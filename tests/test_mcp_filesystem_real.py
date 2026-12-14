"""Opt-in integration against the separately installed official MCP filesystem server.

Set GRANTFENCE_FILESYSTEM_MCP_ENTRY to its absolute dist/index.js path. This test never reads or
changes a user's MCP settings and writes only inside pytest's temporary directory.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from grantfence.store import AuthorityStore, new_operator_token

ENTRY = os.environ.get("GRANTFENCE_FILESYSTEM_MCP_ENTRY")
EVIDENCE_DIR = os.environ.get("GRANTFENCE_REAL_MCP_EVIDENCE_DIR")
pytestmark = pytest.mark.skipif(not ENTRY, reason="official filesystem MCP package not configured")


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _request(endpoint: str, route: str, token: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(endpoint + route, data=data,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read())


def test_official_filesystem_mcp_effect_revoke_and_independent_grant(tmp_path: Path):
    entry = Path(ENTRY).resolve()
    assert entry.is_file()
    node = Path(subprocess.check_output(["which", "node"], text=True).strip()).resolve()
    project = Path(__file__).resolve().parents[1]
    workspace = tmp_path / "synthetic-workspace"
    if EVIDENCE_DIR:
        workspace = Path(EVIDENCE_DIR).resolve() / "upstream-workspace"
        workspace.parent.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    state = tmp_path / "broker"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    upstream_id = "official-filesystem-fixture"
    routes = [("fixture.fs.write", "write_file")]
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve",
        "--state-dir", str(state), "--port", str(port)], cwd=project,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):
            if broker.poll() is not None:
                raise AssertionError("Broker exited during startup")
            try:
                urllib.request.urlopen(endpoint + "/healthz", timeout=.2).close()
                break
            except Exception:
                time.sleep(.02)
        else:
            raise AssertionError("Broker did not start")
        config = tmp_path / "trusted-mcp.toml"
        config.write_text("\n".join([
            "schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(endpoint)}", "",
            "[upstream]", f"id = {json.dumps(upstream_id)}", 'transport = "stdio"',
            f"command = {json.dumps(str(node))}",
            f"args = {json.dumps([str(entry), str(workspace)])}",
            f"cwd = {json.dumps(str(workspace))}", "env = {}", "timeout_seconds = 5.0", "",
            "[[tools]]", f"id = {json.dumps(routes[0][0])}",
            f"name = {json.dumps(routes[0][1])}", 'effect = "write"',
            'coverage = "dispatch_only"', ""]))
        config.chmod(0o600)
        for route_id, _ in routes:
            approved = subprocess.run([sys.executable, "-m", "grantfence.cli", "mcp", "approve",
                "--config", str(config), "--state-dir", str(state), "--route", route_id],
                cwd=project, capture_output=True, text=True, timeout=20, check=False)
            assert approved.returncode == 0, approved.stderr
        root_principal = store.enroll_agent(operator, "filesystem-root")
        root = store.create_run(operator, root_principal, [routes[0][0]], time.time() + 600)
        independent_principal = store.enroll_agent(operator, "filesystem-independent")
        independent = store.create_run(operator, independent_principal, [routes[0][0]], time.time() + 600)
        token_paths = []
        for label, grant in (("root", root), ("independent", independent)):
            token_path = tmp_path / f"{label}.token"
            token_path.write_text(grant["agent_token"] + "\n")
            token_path.chmod(0o600)
            token_paths.append(token_path)
        params = [StdioServerParameters(command=sys.executable,
            args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config),
                  "--agent-token-file", str(token_file)],
            env={"PATH": os.environ["PATH"], "PYTHONPATH": str(project / "src")})
            for token_file in token_paths]

        async def exercise():
            async with Client(params[0]) as client:
                listed = await client.list_tools(cache_mode="refresh")
                assert [tool.name for tool in listed.tools] == ["write_file"]
                first = await client.call_tool("write_file", {
                    "path": str(workspace / "before-revoke.txt"), "content": "real upstream effect"})
                assert not first.is_error
                assert (workspace / "before-revoke.txt").read_text() == "real upstream effect"
                # A discovered but unapproved tool is absent and cannot dispatch.
                unapproved = await client.call_tool("read_file", {"path": str(workspace / "before-revoke.txt")})
                assert unapproved.is_error
                revoked = _request(endpoint, "/v1/operator/revocations", operator,
                                   {"grant_id": root["grant_id"], "reason": "filesystem-fixture"})
                assert revoked["outcome"] == "UNKNOWN"
                after = await client.call_tool("write_file", {
                    "path": str(workspace / "after-revoke.txt"), "content": "must be blocked"})
                assert after.is_error and after.content[0].text == "AUTHORITY_REVOKED"
                assert not (workspace / "after-revoke.txt").exists()
            async with Client(params[1]) as independent_client:
                allowed = await independent_client.call_tool("write_file", {
                    "path": str(workspace / "independent.txt"), "content": "independent grant survives"})
                assert not allowed.is_error
                assert (workspace / "independent.txt").read_text() == "independent grant survives"
        asyncio.run(exercise())
        if EVIDENCE_DIR:
            evidence_dir = Path(EVIDENCE_DIR).resolve()
            evidence_dir.mkdir(parents=True, exist_ok=True)
            snapshot = store.console_snapshot(operator)
            record = {
                "upstream": "@modelcontextprotocol/server-filesystem@2026.1.14",
                "official_mcp_sdk_client_and_proxy": True,
                "workspace": str(workspace),
                "effect_oracle": [
                    {"path": name, "exists": (workspace / name).is_file(),
                     "sha256": hashlib.sha256((workspace / name).read_bytes()).hexdigest()
                     if (workspace / name).is_file() else None}
                    for name in ("before-revoke.txt", "after-revoke.txt", "independent.txt")],
                "broker_receipt_outcomes": sorted({item.get("outcome")
                    for item in snapshot.get("receipts", [])}),
                "broker_dispatch_states": sorted(item.get("state")
                    for item in snapshot.get("dispatches", [])),
                "broker_queue_states": sorted(item.get("state")
                    for item in snapshot.get("queue_jobs", [])),
                "scope": "isolated temporary local filesystem fixture",
                "codex_tool_call": "NOT_RUN",
            }
            (evidence_dir / "official-filesystem-mcp.json").write_text(
                json.dumps(record, indent=2, sort_keys=True) + "\n")
    finally:
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=3)
