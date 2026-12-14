"""Operator CLI and local broker lifecycle."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from grantfence import __version__
from grantfence.errors import GrantFenceError, BrokerResponseError
from grantfence.runtime import acquire_daemon_lock, serve
from grantfence.store import (AuthorityStore, REMOTE_TOOL_ID, TOOL_ID, new_operator_token,
                         verify_receipt_file)

DEFAULT_ENDPOINT = "http://127.0.0.1:8765"


def _dump(value: Any, as_json: bool) -> None:
    print(json.dumps(value, sort_keys=True, indent=2))


def _state(state_dir: Path, *, create: bool = False) -> tuple[AuthorityStore, str]:
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    token_path = state_dir / "operator.token"
    if token_path.exists():
        token = token_path.read_text(encoding="utf-8").strip()
    elif create:
        token = new_operator_token()
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(token + "\n")
        os.chmod(state_dir, 0o700)
    else:
        raise FileNotFoundError("GrantFence state is not initialized; run `grantfence init` first.")
    return AuthorityStore(state_dir / "grantfence.sqlite3", token), token


def _request(
    endpoint: str,
    route: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    method: str | None = None,
) -> dict[str, Any]:
    parsed = urlsplit(endpoint)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password:
        raise ValueError("Broker endpoint must be an unauthenticated URL on 127.0.0.1.")
    if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ValueError("Broker endpoint cannot contain a path, query, or fragment.")
    if not route.startswith("/") or "?" in route or "#" in route:
        raise ValueError("Broker route must be a path without query parameters.")
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(endpoint + route, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read(MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read(MAX_RESPONSE_BYTES))
            error = payload.get("error", {})
        except (json.JSONDecodeError, AttributeError):
            error = {}
        raise BrokerResponseError(
            error.get("code", "BROKER_REQUEST_FAILED"),
            error.get("message", "Broker rejected the request."),
            exc.code,
        ) from None
    if not isinstance(payload, dict):
        raise GrantFenceError("Broker returned an invalid response.")
    return payload


MAX_RESPONSE_BYTES = 1024 * 1024


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_broker(state_dir: Path, port: int) -> tuple[subprocess.Popen[Any], str]:
    process = subprocess.Popen(
        [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir), "--port", str(port)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    endpoint = f"http://127.0.0.1:{port}"
    last_error: Exception | None = None
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError("Owned broker process exited before becoming ready.")
        try:
            _request(endpoint, "/healthz")
            return process, endpoint
        except (urllib.error.URLError, BrokerResponseError) as exc:
            last_error = exc
            time.sleep(0.05)
    _stop_broker(process)
    raise RuntimeError(f"Owned broker did not become ready: {last_error}")


def _stop_broker(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


def _revoke_via_cli(state_dir: Path, endpoint: str, grant_id: str, reason: str) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-m", "grantfence.cli", "revoke", "--state-dir", str(state_dir),
         "--endpoint", endpoint, "--grant", grant_id, "--reason", reason, "--json"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
        check=False,
        close_fds=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Independent operator CLI revoke failed (exit {result.returncode}).")
    return json.loads(result.stdout)


def _create_agent(endpoint: str, operator: str, label: str) -> str:
    return _request(endpoint, "/v1/operator/agents", token=operator, body={"label": label})["principal_id"]


def _create_run(endpoint: str, operator: str, agent_id: str, scope: str, ttl: int) -> dict[str, Any]:
    return _request(endpoint, "/v1/operator/runs", token=operator,
                    body={"agent_id": agent_id, "scopes": [scope], "ttl_seconds": ttl})


def _perform(endpoint: str, token: str, document_id: str, content: str, key: str) -> dict[str, Any]:
    return _request(endpoint, "/v1/agent/operations", token=token,
                    body={"tool_id": TOOL_ID,
                          "arguments": {"document_id": document_id, "content": content},
                          "idempotency_key": key})


def _demo(state_dir: Path, store: AuthorityStore, operator: str) -> dict[str, Any]:
    process: subprocess.Popen[Any] | None = None
    port = _free_loopback_port()
    process, endpoint = _start_broker(state_dir, port)
    try:
        root_principal = _create_agent(endpoint, operator, "root-agent")
        child_principal = _create_agent(endpoint, operator, "delegated-agent")
        healthy_principal = _create_agent(endpoint, operator, "independent-agent")
        remote_principal = _create_agent(endpoint, operator, "remote-agent")
        root = _create_run(endpoint, operator, root_principal, TOOL_ID, 3600)
        child = _request(endpoint, "/v1/agent/delegations", token=root["agent_token"],
                         body={"subject_principal": child_principal, "scopes": [TOOL_ID],
                               "ttl_seconds": 1800})
        healthy = _create_run(endpoint, operator, healthy_principal, TOOL_ID, 3600)
        remote = _create_run(endpoint, operator, remote_principal, REMOTE_TOOL_ID, 3600)

        before = _perform(endpoint, root["agent_token"], "before-revoke", "committed before revoke", "demo-before")
        child_before = _perform(endpoint, child["agent_token"], "child-before-revoke", "delegated commit",
                                "demo-child-before")
        receipt = _revoke_via_cli(state_dir, endpoint, root["grant_id"], "cli_demo")
        after_denials: dict[str, str] = {}
        for name, token in (("root", root["agent_token"]), ("child", child["agent_token"])):
            try:
                _perform(endpoint, token, "after-revoke", name, f"demo-after-{name}")
            except BrokerResponseError as exc:
                if exc.status != 403:
                    raise
                after_denials[name] = exc.code
        healthy_after = _perform(endpoint, healthy["agent_token"], "independent-still-allowed", "healthy",
                                 "demo-healthy")

        remote_reservation = _request(endpoint, "/v1/agent/remote-dispatches",
                                      token=remote["agent_token"],
                                      body={"arguments": {"document_id": "mock-remote-late-effect",
                                                           "content": "benign delayed effect"},
                                            "idempotency_key": "demo-remote-reservation"})
        lease = store.claim_remote_job(remote["agent_token"], remote_reservation["job_id"])
        dispatch = store.reserve_remote_dispatch(remote["agent_token"], remote_reservation["job_id"],
                                                 lease["lease_id"], lease["lease_generation"])
        remote_reservation = {**remote_reservation, **dispatch}
        remote_initial_receipt = _revoke_via_cli(state_dir, endpoint, remote["grant_id"], "cli_demo_remote")
        remote_effect = store.deliver_mock_remote(remote_reservation["dispatch_id"])
        remote_evidence = _request(
            endpoint,
            f"/v1/operator/test/mock-remote/{remote_reservation['dispatch_id']}/evidence",
            token=operator,
            body={},
            method="POST",
        )
        remote_receipt = remote_evidence["receipt"]
        try:
            _request(endpoint, "/v1/agent/remote-dispatches", token=remote["agent_token"],
                     body={"arguments": {"document_id": "remote-after", "content": "must be denied"},
                           "idempotency_key": "demo-remote-after"})
            remote_denied_after_revoke = False
        except BrokerResponseError as exc:
            if exc.status != 403:
                raise
            remote_denied_after_revoke = True

        # Stop and relaunch the independently running broker against the same durable DB.
        _stop_broker(process)
        process = None
        process, endpoint = _start_broker(state_dir, port)
        for name, token in (("root", root["agent_token"]), ("child", child["agent_token"])):
            try:
                _perform(endpoint, token, "after-restart", name, f"demo-after-restart-{name}")
                after_denials[f"{name}_after_restart"] = "UNEXPECTED_ALLOW"
            except BrokerResponseError as exc:
                if exc.status != 403:
                    raise
                after_denials[f"{name}_after_restart"] = exc.code
        try:
            _request(endpoint, "/v1/agent/remote-dispatches", token=remote["agent_token"],
                     body={"arguments": {"document_id": "remote-after-restart", "content": "denied"},
                           "idempotency_key": "demo-remote-after-restart"})
            remote_after_restart_denied = False
        except BrokerResponseError as exc:
            if exc.status != 403:
                raise
            remote_after_restart_denied = True

        final_receipt = _request(endpoint, f"/v1/operator/revocations/{receipt['revocation_id']}", token=operator)
        persisted_remote_receipt = _request(
            endpoint, f"/v1/operator/revocations/{remote_receipt['revocation_id']}", token=operator
        )
        status = _request(endpoint, "/v1/operator/status", token=operator)
        observed_effects = store.effects(operator)
        remote_effects = store.mock_remote_effects()
        return {
            "schema_version": 1,
            "demo": "independent_loopback_broker_authority_revocation",
            "state_database": str(store.path),
            "broker_endpoint": endpoint,
            "revocation": {"grant_id": root["grant_id"], "revocation_id": receipt["revocation_id"]},
            "observations": {
                "protected_effect_before_revoke": before["effect"],
                "delegated_effect_before_revoke": child_before["effect"],
                "root_denied_after_revoke": after_denials.get("root") == "AUTHORITY_REVOKED",
                "child_denied_after_revoke": after_denials.get("child") == "AUTHORITY_REVOKED",
                "denial_codes": after_denials,
                "independent_grant_allowed_after_revoke": healthy_after["state"] == "COMMITTED",
                "root_denied_after_process_restart": after_denials.get("root_after_restart") == "AUTHORITY_REVOKED",
                "child_denied_after_process_restart": after_denials.get("child_after_restart") == "AUTHORITY_REVOKED",
                "independent_effect_oracle_count": len(observed_effects),
                "remote_dispatch_denied_after_revoke": remote_denied_after_revoke,
                "remote_dispatch_denied_after_process_restart": remote_after_restart_denied,
                "remote_initial_receipt_unknown": remote_initial_receipt["outcome"] == "UNKNOWN",
                "late_remote_effect_observed": remote_effect["dispatch_id"] == remote_reservation["dispatch_id"],
                "remote_receipt_remains_unknown_after_evidence": remote_receipt["outcome"] == "UNKNOWN",
                "remote_receipt_revision": remote_receipt["revision"],
                "remote_effect_oracle_count": len(remote_effects),
                "forbidden_local_post_revoke_effects": [
                    effect["document_id"] for effect in observed_effects
                    if effect["document_id"] in {"after-revoke", "after-restart"}
                ],
            },
            "operator_status": status,
            "receipt": final_receipt,
            "remote_receipt": persisted_remote_receipt,
            "remote_demo_boundary": {
                "sink": "independent local SQLite mock, no external service",
                "dispatch_id": remote_reservation["dispatch_id"],
                "effect": remote_effect,
                "trusted_observation": remote_evidence["evidence_id"],
                "relative_to_broker_cutoff": "UNORDERED",
                "note": "The demo delivers after revoke returns, but separate databases have no shared ordering proof.",
            },
        }
    finally:
        if process is not None:
            _stop_broker(process)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="grantfence", description="Local-first agent authority control plane")
    parser.add_argument("--version", action="version", version=f"grantfence {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create a local SQLite state directory and operator token")
    init.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    serve_parser = sub.add_parser("serve", help="run the authenticated loopback broker in the foreground")
    serve_parser.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    serve_parser.add_argument("--port", type=int, default=8765)
    demo = sub.add_parser("demo", help="run the broker, operator revoke, mock sink and restart demo")
    demo.add_argument("--state-dir", type=Path, help="use persistent state; default uses a temporary directory")
    demo.add_argument("--json", action="store_true", help="emit stable versioned JSON")
    status = sub.add_parser("status", help="show local broker state counts")
    status.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    status.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    status.add_argument("--json", action="store_true")
    revoke = sub.add_parser("revoke", help="revoke a grant through the independent operator API")
    revoke.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    revoke.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    revoke.add_argument("--grant", required=True)
    revoke.add_argument("--reason", default="operator_request")
    revoke.add_argument("--json", action="store_true")
    run = sub.add_parser("run", help="create a local run through the operator API")
    run_sub = run.add_subparsers(dest="run_command", required=True)
    create = run_sub.add_parser("create")
    create.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    create.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    create.add_argument("--agent", required=True)
    create.add_argument("--scope", action="append", required=True)
    create.add_argument("--ttl-seconds", type=int, default=3600)
    create.add_argument("--json", action="store_true")
    receipt = sub.add_parser("receipt", help="export or offline-verify immutable receipts")
    receipt_sub = receipt.add_subparsers(dest="receipt_command", required=True)
    export = receipt_sub.add_parser("export")
    export.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    export.add_argument("--revocation", required=True)
    export.add_argument("--revision", type=int)
    export.add_argument("--output", type=Path, required=True)
    anchor = receipt_sub.add_parser("anchor-export")
    anchor.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    anchor.add_argument("--sequence", type=int)
    anchor.add_argument("--output", type=Path, required=True)
    verify = receipt_sub.add_parser("verify-file")
    verify.add_argument("receipt", type=Path)
    verify.add_argument("--anchor", type=Path)
    chain_verify = sub.add_parser("verify", help="verify the local event hash chain")
    chain_verify.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    chain_verify.add_argument("--anchor", type=Path)
    mcp = sub.add_parser("mcp", help="operator-controlled MCP route discovery and approval")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    inspect = mcp_sub.add_parser("inspect", help="discover descriptors without granting authority")
    inspect.add_argument("--config", type=Path, required=True)
    approve = mcp_sub.add_parser("approve", help="discover and approve one exact upstream tool")
    approve.add_argument("--config", type=Path, required=True)
    approve.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    approve.add_argument("--route", required=True)
    registry = mcp_sub.add_parser("registry", help="show registered MCP routes")
    registry.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    sink = sub.add_parser("sink", help="operator management for the local cooperative sink profile")
    sink_sub = sink.add_subparsers(dest="sink_command", required=True)
    sink_register = sink_sub.add_parser("register", help="register one trusted loopback sink")
    sink_register.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    sink_register.add_argument("--id", required=True)
    sink_register.add_argument("--endpoint", required=True)
    sink_register.add_argument("--key-file", required=True, type=Path)
    sink_register.add_argument("--credential-id", required=True)
    sink_bind = sink_sub.add_parser("bind", help="bind one approved MCP route to a registered sink")
    sink_bind.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    sink_bind.add_argument("--tool", required=True)
    sink_bind.add_argument("--sink", required=True)
    sink_list = sink_sub.add_parser("list", help="list trusted sinks without credential values")
    sink_list.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    sink_sync = sink_sub.add_parser("sync", help="retry durable remote fence requests")
    sink_sync.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    sink_sync.add_argument("--revocation")
    sink_sync.add_argument("--limit", type=int, default=32)
    sink_verify = sink_sub.add_parser("verify", help="challenge sinks and inspect current cooperative enforcement")
    sink_verify.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    sink_verify.add_argument("--revocation")
    proxy = sub.add_parser("mcp-proxy", help="run the official MCP SDK stdio authority proxy")
    proxy.add_argument("--config", required=True, type=Path)
    proxy.add_argument("--agent-token-file", required=True, type=Path)
    connect = sub.add_parser("connect", help="plan or apply an MCP client fixture connection")
    connect.add_argument("client", nargs="?", choices=("codex", "claude", "cursor"))
    connect.add_argument("--detect", action="store_true", help="inspect known fixture paths without writing")
    connect.add_argument("--fixture-root", type=Path, required=True)
    connect.add_argument("--config-path", type=Path)
    connect.add_argument("--server")
    connect.add_argument("--proxy-config", type=Path)
    connect.add_argument("--agent-token-file", type=Path)
    connect.add_argument("--dry-run", action="store_true", help="show the default read-only plan")
    connect.add_argument("--apply", action="store_true", help="explicitly apply a reviewed plan")
    connect.add_argument("--expected-sha256")
    disconnect = sub.add_parser("disconnect", help="restore one unchanged fixture-managed MCP entry")
    disconnect.add_argument("client", choices=("codex", "claude", "cursor"))
    disconnect.add_argument("--fixture-root", type=Path, required=True)
    disconnect.add_argument("--config-path", type=Path, required=True)
    disconnect.add_argument("--server", required=True)
    disconnect.add_argument("--apply", action="store_true", help="explicitly apply the restoration")
    doctor = sub.add_parser("doctor", help="read-only broker and route diagnostics")
    doctor.add_argument("--config", type=Path)
    doctor.add_argument("--state-dir", type=Path)
    doctor.add_argument("--agent-token-file", type=Path)
    doctor.add_argument("--endpoint")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--test", action="store_true",
                        help="run a harmless synthetic local revoke/effect fixture in temporary state")
    console = sub.add_parser("console", help="serve the local operator Control Center (read-only unless controls are explicitly enabled)")
    console.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    console.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    console.add_argument("--port", type=int, default=0,
                         help="loopback port; 0 selects an ephemeral port")
    console.add_argument("--enable-revocation-controls", action="store_true",
                         help="opt in to a separately authenticated dashboard revoke session")
    runtime = sub.add_parser("runtime", help="experimental disposable process isolation reference profile")
    runtime_sub = runtime.add_subparsers(dest="runtime_command", required=True)
    runtime_backend = runtime_sub.add_parser("backend", help="show local isolation backend availability")
    runtime_backend.add_argument("--json", action="store_true", help="emit machine-readable status")
    runtime_run = runtime_sub.add_parser("run", help="run a command in an experimental isolated workspace")
    runtime_run.add_argument("--state-dir", type=Path, default=Path(".grantfence"))
    runtime_run.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    runtime_run.add_argument("--agent-id", required=True,
                             help="operator-selected existing principal ID; not passed into the child")
    runtime_run.add_argument("--grant-id", required=True,
                             help="operator-selected active Grant ID; not passed into the child")
    runtime_run.add_argument("--agent-token-file", type=Path,
                             help="optional owner-only Agent token file; enables runtime-bound MCP relay")
    runtime_run.add_argument("--protect", action="append", required=True, type=Path,
                             help="synthetic or explicitly protected local path (repeatable)")
    runtime_run.add_argument("argv", nargs=argparse.REMAINDER,
                             help="command and arguments after --")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "mcp-proxy":
            try:
                from grantfence.mcp_proxy import main as mcp_proxy_main
            except ImportError:
                print("Install the optional MCP SDK dependency with `uv sync --extra mcp`.",
                      file=sys.stderr)
                return 2
            return mcp_proxy_main(["--config", str(args.config), "--agent-token-file",
                                   str(args.agent_token_file)])
        if args.command == "connect":
            try:
                from grantfence import connect as connect_module
            except ImportError:
                print("Install the optional Connect parser with `uv sync --extra connect`.",
                      file=sys.stderr)
                return 2
            if args.detect:
                _dump(connect_module.detect(args.fixture_root), True)
                return 0
            if not all((args.client, args.config_path, args.server,
                        args.proxy_config, args.agent_token_file)):
                raise ValueError("Client, config path, server, proxy config and agent token file are required.")
            if args.apply:
                if not args.expected_sha256:
                    raise ValueError("--apply requires the SHA-256 digest shown by the dry-run plan.")
                result = connect_module.apply_connect(client=args.client, config_path=args.config_path,
                    server=args.server, fixture_root=args.fixture_root, proxy_config=args.proxy_config,
                    agent_token_file=args.agent_token_file, expected_sha256=args.expected_sha256)
            else:
                result, _before, _after = connect_module.plan_connect(client=args.client,
                    config_path=args.config_path, server=args.server, fixture_root=args.fixture_root,
                    proxy_config=args.proxy_config, agent_token_file=args.agent_token_file)
            _dump(result, True)
            return 0
        if args.command == "disconnect":
            from grantfence.connect import disconnect
            _dump(disconnect(client=args.client, config_path=args.config_path,
                server=args.server, fixture_root=args.fixture_root, dry_run=not args.apply), True)
            return 0
        if args.command == "doctor":
            from grantfence.doctor import diagnose, render_human
            report = diagnose(config_path=args.config, state_dir=args.state_dir,
                agent_token_file=args.agent_token_file, endpoint_override=args.endpoint,
                run_fixture=args.test)
            if args.json:
                _dump(report, True)
            else:
                print(render_human(report))
            return 0
        if args.command == "console":
            _store, operator = _state(args.state_dir)
            from grantfence.console import serve_console
            serve_console(broker_endpoint=args.endpoint, operator_token=operator, port=args.port,
                          enable_revocation_controls=args.enable_revocation_controls)
            return 0
        if args.command == "runtime":
            from grantfence.runtime_isolation import RuntimeIsolationError
            from grantfence.runtime_backend import current_runtime_backend

            backend = current_runtime_backend()
            if args.runtime_command == "backend":
                status = backend.backend_status()
                if args.json:
                    _dump(status, True)
                else:
                    print(f"Backend: {status['backend']}\nAvailable: {status['available']}\n"
                          f"Deprecated by platform: {status.get('deprecated_by_platform', False)}\n"
                          f"Network policy: {status['network_policy']}\n"
                          f"Resource limits: {status.get('resource_limits', 'not reported')}")
                return 0 if status["available"] else 2
            if not args.argv or args.argv[0] != "--":
                raise ValueError("Runtime command must follow an explicit `--` separator.")
            command = args.argv[1:]
            if not command:
                raise ValueError("A command is required after `--`.")
            store, operator = _state(args.state_dir)
            ready = _request(args.endpoint, "/readyz")
            if ready.get("broker_id") != store.broker_id:
                raise ValueError("Runtime state directory does not match the connected Broker.")
            snapshot = _request(args.endpoint, "/v1/operator/console-snapshot", token=operator)
            grant = next((item for item in snapshot["grants"]
                          if item["grant_id"] == args.grant_id), None)
            if (grant is None or grant["subject_principal"] != args.agent_id or
                    grant["display_state"] != "ACTIVE"):
                raise ValueError("Selected Grant is missing, inactive, or bound to another Agent.")
            protected = tuple(path.resolve(strict=True) for path in args.protect)
            protected += (args.state_dir.resolve(strict=True),)
            token_path = args.agent_token_file
            if token_path is not None:
                protected += (token_path.resolve(strict=True),)
            relay = None
            relay_directory = None
            try:
                if token_path is not None:
                    import stat
                    from grantfence.runtime_relay import RuntimeMcpRelay
                    info = token_path.stat()
                    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
                        raise ValueError("Agent token file must be a regular owner-only file (mode 0600).")
                    agent_token = token_path.read_text(encoding="utf-8").strip()
                    if not agent_token or len(agent_token) > 256:
                        raise ValueError("Agent token file is empty or invalid.")
                    relay_options: dict[str, Any] = {}
                    if backend.uses_unix_socket:
                        relay_directory = Path(tempfile.mkdtemp(prefix="gfr-", dir="/tmp"))
                        os.chmod(relay_directory, 0o700)
                        relay_options = {
                            "unix_socket_path": relay_directory / "mcp.sock",
                            "child_unix_socket_path": "/run/grantfence/mcp.sock",
                        }
                    relay = RuntimeMcpRelay(args.endpoint, agent_token,
                        expected_grant_id=args.grant_id, expected_principal_id=args.agent_id,
                        **relay_options).start()
                result = backend.run_isolated(command, protected_paths=protected,
                    broker_endpoint=relay.base_url if relay is not None else args.endpoint,
                    child_env=relay.child_environment if relay is not None else None,
                    runtime_id=relay.runtime_id if relay is not None else None,
                    relay_socket_path=(relay.unix_socket_path if relay is not None
                                       and backend.uses_unix_socket else None))
            except RuntimeIsolationError as exc:
                raise ValueError(str(exc)) from exc
            finally:
                if relay is not None:
                    relay.close()
                if relay_directory is not None:
                    shutil.rmtree(relay_directory, ignore_errors=True)
            linux_backend = backend.name.startswith("linux-")
            _dump({
                "schema_version": 1,
                "runtime_id": result.runtime_id,
                "agent_principal_id": args.agent_id,
                "grant_id": args.grant_id,
                "grant_state_at_start": grant["display_state"],
                "backend": result.backend,
                "profile": backend.profile,
                "network_policy": (("private network namespace; one private UDS relay; no TCP egress"
                                    if relay is not None else
                                    "private network namespace; no TCP egress") if linux_backend else
                                   ("runtime-bound MCP relay localhost TCP port only; no internet egress"
                                    if relay is not None else
                                    "broker localhost TCP port only; no internet egress")),
                "resource_limits": ("NOT_ENFORCED_CGROUP_V2_NOT_DELEGATED" if linux_backend else
                                    "not reported by Seatbelt prototype"),
                "credentials_passed_to_child": relay is not None,
                "privileged_credentials_passed_to_child": False,
                "broker_agent_token_passed_to_child": False,
                "operator_credentials_passed_to_child": False,
                "runtime_capability_kind": "restricted_grant_bound_mcp" if relay is not None else None,
                "exit_code": result.exit_code,
                "elapsed_seconds": round(result.elapsed_seconds, 6),
                "workspace_write_allowed_by_profile": result.workspace_write_allowed_by_profile,
                "disposable_root_removed": result.root_removed,
                "runtime_identity_is_host_metadata_only": True,
                "mediation_inside_runtime": ("RUNTIME_BOUND_MCP_RELAY" if relay is not None
                                             else "NOT_IMPLEMENTED"),
                "runtime_capability_passed_to_child": relay is not None,
                "unimplemented": (["framework Agent launch", "runtime Control Center state"]
                                  if relay is not None else
                                  ["MCP connector isolation", "per-operation authority checks inside runtime",
                                   "framework Agent launch", "runtime Control Center state"]),
            }, True)
            return result.exit_code
        if args.command == "mcp":
            if args.mcp_command == "inspect":
                try:
                    from grantfence.mcp_proxy import inspect_config
                except ImportError:
                    print("Install the optional MCP SDK dependency with `uv sync --extra mcp`.",
                          file=sys.stderr)
                    return 2
                _dump(inspect_config(args.config), True)
                return 0
            store, operator = _state(args.state_dir)
            if args.mcp_command == "registry":
                _dump({"tools": store.mcp_tool_registry(operator)}, True)
                return 0
            try:
                from grantfence.mcp_proxy import approve_route
            except ImportError:
                print("Install the optional MCP SDK dependency with `uv sync --extra mcp`.",
                      file=sys.stderr)
                return 2
            _dump(approve_route(args.config, args.state_dir, args.route), True)
            return 0
        if args.command == "sink":
            store, operator = _state(args.state_dir)
            if args.sink_command == "register":
                result = store.register_trusted_sink(operator, args.id, args.endpoint,
                    args.key_file, args.credential_id)
            elif args.sink_command == "bind":
                result = store.bind_cooperative_route(operator, args.tool, args.sink)
            elif args.sink_command == "list":
                result = {"sinks": store.trusted_sink_registry(operator)}
            elif args.sink_command == "verify":
                result = store.verify_current_cooperative_fences(operator, args.revocation)
            else:
                result = store.sync_cooperative_fences(operator, args.revocation, args.limit)
            _dump(result, True)
            return 0
        if args.command == "init":
            store, _ = _state(args.state_dir, create=True)
            _dump({"schema_version": 1, "state_dir": str(args.state_dir.resolve()),
                   "database": str(store.path), "operator_token_file": str(args.state_dir / "operator.token"),
                   "permissions": "operator token file mode 0600"}, True)
            return 0
        if args.command == "serve":
            args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_fd = acquire_daemon_lock(args.state_dir)
            try:
                store, operator = _state(args.state_dir)
                serve(store, args.port, operator_token=operator)
            finally:
                os.close(lock_fd)
            return 0
        if args.command == "demo":
            temporary_state = args.state_dir is None
            state_dir = args.state_dir or Path(tempfile.mkdtemp(prefix="grantfence-demo-"))
            try:
                store, operator = _state(state_dir, create=True)
                result = _demo(state_dir, store, operator)
                if temporary_state:
                    result["state_database"] = "temporary state removed after demo"
                    result["cleanup"] = "temporary database and operator token removed"
                _dump(result, args.json)
                checks = result["observations"]
                passed = all((
                    checks["root_denied_after_revoke"], checks["child_denied_after_revoke"],
                    checks["independent_grant_allowed_after_revoke"],
                    checks["root_denied_after_process_restart"], checks["child_denied_after_process_restart"],
                    checks["remote_dispatch_denied_after_revoke"],
                    checks["remote_dispatch_denied_after_process_restart"],
                    checks["remote_initial_receipt_unknown"], checks["late_remote_effect_observed"],
                    checks["remote_receipt_remains_unknown_after_evidence"],
                    not checks["forbidden_local_post_revoke_effects"],
                    result["receipt"]["outcome"] == "CLOSED",
                    result["remote_receipt"]["outcome"] == "UNKNOWN",
                ))
                return 0 if passed else 5
            finally:
                if temporary_state:
                    shutil.rmtree(state_dir, ignore_errors=True)
        if args.command == "status":
            _, operator = _state(args.state_dir)
            _dump(_request(args.endpoint, "/v1/operator/status", token=operator), args.json)
            return 0
        if args.command == "revoke":
            _, operator = _state(args.state_dir)
            result = _request(args.endpoint, "/v1/operator/revocations", token=operator,
                              body={"grant_id": args.grant, "reason": args.reason}, method="POST")
            _dump(result, args.json)
            return 0
        if args.command == "run" and args.run_command == "create":
            if args.ttl_seconds < 1 or args.ttl_seconds > 30 * 24 * 3600:
                raise ValueError("--ttl-seconds must be between 1 and 2592000")
            _, operator = _state(args.state_dir)
            principal = _request(args.endpoint, "/v1/operator/agents", token=operator,
                                 body={"label": args.agent}, method="POST")["principal_id"]
            result = _request(args.endpoint, "/v1/operator/runs", token=operator,
                              body={"agent_id": principal, "scopes": args.scope,
                                    "ttl_seconds": args.ttl_seconds}, method="POST")
            _dump({"schema_version": 1, "agent": args.agent, **result,
                   "warning": "Agent token is shown once. Store it outside model-visible context."}, True)
            return 0
        if args.command == "receipt" and args.receipt_command == "export":
            store, operator = _state(args.state_dir)
            receipt_data = store.export_receipt(operator, args.revocation, args.revision)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(receipt_data, sort_keys=True, indent=2) + "\n",
                                   encoding="utf-8")
            _dump({"exported": str(args.output), "receipt_id": receipt_data["receipt_id"],
                   "revision": receipt_data["revision"],
                   "digest": receipt_data["integrity"]["receipt_digest"]}, True)
            return 0
        if args.command == "receipt" and args.receipt_command == "anchor-export":
            store, operator = _state(args.state_dir)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            anchor_data = store.export_anchor(operator, args.sequence)
            args.output.write_text(json.dumps(anchor_data, sort_keys=True, indent=2) + "\n",
                                   encoding="utf-8")
            _dump({"exported_anchor": str(args.output), **anchor_data}, True)
            return 0
        if args.command == "receipt" and args.receipt_command == "verify-file":
            receipt_data = json.loads(args.receipt.read_text(encoding="utf-8"))
            anchor_data = json.loads(args.anchor.read_text(encoding="utf-8")) if args.anchor else None
            result = verify_receipt_file(receipt_data, anchor_data)
            _dump(result, True)
            return 0 if result["valid"] else 6
        if args.command == "verify":
            store, operator = _state(args.state_dir)
            anchor_data = json.loads(args.anchor.read_text(encoding="utf-8")) if args.anchor else None
            result = store.verify_event_chain(operator, anchor_data)
            _dump(result, True)
            return 0 if result["valid"] else 6
    except BrokerResponseError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": str(exc)}}, sort_keys=True), file=sys.stderr)
        return 3
    except urllib.error.URLError as exc:
        print(json.dumps({"error": {"code": "BROKER_UNAVAILABLE", "message": str(exc.reason)}},
                         sort_keys=True), file=sys.stderr)
        return 5
    except (GrantFenceError, OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": {"code": getattr(exc, "code", "INVALID_CONFIG"),
                                     "message": str(exc)}}, sort_keys=True), file=sys.stderr)
        return 3 if isinstance(exc, GrantFenceError) else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
