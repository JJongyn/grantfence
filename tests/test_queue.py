from __future__ import annotations

import time

import pytest

from grantfence.errors import AuthorityDenied, AuthorityRevoked, ResourceLimit
from grantfence.store import REMOTE_TOOL_ID


def _job(store, operator, principal):
    grant = store.create_run(operator, principal, [REMOTE_TOOL_ID], time.time() + 3600)
    queued = store.reserve_remote(grant["agent_token"],
        {"document_id": "queued", "content": "benign"}, "queue-key")
    return grant, queued


def test_queue_revoke_fences_queued_and_claim_revalidates(env):
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "queue-agent")
    grant, queued = _job(store, operator, principal)
    assert queued["state"] == "QUEUED"
    receipt = store.revoke(operator, grant["grant_id"])
    assert receipt["outcome"] == "CLOSED"
    db = store._connect()
    try:
        assert db.execute("SELECT state FROM queue_jobs WHERE job_id=?",
                          (queued["job_id"],)).fetchone()[0] == "FENCED"
    finally:
        db.close()
    with pytest.raises(AuthorityRevoked):
        store.claim_remote_job(grant["agent_token"], queued["job_id"])
    assert store.mock_remote_effects() == []


def test_expired_lease_generation_fences_stale_worker(env):
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "lease-agent")
    grant, queued = _job(store, operator, principal)
    old = store.claim_remote_job(grant["agent_token"], queued["job_id"], lease_seconds=0.05)
    time.sleep(0.06)
    new = store.claim_remote_job(grant["agent_token"], queued["job_id"], lease_seconds=2)
    assert new["lease_generation"] == old["lease_generation"] + 1
    with pytest.raises(AuthorityDenied):
        store.reserve_remote_dispatch(grant["agent_token"], queued["job_id"],
                                      old["lease_id"], old["lease_generation"])
    reserved = store.reserve_remote_dispatch(grant["agent_token"], queued["job_id"],
                                             new["lease_id"], new["lease_generation"])
    assert reserved["state"] == "DISPATCH_RESERVED"


def test_revoke_after_reservation_blocks_inflight_delivery_revalidation(env):
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "dispatch-revalidation-agent")
    grant, queued = _job(store, operator, principal)
    lease = store.claim_remote_job(grant["agent_token"], queued["job_id"])
    dispatch = store.reserve_remote_dispatch(grant["agent_token"], queued["job_id"],
                                             lease["lease_id"], lease["lease_generation"])

    revoked = store.revoke(operator, grant["grant_id"])
    assert revoked["outcome"] == "UNKNOWN"
    with pytest.raises(AuthorityRevoked):
        store.mark_remote_dispatch_inflight(grant["agent_token"], queued["job_id"],
                                            dispatch["dispatch_id"])
    assert store.mock_remote_effects() == []
    db = store._connect()
    try:
        assert db.execute("SELECT state FROM queue_jobs WHERE job_id=?",
                          (queued["job_id"],)).fetchone()[0] == "AMBIGUOUS"
    finally:
        db.close()


def test_restart_requeues_unreserved_lease_but_marks_reserved_ambiguous(env):
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "recovery-agent")
    grant, first = _job(store, operator, principal)
    lease = store.claim_remote_job(grant["agent_token"], first["job_id"])
    second = store.reserve_remote(grant["agent_token"],
        {"document_id": "reserved", "content": "possibly delivered"}, "reserved-key")
    lease2 = store.claim_remote_job(grant["agent_token"], second["job_id"])
    dispatch = store.reserve_remote_dispatch(grant["agent_token"], second["job_id"],
                                             lease2["lease_id"], lease2["lease_generation"])
    recovered = store.recover_queue_after_restart()
    assert recovered == {"requeued": 1, "fenced": 0, "ambiguous": 1}
    db = store._connect()
    try:
        assert db.execute("SELECT state FROM queue_jobs WHERE job_id=?",
                          (first["job_id"],)).fetchone()[0] == "QUEUED"
        assert db.execute("SELECT state FROM queue_jobs WHERE job_id=?",
                          (second["job_id"],)).fetchone()[0] == "AMBIGUOUS"
        assert db.execute("SELECT state FROM remote_dispatches WHERE dispatch_id=?",
                          (dispatch["dispatch_id"],)).fetchone()[0] == "AMBIGUOUS"
    finally:
        db.close()
    with pytest.raises(AuthorityDenied):
        store.reserve_remote_dispatch(grant["agent_token"], second["job_id"],
                                      lease2["lease_id"], lease2["lease_generation"])
    requeued_lease = store.claim_remote_job(grant["agent_token"], first["job_id"])
    assert requeued_lease["lease_generation"] > lease["lease_generation"]


def test_queue_capacity_fails_closed_without_creating_extra_work(env, monkeypatch):
    import grantfence.store as store_module

    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "bounded-queue-agent")
    grant = store.create_run(operator, principal, [REMOTE_TOOL_ID], time.time() + 3600)
    monkeypatch.setattr(store_module, "MAX_QUEUE_DEPTH", 1)
    first = store.reserve_remote(grant["agent_token"],
        {"document_id": "bounded-one", "content": "ok"}, "bounded-1")
    with pytest.raises(ResourceLimit):
        store.reserve_remote(grant["agent_token"],
            {"document_id": "bounded-two", "content": "must-not-queue"}, "bounded-2")
    db = store._connect()
    try:
        assert db.execute("SELECT count(*) FROM queue_jobs WHERE state='QUEUED'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM queue_jobs WHERE job_id=?",
                          (first["job_id"],)).fetchone()[0] == 1
    finally:
        db.close()
