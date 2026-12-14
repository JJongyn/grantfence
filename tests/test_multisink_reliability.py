from __future__ import annotations

import json
import hashlib
import hmac
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from grantfence.errors import AuthorityRevoked
from grantfence.remote_fence import (RemoteFenceClient, RemoteFenceStore, _canonical,
                                    _subkey, canonical_digest, create_key_file, load_key_file)
from grantfence.store import AuthorityStore, _fence_retry_delay, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_sink(store, tmp_path, name):
    key_file = tmp_path / f"{name}.key"
    create_key_file(key_file)
    key = load_key_file(key_file)
    database = tmp_path / f"{name}.sqlite3"
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    process = subprocess.Popen([sys.executable, "-m", "grantfence.remote_fence", "serve",
        "--database", str(database), "--sink-id", name, "--key-file", str(key_file),
        "--port", str(port), "--broker-id", store.broker_id], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = RemoteFenceClient(endpoint, name, key, broker_id=store.broker_id)
    for _ in range(150):
        if process.poll() is not None:
            raise AssertionError(f"sink process {name} exited during startup")
        try:
            client.request("/healthz")
            return {"id": name, "key_file": key_file, "key": key, "db": database,
                    "endpoint": endpoint, "process": process, "client": client}
        except Exception:
            time.sleep(.02)
    process.terminate()
    process.wait(timeout=3)
    raise AssertionError(f"sink process {name} did not become ready")


def _restart_sink(store, sink):
    port = urlsplit(sink["endpoint"]).port
    endpoint = f"http://127.0.0.1:{port}"
    process = subprocess.Popen([sys.executable, "-m", "grantfence.remote_fence", "serve",
        "--database", str(sink["db"]), "--sink-id", sink["id"], "--key-file", str(sink["key_file"]),
        "--port", str(port), "--broker-id", store.broker_id], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = RemoteFenceClient(endpoint, sink["id"], sink["key"], broker_id=store.broker_id)
    for _ in range(150):
        if process.poll() is not None:
            raise AssertionError("restarted sink process exited during startup")
        try:
            client.request("/healthz")
            return {**sink, "endpoint": endpoint, "process": process, "client": client}
        except Exception:
            time.sleep(.02)
    process.terminate()
    process.wait(timeout=3)
    raise AssertionError("sink process did not recover")


@pytest.fixture
def multisink(tmp_path):
    operator = new_operator_token()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    token_path = state / "operator.token"
    token_path.write_text(operator + "\n", encoding="utf-8")
    token_path.chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    sinks = [_start_sink(store, tmp_path, "sink-a"), _start_sink(store, tmp_path, "sink-b")]
    principal = store.enroll_agent(operator, "multi-sink-agent")
    routes = []
    for index, sink in enumerate(sinks):
        descriptor = {"name": f"append_{index}", "inputSchema": {"type": "object",
            "properties": {"note": {"type": "string"}}, "required": ["note"],
            "additionalProperties": False}}
        route = store.register_mcp_tool(operator, f"fixture.sink{index}.append", "fixture",
                                        "write", descriptor)
        store.register_trusted_sink(operator, sink["id"], sink["endpoint"], sink["key_file"],
                                    f"credential-{index}")
        store.bind_cooperative_route(operator, route["tool_id"], sink["id"])
        routes.append(route)
    grant = store.create_run(operator, principal, [route["tool_id"] for route in routes],
                             time.time() + 600)
    result = {"store": store, "operator": operator, "sinks": sinks, "routes": routes,
              "grant": grant, "tmp_path": tmp_path, "state": state}
    try:
        yield result
    finally:
        for sink in sinks:
            if sink["process"].poll() is None:
                sink["process"].terminate()
                sink["process"].wait(timeout=5)


def _dispatch(env, index, operation_id, note):
    store, grant, route = env["store"], env["grant"], env["routes"][index]
    job = store.reserve_remote(grant["agent_token"], {"note": note}, operation_id,
        tool_id=route["tool_id"], descriptor_hash=route["descriptor_hash"])
    lease = store.claim_remote_job(grant["agent_token"], job["job_id"])
    dispatch = store.reserve_remote_dispatch(grant["agent_token"], job["job_id"],
        lease["lease_id"], lease["lease_generation"])
    store.mark_remote_dispatch_inflight(grant["agent_token"], job["job_id"], dispatch["dispatch_id"])
    return job, dispatch


def _sink_rows(sink, table, sql, params=()):
    with sqlite3.connect(f"file:{sink['db']}?mode=ro", uri=True) as db:
        return db.execute(sql, params).fetchall()


def test_two_sinks_partial_failure_recovers_without_erasing_evidence(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    committed_job, committed_dispatch = _dispatch(env, 0, "historical-a", "committed before cutoff")
    store.execute_cooperative_remote(grant["agent_token"], committed_job["job_id"],
                                     committed_dispatch["dispatch_id"])
    pending_a, _ = _dispatch(env, 0, "old-epoch-a", "must be fenced on sink a")
    pending_job, _ = _dispatch(env, 1, "old-epoch-b", "must be fenced")
    second = env["sinks"][1]
    second["process"].terminate()
    second["process"].wait(timeout=5)

    initial = store.revoke(operator, grant["grant_id"])
    assert initial["outcome"] == "UNKNOWN"
    delivered = store.sync_cooperative_fences(operator, initial["revocation_id"])
    assert delivered == {"delivered": 1, "unresolved": 1, "remaining": 1}
    partial = store.receipt(operator, initial["revocation_id"])
    assert partial["outcome"] == "UNKNOWN"
    assert [(f["sink_id"], f["state"]) for f in partial["cooperative_fences"]] == [
        ("sink-a", "ACKNOWLEDGED"), ("sink-b", "PENDING")]
    assert partial["cooperative_fences"][0]["ack"]["issuer"] == "sink-a"
    assert _sink_rows(env["sinks"][0], "effects", "SELECT operation_id FROM effects") == [
        (committed_job["job_id"],)]
    route_a = env["routes"][0]
    stale_a = env["sinks"][0]["client"].request("/v1/operations/reserve", {
        "operation_id": pending_a["job_id"], "grant_id": grant["grant_id"], "epoch": 1,
        "payload": {"tool_id": route_a["tool_id"], "route_revision": route_a["route_revision"],
                    "descriptor_hash": route_a["descriptor_hash"],
                    "arguments": {"note": "must be fenced on sink a"}},
    }, method="POST")
    assert stale_a["state"] == "DENIED_FENCED"

    second.update(_restart_sink(store, second))
    recovered = store.sync_cooperative_fences(operator, initial["revocation_id"])
    assert recovered == {"delivered": 1, "unresolved": 0, "remaining": 0}
    final = store.receipt(operator, initial["revocation_id"])
    assert final["outcome"] == "CLOSED" and final["external_closure"] == "SCOPED_VERIFIED"
    assert [f["state"] for f in final["cooperative_fences"]] == ["ACKNOWLEDGED", "ACKNOWLEDGED"]
    assert final["revision"] > partial["revision"]
    history = store._connect()
    try:
        revisions = history.execute("SELECT outcome FROM receipts WHERE revocation_id=? ORDER BY revision",
                                    (initial["revocation_id"],)).fetchall()
    finally:
        history.close()
    assert revisions[0][0] == "UNKNOWN" and revisions[-1][0] == "CLOSED"
    assert _sink_rows(env["sinks"][0], "effects", "SELECT operation_id FROM effects") == [
        (committed_job["job_id"],)]
    assert _sink_rows(second, "effects", "SELECT operation_id FROM effects") == []
    assert _sink_rows(second, "operations", "SELECT state FROM operations WHERE operation_id=?",
                      (pending_job["job_id"],)) == [("DENIED_FENCED",)]
    route_b = env["routes"][1]
    stale_b = second["client"].request("/v1/operations/reserve", {
        "operation_id": pending_job["job_id"], "grant_id": grant["grant_id"], "epoch": 1,
        "payload": {"tool_id": route_b["tool_id"], "route_revision": route_b["route_revision"],
                    "descriptor_hash": route_b["descriptor_hash"],
                    "arguments": {"note": "must be fenced"}},
    }, method="POST")
    assert stale_b["state"] == "DENIED_FENCED"
    assert _sink_rows(env["sinks"][0], "effects", "SELECT count(*) FROM effects WHERE operation_id=?",
                      (pending_a["job_id"],)) == [(0,)]
    assert _sink_rows(second, "effects", "SELECT count(*) FROM effects WHERE operation_id=?",
                      (pending_job["job_id"],)) == [(0,)]


def test_broker_restart_preserves_partial_ack_then_recovers_other_sink(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    _dispatch(env, 0, "broker-restart-a", "first sink")
    _dispatch(env, 1, "broker-restart-b", "second sink")
    sink_b = env["sinks"][1]
    sink_b["process"].terminate()
    sink_b["process"].wait(timeout=5)
    receipt = store.revoke(operator, grant["grant_id"])
    partial = store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert partial["delivered"] == 1 and partial["remaining"] == 1
    before_restart = store.receipt(operator, receipt["revocation_id"])
    ack_a = before_restart["cooperative_fences"][0]["ack"]

    broker_port = _port()
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(env["state"]), "--port", str(broker_port)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    endpoint = f"http://127.0.0.1:{broker_port}"
    try:
        for _ in range(150):
            if broker.poll() is not None:
                raise AssertionError("Broker exited during restart recovery test")
            try:
                urllib.request.urlopen(endpoint + "/healthz", timeout=.2).close()
                break
            except Exception:
                time.sleep(.02)
        else:
            raise AssertionError("restarted Broker did not become healthy")
        after_restart = store.receipt(operator, receipt["revocation_id"])
        assert after_restart["outcome"] == "UNKNOWN"
        assert after_restart["cooperative_fences"][0]["ack"] == ack_a
        sink_b.update(_restart_sink(store, sink_b))
        request = urllib.request.Request(endpoint + "/v1/operator/cooperative-fences/sync",
            data=json.dumps({"revocation_id": receipt["revocation_id"], "force": True}).encode(),
            headers={"Authorization": f"Bearer {operator}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            delivery = json.loads(response.read())
        assert delivery["remaining"] == 0
        final = store.receipt(operator, receipt["revocation_id"])
        assert final["outcome"] == "CLOSED"
        assert final["cooperative_fences"][0]["ack"] == ack_a
        with store.transaction() as tx:
            revisions = tx.execute("SELECT outcome FROM receipts WHERE revocation_id=? ORDER BY revision",
                                    (receipt["revocation_id"],)).fetchall()
        assert revisions[0]["outcome"] == "UNKNOWN" and revisions[-1]["outcome"] == "CLOSED"
    finally:
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=5)


def test_two_sink_lost_ack_recovers_after_broker_restart_without_duplicate_effect(multisink, monkeypatch):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    jobs = []
    for index in range(2):
        job, dispatch = _dispatch(env, index, f"dual-lost-ack-{index}", f"effect-{index}")
        terminal = store.execute_cooperative_remote(grant["agent_token"], job["job_id"],
                                                    dispatch["dispatch_id"])
        assert terminal["state"] == "COMMITTED"
        jobs.append(job)
    receipt = store.revoke(operator, grant["grant_id"])
    original = RemoteFenceClient.request
    dropped = {"done": False}

    def lose_sink_b_ack(self, path, body=None, *, method="GET"):
        response = original(self, path, body, method=method)
        if path == "/v1/fences" and self.sink_id == "sink-b" and not dropped["done"]:
            dropped["done"] = True
            raise TimeoutError("simulated response loss after sink commit")
        return response

    monkeypatch.setattr(RemoteFenceClient, "request", lose_sink_b_ack)
    partial_delivery = store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert dropped["done"] and partial_delivery["delivered"] == 1
    partial = store.receipt(operator, receipt["revocation_id"])
    assert partial["outcome"] == "UNKNOWN"
    assert [item["state"] for item in partial["cooperative_fences"]] == [
        "ACKNOWLEDGED", "PENDING"]
    assert _sink_rows(env["sinks"][1], "fence_history",
        "SELECT count(*) FROM fence_history WHERE revocation_id=? AND grant_id=?",
        (receipt["revocation_id"], grant["grant_id"])) == [(1,)]
    assert _sink_rows(env["sinks"][1], "effects",
        "SELECT count(*) FROM effects WHERE operation_id=?", (jobs[1]["job_id"],)) == [(1,)]

    monkeypatch.setattr(RemoteFenceClient, "request", original)
    broker_port = _port()
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(env["state"]), "--port", str(broker_port)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    endpoint = f"http://127.0.0.1:{broker_port}"
    try:
        for _ in range(150):
            if broker.poll() is not None:
                raise AssertionError("Broker exited during dual lost-ACK recovery")
            try:
                urllib.request.urlopen(endpoint + "/healthz", timeout=.2).close()
                break
            except Exception:
                time.sleep(.02)
        else:
            raise AssertionError("restarted Broker did not become healthy")

        barrier = threading.Barrier(3)
        results = []
        failures = []
        def reconcile():
            request = urllib.request.Request(endpoint + "/v1/operator/cooperative-fences/sync",
                data=json.dumps({"revocation_id": receipt["revocation_id"], "force": True}).encode(),
                headers={"Authorization": f"Bearer {operator}", "Content-Type": "application/json"})
            barrier.wait()
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    results.append(json.loads(response.read()))
            except Exception as exc:
                failures.append(type(exc).__name__)
        threads = [threading.Thread(target=reconcile) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=8)
            assert not thread.is_alive()
        assert not failures
        assert sum(item["delivered"] for item in results) == 1
        final = store.receipt(operator, receipt["revocation_id"])
        assert final["outcome"] == "CLOSED" and final["revision"] > partial["revision"]
        assert [item["state"] for item in final["cooperative_fences"]] == [
            "ACKNOWLEDGED", "ACKNOWLEDGED"]
        for index, job in enumerate(jobs):
            assert _sink_rows(env["sinks"][index], "effects",
                "SELECT count(*) FROM effects WHERE operation_id=?", (job["job_id"],)) == [(1,)]
    finally:
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=5)


def test_independent_grant_survives_multi_sink_fencing(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    independent_id = store.enroll_agent(operator, "independent-grant")
    independent = store.create_run(operator, independent_id,
        [env["routes"][0]["tool_id"]], time.time() + 600)
    independent_env = {**env, "grant": independent}
    job, dispatch = _dispatch(independent_env, 0, "independent-after-multi-revoke", "still allowed")
    result = store.execute_cooperative_remote(independent["agent_token"], job["job_id"],
                                               dispatch["dispatch_id"])
    assert result["state"] == "COMMITTED"
    assert _sink_rows(env["sinks"][0], "effects", "SELECT operation_id FROM effects WHERE operation_id=?",
                      (job["job_id"],)) == [(job["job_id"],)]


def test_unfenced_generic_mcp_route_keeps_mixed_scope_unknown(multisink):
    env = multisink
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "mixed-profile-agent")
    generic = store.register_mcp_tool(operator, "fixture.generic.write", "generic-upstream",
        "write", {"name": "write", "inputSchema": {"type": "object", "properties": {},
        "additionalProperties": False}})
    grant = store.create_run(operator, principal,
        [env["routes"][0]["tool_id"], generic["tool_id"]], time.time() + 600)
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    final = store.receipt(operator, receipt["revocation_id"])
    assert final["outcome"] == "UNKNOWN"
    assert final["external_closure"] == "UNKNOWN"
    assert final["route_coverage"] == {
        "cooperative": [env["routes"][0]["tool_id"]],
        "unfenced_mcp": [generic["tool_id"]],
    }
    snapshot = store.console_snapshot(operator)
    receipt_view = next(item for item in snapshot["receipts"]
                        if item["revocation_id"] == receipt["revocation_id"])
    assert receipt_view["route_coverage"] == final["route_coverage"]


def test_fence_network_delivery_is_bounded_concurrent(multisink, monkeypatch):
    from grantfence.remote_fence import RemoteFenceClient

    env = multisink
    receipt = env["store"].revoke(env["operator"], env["grant"]["grant_id"])
    rendezvous = threading.Barrier(2)
    original = RemoteFenceClient.request

    def synchronized_request(self, path, body=None, *, method="GET"):
        if path == "/v1/fences":
            rendezvous.wait(timeout=3)
        return original(self, path, body, method=method)

    monkeypatch.setattr(RemoteFenceClient, "request", synchronized_request)
    result = env["store"].sync_cooperative_fences(env["operator"], receipt["revocation_id"])
    assert result == {"delivered": 2, "unresolved": 0, "remaining": 0}


def test_sink_recovers_after_saturated_failure_counter(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    sink = env["sinks"][1]
    sink["process"].terminate()
    sink["process"].wait(timeout=5)
    receipt = store.revoke(operator, grant["grant_id"])
    for _ in range(6):
        store.sync_cooperative_fences(operator, receipt["revocation_id"])
    pending = store.receipt(operator, receipt["revocation_id"])
    failed_fence = next(fence for fence in pending["cooperative_fences"] if fence["sink_id"] == "sink-b")
    assert pending["outcome"] == "UNKNOWN" and failed_fence["state"] == "PENDING"
    assert failed_fence["attempts"] == 5
    db = store._connect()
    try:
        attempts = db.execute("SELECT attempts FROM fence_outbox WHERE revocation_id=? AND sink_id='sink-b'",
                              (receipt["revocation_id"],)).fetchone()[0]
    finally:
        db.close()
    assert attempts == 5
    sink.update(_restart_sink(store, sink))
    assert store.sync_cooperative_fences(operator, receipt["revocation_id"])["remaining"] == 0
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def _resign(document, key):
    unsigned = {name: value for name, value in document.items() if name != "auth"}
    mac = hmac.new(_subkey(key, b"evidence"), _canonical(unsigned), hashlib.sha256).hexdigest()
    return {**unsigned, "auth": {"scheme": "HMAC-SHA256", "key_id": document["issuer"], "mac": mac}}


@pytest.mark.parametrize("attack", ["bad_mac", "authenticated_incomplete", "cross_sink_substitution"])
def test_adversarial_sink_response_cannot_erase_other_ack(multisink, monkeypatch, attack):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    for index in range(2):
        _dispatch(env, index, f"adversarial-op-{index}", f"payload-{index}")
    receipt = store.revoke(operator, grant["grant_id"])
    second_key = env["sinks"][1]["key"]
    original = RemoteFenceClient.request
    captured_a = {}
    captured_a_event = threading.Event()

    def adversarial_response(self, path, body=None, *, method="GET"):
        response = original(self, path, body, method=method)
        if path != "/v1/fences":
            return response
        if self.sink_id == "sink-a":
            captured_a["ack"] = response["proof"]
            captured_a_event.set()
            return response
        if attack == "cross_sink_substitution":
            assert captured_a_event.wait(timeout=3)
            return {**response, "proof": captured_a["ack"]}
        proof = dict(response["proof"])
        if attack == "bad_mac":
            proof["auth"] = {**proof["auth"], "mac": "0" * 64}
        else:
            proof["obligation_ids"] = []
            proof = _resign(proof, second_key)
        return {**response, "proof": proof}

    monkeypatch.setattr(RemoteFenceClient, "request", adversarial_response)
    result = store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert result["delivered"] == 1 and result["unresolved"] == 1
    partial = store.receipt(operator, receipt["revocation_id"])
    assert partial["outcome"] == "UNKNOWN"
    assert [(row["sink_id"], row["state"]) for row in partial["cooperative_fences"]] == [
        ("sink-a", "ACKNOWLEDGED"), ("sink-b", "PENDING")]
    assert partial["cooperative_fences"][0]["ack"]["issuer"] == "sink-a"
    monkeypatch.setattr(RemoteFenceClient, "request", original)
    assert store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)["remaining"] == 0
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def test_global_delivery_leases_prevent_duplicate_workers_across_store_instances(multisink, monkeypatch):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    other_store = AuthorityStore(env["state"] / "grantfence.sqlite3", operator)
    receipt = store.revoke(operator, grant["grant_id"])
    original = RemoteFenceClient.request
    release = threading.Event()
    failures = []
    reached_count = 0
    reached_lock = threading.Lock()

    def held_request(self, path, body=None, *, method="GET"):
        nonlocal reached_count
        if path == "/v1/fences":
            with reached_lock:
                reached_count += 1
                if reached_count == 2:
                    both_entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test release gate timed out")
        return original(self, path, body, method=method)

    monkeypatch.setattr(RemoteFenceClient, "request", held_request)

    def first_sync():
        try:
            failures.append(store.sync_cooperative_fences(operator, receipt["revocation_id"]))
        except Exception as exc:  # pragma: no cover - reported by assertion below
            failures.append(exc)

    both_entered = threading.Event()
    worker = threading.Thread(target=first_sync)
    worker.start()
    assert both_entered.wait(timeout=5)
    db = store._connect()
    try:
        assert db.execute("SELECT count(*) FROM fence_delivery_slots").fetchone()[0] == 2
    finally:
        db.close()
    duplicate = other_store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert duplicate == {"delivered": 0, "unresolved": 0, "remaining": 2}
    release.set()
    worker.join(timeout=8)
    assert not worker.is_alive()
    assert failures == [{"delivered": 2, "unresolved": 0, "remaining": 0}]
    db = store._connect()
    try:
        assert db.execute("SELECT count(*) FROM fence_delivery_slots").fetchone()[0] == 0
    finally:
        db.close()


def test_expired_lease_rejects_late_conflicting_response(multisink, monkeypatch):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    original = RemoteFenceClient.request
    first_response = threading.Event()
    release_old = threading.Event()
    seen = 0
    lock = threading.Lock()

    def delayed_bad_response(self, path, body=None, *, method="GET"):
        nonlocal seen
        response = original(self, path, body, method=method)
        if path == "/v1/fences":
            with lock:
                seen += 1
                first = seen == 1
            if first:
                first_response.set()
                if not release_old.wait(timeout=5):
                    raise TimeoutError("test release gate timed out")
                response["proof"]["auth"]["mac"] = "f" * 64
        return response

    monkeypatch.setattr(RemoteFenceClient, "request", delayed_bad_response)
    old_result = []
    old_worker = threading.Thread(target=lambda: old_result.append(
        store.sync_cooperative_fences(operator, receipt["revocation_id"])))
    old_worker.start()
    assert first_response.wait(timeout=5)
    db = store._connect()
    try:
        db.execute("UPDATE fence_delivery_slots SET lease_until=0")
    finally:
        db.close()
    recovered = store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)
    assert recovered["delivered"] == 2
    release_old.set()
    old_worker.join(timeout=8)
    assert not old_worker.is_alive()
    assert old_result[0]["unresolved"] >= 1
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def test_retry_backoff_is_bounded_and_force_retry_is_operator_available(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    assert [_fence_retry_delay(n) for n in (1, 2, 3, 4, 5, 40)] == [0.5, 1.0, 2.0, 4.0, 8.0, 8.0]
    sink = env["sinks"][1]
    sink["process"].terminate()
    sink["process"].wait(timeout=5)
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)
    db = store._connect()
    try:
        retry = db.execute("SELECT next_attempt_at,attempts FROM fence_outbox "
                            "WHERE revocation_id=? AND sink_id='sink-b'",
                            (receipt["revocation_id"],)).fetchone()
        assert retry["next_attempt_at"] > time.time() and retry["attempts"] == 1
    finally:
        db.close()
    deferred = store.sync_cooperative_fences(operator, receipt["revocation_id"], force=False)
    assert deferred == {"delivered": 0, "unresolved": 0, "remaining": 1}
    sink.update(_restart_sink(store, sink))
    assert store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)["remaining"] == 0


def test_schema_v9_migrates_current_fence_verification(tmp_path):
    operator = new_operator_token()
    database = tmp_path / "migrating.sqlite3"
    store = AuthorityStore(database, operator)
    with store.transaction() as tx:
        tx.execute("DROP TABLE fence_delivery_slots")
        tx.execute("DROP TABLE current_fence_verifications")
        tx.execute("ALTER TABLE fence_outbox DROP COLUMN next_attempt_at")
        tx.execute("ALTER TABLE fence_outbox DROP COLUMN route_manifest_json")
        tx.execute("ALTER TABLE fence_outbox DROP COLUMN route_manifest_digest")
        tx.execute("UPDATE meta SET value='9' WHERE key='schema_version'")
    migrated = AuthorityStore(database, operator)
    with migrated.transaction() as tx:
        assert tx.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "10"
        columns = {row[1] for row in tx.execute("PRAGMA table_info(fence_outbox)")}
        assert "next_attempt_at" in columns
        assert tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='fence_delivery_slots'").fetchone()
        assert tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='current_fence_verifications'").fetchone()
        outbox_columns = {row[1] for row in tx.execute("PRAGMA table_info(fence_outbox)")}
        assert {"route_manifest_json", "route_manifest_digest"} <= outbox_columns


def test_fixed_seed_100_iteration_reservation_revocation_campaign(multisink):
    env = multisink
    store, operator = env["store"], env["operator"]
    route = env["routes"][0]
    principal = store.enroll_agent(operator, "100-iteration-race-agent")
    rng = random.Random(20261213)
    strategies = ["reservation_first"] * 25 + ["revocation_first"] * 25 + ["barrier_race"] * 50
    rng.shuffle(strategies)
    observations = []

    for iteration, strategy in enumerate(strategies):
        grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 1800)
        gate = threading.Barrier(3)
        reservation_done = threading.Event()
        revocation_done = threading.Event()
        result = {}

        def reserve():
            gate.wait()
            if strategy == "revocation_first":
                revocation_done.wait(timeout=5)
            try:
                result["reservation"] = store.reserve_remote(grant["agent_token"],
                    {"note": f"race-{iteration}"}, f"fixed-seed-{iteration}",
                    tool_id=route["tool_id"], descriptor_hash=route["descriptor_hash"])
            except Exception as exc:
                result["reservation_error"] = type(exc).__name__
            finally:
                reservation_done.set()

        def revoke():
            gate.wait()
            if strategy == "reservation_first":
                reservation_done.wait(timeout=5)
            result["receipt"] = store.revoke(operator, grant["grant_id"],
                                             f"race_iteration_{iteration}")
            revocation_done.set()

        threads = [threading.Thread(target=reserve), threading.Thread(target=revoke)]
        for thread in threads:
            thread.start()
        gate.wait()
        for thread in threads:
            thread.join(timeout=8)
            assert not thread.is_alive(), f"race iteration {iteration} did not finish"
        receipt = result["receipt"]
        accepted = "reservation" in result
        assert accepted or result.get("reservation_error") == "AuthorityRevoked"
        db = store._connect()
        try:
            row = db.execute("SELECT created_seq FROM cooperative_obligations WHERE job_id=?",
                             (result["reservation"]["job_id"],)).fetchone() if accepted else None
            cutoff = db.execute("SELECT cutoff_seq FROM revocations WHERE revocation_id=?",
                                (receipt["revocation_id"],)).fetchone()[0]
            frozen = db.execute("SELECT obligations_json FROM fence_outbox WHERE revocation_id=? "
                                "AND sink_id='sink-a'", (receipt["revocation_id"],)).fetchone()[0]
        finally:
            db.close()
        if accepted:
            assert row is not None and row["created_seq"] < cutoff
            assert result["reservation"]["job_id"] in {
                item["operation_id"] for item in json.loads(frozen)}
        else:
            assert not json.loads(frozen)
        delivery = store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)
        assert delivery["remaining"] == 0
        observations.append({"iteration": iteration, "strategy": strategy,
                             "reservation": "ACCEPTED_BEFORE_CUTOFF" if accepted else "DENIED_AFTER_CUTOFF",
                             "cutoff_seq": cutoff})

    assert len(observations) == 100
    assert sum(item["reservation"] == "ACCEPTED_BEFORE_CUTOFF" for item in observations
               if item["strategy"] == "reservation_first") == 25
    assert sum(item["reservation"] == "DENIED_AFTER_CUTOFF" for item in observations
               if item["strategy"] == "revocation_first") == 25
    (env["tmp_path"] / "reservation-revocation-stress.json").write_text(
        json.dumps({"seed": 20261213, "iterations": len(observations),
                    "strategies": {name: sum(item["strategy"] == name for item in observations)
                                   for name in sorted(set(strategies))},
                    "accepted_pre_cutoff": sum(item["reservation"] == "ACCEPTED_BEFORE_CUTOFF"
                                               for item in observations),
                    "denied_post_cutoff": sum(item["reservation"] == "DENIED_AFTER_CUTOFF"
                                               for item in observations),
                    "observations": observations}, indent=2) + "\n", encoding="utf-8")


def test_fixed_seed_145_iteration_final_gate_race_campaign(multisink, monkeypatch):
    env = multisink
    store, operator = env["store"], env["operator"]
    route = env["routes"][0]
    principal = store.enroll_agent(operator, "final-gate-campaign-agent")
    child_subject = store.enroll_agent(operator, "final-gate-campaign-child")
    rng = random.Random(20261214)
    plan = (["delegation_vs_parent_revoke"] * 25 + ["route_rebind_vs_admission"] * 25
        + ["duplicate_revoke"] * 25 + ["delivery_vs_reconciliation"] * 25
        + ["restart_after_cutoff"] * 10 + ["restart_after_sink_commit"] * 10
        + ["late_old_epoch_vs_fence"] * 25)
    rng.shuffle(plan)
    observations = []

    def drain(revocation):
        for _ in range(8):
            result = store.sync_cooperative_fences(operator, revocation, force=True)
            if result["remaining"] == 0:
                return result
        raise AssertionError(f"fence outbox did not drain for revocation {revocation}")

    def broker_start():
        port = _port()
        process = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
            str(env["state"]), "--port", str(port)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        endpoint = f"http://127.0.0.1:{port}"
        for _ in range(150):
            if process.poll() is not None:
                raise AssertionError("campaign Broker process exited during startup")
            try:
                urllib.request.urlopen(endpoint + "/healthz", timeout=.2).close()
                return process, endpoint
            except Exception:
                time.sleep(.02)
        process.terminate()
        process.wait(timeout=3)
        raise AssertionError("campaign Broker process did not become healthy")

    def sync_over_http(endpoint, revocation):
        request = urllib.request.Request(endpoint + "/v1/operator/cooperative-fences/sync",
            data=json.dumps({"revocation_id": revocation, "force": True}).encode(),
            headers={"Authorization": f"Bearer {operator}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read())

    for iteration, scenario in enumerate(plan):
        if scenario == "delegation_vs_parent_revoke":
            parent = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            gate = threading.Barrier(3)
            outcome = {}
            def delegate():
                gate.wait()
                try:
                    outcome["child"] = store.delegate(parent["agent_token"], child_subject,
                        [route["tool_id"]], time.time() + 300)
                except Exception as exc:
                    outcome["delegate_error"] = type(exc).__name__
            def revoke_parent():
                gate.wait()
                outcome["receipt"] = store.revoke(operator, parent["grant_id"],
                    f"campaign_delegation_{iteration}")
            workers = [threading.Thread(target=delegate), threading.Thread(target=revoke_parent)]
            for worker in workers:
                worker.start()
            gate.wait()
            for worker in workers:
                worker.join(timeout=5)
                assert not worker.is_alive()
            child_state = None
            if "child" in outcome:
                with store.transaction() as tx:
                    child_state = tx.execute("SELECT state FROM grants WHERE grant_id=?",
                        (outcome["child"]["grant_id"],)).fetchone()[0]
                assert child_state == "REVOKED"
            else:
                assert outcome.get("delegate_error") in {"AuthorityRevoked", "AuthorityDenied"}
            drain(outcome["receipt"]["revocation_id"])
            observed_order = "DELEGATION_THEN_CASCADE" if child_state else "REVOKE_THEN_DENY"

        elif scenario == "route_rebind_vs_admission":
            with store.transaction() as tx:
                current_sink = tx.execute("SELECT sink_id FROM cooperative_routes WHERE tool_id=?",
                    (route["tool_id"],)).fetchone()[0]
            target_sink = next(item["id"] for item in env["sinks"] if item["id"] != current_sink)
            store.bind_cooperative_route(operator, route["tool_id"], current_sink)
            grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            gate = threading.Barrier(3)
            outcome = {}
            def reserve():
                gate.wait()
                outcome["job"] = store.reserve_remote(grant["agent_token"],
                    {"note": f"route-race-{iteration}"}, f"route-race-{iteration}",
                    tool_id=route["tool_id"], descriptor_hash=route["descriptor_hash"])
            def rebind():
                gate.wait()
                try:
                    outcome["binding"] = store.bind_cooperative_route(operator,
                        route["tool_id"], target_sink)
                except Exception as exc:
                    outcome["bind_error"] = type(exc).__name__
            workers = [threading.Thread(target=reserve), threading.Thread(target=rebind)]
            for worker in workers:
                worker.start()
            gate.wait()
            for worker in workers:
                worker.join(timeout=5)
                assert not worker.is_alive()
            with store.transaction() as tx:
                obligation = tx.execute("SELECT sink_id FROM cooperative_obligations WHERE job_id=?",
                    (outcome["job"]["job_id"],)).fetchone()
                binding = tx.execute("SELECT sink_id FROM cooperative_routes WHERE tool_id=?",
                    (route["tool_id"],)).fetchone()
            assert obligation["sink_id"] == binding["sink_id"]
            if "binding" not in outcome:
                assert outcome["bind_error"] == "IdempotencyConflict"
            receipt = store.revoke(operator, grant["grant_id"], f"campaign_route_{iteration}")
            drain(receipt["revocation_id"])
            observed_order = "ADMISSION_THEN_REBIND_BLOCKED" if "binding" not in outcome else "REBIND_THEN_ADMISSION"

        elif scenario == "duplicate_revoke":
            grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            gate = threading.Barrier(3)
            receipts = []
            def revoke_same():
                gate.wait()
                receipts.append(store.revoke(operator, grant["grant_id"],
                    f"campaign_duplicate_{iteration}"))
            workers = [threading.Thread(target=revoke_same) for _ in range(2)]
            for worker in workers:
                worker.start()
            gate.wait()
            for worker in workers:
                worker.join(timeout=5)
                assert not worker.is_alive()
            assert len({item["revocation_id"] for item in receipts}) == 1
            with store.transaction() as tx:
                assert tx.execute("SELECT count(*) FROM revocations WHERE grant_id=?",
                    (grant["grant_id"],)).fetchone()[0] == 1
            drain(receipts[0]["revocation_id"])
            observed_order = "SINGLE_REVOCATION_ID"

        elif scenario == "delivery_vs_reconciliation":
            grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            job, _dispatch_id = _dispatch({**env, "grant": grant}, 0,
                f"reconcile-race-{iteration}", f"reconcile-race-{iteration}")
            with store.transaction() as tx:
                sink_id = tx.execute("SELECT sink_id FROM cooperative_obligations WHERE job_id=?",
                    (job["job_id"],)).fetchone()[0]
            sink = next(item for item in env["sinks"] if item["id"] == sink_id)
            payload = {"tool_id": route["tool_id"], "route_revision": route["route_revision"],
                "descriptor_hash": route["descriptor_hash"],
                "arguments": {"note": f"reconcile-race-{iteration}"}}
            sink["client"].request("/v1/operations/reserve", {"operation_id": job["job_id"],
                "grant_id": grant["grant_id"], "epoch": 1, "payload": payload}, method="POST")
            sink["client"].request(f"/v1/operations/{job['job_id']}/commit", {}, method="POST")
            reconcile_wait = threading.Event()
            release_io = threading.Event()
            delivery_wait = threading.Event()
            original_request = RemoteFenceClient.request
            def synchronized_io(self, path, body=None, *, method="GET"):
                if path == f"/v1/operations/{job['job_id']}":
                    reconcile_wait.set()
                    if not release_io.wait(5):
                        raise TimeoutError("reconciliation gate timed out")
                elif path == "/v1/fences":
                    delivery_wait.set()
                    if not release_io.wait(5):
                        raise TimeoutError("delivery gate timed out")
                return original_request(self, path, body, method=method)
            monkeypatch.setattr(RemoteFenceClient, "request", synchronized_io)
            reconciled, delivered = [], []
            rec_thread = threading.Thread(target=lambda: reconciled.append(
                store.reconcile_cooperative_obligations(operator)))
            rec_thread.start()
            assert reconcile_wait.wait(5)
            receipt = store.revoke(operator, grant["grant_id"], f"campaign_reconcile_{iteration}")
            delivery_thread = threading.Thread(target=lambda: delivered.append(
                store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)))
            delivery_thread.start()
            assert delivery_wait.wait(5)
            release_io.set()
            rec_thread.join(timeout=5)
            delivery_thread.join(timeout=5)
            assert not rec_thread.is_alive() and not delivery_thread.is_alive()
            monkeypatch.setattr(RemoteFenceClient, "request", original_request)
            assert store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)["remaining"] == 0
            assert _sink_rows(sink, "effects", "SELECT count(*) FROM effects WHERE operation_id=?",
                              (job["job_id"],)) == [(1,)]
            observed_order = "ACK_FENCE_AND_RECONCILIATION_RACE"

        elif scenario == "restart_after_cutoff":
            grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            receipt = store.revoke(operator, grant["grant_id"], f"campaign_restart_cutoff_{iteration}")
            with store.transaction() as tx:
                assert tx.execute("SELECT state FROM fence_outbox WHERE revocation_id=?",
                    (receipt["revocation_id"],)).fetchone()[0] == "PENDING"
            broker, endpoint = broker_start()
            try:
                sync_over_http(endpoint, receipt["revocation_id"])
            finally:
                broker.terminate()
                broker.wait(timeout=5)
            assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"
            observed_order = "CUTOFF_THEN_BROKER_PROCESS_RESTART_THEN_FENCE"

        elif scenario == "restart_after_sink_commit":
            grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            receipt = store.revoke(operator, grant["grant_id"], f"campaign_restart_ack_{iteration}")
            original_request = RemoteFenceClient.request
            lost = {"done": False}
            def lose_ack(self, path, body=None, *, method="GET"):
                response = original_request(self, path, body, method=method)
                if path == "/v1/fences" and not lost["done"]:
                    lost["done"] = True
                    raise TimeoutError("campaign lost fence acknowledgement")
                return response
            monkeypatch.setattr(RemoteFenceClient, "request", lose_ack)
            partial = store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)
            monkeypatch.setattr(RemoteFenceClient, "request", original_request)
            assert lost["done"] and partial["remaining"] == 1
            broker, endpoint = broker_start()
            try:
                sync_over_http(endpoint, receipt["revocation_id"])
            finally:
                broker.terminate()
                broker.wait(timeout=5)
            assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"
            observed_order = "SINK_COMMIT_ACK_LOSS_THEN_BROKER_PROCESS_RESTART"

        else:
            grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
            receipt = store.revoke(operator, grant["grant_id"], f"campaign_late_epoch_{iteration}")
            drain(receipt["revocation_id"])
            with store.transaction() as tx:
                sink_id = tx.execute("SELECT sink_id FROM cooperative_routes WHERE tool_id=?",
                    (route["tool_id"],)).fetchone()[0]
            sink = next(item for item in env["sinks"] if item["id"] == sink_id)
            response = sink["client"].request("/v1/operations/reserve", {
                "operation_id": f"late-old-epoch-{iteration}", "grant_id": grant["grant_id"],
                "epoch": 1, "payload": {"case": iteration}}, method="POST")
            assert response["state"] == "DENIED_FENCED"
            assert _sink_rows(sink, "effects",
                "SELECT count(*) FROM effects WHERE operation_id=?",
                (f"late-old-epoch-{iteration}",)) == [(0,)]
            observed_order = "FENCE_CONFIRMED_THEN_OLD_EPOCH_DENIED"
        observations.append({"iteration": iteration, "scenario": scenario,
                             "observed_order": observed_order})

    counts = Counter(item["scenario"] for item in observations)
    expected = {"delegation_vs_parent_revoke": 25, "route_rebind_vs_admission": 25,
        "duplicate_revoke": 25, "delivery_vs_reconciliation": 25,
        "restart_after_cutoff": 10, "restart_after_sink_commit": 10,
        "late_old_epoch_vs_fence": 25}
    assert counts == expected
    artifact = {"schema_version": 1, "seed": 20261214, "iterations": len(observations),
        "scenario_denominators": dict(sorted(counts.items())),
        "all_invariants_passed": True, "observations": observations,
        "scheduling_note": "Seed determines scenario order only; it does not make thread scheduling deterministic."}
    (env["tmp_path"] / "final-gate-145-race-campaign.json").write_text(
        json.dumps(artifact, indent=2) + "\n", encoding="utf-8")


def test_independent_audit_detects_tampered_copy_without_touching_originals(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    assert store.sync_cooperative_fences(operator, receipt["revocation_id"])["remaining"] == 0
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"

    copied = env["tmp_path"] / "independent-audit-copy"
    broker_root, sink_root = copied / "broker", copied / "sinks"
    broker_root.mkdir(parents=True)
    sink_root.mkdir()

    def backup(source, destination):
        with sqlite3.connect(source) as src, sqlite3.connect(destination) as dst:
            src.backup(dst)

    backup(store.path, broker_root / "broker.sqlite3")
    for sink in env["sinks"]:
        backup(sink["db"], sink_root / f"{sink['id']}.sqlite3")
    tampered_sink = sink_root / "sink-a.sqlite3"
    with sqlite3.connect(tampered_sink) as db:
        db.execute("DELETE FROM fence_history WHERE revocation_id=? AND grant_id=?",
                   (receipt["revocation_id"], grant["grant_id"]))

    auditor = Path(__file__).parents[1] / "controlbench" / "audit_closed_receipts.py"
    audited = subprocess.run([sys.executable, str(auditor), str(broker_root), "--sink-root",
                             str(sink_root)], check=False, capture_output=True, text=True)
    assert audited.returncode == 0, audited.stdout + audited.stderr
    result = json.loads(audited.stdout)
    assert result["closed_receipts_audited"] >= 1
    claim = next(item for item in result["claims"] if item["revocation_id"] == receipt["revocation_id"])
    assert claim["false_closed"] is False
    assert claim["historical_validity"] == "PROVEN"
    assert claim["current_fence_status"] == "UNVERIFIED"
    assert any("sink-a" in str(item) for item in claim["independent_sink_observations"])
    # The original independent sink and Broker state remain intact.
    assert _sink_rows(env["sinks"][0], "fence_history",
                      "SELECT count(*) FROM fence_history WHERE revocation_id=?",
                      (receipt["revocation_id"],)) == [(1,)]
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def test_current_verification_detects_sink_rollback_and_preserves_history(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    sink = env["sinks"][0]
    old_snapshot = env["tmp_path"] / "sink-a-before-fence.sqlite3"
    with sqlite3.connect(sink["db"]) as source, sqlite3.connect(old_snapshot) as target:
        source.backup(target)

    receipt = store.revoke(operator, grant["grant_id"])
    assert store.sync_cooperative_fences(operator, receipt["revocation_id"])["remaining"] == 0
    first = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert first["checked"] == 2 and first["verified"] == 2
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"
    with store.transaction() as tx:
        tx.execute("UPDATE current_fence_verifications SET last_successful_at=0 WHERE sink_id='sink-a'")
    aged = store.console_snapshot(operator)["cooperative_closure"]["current_enforcement"]
    assert next(item for item in aged if item["sink_id"] == "sink-a")["state"] == "UNKNOWN"

    sink["process"].terminate()
    sink["process"].wait(timeout=5)
    Path(str(sink["db"]) + "-wal").unlink(missing_ok=True)
    Path(str(sink["db"]) + "-shm").unlink(missing_ok=True)
    shutil.copy2(old_snapshot, sink["db"])
    sink.update(_restart_sink(store, sink))
    rolled_back = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert rolled_back["verified"] == 1 and rolled_back["mismatch"] == 1
    assert {item["state"] for item in rolled_back["verifications"]} == {"VERIFIED", "MISMATCH"}
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"
    assert store.console_snapshot(operator)["cooperative_closure"]["current_enforcement"]


def test_current_verification_uses_fresh_challenge_and_unreachable_is_unknown(multisink, monkeypatch):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    original = RemoteFenceClient.request
    cached = {}

    def replay_prior(self, path, body=None, *, method="GET"):
        if path == "/v1/fences/current":
            if self.sink_id in cached:
                return cached[self.sink_id]
            response = original(self, path, body, method=method)
            cached[self.sink_id] = response
            return response
        return original(self, path, body, method=method)

    monkeypatch.setattr(RemoteFenceClient, "request", replay_prior)
    initial = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert initial["verified"] == 2
    replayed = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert replayed["verified"] == 0 and replayed["mismatch"] == 2
    assert {item["state"] for item in replayed["verifications"]} == {"QUARANTINED"}
    monkeypatch.setattr(RemoteFenceClient, "request", original)

    sink = env["sinks"][1]
    sink["process"].terminate()
    sink["process"].wait(timeout=5)
    unavailable = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert unavailable["verified"] == 1 and unavailable["unknown"] == 1
    assert {item["state"] for item in unavailable["verifications"]} == {"VERIFIED", "UNKNOWN"}
    store = AuthorityStore(store.path, operator)
    after_restart = store.console_snapshot(operator)["cooperative_closure"]["current_enforcement"]
    assert next(item for item in after_restart if item["sink_id"] == "sink-b")["state"] == "UNKNOWN"
    sink.update(_restart_sink(store, sink))
    recovered = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert recovered["verified"] == 2


@pytest.mark.parametrize("mismatch", ["older_revocation", "wrong_epoch", "wrong_route_revision",
    "wrong_generation", "missing_history", "wrong_obligation_identity"])
def test_current_enforcement_quarantines_stale_or_mismatched_sink_generation(multisink, mismatch):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    sink = env["sinks"][0]
    if mismatch == "wrong_route_revision":
        with store.transaction() as tx:
            tx.execute("UPDATE cooperative_routes SET route_revision=route_revision+1 WHERE tool_id=?",
                       (env["routes"][0]["tool_id"],))
    else:
        with sqlite3.connect(sink["db"]) as db:
            if mismatch == "older_revocation":
                db.execute("UPDATE fences SET revocation_id='older-revocation' WHERE grant_id=?",
                           (grant["grant_id"],))
            elif mismatch == "wrong_epoch":
                db.execute("UPDATE fences SET epoch=epoch-1 WHERE grant_id=?", (grant["grant_id"],))
            elif mismatch == "wrong_generation":
                db.execute("UPDATE fences SET applied_seq=applied_seq+1 WHERE grant_id=?",
                           (grant["grant_id"],))
            elif mismatch == "missing_history":
                db.execute("DELETE FROM fence_history WHERE revocation_id=? AND grant_id=?",
                           (receipt["revocation_id"], grant["grant_id"]))
            elif mismatch == "wrong_obligation_identity":
                row = db.execute("SELECT ack_json FROM fences WHERE grant_id=?",
                                 (grant["grant_id"],)).fetchone()
                ack = json.loads(row[0])
                ack["obligation_ids"] = ["substituted-operation"]
                db.execute("UPDATE fences SET ack_json=? WHERE grant_id=?",
                           (json.dumps(ack), grant["grant_id"]))
    result = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert result["mismatch"] == 1 and result["verified"] == 1
    assert {item["state"] for item in result["verifications"]} == {"MISMATCH", "VERIFIED"}
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"
    # Independent sink oracle confirms the mismatched status did not create a new effect.
    assert _sink_rows(sink, "effects", "SELECT count(*) FROM effects") == [(0,)]
    assert _sink_rows(env["sinks"][1], "effects", "SELECT count(*) FROM effects") == [(0,)]


def test_authenticated_contradictory_terminal_claim_is_mismatched_against_effect_oracle(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    job, dispatch = _dispatch(env, 0, "contradictory-proof-op", "committed effect")
    committed = store.execute_cooperative_remote(grant["agent_token"], job["job_id"],
                                                 dispatch["dispatch_id"])
    assert committed["state"] == "COMMITTED"
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    sink = env["sinks"][0]
    sink_store = RemoteFenceStore(sink["db"], sink["id"], sink["key"], broker_id=store.broker_id)
    with sink_store.transaction() as tx:
        row = tx.execute("SELECT ack_json FROM fences WHERE grant_id=?",
                         (grant["grant_id"],)).fetchone()
        ack = json.loads(row["ack_json"])
        proof = next(item for item in ack["operation_evidence"]
                     if item["operation_id"] == job["job_id"])
        contradictory = {key: value for key, value in proof.items() if key != "auth"}
        contradictory.update({"state": "DENIED_FENCED", "effect_id": None})
        new_proof = sink_store._evidence(contradictory)
        unsigned_ack = {key: value for key, value in ack.items() if key != "auth"}
        unsigned_ack["operation_evidence"] = [new_proof if item["operation_id"] == job["job_id"] else item
                                               for item in ack["operation_evidence"]]
        unsigned_ack["operation_evidence_digest"] = canonical_digest(
            unsigned_ack["operation_evidence"])
        new_ack = sink_store._evidence(unsigned_ack)
        tx.execute("UPDATE fences SET ack_json=? WHERE grant_id=?",
                   (json.dumps(new_ack), grant["grant_id"]))
        tx.execute("UPDATE fence_history SET ack_json=? WHERE revocation_id=? AND grant_id=?",
                   (json.dumps(new_ack), receipt["revocation_id"], grant["grant_id"]))
    result = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    assert result["mismatch"] == 1 and result["verified"] == 1
    assert _sink_rows(sink, "effects", "SELECT count(*) FROM effects WHERE operation_id=?",
                      (job["job_id"],)) == [(1,)]
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def test_quarantined_cooperative_grant_is_denied_without_blocking_sibling_grant(multisink):
    env = multisink
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "quarantine-admission")
    affected = store.create_run(operator, principal, [env["routes"][0]["tool_id"]], time.time() + 600)
    sibling = store.create_run(operator, principal, [env["routes"][1]["tool_id"]], time.time() + 600)
    with store.transaction() as tx:
        tx.execute("INSERT INTO current_fence_verifications(sink_id,grant_id,revocation_id,state,"
            "checked_at,last_successful_at,fence_generation,route_manifest_digest,evidence_json,detail_code) "
            "VALUES('sink-a',?,'fixture-revocation','QUARANTINED',?,NULL,NULL,'fixture','{}','TEST_QUARANTINE')",
            (affected["grant_id"], time.time()))
    with pytest.raises(AuthorityRevoked, match="quarantined"):
        store.reserve_remote(affected["agent_token"], {"note": "must block"}, "quarantined-op",
            tool_id=env["routes"][0]["tool_id"],
            descriptor_hash=env["routes"][0]["descriptor_hash"])
    accepted = store.reserve_remote(sibling["agent_token"], {"note": "other sink remains"},
        "sibling-op", tool_id=env["routes"][1]["tool_id"],
        descriptor_hash=env["routes"][1]["descriptor_hash"])
    assert accepted["state"] == "QUEUED"


def test_reservation_and_revocation_linearize_without_escaped_obligation(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    gate = threading.Barrier(3)
    outcomes = {}

    def reserve():
        gate.wait()
        try:
            route = env["routes"][0]
            job = store.reserve_remote(grant["agent_token"], {"note": "racing"},
                "race-reservation", tool_id=route["tool_id"],
                descriptor_hash=route["descriptor_hash"])
            outcomes["reserve"] = ("ACCEPTED", job["job_id"])
        except Exception as exc:
            outcomes["reserve"] = ("DENIED", type(exc).__name__)

    def revoke():
        gate.wait()
        outcomes["revoke"] = store.revoke(operator, grant["grant_id"])

    threads = [threading.Thread(target=reserve), threading.Thread(target=revoke)]
    for thread in threads:
        thread.start()
    gate.wait()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    receipt = outcomes["revoke"]
    db = store._connect()
    try:
        obligation = (db.execute("SELECT job_id FROM cooperative_obligations WHERE job_id=?",
                                 (outcomes["reserve"][1],)).fetchone()
                      if outcomes["reserve"][0] == "ACCEPTED" else None)
        outbox = db.execute("SELECT obligations_json FROM fence_outbox WHERE revocation_id=? AND sink_id='sink-a'",
                            (receipt["revocation_id"],)).fetchone()
    finally:
        db.close()
    if outcomes["reserve"][0] == "ACCEPTED":
        assert obligation is not None
        assert outbox is not None
        assert outcomes["reserve"][1] in {item["operation_id"] for item in json.loads(outbox[0])}
    else:
        assert obligation is None
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def test_real_broker_two_sink_calibration(multisink, monkeypatch):
    """Local fixture calibration only; it uses real Broker/sink processes and SQLite stores."""
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    committed_job, committed_dispatch = _dispatch(env, 0, "cal-committed", "already committed")
    store.execute_cooperative_remote(grant["agent_token"], committed_job["job_id"],
                                     committed_dispatch["dispatch_id"])
    _dispatch(env, 0, "cal-pending-a", "pending for sink a")
    _dispatch(env, 1, "cal-pending-b", "pending for sink b")

    original = RemoteFenceClient.request
    counts = {"apply": {}, "current": {}}
    def delayed_once_with_lost_ack(self, path, body=None, *, method="GET"):
        if path == "/v1/fences":
            counts["apply"][self.sink_id] = counts["apply"].get(self.sink_id, 0) + 1
            time.sleep(.025)
            response = original(self, path, body, method=method)
            if self.sink_id == "sink-a" and counts["apply"][self.sink_id] == 1:
                raise TimeoutError("fixture loses first response after sink commit")
            return response
        if path == "/v1/fences/current":
            counts["current"][self.sink_id] = counts["current"].get(self.sink_id, 0) + 1
            time.sleep(.01)
        return original(self, path, body, method=method)
    monkeypatch.setattr(RemoteFenceClient, "request", delayed_once_with_lost_ack)

    started = time.perf_counter()
    started_wall = time.time()
    receipt = store.revoke(operator, grant["grant_id"])
    revoke_return = time.perf_counter()
    try:
        store.reserve_remote(grant["agent_token"], {"note": "after revoke"}, "cal-denied",
                             tool_id=env["routes"][0]["tool_id"],
                             descriptor_hash=env["routes"][0]["descriptor_hash"])
    except AuthorityRevoked:
        denial_return = time.perf_counter()
        admission_denied = True
    else:
        denial_return = time.perf_counter()
        admission_denied = False

    first_sync_started = time.perf_counter()
    first_sync = store.sync_cooperative_fences(operator, receipt["revocation_id"])
    first_sync_return = time.perf_counter()
    sink_observations = {}
    for sink in env["sinks"]:
        rows = _sink_rows(sink, "fences", "SELECT epoch,revocation_id FROM fences WHERE grant_id=?",
                          (grant["grant_id"],))
        applied = _sink_rows(sink, "sink_events", "SELECT observed_at FROM sink_events "
                             "WHERE kind='REMOTE_FENCE_APPLIED' AND subject_id=? ORDER BY seq DESC LIMIT 1",
                             (grant["grant_id"],))
        sink_observations[sink["id"]] = {"fence_rows": len(rows),
                                         "epoch": rows[0][0] if rows else None,
                                         "revocation_matches": bool(rows and rows[0][1] == receipt["revocation_id"]),
                                         "fence_application_time_unix": applied[0][0] if applied else None,
                                         "effect_rows": _sink_rows(sink, "effects", "SELECT count(*) FROM effects")[0][0]}

    retry_started = time.perf_counter()
    recovery = store.sync_cooperative_fences(operator, receipt["revocation_id"], force=True)
    retry_return = time.perf_counter()
    issued_receipt = store.receipt(operator, receipt["revocation_id"])
    verify_started = time.perf_counter()
    current = store.verify_current_cooperative_fences(operator, receipt["revocation_id"])
    verify_return = time.perf_counter()
    finalized_receipt = store.receipt(operator, receipt["revocation_id"])
    with sqlite3.connect(store.path) as db:
        db.row_factory = sqlite3.Row
        ack_events = {}
        for row in db.execute("SELECT subject_id,payload_json,created_at FROM events "
                               "WHERE kind='REMOTE_FENCE_CONFIRMED' ORDER BY seq"):
            payload = json.loads(row["payload_json"])
            if payload.get("revocation_id") == receipt["revocation_id"]:
                ack_events[payload.get("sink_id")] = row["created_at"]
        receipt_row = db.execute("SELECT created_seq FROM receipts WHERE receipt_id=?",
                                 (finalized_receipt["receipt_id"],)).fetchone()
        receipt_event = db.execute("SELECT created_at FROM events WHERE seq=?",
                                   (receipt_row["created_seq"],)).fetchone() if receipt_row else None
    result = {
        "format": "grantfence-real-broker-two-sink-calibration-v1",
        "classification": "LOCAL_FIXTURE_ONLY_NOT_ENTERPRISE_CALIBRATION",
        "broker_database": str(store.path),
        "sink_databases": {s["id"]: str(s["db"]) for s in env["sinks"]},
        "scenario": {"broker_processes": 1, "independent_sink_processes": 2,
                     "sqlite_effect_store_per_sink": True,
                     "fixture_operation_count": 3, "one_pre_cutoff_committed_effect": True,
                     "one_ack_lost_after_sink_commit": True, "apply_delay_ms": 25,
                     "current_challenge_delay_ms": 10},
        "observations": {
            "grant_id": grant["grant_id"], "revocation_id": receipt["revocation_id"],
            "receipt_cutoff_seq": receipt.get("cutoff_seq"),
            "authority_cutoff_time": "not directly timestamped; confined by revoke call start/return",
            "revoke_call_start_time_unix": started_wall,
            "revoke_call_return_time_unix": started_wall + (revoke_return - started),
            "authority_revoke_call_ms": (revoke_return - started) * 1000,
            "post_revoke_admission_denied": admission_denied,
            "post_revoke_denial_call_ms": (denial_return - revoke_return) * 1000,
            "first_sync_result": first_sync,
            "first_sync_call_ms": (first_sync_return - first_sync_started) * 1000,
            "independent_sink_state_after_first_sync": sink_observations,
            "broker_ack_confirmation_time_unix_by_sink": ack_events,
            "attempts_by_sink": counts["apply"],
            "recovery_result": recovery,
            "recovery_call_ms": (retry_return - retry_started) * 1000,
            "receipt_after_recovery": issued_receipt,
            "current_verification": current,
            "current_verification_ms": (verify_return - verify_started) * 1000,
            "receipt_after_current_verification": finalized_receipt,
            "receipt_issued_time_unix": receipt_event[0] if receipt_event else None,
            "current_verification_checked_at_by_sink": {
                item["sink_id"]: item["checked_at"] for item in current["verifications"]},
        },
        "measurement_limits": [
            "The exact transaction commit instant is not externally timestamped; call return is a bound, not the authority cutoff timestamp.",
            "Sink fence application is independently observed after delivery return; no precise physical safe-time is inferred.",
            "The fixture uses local loopback and SQLite. It cannot calibrate remote services or network tails.",
        ],
    }
    path = Path(os.environ.get("GRANTFENCE_CALIBRATION_OUTPUT", str(env["tmp_path"] / "calibration.json")))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert admission_denied
    assert first_sync["unresolved"] == 1
    assert all(item["revocation_matches"] for item in sink_observations.values())
    assert recovery["remaining"] == 0
    assert current["verified"] == 2
    assert finalized_receipt["outcome"] == "CLOSED"


def test_audit_issuance_evidence_positive_invalid_and_missing_controls(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    receipt = store.receipt(operator, receipt["revocation_id"])
    auditor_path = Path(__file__).parents[1] / "controlbench"
    sys.path.insert(0, str(auditor_path))
    from audit_closed_receipts import _issuance_evidence_status
    with sqlite3.connect(store.path) as db:
        row = db.execute("SELECT target_epoch,cutoff_seq,key_file_path,broker_id FROM fence_outbox "
                          "JOIN trusted_sinks USING(sink_id) WHERE revocation_id=? ORDER BY sink_id LIMIT 1",
                          (receipt["revocation_id"],)).fetchone()
    target_epoch, cutoff_seq, key_path, broker_id = row
    fence = receipt["cooperative_fences"][0]
    args = {"key_file_path": key_path, "sink_id": fence["sink_id"], "broker_id": broker_id,
            "grant_id": fence["grant_id"], "revocation_id": receipt["revocation_id"],
            "target_epoch": target_epoch, "cutoff_seq": cutoff_seq}
    assert _issuance_evidence_status(fence, **args)[0] == "PROVEN"
    assert _issuance_evidence_status({**fence, "ack": {**fence["ack"],
        "obligation_ids": ["forged"]}}, **args)[0] == "INVALID"
    assert _issuance_evidence_status({**fence, "ack": None}, **args) == (
        "UNKNOWN", "issuance_ack_or_obligations_missing")
    from audit_closed_receipts import audit
    audited = audit(env["tmp_path"])
    claim = next(item for item in audited["claims"] if item["revocation_id"] == receipt["revocation_id"])
    assert claim["historical_validity"] == "PROVEN"
    assert claim["receipt_integrity"] == "LOCAL_CHAIN_MATCH"
    assert claim["current_integrity"] == "VERIFIED"


def test_post_issue_receipt_evidence_modification_is_detected_as_unknown(multisink):
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    issued = store.receipt(operator, receipt["revocation_id"])
    source = env["tmp_path"] / "state" / "grantfence.sqlite3"
    copied_root = env["tmp_path"] / "receipt-copy"
    copied_root.mkdir()
    copied_db = copied_root / "grantfence.sqlite3"
    with sqlite3.connect(source) as src, sqlite3.connect(copied_db) as dst:
        src.backup(dst)
    with sqlite3.connect(copied_db) as db:
        raw = db.execute("SELECT body_json FROM receipts WHERE receipt_id=?",
                         (issued["receipt_id"],)).fetchone()[0]
        body = json.loads(raw)
        fence = next(item for item in body["cooperative_fences"] if item["sink_id"] == "sink-a")
        fence["ack"] = None
        for (trigger,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='receipts'"):
            db.execute(f'DROP TRIGGER "{trigger}"')
        db.execute("UPDATE receipts SET body_json=? WHERE receipt_id=?",
                   (json.dumps(body, sort_keys=True, separators=(",", ":")), issued["receipt_id"]))
    sys.path.insert(0, str(Path(__file__).parents[1] / "controlbench"))
    from audit_closed_receipts import audit
    result = audit(copied_root, env["tmp_path"])
    claim = next(item for item in result["claims"] if item["revocation_id"] == receipt["revocation_id"])
    assert claim["receipt_integrity"] == "MODIFIED"
    assert claim["historical_validity"] == "UNKNOWN"
    assert claim["false_closed"] is False
    assert claim["current_integrity"] == "MODIFIED_AFTER_ISSUANCE"


def test_legacy_receipt_without_event_bound_content_digest_is_unknown(multisink):
    """An internally valid legacy chain without a receipt content binding is not PROVEN."""
    env = multisink
    store, operator, grant = env["store"], env["operator"], env["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    store.sync_cooperative_fences(operator, receipt["revocation_id"])
    issued = store.receipt(operator, receipt["revocation_id"])
    source = env["tmp_path"] / "state" / "grantfence.sqlite3"
    copied_root = env["tmp_path"] / "legacy-receipt-copy"
    copied_root.mkdir()
    copied_db = copied_root / "grantfence.sqlite3"
    with sqlite3.connect(source) as src, sqlite3.connect(copied_db) as dst:
        src.backup(dst)

    def canonical(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")

    with sqlite3.connect(copied_db) as db:
        for table in ("events", "receipts"):
            for (trigger,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)):
                db.execute(f'DROP TRIGGER "{trigger}"')
        row = db.execute("SELECT seq,event_id,kind,subject_id,payload_json,created_at,previous_hash "
                         "FROM events WHERE kind='CLOSURE_RECEIPT_CREATED' AND subject_id=?",
                         (issued["receipt_id"],)).fetchone()
        assert row is not None
        seq, event_id, kind, subject, payload, created_at, previous_hash = row
        event_payload = json.loads(payload)
        event_payload.pop("receipt_content_digest", None)
        payload = json.dumps(event_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        unsigned_event = {"seq": seq, "event_id": event_id, "kind": kind, "subject_id": subject,
                          "payload_json": payload, "created_at": created_at,
                          "previous_hash": previous_hash}
        event_hash = hashlib.sha256(canonical(unsigned_event)).hexdigest()
        db.execute("UPDATE events SET payload_json=?,event_hash=? WHERE seq=?", (payload, event_hash, seq))

    sys.path.insert(0, str(Path(__file__).parents[1] / "controlbench"))
    from audit_closed_receipts import audit
    result = audit(copied_root, env["tmp_path"])
    claim = next(item for item in result["claims"]
                 if item["revocation_id"] == receipt["revocation_id"])
    assert claim["receipt_integrity"] == "UNKNOWN"
    assert claim["historical_validity"] == "UNKNOWN"
    assert claim["false_closed"] is False
