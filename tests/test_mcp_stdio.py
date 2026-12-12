from __future__ import annotations

import json
import os
import asyncio
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError

from grantfence.store import AuthorityStore, new_operator_token


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _mcp_descendant_pids(root_pid: int) -> set[int]:
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="], text=True).splitlines()
    parents: dict[int, int] = {}
    commands: dict[int, str] = {}
    for row in rows:
        fields = row.strip().split(maxsplit=2)
        if len(fields) == 3:
            pid, ppid = int(fields[0]), int(fields[1])
            parents[pid] = ppid
            commands[pid] = fields[2]
    descendants = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, ppid in parents.items():
            if ppid in descendants and pid not in descendants:
                descendants.add(pid)
                changed = True
    descendants.discard(root_pid)
    return {pid for pid in descendants if
            "mcp-proxy" in commands.get(pid, "") or "grantfence.mcp_test_server" in commands.get(pid, "")}


def _http(endpoint: str, route: str, token: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(endpoint + route, data=data,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as response:
        return json.loads(response.read())


def test_official_mcp_stdio_proxy_enforces_revoke_with_independent_effect_sink(tmp_path, capsys):
    project = Path(__file__).resolve().parents[1]
    state = tmp_path / "broker"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "mcp-stdio-test")
    port = _free_port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
                              str(state), "--port", str(port)], cwd=project,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True)
    for _ in range(100):
        if broker.poll() is not None:
            raise AssertionError("Broker exited before becoming ready")
        try:
            _http(endpoint, "/healthz", "")
            break
        except (urllib.error.URLError, urllib.error.HTTPError):
            time.sleep(0.03)
    else:
        broker.terminate()
        broker.wait(timeout=3)
        raise AssertionError("Broker did not become ready")
    peak_mcp_children = 0

    effects = tmp_path / "independent-sink" / "effects.jsonl"
    drift_marker = tmp_path / "upstream-schema-drift"
    cancellation_marker = tmp_path / "cancel-mode"
    control_events = tmp_path / "sink-control.jsonl"
    env_audit = tmp_path / "upstream-env-key-audit.jsonl"
    upstream_env = {"GRANTFENCE_EFFECT_PATH": str(effects),
                    "GRANTFENCE_SCHEMA_DRIFT_MARKER": str(drift_marker),
                    "GRANTFENCE_CANCELLATION_MARKER": str(cancellation_marker),
                    "GRANTFENCE_CONTROL_PATH": str(control_events),
                    "GRANTFENCE_ENV_AUDIT_PATH": str(env_audit),
                    "PYTHONPATH": str(project / "src"), "PATH": os.environ["PATH"]}
    upstream_id = "mcp-test-fixture"
    routes = [("test.remote.write_document", "write_document", "write"),
              ("test.remote.append_note", "append_note", "write")]
    config = tmp_path / "proxy.toml"
    config.write_text("\n".join([
        "schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(endpoint)}", "",
        "[upstream]", f"id = {json.dumps(upstream_id)}", 'transport = "stdio"',
        f"command = {json.dumps(sys.executable)}",
        f"args = {json.dumps(['-m', 'grantfence.mcp_test_server'])}",
        f"cwd = {json.dumps(str(project))}", "timeout_seconds = 0.5",
        "env = { " + ", ".join(f"{json.dumps(key)} = {json.dumps(value)}"
                                for key, value in upstream_env.items()) + " }", "",
        *sum((["[[tools]]", f"id = {json.dumps(route_id)}", f"name = {json.dumps(name)}",
               f"effect = {json.dumps(effect)}", 'coverage = "dispatch_only"', ""]
              for route_id, name, effect in routes), [])]))
    for route_id, _name, _effect in routes:
        approval = subprocess.run([sys.executable, "-m", "grantfence.cli", "mcp", "approve",
                                   "--config", str(config), "--state-dir", str(state),
                                   "--route", route_id], cwd=project, env={**os.environ,
                                       "PYTHONPATH": str(project / "src")}, capture_output=True,
                                  text=True, timeout=15, check=False)
        assert approval.returncode == 0, approval.stderr
    grant = store.create_run(operator, principal, [route[0] for route in routes], time.time() + 600)
    token_file = tmp_path / "agent.token"
    token_file.write_text(grant["agent_token"] + "\n")
    token_file.chmod(0o600)
    independent_principal = store.enroll_agent(operator, "mcp-stdio-independent")
    independent_grant = store.create_run(operator, independent_principal,
                                          [routes[1][0]], time.time() + 600)
    independent_token_file = tmp_path / "independent-agent.token"
    independent_token_file.write_text(independent_grant["agent_token"] + "\n")
    independent_token_file.chmod(0o600)
    client_env = {"PYTHONPATH": str(project / "src"), "PATH": os.environ["PATH"]}
    proxy_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config),
              "--agent-token-file", str(token_file)], env=client_env,
    )
    independent_proxy_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config),
              "--agent-token-file", str(independent_token_file)], env=client_env,
    )
    try:
        async def exercise_client():
            nonlocal peak_mcp_children
            nonlocal broker
            async with Client(proxy_params) as client:
                listed = await client.list_tools(cache_mode="refresh")
                assert [tool.name for tool in listed.tools] == ["write_document", "append_note"]
                env_rows = [json.loads(line) for line in env_audit.read_text().splitlines()]
                env_keys = set(env_rows[-1]["environment_key_names"])
                assert not any(any(secret in key.upper() for secret in
                                   ("TOKEN", "SECRET", "PASSWORD", "API_KEY", "CREDENTIAL"))
                               for key in env_keys)
                try:
                    await client.list_resources()
                except MCPError:
                    pass
                else:
                    raise AssertionError("Unsupported resources operation did not fail explicitly")
                try:
                    await client.list_prompts()
                except MCPError:
                    pass
                else:
                    raise AssertionError("Unsupported prompts operation did not fail explicitly")
                malformed = await client.call_tool("write_document", {
                    "document_id": "invalid-arguments", "content": 42})
                assert malformed.is_error
                oversized = await client.call_tool("write_document", {
                    "document_id": "oversized-arguments", "content": "x" * (70 * 1024)})
                assert oversized.is_error
                unknown = await client.call_tool("unregistered_tool", {"anything": True})
                assert unknown.is_error
                assert not effects.exists()
                drift_marker.touch()
                stale = await client.call_tool("write_document", {
                    "document_id": "stale-schema", "content": "must not be dispatched"})
                assert stale.is_error and stale.content[0].text == "TOOL_NOT_REGISTERED_OR_SCHEMA_CHANGED"
                assert not effects.exists()
                drift_marker.unlink()
                before = await client.call_tool("write_document", {
                    "document_id": "before-revoke", "content": "committed through actual MCP stdio"})
                assert not before.is_error
                assert before.structured_content["accepted"] is True
                assert before.content[0].text == "stored"
                note = await client.call_tool("append_note", {"topic": "日本語", "note": "효과 확인",
                                                               "metadata": {"labels": ["安全", "✓"]}})
                assert not note.is_error
                first_events = [json.loads(line) for line in effects.read_text().splitlines()]
                assert len(first_events) == 2 and first_events[0]["document_id"] == "before-revoke"
                assert first_events[1]["arguments"]["topic"] == "日本語"
                upstream_error = await client.call_tool("append_note", {
                    "topic": "return-error", "note": "tool reported an error"})
                assert upstream_error.is_error
                assert upstream_error.content[0].text == "UPSTREAM_TOOL_ERROR"
                logical_meta = {"grantfenceOperationId": "stable-logical-note-1"}
                replay_payload = {"topic": "idempotency", "note": "only one external dispatch"}
                replay_first = await client.call_tool("append_note", replay_payload, meta=logical_meta)
                assert not replay_first.is_error
                count_after_first = len(effects.read_text().splitlines())
                replay_again = await client.call_tool("append_note", replay_payload, meta=logical_meta)
                changed_replay = await client.call_tool("append_note",
                    {"topic": "idempotency", "note": "changed payload"}, meta=logical_meta)
                assert replay_again.is_error and changed_replay.is_error
                assert len(effects.read_text().splitlines()) == count_after_first

                cancellation_marker.touch()
                cancelled_call = asyncio.create_task(client.call_tool("write_document", {
                    "document_id": "late-after-cancel", "content": "fixture continues after cancellation"}))
                for _ in range(100):
                    if control_events.exists() and "started" in control_events.read_text():
                        break
                    await asyncio.sleep(0.02)
                else:
                    raise AssertionError("Upstream did not reach the cancellation barrier")
                cancelled_call.cancel()
                try:
                    await cancelled_call
                except asyncio.CancelledError:
                    pass
                for _ in range(100):
                    if effects.exists() and "late-after-cancel" in effects.read_text():
                        break
                    await asyncio.sleep(0.02)
                else:
                    raise AssertionError("Non-cooperative fixture did not produce its late effect")
                cancellation_events = [json.loads(line) for line in control_events.read_text().splitlines()]
                assert any(item["event"] == "cancel_received" for item in cancellation_events)
                with sqlite3.connect(state / "grantfence.sqlite3") as db:
                    uncertain = db.execute("SELECT count(*) FROM queue_jobs WHERE "
                        "state='AMBIGUOUS' AND last_error='cancelled'").fetchone()[0]
                assert uncertain == 1
                cancellation_marker.unlink()
                timed_out = await client.call_tool("write_document", {
                    "document_id": "timeout-after-effect", "content": "sink committed before timeout"})
                assert timed_out.is_error and timed_out.content[0].text == "UPSTREAM_OUTCOME_UNKNOWN"
                assert "timeout-after-effect" in effects.read_text()
                with sqlite3.connect(state / "grantfence.sqlite3") as db:
                    timeout_uncertain = db.execute("SELECT count(*) FROM queue_jobs WHERE "
                        "state='AMBIGUOUS' AND last_error='timeout'").fetchone()[0]
                assert timeout_uncertain == 1

                async with Client(independent_proxy_params) as parallel_independent:
                    root_parallel, independent_parallel = await asyncio.gather(
                        client.call_tool("write_document", {
                            "document_id": "parallel-root", "content": "root scope"}),
                        parallel_independent.call_tool("append_note", {
                            "topic": "parallel-independent", "note": "independent scope"}))
                    assert not root_parallel.is_error and not independent_parallel.is_error
                    peak_mcp_children = max(peak_mcp_children,
                                           len(_mcp_descendant_pids(os.getpid())))
                    cross_scope = await parallel_independent.call_tool("write_document", {
                        "document_id": "parallel-forbidden", "content": "outside independent scope"})
                    assert cross_scope.is_error
                parallel_events = [json.loads(line) for line in effects.read_text().splitlines()]
                assert any(event.get("document_id") == "parallel-root" for event in parallel_events)
                assert any(event["arguments"].get("topic") == "parallel-independent"
                           for event in parallel_events)
                assert all(event.get("document_id") != "parallel-forbidden" for event in parallel_events)
                burst_results = await asyncio.gather(*(client.call_tool("write_document", {
                    "document_id": f"parallel-burst-{index}", "content": "bounded parallel"})
                    for index in range(8)))
                assert all(not item.is_error for item in burst_results)
                burst_events = [json.loads(line) for line in effects.read_text().splitlines()
                                if "parallel-burst-" in line]
                assert len(burst_events) == 8
                assert len({item["effect_id"] for item in burst_events}) == 8
                concurrency_events = [json.loads(line) for line in control_events.read_text().splitlines()
                                      if json.loads(line).get("event") == "parallel_complete"]
                assert concurrency_events and max(item["peak_active"] for item in concurrency_events) <= 4
                assert max(item["peak_active"] for item in concurrency_events) > 1
                assert concurrency_events[-1]["active_after"] == 0

                revoked = _http(endpoint, "/v1/operator/revocations", operator,
                                {"grant_id": grant["grant_id"], "reason": "mcp_stdio_test"})
                assert revoked["outcome"] == "UNKNOWN"
                with sqlite3.connect(state / "grantfence.sqlite3") as db:
                    reservations_before_denial = db.execute("SELECT count(*) FROM queue_jobs").fetchone()[0]

                after = await client.call_tool("write_document", {
                    "document_id": "after-revoke", "content": "must not reach upstream"})
                assert after.is_error
                assert after.content[0].text == "AUTHORITY_REVOKED"
                with sqlite3.connect(state / "grantfence.sqlite3") as db:
                    reservations_after_denial = db.execute("SELECT count(*) FROM queue_jobs").fetchone()[0]
                assert reservations_after_denial == reservations_before_denial
                final_events = [json.loads(line) for line in effects.read_text().splitlines()]
                assert len(final_events) == 16
                assert all(event.get("document_id") != "after-revoke" for event in final_events)

                broker.terminate()
                broker.wait(timeout=3)
                unavailable = await client.call_tool("write_document", {
                    "document_id": "broker-down", "content": "must remain unreserved"})
                assert unavailable.is_error
                assert unavailable.content[0].text == "UPSTREAM_OUTCOME_UNKNOWN"
                assert len([json.loads(line) for line in effects.read_text().splitlines()]) == 16
                broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
                    str(state), "--port", str(port)], cwd=project, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
                for _ in range(100):
                    if broker.poll() is not None:
                        raise AssertionError("Broker failed after restart")
                    try:
                        _http(endpoint, "/healthz", "")
                        break
                    except (urllib.error.URLError, urllib.error.HTTPError):
                        await asyncio.sleep(0.03)
                else:
                    raise AssertionError("Broker did not recover after restart")
                restarted_denial = await client.call_tool("write_document", {
                    "document_id": "after-broker-restart", "content": "revocation persists"})
                assert restarted_denial.is_error
                assert restarted_denial.content[0].text == "AUTHORITY_REVOKED"
                with sqlite3.connect(state / "grantfence.sqlite3") as db:
                    durable = db.execute("SELECT count(*) FROM queue_jobs WHERE state='AMBIGUOUS'").fetchone()[0]
                    job_total_after_restart = db.execute("SELECT count(*) FROM queue_jobs").fetchone()[0]
                assert durable >= 2
                assert job_total_after_restart == reservations_before_denial
                async with Client(independent_proxy_params) as independent_client:
                    listed_independent = await independent_client.list_tools(cache_mode="refresh")
                    assert [tool.name for tool in listed_independent.tools] == ["append_note"]
                    independent_result = await independent_client.call_tool(
                        "append_note", {"topic": "still-authorized", "note": "independent grant"})
                    assert not independent_result.is_error
                    denied_known_route = await independent_client.call_tool("write_document", {
                        "document_id": "outside-independent-scope", "content": "must not dispatch"})
                    assert denied_known_route.is_error
                assert len([json.loads(line) for line in effects.read_text().splitlines()]) == 17

        asyncio.run(exercise_client())
        assert 0 < peak_mcp_children <= 4
        time.sleep(0.15)
        assert not _mcp_descendant_pids(os.getpid())
        captured = capsys.readouterr()
        for secret_or_argument in (operator, grant["agent_token"], independent_grant["agent_token"],
                                   "timeout-after-effect", "parallel-burst-0"):
            assert secret_or_argument not in captured.err
    finally:
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=3)
