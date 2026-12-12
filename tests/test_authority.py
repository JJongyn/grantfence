from __future__ import annotations

import sqlite3
import random
import time

import pytest

from grantfence.errors import (
    AuthenticationError,
    AuthorityDenied,
    AuthorityRevoked,
    IdempotencyConflict,
    InvalidRequest,
    ScopeDenied,
)
from grantfence.store import TOOL_ID


def test_operator_and_agent_credentials_are_separate(env):
    with pytest.raises(AuthenticationError):
        env["store"].revoke(env["root"]["agent_token"], env["root"]["grant_id"])
    with pytest.raises(AuthorityDenied):
        env["store"].perform("forged-token", TOOL_ID,
                             {"document_id": "x", "content": "x"}, "forged")


def test_bearer_capabilities_are_persisted_as_digests_only(env):
    db = sqlite3.connect(env["store"].path)
    try:
        values = [row[0] for row in db.execute("SELECT token_digest FROM credentials")]
        operator_digest = db.execute(
            "SELECT value FROM meta WHERE key='operator_digest'"
        ).fetchone()[0]
    finally:
        db.close()
    assert env["root"]["agent_token"] not in values
    assert all(len(value) == 64 for value in values)
    assert env["operator"] not in operator_digest
    assert len(operator_digest) == 64


def test_expired_grant_is_denied_at_admission(env):
    store, operator = env["store"], env["operator"]
    expiring = store.create_run(operator, env["principal"], [TOOL_ID], time.time() + 0.03)
    time.sleep(0.04)
    with pytest.raises(AuthorityDenied):
        store.perform(expiring["agent_token"], TOOL_ID,
                      {"document_id": "expired", "content": "denied"}, "expired-call")


def test_exact_scope_and_unknown_tool_fail_closed(env):
    with pytest.raises(ScopeDenied):
        env["store"].perform(env["root"]["agent_token"], "demo.unknown", {}, "unknown")
    with pytest.raises(InvalidRequest):
        env["store"].create_run(env["operator"], env["principal"], ["*"], time.time() + 100)
    with pytest.raises(ScopeDenied):
        env["store"].create_run(env["operator"], env["principal"], ["unregistered"], time.time() + 100)


def test_delegation_is_narrower_and_cannot_extend_expiry(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    child_principal = store.enroll_agent(operator, "child")
    with pytest.raises(InvalidRequest):
        store.delegate(root["agent_token"], child_principal, [TOOL_ID], time.time() + 3700)
    with pytest.raises(ScopeDenied):
        store.delegate(root["agent_token"], child_principal, ["other.tool"], time.time() + 100)
    child = store.delegate(root["agent_token"], child_principal, [TOOL_ID], time.time() + 1000)
    assert child["grant_id"] != root["grant_id"]
    receipt = store.revoke(operator, root["grant_id"])
    with pytest.raises(AuthorityRevoked):
        store.perform(child["agent_token"], TOOL_ID,
                      {"document_id": "post", "content": "denied"}, "child-after-revoke")
    assert receipt["outcome"] == "CLOSED"


def test_grandchild_is_invalidated_and_independent_root_for_same_principal_survives(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    child_principal = store.enroll_agent(operator, "child-layer")
    grandchild_principal = store.enroll_agent(operator, "grandchild-layer")
    child = store.delegate(root["agent_token"], child_principal, [TOOL_ID], time.time() + 1000)
    grandchild = store.delegate(child["agent_token"], grandchild_principal,
                                [TOOL_ID], time.time() + 500)
    same_agent_other_root = store.create_run(operator, env["principal"], [TOOL_ID], time.time() + 1200)
    store.revoke(operator, root["grant_id"])
    for token, key in ((child["agent_token"], "child-grand"),
                       (grandchild["agent_token"], "grandchild-grand")):
        with pytest.raises(AuthorityRevoked):
            store.perform(token, TOOL_ID, {"document_id": key, "content": "denied"}, key)
    allowed = store.perform(same_agent_other_root["agent_token"], TOOL_ID,
                            {"document_id": "same-principal-independent-root", "content": "allowed"},
                            "same-principal-root")
    assert allowed["state"] == "COMMITTED"


@pytest.mark.parametrize("seed", [20261211, 9, 44])
def test_seeded_generated_grant_tree_revocation_matches_descendant_set(env, seed):
    """Deterministic bounded property-style check; seed and generator size are recorded here."""
    store, operator, root = env["store"], env["operator"], env["root"]
    rng = random.Random(seed)
    nodes = [{"grant_id": root["grant_id"], "token": root["agent_token"], "parent": None}]
    deadline = time.time() + 1200
    for index in range(24):
        parent = rng.choice(nodes)
        principal = store.enroll_agent(operator, f"seed-{seed}-node-{index}")
        child = store.delegate(parent["token"], principal, [TOOL_ID], deadline)
        nodes.append({"grant_id": child["grant_id"], "token": child["agent_token"],
                      "parent": parent["grant_id"]})
    target = rng.choice(nodes[1:])
    descendants: set[str] = set()
    frontier = [target["grant_id"]]
    while frontier:
        current = frontier.pop()
        descendants.add(current)
        frontier.extend(node["grant_id"] for node in nodes if node["parent"] == current)

    receipt = store.revoke(operator, target["grant_id"], f"seeded_tree_{seed}")
    assert receipt["outcome"] == "CLOSED"
    for index, node in enumerate(nodes):
        args = {"document_id": f"seed-{seed}-{index}", "content": "tree property"}
        if node["grant_id"] in descendants:
            with pytest.raises(AuthorityRevoked):
                store.perform(node["token"], TOOL_ID, args, f"tree-{seed}-{index}")
        else:
            assert store.perform(node["token"], TOOL_ID, args,
                                 f"tree-{seed}-{index}")["state"] == "COMMITTED"


def test_revoke_is_durable_and_idempotent(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    first = store.revoke(operator, root["grant_id"], "test")
    second = store.revoke(operator, root["grant_id"], "test-again")
    assert first == second
    restarted = type(store)(store.path, operator)
    with pytest.raises(AuthorityRevoked):
        restarted.perform(root["agent_token"], TOOL_ID,
                          {"document_id": "post", "content": "denied"}, "post-restart")


def test_idempotency_prevents_duplicate_and_rejects_changed_request(env):
    store, root = env["store"], env["root"]
    args = {"document_id": "one", "content": "first"}
    first = store.perform(root["agent_token"], TOOL_ID, args, "same-key")
    replay = store.perform(root["agent_token"], TOOL_ID, args, "same-key")
    assert first["operation_id"] == replay["operation_id"]
    assert len(store.effects(env["operator"])) == 1
    with pytest.raises(IdempotencyConflict):
        store.perform(root["agent_token"], TOOL_ID,
                      {"document_id": "one", "content": "changed"}, "same-key")
    store.revoke(env["operator"], root["grant_id"])
    with pytest.raises(AuthorityRevoked):
        store.perform(root["agent_token"], TOOL_ID, args, "same-key")


def test_schema_and_payload_limits_fail_before_effect(env):
    store, root = env["store"], env["root"]
    with pytest.raises(InvalidRequest):
        store.perform(root["agent_token"], TOOL_ID,
                      {"document_id": "x", "content": "x", "run_id": "forged"}, "extra")
    with pytest.raises(InvalidRequest):
        store.perform(root["agent_token"], TOOL_ID,
                      {"document_id": "x", "content": "a" * 70_000}, "large")
    assert store.effects(env["operator"]) == []


def test_registered_tool_schema_change_fails_closed(env):
    store, root = env["store"], env["root"]
    db = sqlite3.connect(store.path)
    try:
        db.execute("UPDATE tools SET schema_json='{}' WHERE tool_id=?", (TOOL_ID,))
        db.commit()
    finally:
        db.close()
    with pytest.raises(AuthorityDenied, match="schema changed"):
        store.perform(root["agent_token"], TOOL_ID,
                      {"document_id": "schema-change", "content": "denied"}, "schema-change")


def test_sqlite_busy_during_authorization_fails_closed(env, tmp_path):
    store, root = env["store"], env["root"]
    bounded = type(store)(store.path, env["operator"], timeout_seconds=0.05)
    lock = sqlite3.connect(store.path, isolation_level=None)
    try:
        lock.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            bounded.perform(root["agent_token"], TOOL_ID,
                            {"document_id": "db-busy", "content": "denied"}, "db-busy")
        lock.rollback()
    finally:
        lock.close()
    assert not [e for e in store.effects(env["operator"]) if e["document_id"] == "db-busy"]


