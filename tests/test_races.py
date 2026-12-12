from __future__ import annotations

import threading
import time

import pytest

from grantfence.errors import AuthorityDenied, AuthorityRevoked
from grantfence.store import TOOL_ID


def test_commit_then_revoke_has_effect_before_cutoff(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    result = store.perform(root["agent_token"], TOOL_ID,
                           {"document_id": "ordered-before", "content": "allowed"}, "ordered-before")
    receipt = store.revoke(operator, root["grant_id"])
    assert result["effect"]["committed_seq"] < receipt["cutoff_seq"]


def test_revoke_then_commit_is_denied(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    receipt = store.revoke(operator, root["grant_id"])
    with pytest.raises(AuthorityRevoked):
        store.perform(root["agent_token"], TOOL_ID,
                      {"document_id": "ordered-after", "content": "denied"}, "ordered-after")
    assert not [e for e in store.effects(operator) if e["document_id"] == "ordered-after"]
    assert receipt["outcome"] == "CLOSED"


def test_concurrent_commit_and_revoke_linearize_on_sqlite_writer_lock(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    barrier = threading.Barrier(2)
    result: dict[str, object] = {}

    def commit() -> None:
        barrier.wait()
        try:
            result["call"] = store.perform(
                root["agent_token"], TOOL_ID,
                {"document_id": "race", "content": "benign"}, "concurrent-race",
            )
        except AuthorityDenied as exc:
            result["denied"] = exc.code

    def revoke() -> None:
        barrier.wait()
        result["receipt"] = store.revoke(operator, root["grant_id"], "concurrency_test")

    threads = [threading.Thread(target=commit), threading.Thread(target=revoke)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)
    receipt = result["receipt"]
    effects = [e for e in store.effects(operator) if e["document_id"] == "race"]
    if effects:
        assert len(effects) == 1
        assert effects[0]["committed_seq"] < receipt["cutoff_seq"]
        assert result["call"]["state"] == "COMMITTED"
    else:
        assert result.get("denied") == "AUTHORITY_REVOKED"
    assert receipt["outcome"] == "CLOSED"


def test_concurrent_delegate_and_revoke_never_leaves_usable_child(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    child_principal = store.enroll_agent(operator, "racing-child")
    barrier = threading.Barrier(2)
    result: dict[str, object] = {}

    def delegate() -> None:
        barrier.wait()
        try:
            result["child"] = store.delegate(root["agent_token"], child_principal,
                                             [TOOL_ID], time.time() + 500)
        except AuthorityDenied as exc:
            result["delegate_denied"] = exc.code

    def revoke() -> None:
        barrier.wait()
        result["receipt"] = store.revoke(operator, root["grant_id"], "delegate_race")

    threads = [threading.Thread(target=delegate), threading.Thread(target=revoke)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)
    if "child" in result:
        with pytest.raises(AuthorityRevoked):
            store.perform(result["child"]["agent_token"], TOOL_ID,
                          {"document_id": "racing-child", "content": "denied"}, "child-race")
    else:
        assert result.get("delegate_denied") == "AUTHORITY_REVOKED"
    assert result["receipt"]["outcome"] == "CLOSED"


def test_both_serial_delegate_revoke_orders(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    first_subject = store.enroll_agent(operator, "delegate-first")
    child = store.delegate(root["agent_token"], first_subject, [TOOL_ID], time.time() + 300)
    store.revoke(operator, root["grant_id"])
    with pytest.raises(AuthorityRevoked):
        store.perform(child["agent_token"], TOOL_ID,
                      {"document_id": "delegate-first-then-revoke", "content": "denied"}, "d1")

    second = store.create_run(operator, env["principal"], [TOOL_ID], time.time() + 600)
    second_subject = store.enroll_agent(operator, "revoke-first")
    store.revoke(operator, second["grant_id"])
    with pytest.raises(AuthorityRevoked):
        store.delegate(second["agent_token"], second_subject, [TOOL_ID], time.time() + 300)

