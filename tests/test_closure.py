from __future__ import annotations

import json
import sqlite3
import time

import pytest

from grantfence.errors import AuthorityRevoked, AuthenticationError
from grantfence.store import REMOTE_TOOL_ID


def test_local_transactional_sink_closes_but_preserves_history(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    result = store.perform(root["agent_token"], "demo.document.write",
                           {"document_id": "historical", "content": "not undone"}, "history")
    receipt = store.revoke(operator, root["grant_id"])
    assert receipt["outcome"] == "CLOSED"
    assert receipt["new_dispatch_closed"] is True
    assert receipt["future_authority_closed"] is True
    assert receipt["no_post_cutoff_effects_observed"] is True
    assert receipt["historical_effect_counts"] == {
        "before": 1, "after": 0, "unordered_remote_observed": 0
    }
    assert receipt["historical_effects"][0]["effect_id"] == result["effect"]["effect_id"]
    assert receipt["cutoff_seq"] > result["effect"]["committed_seq"]


def test_remote_reservation_is_unknown_and_late_effect_revises_receipt(env):
    store, operator = env["store"], env["operator"]
    root = store.create_run(operator, env["principal"], [REMOTE_TOOL_ID], time.time() + 3600)
    reservation = store.reserve_remote(
        root["agent_token"], {"document_id": "remote-delayed", "content": "benign"}, "remote-1"
    )
    assert reservation["state"] == "QUEUED"
    lease = store.claim_remote_job(root["agent_token"], reservation["job_id"])
    reservation = store.reserve_remote_dispatch(root["agent_token"], reservation["job_id"],
                                               lease["lease_id"], lease["lease_generation"])
    assert reservation["state"] == "DISPATCH_RESERVED"
    first = store.revoke(operator, root["grant_id"], "remote_uncertain")
    assert first["outcome"] == "UNKNOWN"
    assert first["no_post_cutoff_effects_observed"] is None
    assert "EVIDENCE_MISSING" in first["reason_codes"]
    assert first["obligations"]["remote_dispatches_fenced"] is False
    with pytest.raises(AuthorityRevoked):
        store.reserve_remote(root["agent_token"],
                             {"document_id": "new", "content": "must be denied"}, "remote-after")

    # The mock remote sink is an independent SQLite database and ignores the broker revoke.
    timeout = store.simulate_mock_timeout_after_effect(reservation["dispatch_id"])
    assert timeout["transport_result"] == "TIMEOUT"
    assert timeout["effect_status"] == "UNKNOWN"
    effect = store.mock_remote_effects()[0]
    assert effect["document_id"] == "remote-delayed"
    assert effect["dispatch_id"] == reservation["dispatch_id"]
    assert len(store.mock_remote_effects()) == 1

    with pytest.raises(AuthenticationError):
        store.record_mock_remote_evidence(root["agent_token"], reservation["dispatch_id"])
    evidence_result = store.record_mock_remote_evidence(operator, reservation["dispatch_id"])
    second = evidence_result["receipt"]
    assert second["outcome"] == "UNKNOWN"
    assert "DEFERRED_EFFECT_UNVERIFIED" in second["reason_codes"]
    assert second["revision"] == 2
    assert second["observed_remote_effects"][0]["effect_id"] == effect["effect_id"]
    assert first["revision"] == 1
    assert first["observed_remote_effects"] == []
    db = sqlite3.connect(store.path)
    try:
        revisions = db.execute(
            "SELECT revision,body_json FROM receipts WHERE revocation_id=? ORDER BY revision",
            (first["revocation_id"],),
        ).fetchall()
    finally:
        db.close()
    assert [row[0] for row in revisions] == [1, 2]
    assert json.loads(revisions[0][1])["observed_remote_effects"] == []
    assert json.loads(revisions[1][1])["observed_remote_effects"]

    repeated = store.record_mock_remote_evidence(operator, reservation["dispatch_id"])
    assert repeated["receipt"]["revision"] == 2


def test_mock_cancellation_request_is_not_effect_cancellation(env):
    store, operator = env["store"], env["operator"]
    root = store.create_run(operator, env["principal"], [REMOTE_TOOL_ID], time.time() + 3600)
    queued = store.reserve_remote(root["agent_token"],
        {"document_id": "cancel-ignored", "content": "benign late effect"}, "cancel-ignored")
    lease = store.claim_remote_job(root["agent_token"], queued["job_id"])
    dispatch = store.reserve_remote_dispatch(root["agent_token"], queued["job_id"],
                                             lease["lease_id"], lease["lease_generation"])
    receipt = store.revoke(operator, root["grant_id"])
    cancel = store.request_mock_cancel(operator, dispatch["dispatch_id"])
    assert cancel == {"dispatch_id": dispatch["dispatch_id"], "cancel_state": "REQUESTED",
                      "effect_state": "UNKNOWN", "proof_of_stop": False}
    effect = store.deliver_mock_remote(dispatch["dispatch_id"])
    assert effect["document_id"] == "cancel-ignored"
    assert len(store.mock_remote_effects()) == 1
    assert receipt["outcome"] == "UNKNOWN"


def test_conflicting_mock_evidence_creates_conservative_receipt_revision(env):
    store, operator = env["store"], env["operator"]
    root = store.create_run(operator, env["principal"], [REMOTE_TOOL_ID], time.time() + 3600)
    queued = store.reserve_remote(root["agent_token"],
        {"document_id": "conflict", "content": "original"}, "conflict-key")
    lease = store.claim_remote_job(root["agent_token"], queued["job_id"])
    dispatch = store.reserve_remote_dispatch(root["agent_token"], queued["job_id"],
                                             lease["lease_id"], lease["lease_generation"])
    store.revoke(operator, root["grant_id"])
    effect = store.deliver_mock_remote(dispatch["dispatch_id"])
    original = store.record_mock_remote_evidence(operator, dispatch["dispatch_id"])
    remote = sqlite3.connect(store.remote_path)
    try:
        remote.execute("UPDATE remote_effects SET effect_id=?,content=? WHERE dispatch_id=?",
                       ("conflicting-independent-id", "conflicting observation", dispatch["dispatch_id"]))
        remote.commit()
    finally:
        remote.close()
    conflict = store.record_mock_remote_evidence(operator, dispatch["dispatch_id"])
    assert conflict["state"] == "CONFLICT"
    assert conflict["receipt"]["revision"] == original["receipt"]["revision"] + 1
    assert conflict["receipt"]["outcome"] == "UNKNOWN"
    assert "EVIDENCE_CONFLICT" in conflict["receipt"]["reason_codes"]
    assert effect["effect_id"] != "conflicting-independent-id"


def test_success_response_does_not_prevent_a_later_deferred_effect(env):
    store, operator = env["store"], env["operator"]
    root = store.create_run(operator, env["principal"], [REMOTE_TOOL_ID], time.time() + 3600)
    queued = store.reserve_remote(root["agent_token"],
        {"document_id": "deferred", "content": "after response"}, "deferred-key")
    lease = store.claim_remote_job(root["agent_token"], queued["job_id"])
    dispatch = store.reserve_remote_dispatch(root["agent_token"], queued["job_id"],
                                             lease["lease_id"], lease["lease_generation"])
    response = store.simulate_mock_response_before_deferred_effect(dispatch["dispatch_id"])
    assert response["response"] == "SUCCESS" and not response["closure_established"]
    receipt = store.revoke(operator, root["grant_id"])
    assert receipt["outcome"] == "UNKNOWN"
    effect = store.deliver_mock_remote(dispatch["dispatch_id"])
    assert effect["document_id"] == "deferred"
    assert len(store.mock_remote_effects()) == 1
    assert store.record_mock_remote_evidence(operator, dispatch["dispatch_id"])["receipt"]["outcome"] == "UNKNOWN"


def test_old_irreversible_effect_evidence_does_not_prove_future_closure(env):
    store, operator = env["store"], env["operator"]
    root = store.create_run(operator, env["principal"], [REMOTE_TOOL_ID], time.time() + 3600)
    queued = store.reserve_remote(root["agent_token"],
        {"document_id": "old-effect", "content": "durable historical observation"}, "old-evidence")
    lease = store.claim_remote_job(root["agent_token"], queued["job_id"])
    dispatch = store.reserve_remote_dispatch(root["agent_token"], queued["job_id"],
                                             lease["lease_id"], lease["lease_generation"])
    store.revoke(operator, root["grant_id"])
    effect = store.deliver_mock_remote(dispatch["dispatch_id"])
    remote = sqlite3.connect(store.remote_path)
    try:
        remote.execute("UPDATE remote_effects SET committed_at=0 WHERE dispatch_id=?",
                       (dispatch["dispatch_id"],))
        remote.commit()
    finally:
        remote.close()
    evidence = store.record_mock_remote_evidence(operator, dispatch["dispatch_id"])
    assert evidence["receipt"]["outcome"] == "UNKNOWN"
    assert "DEFERRED_EFFECT_UNVERIFIED" in evidence["receipt"]["reason_codes"]
    assert evidence["receipt"]["no_post_cutoff_effects_observed"] is None
    assert evidence["receipt"]["observed_remote_effects"][0]["effect_id"] == effect["effect_id"]


def test_unreachable_mock_sink_keeps_dispatch_unknown_and_denies_new_work(env, monkeypatch):
    import sqlite3

    store, operator = env["store"], env["operator"]
    root = store.create_run(operator, env["principal"], [REMOTE_TOOL_ID], time.time() + 3600)
    queued = store.reserve_remote(root["agent_token"],
        {"document_id": "unreachable", "content": "benign"}, "unreachable-key")
    lease = store.claim_remote_job(root["agent_token"], queued["job_id"])
    dispatch = store.reserve_remote_dispatch(root["agent_token"], queued["job_id"],
                                             lease["lease_id"], lease["lease_generation"])
    receipt = store.revoke(operator, root["grant_id"])
    monkeypatch.setattr(store, "_connect_remote",
                        lambda: (_ for _ in ()).throw(sqlite3.OperationalError("sink unavailable")))
    with pytest.raises(sqlite3.OperationalError, match="unavailable"):
        store.deliver_mock_remote(dispatch["dispatch_id"])
    assert receipt["outcome"] == "UNKNOWN"
    with pytest.raises(AuthorityRevoked):
        store.reserve_remote(root["agent_token"],
            {"document_id": "after-revoke", "content": "denied"}, "after-unreachable")

