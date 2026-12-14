from __future__ import annotations

import http.cookiejar
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from grantfence.store import AuthorityStore, REMOTE_TOOL_ID, TOOL_ID, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_read_only_console_requires_one_time_same_origin_session_and_reads_broker(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "<script>synthetic</script>")
    grant = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    store.revoke(operator, grant["grant_id"], "console_test")
    remote_principal = store.enroll_agent(operator, "remote-console-fixture")
    remote_grant = store.create_run(operator, remote_principal, [REMOTE_TOOL_ID], time.time() + 600)
    queued = store.reserve_remote(remote_grant["agent_token"],
        {"document_id": "unknown-fixture", "content": "not committed by this fixture"},
        "console-unknown")
    lease = store.claim_remote_job(remote_grant["agent_token"], queued["job_id"])
    store.reserve_remote_dispatch(remote_grant["agent_token"], queued["job_id"],
        lease["lease_id"], lease["lease_generation"])
    assert store.revoke(operator, remote_grant["grant_id"], "console_unknown_test")["outcome"] == "UNKNOWN"

    broker_port = _port()
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(broker_port)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    console_port = _port()
    console = None
    endpoint = f"http://127.0.0.1:{console_port}"
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{broker_port}/healthz", timeout=.2):
                    break
            except Exception:
                if broker.poll() is not None:
                    raise AssertionError("broker exited before health check")
                time.sleep(.02)
        console = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "console",
            "--state-dir", str(state), "--endpoint", f"http://127.0.0.1:{broker_port}",
            "--port", str(console_port)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True)
        first = console.stdout.readline().strip()
        second = console.stdout.readline().strip()
        assert first == f"GrantFence read-only console: {endpoint}/"
        code = second.split(": ", 1)[1]
        html = urllib.request.urlopen(endpoint + "/", timeout=2).read().decode()
        assert "GrantFence · Control Center" in html
        assert "/assets/" in html and "type=\"module\"" in html
        assert code not in html and operator not in html and grant["agent_token"] not in html
        try:
            urllib.request.urlopen(endpoint + "/api/snapshot", timeout=2)
            raise AssertionError("snapshot was returned without browser session")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        login = urllib.request.Request(endpoint + "/session", data=json.dumps({"code": code}).encode(),
            headers={"Content-Type": "application/json", "Origin": endpoint})
        assert opener.open(login, timeout=2).status == 204
        snapshot = json.loads(opener.open(endpoint + "/api/snapshot", timeout=2).read())
        assert json.loads(opener.open(endpoint + "/api/capabilities", timeout=2).read()) == {"revocation_controls": False}
        assert snapshot["source"].startswith("authenticated broker snapshot")
        assert snapshot["grants"][0]["display_state"] == "REVOKED"
        assert snapshot["status"]["ambiguous_remote_dispatches"] == 1
        assert snapshot["receipts"][0]["outcome"] == "UNKNOWN"
        assert any(agent["display_name"] == "<script>synthetic</script>"
                   for agent in snapshot["agents"])
        assert operator not in json.dumps(snapshot) and grant["agent_token"] not in json.dumps(snapshot)
        denied_mutation = urllib.request.Request(endpoint + "/api/revocations", data=b"{}",
            headers={"Content-Type": "application/json", "Origin": endpoint})
        try:
            opener.open(denied_mutation, timeout=2)
            raise AssertionError("default console exposed a mutation route")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        replay = urllib.request.Request(endpoint + "/session", data=json.dumps({"code": code}).encode(),
            headers={"Content-Type": "application/json", "Origin": endpoint})
        try:
            opener.open(replay, timeout=2)
            raise AssertionError("one-time session code was reusable")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        cross_origin = urllib.request.Request(endpoint + "/session", data=b'{"code":"bad"}',
            headers={"Content-Type": "application/json", "Origin": "https://evil.invalid"})
        try:
            opener.open(cross_origin, timeout=2)
            raise AssertionError("cross-origin session request was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
    finally:
        if console is not None:
            console.terminate()
            console.wait(timeout=3)
        broker.terminate()
        broker.wait(timeout=3)
