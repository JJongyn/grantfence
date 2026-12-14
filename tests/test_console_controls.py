from __future__ import annotations

import http.cookiejar
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from grantfence.store import AuthorityStore, REMOTE_TOOL_ID, TOOL_ID, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait(url: str) -> None:
    for _ in range(100):
        try:
            urllib.request.urlopen(url, timeout=.2).close()
            return
        except Exception:
            time.sleep(.02)
    raise AssertionError(f"service failed to start: {url}")


def _post(opener, url: str, origin: str, body: dict, headers: dict | None = None):
    request_headers = {"Content-Type": "application/json", "Origin": origin, **(headers or {})}
    return opener.open(urllib.request.Request(url, data=json.dumps(body).encode(), headers=request_headers), timeout=3)


def test_dashboard_controls_are_opt_in_isolated_stale_safe_and_broker_backed(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    root_agent = store.enroll_agent(operator, "synthetic-root")
    child_agent = store.enroll_agent(operator, "synthetic-child")
    independent_agent = store.enroll_agent(operator, "synthetic-independent")
    root = store.create_run(operator, root_agent, [REMOTE_TOOL_ID], time.time() + 600)
    child = store.delegate(root["agent_token"], child_agent, [REMOTE_TOOL_ID], time.time() + 300)
    independent = store.create_run(operator, independent_agent, [TOOL_ID], time.time() + 600)
    job = store.reserve_remote(root["agent_token"], {"document_id": "pending-fixture", "content": "not executed"}, "control-unknown")
    lease = store.claim_remote_job(root["agent_token"], job["job_id"])
    store.reserve_remote_dispatch(root["agent_token"], job["job_id"], lease["lease_id"], lease["lease_generation"])

    broker_port, console_port = _port(), _port()
    endpoint = f"http://127.0.0.1:{console_port}"
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state), "--port", str(broker_port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    console = None
    try:
        _wait(f"http://127.0.0.1:{broker_port}/healthz")
        console = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "console", "--state-dir", str(state), "--endpoint", f"http://127.0.0.1:{broker_port}", "--port", str(console_port), "--enable-revocation-controls"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        first = console.stdout.readline().strip()
        read_line = console.stdout.readline().strip()
        control_line = console.stdout.readline().strip()
        assert first == f"GrantFence operator console: {endpoint}/"
        read_code, control_code = read_line.split(": ", 1)[1], control_line.split(": ", 1)[1]
        cookies = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
        assert _post(opener, endpoint + "/session", endpoint, {"code": read_code}).status == 204
        caps = json.loads(opener.open(endpoint + "/api/capabilities").read())
        assert caps == {"revocation_controls": True}

        snapshot = json.loads(opener.open(endpoint + "/api/snapshot").read())
        assert snapshot["snapshot_seq"] > 0
        assert snapshot["bounds"]["grants"]["complete"] is True
        assert [x["state"] for x in snapshot["queue_jobs"]] == ["AMBIGUOUS"]
        read_only_mutation = urllib.request.Request(endpoint + "/api/revocations", data=json.dumps({"grant_id": root["grant_id"], "reason": "x", "expected_snapshot_seq": snapshot["snapshot_seq"]}).encode(), headers={"Content-Type": "application/json", "Origin": endpoint})
        try:
            opener.open(read_only_mutation, timeout=3)
            raise AssertionError("read-only session unexpectedly mutated")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        # Read session is not a mutation session. Now establish the separate one-time control session.
        control = _post(opener, endpoint + "/session", endpoint, {"code": control_code, "mode": "control"})
        csrf = json.loads(control.read())["csrf_token"]
        cross_origin_mutation = urllib.request.Request(endpoint + "/api/revocations", data=b"{}", headers={"Content-Type": "application/json", "Origin": "https://evil.invalid", "X-CSRF-Token": csrf})
        try:
            opener.open(cross_origin_mutation, timeout=3)
            raise AssertionError("cross-origin mutation was accepted")
        except urllib.error.HTTPError as origin_error:
            assert origin_error.code == 403
        snapshot = json.loads(opener.open(endpoint + "/api/snapshot").read())
        stale = {"grant_id": root["grant_id"], "reason": "fixture", "expected_snapshot_seq": snapshot["snapshot_seq"]}
        stale_request = urllib.request.Request(endpoint + "/api/revocations", data=json.dumps(stale).encode(), headers={"Content-Type": "application/json", "Origin": endpoint, "X-CSRF-Token": csrf})
        # Introduce an unrelated Broker state change after preview; compare-and-revoke must reject atomically.
        store.enroll_agent(operator, "state-changed-after-preview")
        try:
            opener.open(stale_request, timeout=3)
            raise AssertionError("stale preview was accepted")
        except urllib.error.HTTPError as stale_error:
            assert stale_error.code == 409
            assert json.loads(stale_error.read())["error"]["code"] == "STALE_SNAPSHOT"
        assert store.status(operator)["active_grants"] >= 2

        fresh = json.loads(opener.open(endpoint + "/api/snapshot").read())
        duplicate_body = json.dumps({**stale, "expected_snapshot_seq": fresh["snapshot_seq"]}).encode()
        cookie_header = "; ".join(f"{cookie.name}={cookie.value}" for cookie in cookies)
        duplicate_headers = {"Content-Type": "application/json", "Origin": endpoint,
                             "X-CSRF-Token": csrf, "Cookie": cookie_header}

        def duplicate_revoke():
            request = urllib.request.Request(endpoint + "/api/revocations", data=duplicate_body,
                                             headers=duplicate_headers)
            try:
                with urllib.request.urlopen(request, timeout=3) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        with ThreadPoolExecutor(max_workers=2) as pool:
            duplicate_results = list(pool.map(lambda _index: duplicate_revoke(), range(2)))
        assert sorted(status for status, _payload in duplicate_results) == [201, 409]
        receipt = next(payload for status, payload in duplicate_results if status == 201)
        stale_duplicate = next(payload for status, payload in duplicate_results if status == 409)
        assert receipt["outcome"] == "UNKNOWN"
        assert stale_duplicate["error"]["code"] == "STALE_SNAPSHOT"
        db = store._connect()
        try:
            assert db.execute("SELECT count(*) FROM revocations WHERE grant_id=?",
                              (root["grant_id"],)).fetchone()[0] == 1
        finally:
            db.close()
        states = {grant["grant_id"]: grant["display_state"] for grant in store.console_snapshot(operator)["grants"]}
        assert states[root["grant_id"]] == "REVOKED"
        assert states[child["grant_id"]] == "REVOKED"
        assert states[independent["grant_id"]] == "ACTIVE"
        effect = store.perform(independent["agent_token"], TOOL_ID, {"document_id": "independent-survival", "content": "accepted"}, "survival-after-dashboard-revoke")
        assert effect["state"] == "COMMITTED"
        denied = urllib.request.Request(f"http://127.0.0.1:{broker_port}/v1/agent/operations", data=json.dumps({"tool_id": REMOTE_TOOL_ID, "arguments": {"document_id": "blocked-after-cutoff", "content": "must not run"}, "idempotency_key": "after-cutoff"}).encode(), headers={"Content-Type": "application/json", "Authorization": f"Bearer {root['agent_token']}"})
        try:
            urllib.request.urlopen(denied, timeout=3)
            raise AssertionError("revoked authority unexpectedly reserved a new operation")
        except urllib.error.HTTPError as denied_error:
            assert denied_error.code == 403

        no_csrf = urllib.request.Request(endpoint + "/api/revocations", data=json.dumps({**stale, "expected_snapshot_seq": fresh["snapshot_seq"]}).encode(), headers={"Content-Type": "application/json", "Origin": endpoint})
        try:
            opener.open(no_csrf, timeout=3)
            raise AssertionError("mutation without CSRF token was accepted")
        except urllib.error.HTTPError as csrf_error:
            assert csrf_error.code == 403
    finally:
        if console is not None:
            console.terminate()
            console.wait(timeout=3)
        broker.terminate()
        broker.wait(timeout=3)
