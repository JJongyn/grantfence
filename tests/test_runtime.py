from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from grantfence.errors import AuthorityDenied
from grantfence.store import AuthorityStore, REMOTE_TOOL_ID, TOOL_ID, new_operator_token


def _port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _request(endpoint, route, *, token=None, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    request_headers = {"Accept": "application/json"}
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    request_headers.update(headers or {})
    request = urllib.request.Request(endpoint + route, data=data, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _start(state_dir: Path, port: int):
    process = subprocess.Popen(
        [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir), "--port", str(port)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    endpoint = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if process.poll() is not None:
            raise AssertionError("Broker exited before health check succeeded.")
        try:
            status, payload = _request(endpoint, "/healthz")
            if status == 200 and payload["status"] == "alive":
                return process, endpoint
        except urllib.error.URLError:
            time.sleep(0.05)
    process.terminate()
    process.wait(timeout=3)
    raise AssertionError("Broker did not become healthy.")


def _stop(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=3)


def test_independent_broker_api_authentication_revoke_and_restart(tmp_path):
    state_dir = tmp_path / "grantfence-state"
    init = subprocess.run(
        [sys.executable, "-m", "grantfence.cli", "init", "--state-dir", str(state_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert init.returncode == 0
    operator = (state_dir / "operator.token").read_text().strip()
    port = _port()
    process, endpoint = _start(state_dir, port)
    try:
        created = subprocess.run(
            [sys.executable, "-m", "grantfence.cli", "run", "create", "--state-dir", str(state_dir),
             "--endpoint", endpoint, "--agent", "runtime-agent", "--scope", TOOL_ID,
             "--ttl-seconds", "600", "--json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert created.returncode == 0
        run = json.loads(created.stdout)
        assert run["agent"] == "runtime-agent"
        listed = subprocess.run(
            [sys.executable, "-m", "grantfence.cli", "status", "--state-dir", str(state_dir),
             "--endpoint", endpoint, "--json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert listed.returncode == 0 and json.loads(listed.stdout)["active_grants"] == 1
        op_status, operation = _request(
            endpoint, "/v1/agent/operations", token=run["agent_token"],
            body={"tool_id": TOOL_ID, "arguments": {"document_id": "runtime", "content": "ok"},
                  "idempotency_key": "runtime-op"},
        )
        assert op_status == 200 and operation["state"] == "COMMITTED"

        # Agent credentials cannot call operator routes; browser-origin and Host spoofing fail.
        status, _ = _request(endpoint, "/v1/operator/status", token=run["agent_token"])
        assert status == 401
        status, _ = _request(endpoint, "/v1/operator/console-snapshot", token=run["agent_token"])
        assert status == 401
        status, snapshot = _request(endpoint, "/v1/operator/console-snapshot", token=operator)
        assert status == 200
        assert snapshot["status"]["active_grants"] == 1
        assert run["agent_token"] not in json.dumps(snapshot)
        assert "content" not in json.dumps(snapshot)
        status, enrolled = _request(endpoint, "/v1/operator/agents", token=operator,
            body={"display_name": "Fixture agent", "description": "Local test identity only."})
        assert status == 201
        status, snapshot = _request(endpoint, "/v1/operator/console-snapshot", token=operator)
        profile = next(agent for agent in snapshot["agents"]
                       if agent["principal_id"] == enrolled["principal_id"])
        assert profile["display_name"] == "Fixture agent"
        assert profile["description"] == "Local test identity only."
        status, malformed_profile = _request(endpoint, "/v1/operator/agents", token=operator,
            body={"label": "legacy", "display_name": "ambiguous"})
        assert status == 422 and malformed_profile["error"]["code"] == "INVALID_REQUEST"
        status, _ = _request(endpoint, "/v1/operator/status", token=operator,
                             headers={"Origin": "https://example.invalid"})
        assert status == 403
        status, missing = _request(endpoint, "/v1/operator/revocations/not-a-revocation", token=operator)
        assert status == 404 and missing["error"]["code"] == "NOT_FOUND"
        status, _ = _request(endpoint, "/v1/operator/status", token=operator,
                             headers={"Host": "attacker.invalid"})
        assert status == 400

        # A second runtime refuses the same state path before opening its broker store.
        duplicate = subprocess.run(
            [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir),
             "--port", str(_port())],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        assert duplicate.returncode == 2

        revoke = subprocess.run(
            [sys.executable, "-m", "grantfence.cli", "revoke", "--state-dir", str(state_dir),
             "--endpoint", endpoint, "--grant", run["grant_id"], "--reason", "runtime_test", "--json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert revoke.returncode == 0
        assert json.loads(revoke.stdout)["outcome"] == "CLOSED"
        status, denied = _request(
            endpoint, "/v1/agent/operations", token=run["agent_token"],
            body={"tool_id": TOOL_ID, "arguments": {"document_id": "post", "content": "denied"},
                  "idempotency_key": "post-revoke"},
        )
        assert status == 403 and denied["error"]["code"] == "AUTHORITY_REVOKED"

        _stop(process)
        process = None
        process, endpoint = _start(state_dir, port)
        status, denied = _request(
            endpoint, "/v1/agent/operations", token=run["agent_token"],
            body={"tool_id": TOOL_ID, "arguments": {"document_id": "restarted", "content": "denied"},
                  "idempotency_key": "post-restart"},
        )
        assert status == 403 and denied["error"]["code"] == "AUTHORITY_REVOKED"
    finally:
        if process is not None:
            _stop(process)


def test_broker_startup_recovers_reserved_external_work_without_replay(tmp_path):
    state_dir = tmp_path / "recovery-state"
    state_dir.mkdir()
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "recovery-agent")
    grant = store.create_run(operator, principal, [REMOTE_TOOL_ID], time.time() + 600)
    process, _ = _start(state_dir, _port())
    try:
        queued = store.reserve_remote(grant["agent_token"],
            {"document_id": "crash-window", "content": "benign"}, "crash-window")
        lease = store.claim_remote_job(grant["agent_token"], queued["job_id"])
        reserved = store.reserve_remote_dispatch(grant["agent_token"], queued["job_id"],
                                                 lease["lease_id"], lease["lease_generation"])
        process.kill()
        process.wait(timeout=3)
        process, _ = _start(state_dir, _port())
        db = store._connect()
        try:
            state = db.execute("SELECT state FROM queue_jobs WHERE job_id=?",
                               (queued["job_id"],)).fetchone()[0]
        finally:
            db.close()
        assert state == "AMBIGUOUS"
        with pytest.raises(AuthorityDenied):
            store.claim_remote_job(grant["agent_token"], queued["job_id"])
        assert store.mock_remote_effects() == []
        assert reserved["dispatch_id"]
    finally:
        _stop(process)


def test_broker_crash_after_revoke_keeps_authority_revoked(tmp_path):
    state_dir = tmp_path / "revoke-crash-state"
    state_dir.mkdir()
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "crash-after-revoke")
    grant = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    process, endpoint = _start(state_dir, _port())
    try:
        receipt = store.revoke(operator, grant["grant_id"], "crash_after_cutoff")
        assert receipt["outcome"] == "CLOSED"
        process.kill()
        process.wait(timeout=3)
        process, endpoint = _start(state_dir, _port())
        status, denied = _request(endpoint, "/v1/agent/operations", token=grant["agent_token"],
            body={"tool_id": TOOL_ID, "arguments": {"document_id": "after-crash", "content": "denied"},
                  "idempotency_key": "after-crash"})
        assert status == 403 and denied["error"]["code"] == "AUTHORITY_REVOKED"
        assert not [e for e in store.effects(operator) if e["document_id"] == "after-crash"]
    finally:
        _stop(process)


def test_worker_saturation_drops_excess_request_without_bypass(env, monkeypatch):
    import grantfence.runtime as runtime

    store, root, operator = env["store"], env["root"], env["operator"]
    entered, release = threading.Event(), threading.Event()
    original = store.perform

    def block_one(*args, **kwargs):
        entered.set()
        if not release.wait(timeout=3):
            raise TimeoutError("test barrier timed out")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "perform", block_one)
    monkeypatch.setattr(runtime, "MAX_WORKERS", 1)
    server = runtime._BoundedThreadingHTTPServer(("127.0.0.1", 0), runtime.BrokerRequestHandler, store)
    endpoint = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    request_body = {"tool_id": TOOL_ID,
        "arguments": {"document_id": "saturated-allowed", "content": "first"},
        "idempotency_key": "saturated-first"}
    first_result = {}

    def first_call():
        first_result["result"] = _request(endpoint, "/v1/agent/operations",
                                           token=root["agent_token"], body=request_body)

    caller = threading.Thread(target=first_call)
    caller.start()
    try:
        assert entered.wait(timeout=3)
        try:
            _request(endpoint, "/v1/agent/operations", token=root["agent_token"], body={
                "tool_id": TOOL_ID,
                "arguments": {"document_id": "saturated-extra", "content": "must not execute"},
                "idempotency_key": "saturated-extra"})
            raise AssertionError("Excess worker request unexpectedly received a broker response.")
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        assert not [e for e in store.effects(operator) if e["document_id"] == "saturated-extra"]
    finally:
        release.set()
        caller.join(timeout=3)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert not caller.is_alive()
    assert first_result["result"][0] == 200
    assert len([e for e in store.effects(operator) if e["document_id"].startswith("saturated-")]) == 1
