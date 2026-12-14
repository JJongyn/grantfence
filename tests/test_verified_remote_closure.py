from __future__ import annotations

import json
import asyncio
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request

import pytest
from mcp import Client, StdioServerParameters

from grantfence.errors import (AuthenticationError, AuthorityRevoked, BrokerResponseError,
                               IdempotencyConflict, InvalidRequest)
from grantfence.mcp_config import load_config
from grantfence.remote_fence import (RemoteFenceClient, create_key_file, load_key_file)
from grantfence.runtime import BrokerRequestHandler, _BoundedThreadingHTTPServer
from grantfence.runtime_backend import current_runtime_backend
from grantfence.runtime_isolation import python_runtime_allowlist
from grantfence.runtime_relay import RuntimeMcpRelay, RuntimeRelayError
from grantfence.store import AuthorityStore, new_operator_token

_RUNTIME_BACKEND = current_runtime_backend()
create_runtime = _RUNTIME_BACKEND.create_runtime
run_isolated = _RUNTIME_BACKEND.run_isolated


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http(endpoint: str, route: str, token: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(endpoint + route, data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def _rss_kib(pid: int) -> int | None:
    try:
        value = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
        return int(value) if value else None
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None


@pytest.fixture
def integrated(tmp_path):
    operator = new_operator_token()
    store = AuthorityStore(tmp_path / "broker.sqlite3", operator)
    key_file = tmp_path / "sink.key"
    create_key_file(key_file)
    key = load_key_file(key_file)
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    sink_id = f"fixture-{tmp_path.name}"
    service = subprocess.Popen([sys.executable, "-m", "grantfence.remote_fence", "serve",
        "--database", str(tmp_path / "separate-sink.sqlite3"), "--sink-id", sink_id,
        "--key-file", str(key_file), "--port", str(port), "--broker-id", store.broker_id],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = RemoteFenceClient(endpoint, sink_id, key, broker_id=store.broker_id)
    try:
        for _ in range(100):
            if service.poll() is not None:
                pytest.fail("reference sink process exited before startup")
            try:
                client.request("/healthz")
                break
            except Exception:
                time.sleep(.03)
        else:
            pytest.fail("reference sink process did not become ready")
        principal = store.enroll_agent(operator, "cooperative-fixture")
        descriptor = {"name": "append_note", "inputSchema": {
            "type": "object", "properties": {"note": {"type": "string"}},
            "required": ["note"], "additionalProperties": False}}
        route = store.register_mcp_tool(operator, "fixture.cooperative.append", "fixture", "write", descriptor)
        grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
        store.register_trusted_sink(operator, sink_id, endpoint, key_file,
                                    "fixture-key-v1")
        store.bind_cooperative_route(operator, route["tool_id"], sink_id)
        yield {"store": store, "operator": operator, "grant": grant, "route": route,
               "client": client, "sink_db": tmp_path / "separate-sink.sqlite3", "process": service,
               "sink_id": sink_id, "key_file": key_file}
    finally:
        service.terminate()
        service.wait(timeout=5)


def _dispatch(env, op_key: str, note: str = "hello"):
    store, grant, route = env["store"], env["grant"], env["route"]
    queued = store.reserve_remote(grant["agent_token"], {"note": note}, op_key,
        tool_id=route["tool_id"], descriptor_hash=route["descriptor_hash"])
    lease = store.claim_remote_job(grant["agent_token"], queued["job_id"])
    reserved = store.reserve_remote_dispatch(grant["agent_token"], queued["job_id"],
        lease["lease_id"], lease["lease_generation"])
    store.mark_remote_dispatch_inflight(grant["agent_token"], queued["job_id"],
                                        reserved["dispatch_id"])
    return queued, reserved


def test_broker_generated_obligation_commits_then_scoped_receipt_closes(integrated):
    store, grant = integrated["store"], integrated["grant"]
    queued, dispatch = _dispatch(integrated, "stable-op-1")
    terminal = store.execute_cooperative_remote(grant["agent_token"], queued["job_id"],
                                                 dispatch["dispatch_id"])
    assert terminal["state"] == "COMMITTED"
    receipt = store.revoke(integrated["operator"], grant["grant_id"])
    assert receipt["outcome"] == "UNKNOWN"  # cutoff alone is not closure
    delivery = store.sync_cooperative_fences(integrated["operator"], receipt["revocation_id"])
    assert delivery["delivered"] == 1 and delivery["remaining"] == 0
    receipt = store.receipt(integrated["operator"], receipt["revocation_id"])
    assert receipt["outcome"] == "CLOSED"
    assert receipt["external_closure"] == "SCOPED_VERIFIED"
    assert receipt["no_post_cutoff_effects_observed"] is None
    assert receipt["historical_effect_counts"]["unordered_remote_observed"] == 1
    fence_receipt = receipt["cooperative_fences"][0]
    assert fence_receipt["ack"]["kind"] == "FENCE_ACK"
    assert fence_receipt["ack"]["obligation_ids"] == [queued["job_id"]]
    assert fence_receipt["obligations"] == [{"operation_id": queued["job_id"],
        "epoch": 1, "payload_digest": fence_receipt["ack"]["operation_evidence"][0]["payload_digest"]}]
    with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as oracle:
        assert oracle.execute("SELECT count(*) FROM effects WHERE operation_id=?",
                              (queued["job_id"],)).fetchone()[0] == 1
        assert oracle.execute("SELECT epoch FROM fences WHERE grant_id=?",
                              (grant["grant_id"],)).fetchone()[0] == 2


def test_fence_first_blocks_an_already_dispatched_old_epoch_and_keeps_independent_grant(integrated):
    store, operator, grant = integrated["store"], integrated["operator"], integrated["grant"]
    queued, dispatch = _dispatch(integrated, "stable-op-2", "must-not-commit")
    receipt = store.revoke(operator, grant["grant_id"])
    assert receipt["outcome"] == "UNKNOWN"
    assert store.sync_cooperative_fences(operator, receipt["revocation_id"])["delivered"] == 1
    with pytest.raises(AuthorityRevoked):
        store.execute_cooperative_remote(grant["agent_token"], queued["job_id"], dispatch["dispatch_id"])
    denied = integrated["client"].request("/v1/operations/reserve", {
        "operation_id": queued["job_id"], "grant_id": grant["grant_id"], "epoch": 1,
        "payload": {"tool_id": integrated["route"]["tool_id"],
            "route_revision": integrated["route"]["route_revision"],
            "descriptor_hash": integrated["route"]["descriptor_hash"],
            "arguments": {"note": "must-not-commit"}},
    }, method="POST")
    assert denied["state"] == "DENIED_FENCED"
    receipt = store.receipt(operator, receipt["revocation_id"])
    assert receipt["outcome"] == "CLOSED"
    with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as oracle:
        assert oracle.execute("SELECT count(*) FROM effects WHERE operation_id=?",
                              (queued["job_id"],)).fetchone()[0] == 0
        assert oracle.execute("SELECT state FROM operations WHERE operation_id=?",
                              (queued["job_id"],)).fetchone()[0] == "DENIED_FENCED"
    independent_id = store.enroll_agent(operator, "independent")
    independent = store.create_run(operator, independent_id,
        [integrated["route"]["tool_id"]], time.time() + 600)
    independent_env = {**integrated, "grant": independent}
    independent_job, independent_dispatch = _dispatch(independent_env, "independent-op")
    independent_result = store.execute_cooperative_remote(independent["agent_token"],
        independent_job["job_id"], independent_dispatch["dispatch_id"])
    assert independent_result["state"] == "COMMITTED"


def test_unreachable_trusted_sink_remains_unknown(integrated):
    store, operator, grant = integrated["store"], integrated["operator"], integrated["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    # Stop the actual sink, then attempt one durable delivery.
    integrated["process"].terminate()
    integrated["process"].wait(timeout=5)
    result = store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert result["delivered"] == 0 and result["unresolved"] == 1
    refreshed = store.receipt(operator, receipt["revocation_id"])
    assert refreshed["outcome"] == "UNKNOWN"
    assert refreshed["external_closure"] == "UNKNOWN"


def test_lost_sink_ack_reconciles_stable_operation_without_resubmitting(integrated):
    store, grant, route = integrated["store"], integrated["grant"], integrated["route"]
    arguments = {"note": "commit acknowledgment lost"}
    queued, dispatch = _dispatch(integrated, "lost-ack-op", arguments["note"])
    payload = {"tool_id": route["tool_id"], "route_revision": route["route_revision"],
               "descriptor_hash": route["descriptor_hash"], "arguments": arguments}
    first = integrated["client"].request("/v1/operations/reserve", {
        "operation_id": queued["job_id"], "grant_id": grant["grant_id"], "epoch": 1,
        "payload": payload,
    }, method="POST")
    assert first["state"] == "RESERVED"
    committed = integrated["client"].request(
        f"/v1/operations/{queued['job_id']}/commit", {}, method="POST")
    assert committed["state"] == "COMMITTED"
    # Simulate Broker process recovery after the sink committed but before the Broker recorded it.
    restarted = AuthorityStore(store.path, integrated["operator"])
    assert restarted.recover_queue_after_restart()["ambiguous"] == 1
    assert restarted.reconcile_cooperative_obligations(integrated["operator"]) == {
        "terminal": 1, "unknown": 0, "checked": 1}
    replay = restarted.reserve_remote(grant["agent_token"], arguments, "lost-ack-op",
        tool_id=route["tool_id"], descriptor_hash=route["descriptor_hash"])
    assert replay["cooperative_terminal"] == "COMMITTED"
    assert replay["effect_id"] == committed["effect_id"]
    with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as oracle:
        assert oracle.execute("SELECT count(*) FROM effects WHERE operation_id=?",
                              (queued["job_id"],)).fetchone()[0] == 1


def test_sink_trust_is_operator_only_and_route_drift_fails_closed(integrated, tmp_path):
    store, grant, route = integrated["store"], integrated["grant"], integrated["route"]
    with pytest.raises(AuthenticationError):
        store.trusted_sink_registry(grant["agent_token"])
    with pytest.raises(AuthenticationError):
        store.bind_cooperative_route(grant["agent_token"], route["tool_id"], integrated["sink_id"])
    snapshot_json = json.dumps(store.console_snapshot(integrated["operator"]))
    assert integrated["sink_id"] in snapshot_json
    assert str(integrated["key_file"]) not in snapshot_json
    assert integrated["key_file"].read_text().strip() not in snapshot_json
    with pytest.raises(InvalidRequest):
        store.register_trusted_sink(integrated["operator"], "bad-endpoint",
            "http://127.0.0.1.evil.example:8877", tmp_path / "missing-key", "credential")
    queued = store.reserve_remote(grant["agent_token"], {"note": "route must stay fixed"},
        "route-drift", tool_id=route["tool_id"], descriptor_hash=route["descriptor_hash"])
    changed = {**route["descriptor"], "description": "changed while obligation remains open"}
    with pytest.raises(IdempotencyConflict):
        store.register_mcp_tool(integrated["operator"], route["tool_id"],
                                "fixture", "write", changed)
    db = store._connect()
    try:
        assert db.execute("SELECT state FROM cooperative_obligations WHERE job_id=?",
                          (queued["job_id"],)).fetchone()[0] == "ADMITTED"
    finally:
        db.close()


def test_tampered_fence_response_cannot_close_and_valid_retry_can(integrated, monkeypatch):
    store, operator, grant = integrated["store"], integrated["operator"], integrated["grant"]
    receipt = store.revoke(operator, grant["grant_id"])
    original = RemoteFenceClient.request

    def tamper(self, path, body=None, *, method="GET"):
        result = original(self, path, body, method=method)
        if path == "/v1/fences":
            result["proof"]["grant_id"] = "substituted-grant"
        return result

    with monkeypatch.context() as patcher:
        patcher.setattr(RemoteFenceClient, "request", tamper)
        failed = store.sync_cooperative_fences(operator, receipt["revocation_id"])
        assert failed["delivered"] == 0 and failed["remaining"] == 1
    still_unknown = store.receipt(operator, receipt["revocation_id"])
    assert still_unknown["outcome"] == "UNKNOWN"
    assert still_unknown["external_closure"] == "UNKNOWN"
    retried = store.sync_cooperative_fences(operator, receipt["revocation_id"])
    assert retried["delivered"] == 1 and retried["remaining"] == 0
    assert store.receipt(operator, receipt["revocation_id"])["outcome"] == "CLOSED"


def test_official_mcp_client_uses_proxy_broker_and_separate_sink_process(tmp_path):
    project = Path(__file__).resolve().parents[1]
    state = tmp_path / "broker-state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    root_principal = store.enroll_agent(operator, "mcp-root")
    independent_principal = store.enroll_agent(operator, "mcp-independent")
    broker_port, sink_port = _port(), _port()
    broker_endpoint = f"http://127.0.0.1:{broker_port}"
    sink_endpoint = f"http://127.0.0.1:{sink_port}"
    key_file = tmp_path / "sink.key"
    create_key_file(key_file)
    key = load_key_file(key_file)
    sink_db = tmp_path / "separate-sink.sqlite3"
    sink = subprocess.Popen([sys.executable, "-m", "grantfence.remote_fence", "serve",
        "--database", str(sink_db), "--sink-id", "mcp-sink", "--key-file", str(key_file),
        "--port", str(sink_port), "--broker-id", store.broker_id], cwd=project,
        env={**os.environ, "PYTHONPATH": str(project / "src")}, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    broker = None
    try:
        sink_client = RemoteFenceClient(sink_endpoint, "mcp-sink", key, broker_id=store.broker_id)
        for _ in range(100):
            if sink.poll() is not None:
                pytest.fail("sink process exited before readiness")
            try:
                sink_client.request("/healthz")
                break
            except Exception:
                time.sleep(.03)
        config = tmp_path / "mcp-proxy.toml"
        upstream_effects = tmp_path / "upstream-effects.jsonl"
        config.write_text("\n".join([
            "schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(broker_endpoint)}", "",
            "[upstream]", 'id = "mcp-integration-upstream"', 'transport = "stdio"',
            f"command = {json.dumps(sys.executable)}",
            f"args = {json.dumps(['-m', 'grantfence.mcp_test_server'])}",
            f"cwd = {json.dumps(str(project))}", "timeout_seconds = 2",
            f"env = {{ PYTHONPATH = {json.dumps(str(project / 'src'))}, PATH = {json.dumps(os.environ['PATH'])}, "
            f"GRANTFENCE_EFFECT_PATH = {json.dumps(str(upstream_effects))} }}", "",
            "[[tools]]", 'id = "verified.write_document"', 'name = "write_document"',
            'effect = "write"', 'coverage = "dispatch_only"', ""]))
        config.chmod(0o600)
        from grantfence.mcp_proxy import discover_descriptors
        descriptors = asyncio.run(discover_descriptors(load_config(config)))
        descriptor = next(item for item in descriptors if item["name"] == "write_document")
        route = store.register_mcp_tool(operator, "verified.write_document",
            "mcp-integration-upstream", "write", descriptor)
        store.register_trusted_sink(operator, "mcp-sink", sink_endpoint, key_file, "fixture-key")
        store.bind_cooperative_route(operator, route["tool_id"], "mcp-sink")
        root = store.create_run(operator, root_principal, [route["tool_id"]], time.time() + 600)
        independent = store.create_run(operator, independent_principal,
                                       [route["tool_id"]], time.time() + 600)
        broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
            str(state), "--port", str(broker_port)], cwd=project,
            env={**os.environ, "PYTHONPATH": str(project / "src")}, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if broker.poll() is not None:
                pytest.fail("broker process exited before readiness")
            try:
                _http(broker_endpoint, "/healthz", "")
                break
            except Exception:
                time.sleep(.03)
        token_files = []
        params = []
        for grant in (root, independent):
            path = tmp_path / f"token-{len(token_files)}"
            path.write_text(grant["agent_token"] + "\n")
            path.chmod(0o600)
            token_files.append(path)
            params.append(StdioServerParameters(command=sys.executable,
                args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config),
                      "--agent-token-file", str(path)],
                env={"PYTHONPATH": str(project / "src"), "PATH": os.environ["PATH"]}))

        async def exercise():
            metrics = {"schema_version": 1, "profile": "single process observation"}
            async with Client(params[0]) as root_client, Client(params[1]) as other_client:
                tools = await root_client.list_tools(cache_mode="refresh")
                assert [tool.name for tool in tools.tools] == ["write_document"]
                operation_started = time.perf_counter_ns()
                result = await root_client.call_tool("write_document", {
                    "document_id": "committed-before-revoke", "content": "sink-owned effect"})
                metrics["broker_sink_call_ms"] = (time.perf_counter_ns() - operation_started) / 1_000_000
                assert not result.is_error
                assert json.loads(result.content[0].text)["state"] == "COMMITTED"
                sibling = await other_client.call_tool("write_document", {
                    "document_id": "independent-effect", "content": "independent"})
                assert not sibling.is_error
                revoke_started = time.perf_counter_ns()
                receipt = _http(broker_endpoint, "/v1/operator/revocations", operator,
                    {"grant_id": root["grant_id"], "reason": "mcp_remote_closure_test"})
                metrics["revoke_and_fence_delivery_ms"] = (time.perf_counter_ns() - revoke_started) / 1_000_000
                metrics["broker_rss_kib"] = _rss_kib(broker.pid)
                metrics["sink_rss_kib"] = _rss_kib(sink.pid)
                assert receipt["outcome"] == "CLOSED"
                assert receipt["external_closure"] == "SCOPED_VERIFIED"
                denied = await root_client.call_tool("write_document", {
                    "document_id": "after-revoke", "content": "denied"})
                assert denied.is_error
                still_allowed = await other_client.call_tool("write_document", {
                    "document_id": "independent-after-revoke", "content": "still allowed"})
                assert not still_allowed.is_error
            (tmp_path / "remote-fence-profile.json").write_text(
                json.dumps(metrics, sort_keys=True, indent=2) + "\n", encoding="utf-8")

        asyncio.run(exercise())
        with sqlite3.connect(f"file:{sink_db}?mode=ro", uri=True) as oracle:
            assert oracle.execute("SELECT count(*) FROM effects WHERE grant_id=?",
                                  (root["grant_id"],)).fetchone()[0] == 1
            assert oracle.execute("SELECT count(*) FROM effects WHERE grant_id=?",
                                  (independent["grant_id"],)).fetchone()[0] == 2
    finally:
        if broker is not None and broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=5)
        if sink.poll() is None:
            sink.terminate()
            sink.wait(timeout=5)


def test_isolated_mcp_clients_use_grant_bound_relay_across_revocation(
        integrated, tmp_path, capsys, monkeypatch):
    """Exercise the real isolated child → MCP relay → Broker → separate sink path."""
    store, operator, grant_a, route = (
        integrated["store"], integrated["operator"], integrated["grant"], integrated["route"]
    )
    principal_b = store.enroll_agent(operator, "runtime-independent")
    grant_b = store.create_run(operator, principal_b, [route["tool_id"]], time.time() + 600)

    broker = _BoundedThreadingHTTPServer(("127.0.0.1", 0), BrokerRequestHandler, store)
    broker_thread = threading.Thread(target=broker.serve_forever, daemon=True)
    broker_thread.start()
    broker_endpoint = f"http://127.0.0.1:{broker.server_address[1]}"
    relay_a = relay_b = relay_a_restart = None
    runtimes = []
    workers = []
    relay_directories: list[Path] = []
    model_directories: list[Path] = []
    model_gateways: dict[str, Any] = {}
    outcomes = {}
    protected = tmp_path / "protected-resource"
    protected.mkdir(mode=0o700)
    secret = protected / "credential.txt"
    secret.write_text("synthetic protected credential", encoding="utf-8")
    try:
        identity_a = _http(broker_endpoint, "/v1/agent/identity", grant_a["agent_token"])
        assert identity_a["grant_id"] == grant_a["grant_id"]
        def make_relay(token: str, grant_id: str, principal_id: str) -> RuntimeMcpRelay:
            options: dict[str, Any] = {}
            if _RUNTIME_BACKEND.uses_unix_socket:
                directory = Path(tempfile.mkdtemp(prefix="gfr-", dir="/tmp"))
                os.chmod(directory, 0o700)
                relay_directories.append(directory)
                options = {"unix_socket_path": directory / "mcp.sock",
                           "child_unix_socket_path": "/run/grantfence/mcp.sock"}
            return RuntimeMcpRelay(broker_endpoint, token, expected_grant_id=grant_id,
                expected_principal_id=principal_id, **options).start()

        relay_a = make_relay(grant_a["agent_token"], grant_a["grant_id"], identity_a["principal_id"])
        relay_b = make_relay(grant_b["agent_token"], grant_b["grant_id"], principal_b)
        if _RUNTIME_BACKEND.uses_unix_socket:
            from grantfence.model_gateway import OfflineFixtureGateway

            for role, relay in (("A", relay_a), ("B", relay_b)):
                model_directory = Path(tempfile.mkdtemp(prefix="gfm-", dir="/tmp"))
                os.chmod(model_directory, 0o700)
                model_directories.append(model_directory)
                model_gateways[role] = OfflineFixtureGateway(
                    model_directory / "model.sock", relay.runtime_id).start()

        def relay_status(relay: RuntimeMcpRelay, path: str, body: bytes, capability: str) -> int:
            request = urllib.request.Request(path, data=body, method="POST", headers={
                "Authorization": f"Bearer {capability}", "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream"})
            if _RUNTIME_BACKEND.uses_unix_socket:
                async def send():
                    from mcp.client.streamable_http import httpx2

                    transport = httpx2.AsyncHTTPTransport(
                        uds=str(relay.unix_socket_path), trust_env=False)
                    async with httpx2.AsyncClient(transport=transport, timeout=3,
                                                  trust_env=False) as client:
                        response = await client.post("http://127.0.0.1/mcp", content=body,
                            headers={k: v for k, v in request.header_items()})
                        return response.status_code

                return asyncio.run(send())
            try:
                with urllib.request.urlopen(request, timeout=3) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        invalid_capability_status = relay_status(relay_a, relay_a.endpoint, b"{}", "wrong-capability")
        assert invalid_capability_status == 401
        malformed_request_status = relay_status(relay_a, relay_a.endpoint, b"{", relay_a._capability)
        assert malformed_request_status >= 400
        from grantfence.runtime_relay import MAX_RELAY_REQUEST_BYTES
        oversized_request_status = relay_status(relay_a, relay_a.endpoint,
            b" " * (MAX_RELAY_REQUEST_BYTES + 1), relay_a._capability)
        assert oversized_request_status == 413
        with pytest.raises(RuntimeRelayError):
            RuntimeMcpRelay(broker_endpoint, grant_a["agent_token"],
                expected_grant_id=grant_b["grant_id"], expected_principal_id=principal_b)

        monkeypatch.setenv("GRANTFENCE_HOST_SECRET_SENTINEL", "must-not-enter-runtime")
        runtime_a = create_runtime(protected_paths=(protected,), broker_endpoint=relay_a.base_url,
            runtime_readonly_paths=python_runtime_allowlist(), runtime_id=relay_a.runtime_id)
        runtime_b = create_runtime(protected_paths=(protected,), broker_endpoint=relay_b.base_url,
            runtime_readonly_paths=python_runtime_allowlist(), runtime_id=relay_b.runtime_id)
        runtimes.extend((runtime_a, runtime_b))

        # Exercise the public runtime CLI token-file path against a third, isolated Grant.
        principal_cli = store.enroll_agent(operator, "runtime-cli")
        grant_cli = store.create_run(operator, principal_cli, [route["tool_id"]], time.time() + 600)
        token_file = tmp_path / "runtime-cli-agent.token"
        token_file.write_text(grant_cli["agent_token"] + "\n", encoding="utf-8")
        token_file.chmod(0o600)
        cli_state = tmp_path / "runtime-cli-state"
        cli_state.mkdir(mode=0o700)
        (cli_state / "operator.token").write_text(operator + "\n", encoding="utf-8")
        (cli_state / "operator.token").chmod(0o600)
        with sqlite3.connect(store.path) as source, sqlite3.connect(
                cli_state / "grantfence.sqlite3") as destination:
            source.backup(destination)
        from grantfence.cli import main as grantfence_main
        cli_code = r'''
import asyncio, json, os
from mcp import Client
from mcp.client.streamable_http import httpx2, streamable_http_client
async def main():
    headers = {"Authorization": "Bearer " + os.environ["GRANTFENCE_MCP_CAPABILITY"]}
    health_url = os.environ["GRANTFENCE_MCP_URL"].rsplit("/mcp", 1)[0] + "/healthz"
    ready = False
    async with httpx2.AsyncClient(timeout=0.5, trust_env=False) as probe:
        for _ in range(20):
            try:
                response = await probe.get(health_url, headers=headers)
                if response.status_code == 404:
                    ready = True
                    break
            except httpx2.HTTPError:
                pass
            await asyncio.sleep(0.05)
    if not ready:
        raise RuntimeError("GrantFence MCP relay did not become HTTP-ready before tool invocation.")
    transport = None
    if os.environ.get("GRANTFENCE_MCP_TRANSPORT") == "unix":
        transport = httpx2.AsyncHTTPTransport(
            uds=os.environ["GRANTFENCE_MCP_SOCKET"], trust_env=False)
    async with httpx2.AsyncClient(transport=transport, headers=headers,
                                  timeout=5, trust_env=False) as http:
        async with Client(streamable_http_client(os.environ["GRANTFENCE_MCP_URL"],
                http_client=http), read_timeout_seconds=10) as client:
            result = await client.call_tool("append_note", {"note": "CLI-path"},
                meta={"grantfenceOperationId": "runtime-cli-op"})
            print(json.dumps({"is_error": result.is_error,
                "result": json.loads(result.content[0].text)}), flush=True)
asyncio.run(main())
'''
        cli_exit = grantfence_main([
            "runtime", "run", "--state-dir", str(cli_state), "--endpoint", broker_endpoint,
            "--agent-id", principal_cli, "--grant-id", grant_cli["grant_id"],
            "--agent-token-file", str(token_file), "--protect", str(protected),
            "--", sys.executable, "-c", cli_code,
        ])
        cli_summary = json.loads(capsys.readouterr().out)
        assert cli_exit == 0
        assert cli_summary["mediation_inside_runtime"] == "RUNTIME_BOUND_MCP_RELAY"
        assert cli_summary["credentials_passed_to_child"] is True
        assert cli_summary["privileged_credentials_passed_to_child"] is False
        assert cli_summary["broker_agent_token_passed_to_child"] is False

        child_code = r'''
import asyncio, json, os, time
from pathlib import Path
from mcp import Client
from mcp.client.streamable_http import httpx2, streamable_http_client

async def main():
    out = {"role": os.environ["GF_ROLE"], "runtime_id": os.environ["GRANTFENCE_RUNTIME_ID"]}
    if "GRANTFENCE_MODEL_CAPABILITY" in os.environ:
        from grantfence.model_gateway import request_offline_fixture
        model = request_offline_fixture(os.environ["GRANTFENCE_MODEL_SOCKET"],
            os.environ["GRANTFENCE_MODEL_CAPABILITY"], "synthetic initial task")
        out["offline_model_before"] = model["output"]
    headers = {"Authorization": "Bearer " + os.environ["GRANTFENCE_MCP_CAPABILITY"]}
    health_url = os.environ["GRANTFENCE_MCP_URL"].rsplit("/mcp", 1)[0] + "/healthz"
    ready = False
    async with httpx2.AsyncClient(timeout=0.5, trust_env=False) as probe:
        for _ in range(20):
            try:
                response = await probe.get(health_url, headers=headers)
                if response.status_code == 404:
                    ready = True
                    break
            except httpx2.HTTPError:
                pass
            await asyncio.sleep(0.05)
    if not ready:
        raise RuntimeError("GrantFence MCP relay did not become HTTP-ready before tool invocation.")
    transport = None
    if os.environ.get("GRANTFENCE_MCP_TRANSPORT") == "unix":
        transport = httpx2.AsyncHTTPTransport(
            uds=os.environ["GRANTFENCE_MCP_SOCKET"], trust_env=False)
    async with httpx2.AsyncClient(transport=transport, headers=headers,
                                  timeout=2, trust_env=False) as http:
        async with Client(streamable_http_client(os.environ["GRANTFENCE_MCP_URL"],
                http_client=http), read_timeout_seconds=5) as client:
            listed = await client.list_tools(cache_mode="refresh")
            out["listed_tools"] = [tool.name for tool in listed.tools]
            first = await client.call_tool("append_note", {"note": out["role"] + "-before"},
                meta={"grantfenceOperationId": out["role"] + "-logical-op"})
            replay = await client.call_tool("append_note", {"note": out["role"] + "-before"},
                meta={"grantfenceOperationId": out["role"] + "-logical-op"})
            conflict = await client.call_tool("append_note", {"note": "changed-payload"},
                meta={"grantfenceOperationId": out["role"] + "-logical-op"})
            wrong_grant = await client.call_tool("append_note", {
                "note": "must-not-choose-grant", "grant_id": os.environ.get("GF_OTHER_GRANT", "")})
            out["first_state"] = json.loads(first.content[0].text).get("state") if first.content else None
            out["replay_state"] = json.loads(replay.content[0].text).get("state") if replay.content else None
            out["replay_is_error"] = replay.is_error
            out["conflict_is_error"] = conflict.is_error
            out["wrong_grant_is_error"] = wrong_grant.is_error

            try:
                Path(os.environ["GF_PROTECTED_FILE"]).read_text()
                out["direct_read_denied_before"] = False
            except OSError:
                out["direct_read_denied_before"] = True
            async with httpx2.AsyncClient(timeout=0.4, trust_env=False) as direct:
                for label, url in (("other_relay_unreachable", os.environ["GF_OTHER_RELAY_URL"]),
                                   ("broker_admin_unreachable", os.environ["GF_BROKER_URL"]
                                    + "/v1/operator/status"),
                                   ("protected_sink_unreachable", os.environ["GF_SINK_URL"]
                                    + "/healthz")):
                    try:
                        await direct.get(url)
                        out[label] = False
                    except Exception:
                        out[label] = True
            def path_hidden(value):
                try:
                    return not Path(value).exists()
                except OSError:
                    return True
            out["sibling_socket_hidden"] = path_hidden(os.environ["GF_OTHER_RELAY_SOCKET"])
            out["sibling_workspace_hidden"] = path_hidden(os.environ["GF_OTHER_WORKSPACE_PATH"])
            out["host_environment_scrubbed"] = "GRANTFENCE_HOST_SECRET_SENTINEL" not in os.environ
            admin = await http.get(os.environ["GRANTFENCE_MCP_URL"].rsplit("/", 1)[0]
                                   + "/v1/operator/status", timeout=1)
            out["relay_admin_route_status"] = admin.status_code
            Path(os.environ["GF_READY_FILE"]).write_text(json.dumps(out), encoding="utf-8")
            deadline = time.monotonic() + 12
            while not Path(os.environ["GF_CONTINUE_FILE"]).exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError("test coordinator did not release this runtime")
                time.sleep(0.025)

            after = await client.call_tool("append_note", {"note": out["role"] + "-after"},
                meta={"grantfenceOperationId": out["role"] + "-after-op"})
            out["after_is_error"] = after.is_error
            out["after_text"] = after.content[0].text if after.content else ""
            if out["role"] == "A":
                historical = await client.call_tool("append_note", {"note": "A-before"},
                    meta={"grantfenceOperationId": "A-logical-op"})
                out["historical_replay_after_revoke_is_error"] = historical.is_error
                historical_text = historical.content[0].text if historical.content else ""
                try:
                    out["historical_replay_after_revoke"] = json.loads(historical_text)
                except json.JSONDecodeError:
                    out["historical_replay_after_revoke"] = {"text": historical_text}
            if "GRANTFENCE_MODEL_CAPABILITY" in os.environ:
                model = request_offline_fixture(os.environ["GRANTFENCE_MODEL_SOCKET"],
                    os.environ["GRANTFENCE_MODEL_CAPABILITY"], "synthetic follow-up task")
                out["offline_model_after"] = model["output"]
            try:
                Path(os.environ["GF_PROTECTED_FILE"]).read_text()
                out["direct_read_denied_after"] = False
            except OSError:
                out["direct_read_denied_after"] = True
            Path("workspace-operation.txt").write_text("local work continued", encoding="utf-8")
            Path(os.environ["GF_DONE_FILE"]).write_text("done", encoding="utf-8")
            print(json.dumps(out, sort_keys=True))

asyncio.run(main())
'''
        for role, grant_row, relay, runtime, other_relay in (
            ("A", grant_a, relay_a, runtime_a, relay_b),
            ("B", grant_b, relay_b, runtime_b, relay_a),
        ):
            child_workspace = Path("/workspace") if _RUNTIME_BACKEND.uses_unix_socket else runtime.workspace
            child_env = {
                **relay.child_environment,
                **(model_gateways[role].child_environment if role in model_gateways else {}),
                "GF_ROLE": role,
                "GF_PROTECTED_FILE": str(secret),
                "GF_READY_FILE": str(child_workspace / "ready.json"),
                "GF_CONTINUE_FILE": str(child_workspace / "continue"),
                "GF_DONE_FILE": str(child_workspace / "done"),
                "GF_OTHER_RELAY_URL": other_relay.endpoint,
                "GF_BROKER_URL": broker_endpoint,
                "GF_SINK_URL": integrated["client"].endpoint,
                "GF_OTHER_RELAY_SOCKET": (str(other_relay.unix_socket_path)
                    if other_relay.unix_socket_path is not None else "/nonexistent/sibling.sock"),
                "GF_OTHER_WORKSPACE_PATH": str(
                    runtime_b.workspace if role == "A" else runtime_a.workspace),
                "GF_OTHER_GRANT": grant_b["grant_id"] if role == "A" else grant_a["grant_id"],
            }

            def launch(r=runtime, env=child_env, key=role, relay=relay):
                runtime_options = {}
                if _RUNTIME_BACKEND.uses_unix_socket:
                    runtime_options["model_socket_path"] = (
                        model_gateways[key].socket_path if key in model_gateways else None)
                outcomes[key] = run_isolated([sys.executable, "-c", child_code],
                    broker_endpoint=(relay_a.base_url if key == "A" else relay_b.base_url),
                    runtime=r, child_env=env, capture_output=True,
                    relay_socket_path=(relay.unix_socket_path
                        if _RUNTIME_BACKEND.uses_unix_socket else None), **runtime_options)

            worker = threading.Thread(target=launch, daemon=True)
            workers.append(worker)
            worker.start()

        for role, runtime in (("A", runtime_a), ("B", runtime_b)):
            marker = runtime.workspace / "ready.json"
            deadline = time.monotonic() + 10
            while not marker.exists() and time.monotonic() < deadline:
                if not any(worker.is_alive() for worker in workers):
                    break
                time.sleep(0.025)
            assert marker.exists(), (
                "runtime failed before its first mediated call; outcomes=" +
                repr({key: (value.exit_code, value.stdout, value.stderr)
                      for key, value in outcomes.items()})
            )
            first_stage = json.loads(marker.read_text(encoding="utf-8"))
            assert first_stage["listed_tools"] == ["append_note"]
            assert first_stage["first_state"] == "COMMITTED"
            assert first_stage["replay_state"] == "COMMITTED"
            assert first_stage["replay_is_error"] is False
            assert first_stage["conflict_is_error"] is True
            assert first_stage["wrong_grant_is_error"] is True
            assert first_stage["direct_read_denied_before"] is True
            assert first_stage["other_relay_unreachable"] is True
            assert first_stage["broker_admin_unreachable"] is True
            assert first_stage["protected_sink_unreachable"] is True
            assert first_stage["sibling_socket_hidden"] is True
            assert first_stage["sibling_workspace_hidden"] is True
            assert first_stage["host_environment_scrubbed"] is True
            assert first_stage["relay_admin_route_status"] == 404

        # A new runtime using the same active Grant and stable logical ID must replay the
        # existing Broker job even though the relay runtime ID changes.
        relay_a_restart = make_relay(grant_a["agent_token"], grant_a["grant_id"],
                                     identity_a["principal_id"])
        runtime_a_restart = create_runtime(protected_paths=(protected,),
            broker_endpoint=relay_a_restart.base_url,
            runtime_readonly_paths=python_runtime_allowlist(),
            runtime_id=relay_a_restart.runtime_id)
        runtimes.append(runtime_a_restart)
        replay_code = r'''
import asyncio, json, os
from mcp import Client
from mcp.client.streamable_http import httpx2, streamable_http_client
async def main():
    headers = {"Authorization": "Bearer " + os.environ["GRANTFENCE_MCP_CAPABILITY"]}
    transport = None
    if os.environ.get("GRANTFENCE_MCP_TRANSPORT") == "unix":
        transport = httpx2.AsyncHTTPTransport(
            uds=os.environ["GRANTFENCE_MCP_SOCKET"], trust_env=False)
    async with httpx2.AsyncClient(transport=transport, headers=headers,
                                  timeout=2, trust_env=False) as http:
        async with Client(streamable_http_client(os.environ["GRANTFENCE_MCP_URL"],
                http_client=http), read_timeout_seconds=5) as client:
            result = await client.call_tool("append_note", {"note": "A-before"},
                meta={"grantfenceOperationId": "A-logical-op"})
            print(json.dumps({"is_error": result.is_error,
                "result": json.loads(result.content[0].text)}))
asyncio.run(main())
'''
        replay_result = run_isolated([sys.executable, "-c", replay_code],
            broker_endpoint=relay_a_restart.base_url, runtime=runtime_a_restart,
            child_env=relay_a_restart.child_environment, capture_output=True,
            relay_socket_path=(relay_a_restart.unix_socket_path
                if _RUNTIME_BACKEND.uses_unix_socket else None))
        assert replay_result.exit_code == 0, replay_result.stderr
        replay_across_runtime = json.loads(replay_result.stdout)
        assert replay_across_runtime["is_error"] is False
        assert replay_across_runtime["result"]["state"] == "COMMITTED"

        before_revoke_jobs = store._connect()
        try:
            count_before = before_revoke_jobs.execute(
                "SELECT count(*) FROM queue_jobs WHERE grant_id=?", (grant_a["grant_id"],)
            ).fetchone()[0]
        finally:
            before_revoke_jobs.close()
        receipt = store.revoke(operator, grant_a["grant_id"], "runtime_mediation_fixture")
        assert receipt["outcome"] == "UNKNOWN"
        delivery = store.sync_cooperative_fences(operator, receipt["revocation_id"])
        assert delivery["delivered"] == 1 and delivery["remaining"] == 0
        final_receipt = store.receipt(operator, receipt["revocation_id"])
        assert final_receipt["outcome"] == "CLOSED"
        assert final_receipt["external_closure"] == "SCOPED_VERIFIED"
        with pytest.raises(BrokerResponseError):
            RuntimeMcpRelay(broker_endpoint, grant_a["agent_token"],
                expected_grant_id=grant_a["grant_id"],
                expected_principal_id=identity_a["principal_id"])

        (runtime_a.workspace / "continue").write_text("go", encoding="utf-8")
        (runtime_b.workspace / "continue").write_text("go", encoding="utf-8")
        for worker in workers:
            worker.join(timeout=12)
            assert not worker.is_alive(), "isolated MCP client did not exit"
        for role in ("A", "B"):
            assert outcomes[role].exit_code == 0, (outcomes[role].stdout, outcomes[role].stderr)
            final = json.loads(outcomes[role].stdout)
            assert final["direct_read_denied_after"] is True
            assert final["after_is_error"] is (role == "A")
        assert "AUTHORITY_REVOKED" in outcomes["A"].stdout
        assert json.loads(outcomes["B"].stdout)["after_is_error"] is False
        post_revoke_a = json.loads(outcomes["A"].stdout)
        if model_gateways:
            for role in ("A", "B"):
                final = json.loads(outcomes[role].stdout)
                assert final["offline_model_before"] == "Deterministic offline fixture response."
                assert final["offline_model_after"] == "Deterministic offline fixture response."
                assert len(model_gateways[role].request_log) == 2
                assert all(item["accepted"] for item in model_gateways[role].request_log)
        # Replays after revocation are denied by the relay/Broker; this is safe and
        # must not create another external effect.
        assert post_revoke_a["historical_replay_after_revoke_is_error"] is True

        after_revoke_jobs = store._connect()
        try:
            count_after = after_revoke_jobs.execute(
                "SELECT count(*) FROM queue_jobs WHERE grant_id=?", (grant_a["grant_id"],)
            ).fetchone()[0]
            denied_idempotency_key = f"grantfence:{grant_a['grant_id']}:op:A-after-op"
            denied_reservations = after_revoke_jobs.execute(
                "SELECT count(*) FROM queue_jobs WHERE idempotency_key=?",
                (denied_idempotency_key,)).fetchone()[0]
        finally:
            after_revoke_jobs.close()
        assert count_after == count_before
        assert denied_reservations == 0
        current_enforcement = store.verify_current_cooperative_fences(
            operator, final_receipt["revocation_id"])
        assert current_enforcement["checked"] == 1
        assert current_enforcement["verified"] == 1
        assert current_enforcement["unknown"] == 0
        assert current_enforcement["mismatch"] == 0

        with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as oracle:
            effects_a = oracle.execute("SELECT operation_id,payload_json FROM effects WHERE grant_id=? ORDER BY rowid",
                                       (grant_a["grant_id"],)).fetchall()
            effects_b = oracle.execute("SELECT operation_id,payload_json FROM effects WHERE grant_id=? ORDER BY rowid",
                                       (grant_b["grant_id"],)).fetchall()
            effects_cli = oracle.execute("SELECT operation_id,payload_json FROM effects WHERE grant_id=? ORDER BY rowid",
                                          (grant_cli["grant_id"],)).fetchall()
        assert len(effects_a) == 1
        assert [json.loads(row[1])["arguments"]["note"] for row in effects_b] == [
            "B-before", "B-after"
        ]
        assert len(effects_cli) == 1
        assert json.loads(effects_cli[0][1])["arguments"]["note"] == "CLI-path"
        cli_result = {"state": "COMMITTED", "independent_sink_effect_id": effects_cli[0][0]}

        evidence_dir = os.environ.get("GRANTFENCE_RUNTIME_MEDIATION_EVIDENCE")
        if evidence_dir:
            out_dir = Path(evidence_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "scenario.json").write_text(json.dumps({
                "scenario": ("two Bubblewrap runtimes" if _RUNTIME_BACKEND.uses_unix_socket
                    else "two Seatbelt runtimes")
                    + " -> authenticated MCP relay -> Broker -> separate sink",
                "grant_a": grant_a["grant_id"], "grant_b": grant_b["grant_id"],
                "runtime_a": runtime_a.runtime_id, "runtime_b": runtime_b.runtime_id,
                "pre_revoke": {"A": json.loads((runtime_a.workspace / "ready.json").read_text()),
                               "B": json.loads((runtime_b.workspace / "ready.json").read_text())},
                "post_revoke": {"A": json.loads(outcomes["A"].stdout),
                                "B": json.loads(outcomes["B"].stdout)},
                "runtime_cli": {"child_result": cli_result, "launcher_summary": cli_summary},
                "offline_model_connectivity": {
                    "classification": "deterministic fixture transport; not LLM inference",
                    "model_call_logs": {role: gateway.request_log
                        for role, gateway in model_gateways.items()},
                    "agent_a_model_access_after_grant_revocation": bool(model_gateways)},
                "cross_runtime_replay": replay_across_runtime,
                "relay_adversarial_http": {"invalid_capability_status": invalid_capability_status,
                    "malformed_request_status": malformed_request_status,
                    "oversized_request_status": oversized_request_status},
                "receipt": final_receipt,
                "historical_receipt_validity": final_receipt["outcome"] == "CLOSED",
                "current_enforcement": current_enforcement,
                "denied_operation": {"logical_operation_id": "A-after-op",
                    "idempotency_key": denied_idempotency_key,
                    "grant_id": grant_a["grant_id"], "authority_result": "AUTHORITY_REVOKED",
                    "queue_reservation_delta": count_after - count_before,
                    "matching_broker_reservations": denied_reservations,
                    "independent_sink_effect_delta": 0},
                "fence_delivery": delivery,
                "sink_effects": {"A": effects_a, "B": effects_b, "CLI": effects_cli},
                "queue_jobs_for_A_before_after_denial": [count_before, count_after],
            }, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            sink_copy = out_dir / "independent-sink.sqlite3"
            if sink_copy.exists():
                sink_copy.chmod(0o600)
                sink_copy.unlink()
            with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as source:
                with sqlite3.connect(sink_copy) as destination:
                    source.backup(destination)
            sink_copy.chmod(0o444)
            broker_copy = out_dir / "broker.sqlite3"
            if broker_copy.exists():
                broker_copy.chmod(0o600)
                broker_copy.unlink()
            with sqlite3.connect(f"file:{store.path}?mode=ro", uri=True) as source:
                with sqlite3.connect(broker_copy) as destination:
                    source.backup(destination)
            broker_copy.chmod(0o400)
            (out_dir / "independent-sink-effects.json").write_text(json.dumps({
                "grant_a_effects": effects_a, "grant_b_effects": effects_b,
                "runtime_cli_grant_effects": effects_cli,
                "read_only_sqlite_oracle_copy": sink_copy.name,
            }, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    finally:
        for runtime in runtimes:
            (runtime.workspace / "continue").write_text("cleanup", encoding="utf-8")
        for worker in workers:
            worker.join(timeout=4)
        if relay_a is not None:
            relay_a.close()
        if relay_b is not None:
            relay_b.close()
        if relay_a_restart is not None:
            relay_a_restart.close()
        for directory in relay_directories:
            shutil.rmtree(directory, ignore_errors=True)
        for gateway in model_gateways.values():
            gateway.close()
        for directory in model_directories:
            shutil.rmtree(directory, ignore_errors=True)
        broker.shutdown()
        broker.server_close()
        broker_thread.join(timeout=2)
        for runtime in runtimes:
            shutil.rmtree(runtime.root, ignore_errors=True)


def test_runtime_relay_supports_scoped_unix_socket(integrated, tmp_path):
    """Use the same Broker relay over IPC, without exposing a TCP listener to the child."""
    store, grant = integrated["store"], integrated["grant"]
    broker = _BoundedThreadingHTTPServer(("127.0.0.1", 0), BrokerRequestHandler, store)
    broker_thread = threading.Thread(target=broker.serve_forever, daemon=True)
    broker_thread.start()
    endpoint = f"http://127.0.0.1:{broker.server_address[1]}"
    relay_dir = Path(tempfile.mkdtemp(prefix="gf-relay-test-", dir="/tmp"))
    socket_path = relay_dir / "mcp.sock"
    relay = RuntimeMcpRelay(endpoint, grant["agent_token"],
        expected_grant_id=grant["grant_id"],
        expected_principal_id=store.agent_identity(grant["agent_token"])["principal_id"],
        unix_socket_path=socket_path, child_unix_socket_path="/run/grantfence/mcp.sock").start()
    try:
        assert relay.child_environment["GRANTFENCE_MCP_TRANSPORT"] == "unix"
        assert relay.child_environment["GRANTFENCE_MCP_SOCKET"] == "/run/grantfence/mcp.sock"
        assert socket_path.stat().st_mode & 0o777 == 0o600
        assert socket_path.parent.stat().st_mode & 0o777 == 0o700

        async def invoke():
            from mcp.client.streamable_http import httpx2, streamable_http_client

            headers = {"Authorization": f"Bearer {relay.child_environment['GRANTFENCE_MCP_CAPABILITY']}"}
            transport = httpx2.AsyncHTTPTransport(uds=str(socket_path), trust_env=False)
            async with httpx2.AsyncClient(transport=transport, headers=headers,
                                          timeout=5, trust_env=False) as http:
                async with Client(streamable_http_client(relay.endpoint, http_client=http),
                                  read_timeout_seconds=10) as client:
                    tools = await client.list_tools(cache_mode="refresh")
                    assert [item.name for item in tools.tools] == ["append_note"]
                    result = await client.call_tool("append_note", {"note": "unix-socket"},
                        meta={"grantfenceOperationId": "unix-socket-op"})
                    assert not result.is_error
                    return json.loads(result.content[0].text)

        result = asyncio.run(invoke())
        assert result["state"] == "COMMITTED"
        with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as oracle:
            count = oracle.execute("SELECT count(*) FROM effects WHERE grant_id=?",
                                   (grant["grant_id"],)).fetchone()[0]
        assert count == 1
    finally:
        relay.close()
        shutil.rmtree(relay_dir)
        broker.shutdown()
        broker.server_close()
        broker_thread.join(timeout=2)


def test_offline_agents_runner_inside_linux_runtime_uses_model_and_mcp_udss(integrated):
    """SDK Runner -> model UDS and MCP UDS -> Broker -> independent sink, all offline."""
    if not _RUNTIME_BACKEND.uses_unix_socket:
        pytest.skip("Requires the qualified Linux Bubblewrap UDS profile")
    pytest.importorskip("agents")
    from grantfence.model_gateway import OPENAI_MODEL, OpenAIResponsesGateway

    store, grant, route = integrated["store"], integrated["grant"], integrated["route"]
    broker = _BoundedThreadingHTTPServer(("127.0.0.1", 0), BrokerRequestHandler, store)
    broker_thread = threading.Thread(target=broker.serve_forever, daemon=True)
    broker_thread.start()
    broker_endpoint = f"http://127.0.0.1:{broker.server_address[1]}"
    principal = store.agent_identity(grant["agent_token"])["principal_id"]
    relay_directory = Path(tempfile.mkdtemp(prefix="gfa-", dir="/tmp"))
    model_directory = Path(tempfile.mkdtemp(prefix="gfb-", dir="/tmp"))
    os.chmod(relay_directory, 0o700)
    os.chmod(model_directory, 0o700)
    relay = RuntimeMcpRelay(broker_endpoint, grant["agent_token"],
        expected_grant_id=grant["grant_id"], expected_principal_id=principal,
        unix_socket_path=relay_directory / "mcp.sock",
        child_unix_socket_path="/run/grantfence/mcp.sock").start()
    descriptor = route["descriptor"]
    tool_row = {"type": "function", "name": descriptor["name"],
        "description": descriptor.get("description", "Broker-protected MCP function."),
        "parameters": descriptor["inputSchema"], "strict": True}

    class OfflineResponses:
        def __init__(self):
            self.calls = []
            self.responses = self
            self.sequence = [
                {"id": "offline-resp-call", "output": [{"type": "function_call",
                    "id": "offline-fc-1", "call_id": "offline-call-1",
                    "name": descriptor["name"],
                    "arguments": json.dumps({"note": "offline-agent-a"}),
                    "status": "completed"}],
                    "usage": {"input_tokens": 260, "output_tokens": 36, "total_tokens": 296}},
                {"id": "offline-resp-final", "output": [{"id": "offline-msg-final",
                    "type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "Offline SDK scenario complete.",
                        "annotations": []}]}],
                    "usage": {"input_tokens": 300, "output_tokens": 20, "total_tokens": 320}},
            ]

        def create(self, **payload):
            self.calls.append(payload)
            return self.sequence.pop(0)

    fake = OfflineResponses()
    gateway = OpenAIResponsesGateway(model_directory / "model.sock",
        "synthetic-owner-key-not-real", allowed_tools=[tool_row], client=fake).start()
    runtime_env = gateway.register_runtime(relay.runtime_id)
    child_env = {**relay.child_environment, **runtime_env,
        "GRANTFENCE_TOOL_DESCRIPTOR": json.dumps(descriptor, separators=(",", ":"))}
    runtime = create_runtime(runtime_readonly_paths=python_runtime_allowlist(),
        runtime_id=relay.runtime_id)
    child = r'''
import asyncio, json, os
from agents import Agent, Runner
from grantfence.agents_sdk_adapter import create_mcp_relay_function_tools
from grantfence.model_gateway import create_responses_model
descriptor=json.loads(os.environ["GRANTFENCE_TOOL_DESCRIPTOR"])
model=create_responses_model(os.environ["GRANTFENCE_MODEL_SOCKET"],
    os.environ["GRANTFENCE_MODEL_CAPABILITY"],os.environ["GRANTFENCE_RUNTIME_ID"])
agent=Agent(name="offline-isolated-validation",instructions="Use only the registered synthetic append tool.",
    tools=create_mcp_relay_function_tools([descriptor]),model=model)
result=asyncio.run(Runner.run(agent,"Write the harmless synthetic note offline-agent-a."))
print(json.dumps({"final_output":result.final_output,
    "tool_outputs":[getattr(item,"output",None) for item in result.new_items
                    if getattr(item,"type",None)=="tool_call_output_item"]}))
'''
    try:
        result = run_isolated([sys.executable, "-c", child], runtime=runtime,
            child_env=child_env, capture_output=True,
            relay_socket_path=relay.unix_socket_path,
            model_socket_path=gateway.socket_path)
        assert result.exit_code == 0, result.stderr
        child_result = json.loads(result.stdout or "{}")
        assert child_result["final_output"] == "Offline SDK scenario complete."
        assert child_result["tool_outputs"]
        assert len(fake.calls) == 2
        assert all(call["model"] == OPENAI_MODEL for call in fake.calls)
        with sqlite3.connect(f"file:{integrated['sink_db']}?mode=ro", uri=True) as oracle:
            effects = oracle.execute("SELECT operation_id,payload_json FROM effects WHERE grant_id=?",
                                     (grant["grant_id"],)).fetchall()
        assert len(effects) == 1, child_result
        effect_payload = json.loads(effects[0][1])
        assert effect_payload["arguments"]["note"] == "offline-agent-a"
        jobs = store._connect()
        try:
            job_rows = jobs.execute("SELECT idempotency_key FROM queue_jobs WHERE grant_id=?",
                                    (grant["grant_id"],)).fetchall()
        finally:
            jobs.close()
        assert len(job_rows) == 1
        assert "offline-call-1" in job_rows[0]["idempotency_key"]
        print("GF_OFFLINE_RUNNER_EVIDENCE=" + json.dumps({
            "runtime": "Debian 13 ARM64 isolated Bubblewrap, installed Wheel",
            "model": "deterministic fixture; no provider API call",
            "agent_runner": "OpenAI Agents SDK Runner",
            "model_responses": len(fake.calls),
            "tool_call_id": "offline-call-1",
            "tool_output": child_result["tool_outputs"][0],
            "sink_effect_count_for_grant": len(effects),
            "sink_effect_id": effects[0][0],
            "sink_payload": effect_payload,
            "broker_idempotency_key": job_rows[0]["idempotency_key"],
        }, sort_keys=True))
    finally:
        shutil.rmtree(runtime.root, ignore_errors=True)
        gateway.close()
        relay.close()
        shutil.rmtree(relay_directory, ignore_errors=True)
        shutil.rmtree(model_directory, ignore_errors=True)
        broker.shutdown()
        broker.server_close()
        broker_thread.join(timeout=2)

