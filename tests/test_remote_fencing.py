from __future__ import annotations

import hashlib
import json
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from grantfence.remote_fence import (FenceProtocolError, RemoteFenceClient, RemoteFenceStore,
    create_key_file, load_key_file, verify_evidence, verify_fence_ack)


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False).encode()).hexdigest()


def _obligation(op_id: str, payload: dict) -> dict:
    return {"operation_id": op_id, "epoch": 1, "payload_digest": _digest(payload)}


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_local_reference_preserves_late_and_historical_effects_and_rejects_replay(tmp_path):
    key_file = tmp_path / "keys" / "sink.key"
    create_key_file(key_file)
    key = load_key_file(key_file)
    assert key_file.stat().st_mode & 0o077 == 0
    db = tmp_path / "separate-sink.sqlite3"
    store = RemoteFenceStore(db, "fixture-sink", key)
    reserved_payload = {"path": "old-reservation"}
    historical_payload = {"path": "committed-before-fence"}
    late = store.reserve("late-op", "grant-a", 1, reserved_payload)
    store.reserve("historical-op", "grant-a", 1, historical_payload)
    historical_result = store.commit("historical-op")
    assert late["state"] == "RESERVED"
    assert historical_result["state"] == "COMMITTED"
    obligations = [_obligation("late-op", reserved_payload),
                   _obligation("historical-op", historical_payload)]

    # Model Broker cutoff separately: already-reserved external work remains ambiguous until the
    # independent sink atomically applies its fence. The actual sink rows are the oracle.
    ack_result = store.apply_fence("grant-a", 2, "revoke-a", 17, obligations)
    ack = ack_result["proof"]
    assert ack_result["duplicate"] is False
    assert verify_evidence(key, ack, "fixture-sink")
    verified = verify_fence_ack(key=key, sink_id="fixture-sink", grant_id="grant-a", epoch=2,
        revocation_id="revoke-a", broker_cutoff_seq=17,
        obligation_ids=["late-op", "historical-op"], ack=ack, snapshot_complete=True)
    assert verified["valid"]
    assert verified["historical_effect_count"] == 1
    assert verified["historical_effects"][0]["relative_to_broker_cutoff"] == "UNORDERED"
    incomplete = verify_fence_ack(key=key, sink_id="fixture-sink", grant_id="grant-a", epoch=2,
        revocation_id="revoke-a", broker_cutoff_seq=17, obligation_ids=["late-op"], ack=ack,
        snapshot_complete=True, broker_id="grantfence-local-broker",
        expected_obligations=[{"operation_id": "late-op", "epoch": 1,
                               "payload_digest": _digest(reserved_payload)}])
    assert incomplete["status"] == "UNKNOWN"
    assert store.commit("late-op")["state"] == "DENIED_FENCED"
    assert store.commit("historical-op")["state"] == "COMMITTED"

    # independent lineage is not affected
    assert store.reserve("independent-op", "grant-independent", 1, {"path": "free"})["state"] == "RESERVED"
    assert store.commit("independent-op")["state"] == "COMMITTED"

    duplicate = store.apply_fence("grant-a", 2, "revoke-a", 17, obligations)
    assert duplicate["duplicate"] is True
    assert verify_evidence(key, duplicate["proof"], "fixture-sink")
    with pytest.raises(FenceProtocolError, match="different fence data"):
        store.apply_fence("grant-a", 2, "revoke-a", 18, obligations)
    store.apply_fence("grant-a", 3, "revoke-next", 19, [])
    with pytest.raises(FenceProtocolError, match="monotonically"):
        store.apply_fence("grant-a", 2, "stale-revoke", 16, [])
    with pytest.raises(FenceProtocolError, match="different authority or payload"):
        store.reserve("late-op", "grant-a", 1, {"path": "changed"})

    tampered = dict(ack)
    tampered["broker_cutoff_seq"] = 18
    assert not verify_evidence(key, tampered, "fixture-sink")
    assert verify_fence_ack(key=key, sink_id="fixture-sink", grant_id="grant-a", epoch=2,
        revocation_id="revoke-a", broker_cutoff_seq=17, obligation_ids=["late-op", "historical-op"],
        ack=tampered, snapshot_complete=True)["status"] == "UNKNOWN"
    assert verify_fence_ack(key=key, sink_id="fixture-sink", grant_id="grant-a", epoch=2,
        revocation_id="revoke-a", broker_cutoff_seq=17, obligation_ids=["late-op", "historical-op"],
        ack=ack, snapshot_complete=False)["status"] == "UNKNOWN"
    snapshot = store.snapshot()
    assert len(snapshot["effects"]) == 2
    assert {row["operation_id"] for row in snapshot["effects"]} == {"historical-op", "independent-op"}
    # Independent read-only SQLite oracle, physically separate from Broker storage.
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as oracle:
        assert oracle.execute("SELECT count(*) FROM effects WHERE grant_id='grant-a'").fetchone()[0] == 1
        assert oracle.execute("SELECT state FROM operations WHERE operation_id='late-op'").fetchone()[0] == "DENIED_FENCED"


def test_fence_ack_rejects_malformed_or_conflicting_evidence(tmp_path):
    key = b"k" * 32
    store = RemoteFenceStore(tmp_path / "sink.db", "issuer", key)
    payload = {"v": 1}
    store.reserve("op", "g", 1, payload)
    result = store.apply_fence("g", 2, "r", 3, [_obligation("op", payload)])
    ack = result["proof"]
    proof = dict(ack["operation_evidence"][0])
    proof["epoch"] = True
    forged_ack = dict(ack)
    forged_ack["operation_evidence"] = [proof]
    forged_ack["operation_evidence_digest"] = hashlib.sha256(json.dumps([proof], sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    # Re-signing the outer ack does not make the malformed terminal proof trusted.
    from grantfence.remote_fence import _canonical
    import hmac
    import hashlib as _hashlib
    unsigned = {k: v for k, v in forged_ack.items() if k != "auth"}
    forged_ack["auth"] = {"scheme": "HMAC-SHA256", "key_id": "issuer",
        "mac": hmac.new(key, _canonical(unsigned), _hashlib.sha256).hexdigest()}
    result = verify_fence_ack(key=key, sink_id="issuer", grant_id="g", epoch=2,
        revocation_id="r", broker_cutoff_seq=3, obligation_ids=["op"], ack=forged_ack,
        snapshot_complete=True)
    assert not result["valid"]
    assert result["status"] == "UNKNOWN"


def _ordered_race(tmp_path: Path, first_kind: str) -> str:
    store = RemoteFenceStore(tmp_path / f"{first_kind}.db", f"sink-{first_kind}", b"r" * 32, timeout=3)
    payload = {"value": first_kind}
    store.reserve("race-op", "race-grant", 1, payload)
    entered = threading.Event()
    release = threading.Event()
    first_seen = False
    guard = threading.Lock()

    def hook(kind: str) -> None:
        nonlocal first_seen
        if kind != first_kind:
            return
        with guard:
            if first_seen:
                return
            first_seen = True
        entered.set()
        assert release.wait(3)

    store._transaction_hook = hook
    outcome: list[str] = []
    second_started = threading.Event()

    def commit() -> None:
        try:
            outcome.append(store.commit("race-op")["state"])
        except Exception as exc:  # surfaced in assertion below
            outcome.append(type(exc).__name__)

    def fence() -> None:
        try:
            store.apply_fence("race-grant", 2, "race-revoke", 9, [_obligation("race-op", payload)])
            outcome.append("FENCED")
        except Exception as exc:
            outcome.append(type(exc).__name__)

    first = threading.Thread(target=commit if first_kind == "commit" else fence)

    def run_second() -> None:
        second_started.set()
        (fence if first_kind == "commit" else commit)()

    second = threading.Thread(target=run_second)
    first.start()
    assert entered.wait(2)
    second.start()
    assert second_started.wait(2)
    release.set()
    first.join(3)
    second.join(3)
    assert not first.is_alive() and not second.is_alive(), outcome
    store._transaction_hook = None
    return store.snapshot()["operations"][0]["state"]


def test_same_transaction_lock_serializes_effect_commit_and_fence_both_orders(tmp_path):
    # Commit first is a real historical late effect, never erased or represented as denied.
    assert _ordered_race(tmp_path, "commit") == "COMMITTED"
    # Fence first prevents the already-reserved old epoch from committing any effect.
    assert _ordered_race(tmp_path, "fence") == "DENIED_FENCED"


def test_reference_service_process_restart_and_lost_ack_retry(tmp_path):
    keyfile = tmp_path / "sink.key"
    create_key_file(keyfile)
    key = load_key_file(keyfile)
    database = tmp_path / "remote-sink.sqlite3"
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    service = subprocess.Popen([sys.executable, "-m", "grantfence.remote_fence", "serve",
        "--database", str(database), "--sink-id", "process-sink", "--key-file", str(keyfile),
        "--port", str(port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    client = RemoteFenceClient(endpoint, "process-sink", key)
    try:
        for _ in range(100):
            if service.poll() is not None:
                raise AssertionError("reference sink exited before startup")
            try:
                client.request("/healthz")
                break
            except Exception:
                time.sleep(.03)
        else:
            raise AssertionError("reference sink did not start")
        payload = {"path": "lost-ack"}
        client.request("/v1/operations/reserve", {"operation_id": "lost-ack-op", "grant_id": "g",
            "epoch": 1, "payload": payload}, method="POST")
        request = {"grant_id": "g", "epoch": 2, "revocation_id": "lost-ack-revoke",
                   "broker_cutoff_seq": 4, "obligations": [_obligation("lost-ack-op", payload)]}
        first = client.request("/v1/fences", request, method="POST")
        # Simulate a lost successful response: retry with the same durable revocation identity.
        retry = client.request("/v1/fences", request, method="POST")
        assert first["proof"] == retry["proof"] and retry["duplicate"] is True
        service.terminate()
        service.wait(timeout=3)
        service = subprocess.Popen([sys.executable, "-m", "grantfence.remote_fence", "serve",
            "--database", str(database), "--sink-id", "process-sink", "--key-file", str(keyfile),
            "--port", str(port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        for _ in range(100):
            if service.poll() is not None:
                raise AssertionError("reference sink did not restart")
            try:
                client.request("/healthz")
                break
            except Exception:
                time.sleep(.03)
        else:
            raise AssertionError("reference sink did not recover")
        delayed = client.request("/v1/operations/reserve", {"operation_id": "delayed-old",
            "grant_id": "g", "epoch": 1, "payload": {"path": "late"}}, method="POST")
        assert delayed["state"] == "DENIED_FENCED"
        assert verify_evidence(key, delayed["evidence"], "process-sink")
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=3)
