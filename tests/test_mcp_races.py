from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

from grantfence.store import AuthorityStore, new_operator_token


class _BarrierRelay(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, endpoint: str):
        self.endpoint = endpoint
        self.mode = ""
        self.entered = threading.Event()
        self.release = threading.Event()
        super().__init__(("127.0.0.1", 0), _RelayHandler)


class _RelayHandler(BaseHTTPRequestHandler):
    server: _BarrierRelay

    def log_message(self, *_args: Any) -> None:
        return

    def _relay(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else None
        parsed = json.loads(body) if body else {}
        server = self.server
        should_pause = ((server.mode == "before_queue" and
                         self.path == "/v1/agent/remote-dispatches" and
                         parsed.get("arguments", {}).get("document_id") == "barrier-before-reservation") or
                        (server.mode == "before_inflight" and self.path.endswith("/inflight")))
        if should_pause:
            server.entered.set()
            if not server.release.wait(timeout=5):
                self.send_error(504)
                return
            server.mode = ""
        headers = {"Authorization": self.headers.get("Authorization", "")}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(server.endpoint + self.path, data=body, headers=headers,
                                         method=self.command)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                status, payload = response.status, response.read(1024 * 1024)
        except urllib.error.HTTPError as exc:
            status, payload = exc.code, exc.read(1024 * 1024)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _relay
    do_POST = _relay


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _descendant_pids(root_pid: int) -> set[int]:
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid="], text=True).splitlines()
    parent: dict[int, int] = {}
    for row in rows:
        fields = row.split()
        if len(fields) == 2:
            pid, ppid = map(int, fields)
            parent[pid] = ppid
    found = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, ppid in parent.items():
            if ppid in found and pid not in found:
                found.add(pid)
                changed = True
    found.discard(root_pid)
    return found


def _request(endpoint: str, route: str, token: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(endpoint + route, data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read())


def test_mcp_real_client_revoke_wins_before_reservation_and_reservation_wins_before_send(tmp_path):
    project = Path(__file__).resolve().parents[1]
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "mcp-barrier-races")
    port = _free_port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(port)], cwd=project, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    relay: _BarrierRelay | None = None
    try:
        for _ in range(100):
            if broker.poll() is not None:
                raise AssertionError("Broker exited before race tests")
            try:
                _request(endpoint, "/healthz", "")
                break
            except (urllib.error.URLError, urllib.error.HTTPError):
                time.sleep(0.03)
        else:
            raise AssertionError("Broker did not become ready")

        effects = tmp_path / "independent-sink" / "effects.jsonl"
        drift_marker = tmp_path / "schema-drift"
        upstream_env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(project / "src"),
                        "GRANTFENCE_EFFECT_PATH": str(effects),
                        "GRANTFENCE_SCHEMA_DRIFT_MARKER": str(drift_marker)}
        upstream = StdioServerParameters(command=sys.executable,
            args=["-m", "grantfence.mcp_test_server"], env=upstream_env, cwd=str(project))

        async def get_descriptor():
            async with Client(upstream) as client:
                tools = await client.list_tools(cache_mode="refresh")
                return next(tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                            for tool in tools.tools if tool.name == "write_document")

        route_id, upstream_id = "race.write", "race-fixture"
        store.register_mcp_tool(operator, route_id, upstream_id, "write", asyncio.run(get_descriptor()))
        relay = _BarrierRelay(endpoint)
        relay_thread = threading.Thread(target=relay.serve_forever, daemon=True)
        relay_thread.start()
        baseline_child_pids = _descendant_pids(os.getpid())
        peak_child_count = len(baseline_child_pids)
        config = tmp_path / "proxy.toml"
        relay_endpoint = f"http://127.0.0.1:{relay.server_port}"
        env_table = ", ".join(f"{json.dumps(key)} = {json.dumps(value)}"
                               for key, value in upstream_env.items())
        config.write_text("\n".join([
            "schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(relay_endpoint)}", "",
            "[upstream]", f"id = {json.dumps(upstream_id)}", 'transport = "stdio"',
            f"command = {json.dumps(sys.executable)}", 'args = ["-m", "grantfence.mcp_test_server"]',
            f"cwd = {json.dumps(str(project))}", f"env = {{ {env_table} }}", "",
            "[[tools]]", f"id = {json.dumps(route_id)}", 'name = "write_document"',
            'effect = "write"', 'coverage = "dispatch_only"', ""]))
        client_env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(project / "src")}

        def create_agent(label: str) -> tuple[str, str, Path]:
            grant = store.create_run(operator, principal, [route_id], time.time() + 600)
            token_file = tmp_path / f"{label}.token"
            token_file.write_text(grant["agent_token"] + "\n")
            token_file.chmod(0o600)
            return grant["agent_token"], grant["grant_id"], token_file

        token_before, grant_before, file_before = create_agent("before-reservation")
        token_after, grant_after, file_after = create_agent("after-reservation")
        traces: list[dict[str, Any]] = []

        def params(token_file: Path) -> StdioServerParameters:
            return StdioServerParameters(command=sys.executable,
                args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config),
                      "--agent-token-file", str(token_file)], env=client_env)

        async def exercise() -> None:
            nonlocal peak_child_count
            relay.mode = "before_queue"
            relay.entered.clear()
            relay.release.clear()
            async with Client(params(file_before)) as client:
                request_task = asyncio.create_task(client.call_tool("write_document", {
                    "document_id": "barrier-before-reservation", "content": "deny before queue"}))
                assert await asyncio.to_thread(relay.entered.wait, 5), "pre-reservation barrier was not reached"
                connection = store._connect()
                try:
                    before = connection.execute("SELECT count(*) FROM queue_jobs WHERE grant_id=?",
                                                (grant_before,)).fetchone()[0]
                finally:
                    connection.close()
                revoke_before = _request(endpoint, "/v1/operator/revocations", operator,
                    {"grant_id": grant_before, "reason": "mcp_barrier_before_reservation"})
                relay.release.set()
                denied = await request_task
                assert denied.is_error and denied.content[0].text == "AUTHORITY_REVOKED"
                connection = store._connect()
                try:
                    after = connection.execute("SELECT count(*) FROM queue_jobs WHERE grant_id=?",
                                               (grant_before,)).fetchone()[0]
                finally:
                    connection.close()
                assert after == before == 0
                assert not effects.exists()
                traces.append({"scenario": "M3-07", "order": ["pause_before_queue_request",
                    "revoke_committed", "release_queue_request", "authority_denied"],
                    "grant_id": grant_before, "revocation_id": revoke_before["revocation_id"],
                    "cutoff_seq": revoke_before["cutoff_seq"], "tool_error": denied.content[0].text,
                    "queue_jobs_before_after": [before, after], "independent_effect_count": 0})

            relay.mode = "before_inflight"
            relay.entered.clear()
            relay.release.clear()
            async with Client(params(file_after)) as client:
                request_task = asyncio.create_task(client.call_tool("write_document", {
                    "document_id": "barrier-after-reservation", "content": "reserved before revoke"}))
                assert await asyncio.to_thread(relay.entered.wait, 5), "pre-send reservation barrier was not reached"
                connection = store._connect()
                try:
                    reserved_row = connection.execute(
                        "SELECT job_id,dispatch_id,state FROM queue_jobs WHERE grant_id=?",
                        (grant_after,)).fetchone()
                    queue_before = int(reserved_row is not None and reserved_row["state"] == "DISPATCH_RESERVED")
                finally:
                    connection.close()
                assert queue_before == 1
                revocation = _request(endpoint, "/v1/operator/revocations", operator,
                    {"grant_id": grant_after, "reason": "mcp_barrier_after_reservation"})
                assert revocation["outcome"] == "UNKNOWN"
                relay.release.set()
                denied = await request_task
                assert denied.is_error and denied.content[0].text == "AUTHORITY_REVOKED"
                connection = store._connect()
                try:
                    job = connection.execute("SELECT state,dispatch_id FROM queue_jobs WHERE grant_id=?",
                                             (grant_after,)).fetchone()
                    dispatch = connection.execute("SELECT state FROM remote_dispatches WHERE dispatch_id=?",
                                                  (job["dispatch_id"],)).fetchone()
                finally:
                    connection.close()
                assert job["state"] == "AMBIGUOUS" and dispatch["state"] == "AMBIGUOUS"
                assert not effects.exists()
                traces.append({"scenario": "M3-08", "order": ["queue_and_dispatch_reserved",
                    "pause_before_inflight_and_upstream_send", "revoke_committed",
                    "release_inflight_request", "authority_denied", "receipt_unknown"],
                    "grant_id": grant_after, "job_id": reserved_row["job_id"],
                    "dispatch_id": reserved_row["dispatch_id"],
                    "reservation_state_before_revoke": reserved_row["state"],
                    "revocation_id": revocation["revocation_id"],
                    "cutoff_seq": revocation["cutoff_seq"], "receipt_outcome": revocation["outcome"],
                    "tool_error": denied.content[0].text, "queue_state_after": job["state"],
                    "dispatch_state_after": dispatch["state"], "independent_effect_count": 0})
            assert token_before != token_after

            _token_transport, grant_transport, file_transport = create_agent("transport-before")
            async with Client(params(file_transport)) as client:
                before_effect = await client.call_tool("write_document", {
                    "document_id": "fixture-crash-before-effect", "content": "crash before sink"})
                assert before_effect.is_error
                assert before_effect.content[0].text == "UPSTREAM_OUTCOME_UNKNOWN"
                jobs_before_retry = store._connect()
                try:
                    count_before_retry = jobs_before_retry.execute(
                        "SELECT count(*) FROM queue_jobs WHERE grant_id=?", (grant_transport,)).fetchone()[0]
                finally:
                    jobs_before_retry.close()
                still_broken = await client.call_tool("write_document", {
                    "document_id": "fixture-call-after-transport-loss", "content": "no silent retry"})
                assert still_broken.is_error
                jobs_after_retry = store._connect()
                try:
                    count_after_retry = jobs_after_retry.execute(
                        "SELECT count(*) FROM queue_jobs WHERE grant_id=?", (grant_transport,)).fetchone()[0]
                    ambiguous_before = jobs_after_retry.execute(
                        "SELECT count(*) FROM queue_jobs WHERE grant_id=? AND state='AMBIGUOUS'",
                        (grant_transport,)).fetchone()[0]
                finally:
                    jobs_after_retry.close()
                assert count_after_retry == count_before_retry == 1
                assert ambiguous_before == 1
            async with Client(params(file_transport)) as reconnected:
                recovered = await reconnected.call_tool("write_document", {
                    "document_id": "fixture-after-approved-reconnect", "content": "new operation"})
                assert not recovered.is_error

            _token_crash_after, grant_crash_after, file_crash_after = create_agent("transport-after")
            async with Client(params(file_crash_after)) as client:
                after_effect = await client.call_tool("write_document", {
                    "document_id": "fixture-crash-after-effect", "content": "effect before crash"})
                assert after_effect.is_error
                assert after_effect.content[0].text == "UPSTREAM_OUTCOME_UNKNOWN"
                assert "fixture-crash-after-effect" in effects.read_text()
                connection = store._connect()
                try:
                    ambiguous_after = connection.execute(
                        "SELECT count(*) FROM queue_jobs WHERE grant_id=? AND state='AMBIGUOUS'",
                        (grant_crash_after,)).fetchone()[0]
                finally:
                    connection.close()
                assert ambiguous_after == 1
            async with Client(params(file_crash_after)) as reconnected:
                recovered = await reconnected.call_tool("write_document", {
                    "document_id": "fixture-after-second-reconnect", "content": "new distinct work"})
                assert not recovered.is_error
            traces.append({"scenario": "M3-11", "observations": [
                {"timing": "before_effect", "caller": "UPSTREAM_OUTCOME_UNKNOWN",
                 "grant_id": grant_transport, "ambiguous_jobs_before_retry": 1,
                 "retry_created_new_job": False, "approved_reconnect_new_call_succeeded": True},
                {"timing": "after_effect", "caller": "UPSTREAM_OUTCOME_UNKNOWN",
                 "grant_id": grant_crash_after, "effect_independently_observed": True,
                 "ambiguous_jobs": ambiguous_after,
                 "approved_reconnect_new_call_succeeded": True}],
                "automatic_replay": False})

            _old_token, old_grant, old_token_file = create_agent("old-schema")
            async with Client(params(old_token_file)) as old_client:
                initially_listed = await old_client.list_tools(cache_mode="refresh")
                assert any(tool.name == "write_document" for tool in initially_listed.tools)
                drift_marker.touch()
                drift_call = await old_client.call_tool("write_document", {
                    "document_id": "changed-schema-before-approval", "content": "must be blocked"})
                assert drift_call.is_error
                assert not effects.exists() or "changed-schema-before-approval" not in effects.read_text()
                approval = subprocess.run([sys.executable, "-m", "grantfence.cli", "mcp", "approve",
                    "--config", str(config), "--state-dir", str(state), "--route", route_id],
                    cwd=project, env={**os.environ, "PYTHONPATH": str(project / "src")},
                    capture_output=True, text=True, timeout=15, check=True)
                approved_descriptor = json.loads(approval.stdout)
                assert approved_descriptor["route_revision"] == 2
                stale_list = await old_client.list_tools(cache_mode="refresh")
                assert all(tool.name != "write_document" for tool in stale_list.tools)
                stale_call = await old_client.call_tool("write_document", {
                    "document_id": "old-grant-after-reapproval", "content": "stale grant blocked"})
                assert stale_call.is_error
                old_jobs = store._connect()
                try:
                    old_job_count = old_jobs.execute("SELECT count(*) FROM queue_jobs WHERE grant_id=?",
                                                     (old_grant,)).fetchone()[0]
                finally:
                    old_jobs.close()
                assert old_job_count == 0
            _new_token, new_grant, new_token_file = create_agent("new-schema")
            async with Client(params(new_token_file)) as new_client:
                refreshed = await new_client.list_tools(cache_mode="refresh")
                assert any(tool.name == "write_document" for tool in refreshed.tools)
                approved_call = await new_client.call_tool("write_document", {
                    "document_id": "new-grant-after-reapproval", "content": "new revision allowed"})
                assert not approved_call.is_error
            drift_marker.unlink()
            traces.append({"scenario": "M3-05", "route_revision": approved_descriptor["route_revision"],
                "old_grant_denied_after_reapproval": True, "old_grant_reservations": old_job_count,
                "new_grant_after_reconnect_succeeded": True,
                "new_grant_id": new_grant})
            (tmp_path / "m3-barrier-order.json").write_text(
                json.dumps({"scenarios": traces}, indent=2, sort_keys=True) + "\n")

        asyncio.run(exercise())
    finally:
        if relay is not None:
            relay.shutdown()
            relay.server_close()
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=3)
