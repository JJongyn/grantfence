from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("tomlkit")
pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters

from grantfence.connect import apply_connect
from grantfence.mcp_config import load_config
from grantfence.mcp_proxy import discover_descriptors
from grantfence.store import AuthorityStore, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_c12_generated_client_config_runs_real_mcp_proxy_revokes_and_keeps_sibling(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    sink = tmp_path / "independent-sink.jsonl"
    env = {"PATH": str(Path(sys.executable).parent),
           "GRANTFENCE_EFFECT_PATH": str(sink)}
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    proxy_profile = tmp_path / "grantfence-proxy.toml"
    env_table = "{ " + ", ".join(f"{json.dumps(key)} = {json.dumps(value)}"
                                 for key, value in env.items()) + " }"
    proxy_profile.write_text("\n".join(["schema_version = 1", "", "[broker]",
        f"endpoint = {json.dumps(endpoint)}", "", "[upstream]", 'id = "connect-upstream"',
        'transport = "stdio"', f"command = {json.dumps(sys.executable)}",
        'args = ["-m", "grantfence.mcp_test_server"]', f"cwd = {json.dumps(str(tmp_path))}",
        f"env = {env_table}", "", "[[tools]]", 'id = "connect.write"',
        'name = "write_document"', 'effect = "write"', 'coverage = "dispatch_only"', "",
        "[[tools]]", 'id = "connect.note"', 'name = "append_note"', 'effect = "write"',
        'coverage = "dispatch_only"', ""]))
    proxy_profile.chmod(0o600)
    proxy = load_config(proxy_profile)
    found = asyncio.run(discover_descriptors(proxy))
    by_name = {row["name"]: row for row in found}
    store.register_mcp_tool(operator, "connect.write", proxy.upstream_id, "write",
                             by_name["write_document"])
    store.register_mcp_tool(operator, "connect.note", proxy.upstream_id, "write",
                             by_name["append_note"])
    primary_id = store.enroll_agent(operator, "connect-primary")
    primary = store.create_run(operator, primary_id, ["connect.write"], time.time() + 600)
    sibling_id = store.enroll_agent(operator, "connect-sibling")
    sibling = store.create_run(operator, sibling_id, ["connect.note"], time.time() + 600)
    primary_token = tmp_path / "primary.token"
    primary_token.write_text(primary["agent_token"] + "\n")
    primary_token.chmod(0o600)
    sibling_token = tmp_path / "sibling.token"
    sibling_token.write_text(sibling["agent_token"] + "\n")
    sibling_token.chmod(0o600)

    config_path = tmp_path / "claude" / ".mcp.json"
    config_path.parent.mkdir()
    source_entry = {"command": sys.executable, "args": ["-m", "grantfence.mcp_test_server"],
                    "cwd": str(tmp_path), "env": env}
    config_path.write_text(json.dumps({"mcpServers": {"primary": source_entry,
        "independent": source_entry}}, indent=2) + "\n")
    config_path.chmod(0o600)
    first_digest = __import__("hashlib").sha256(config_path.read_bytes()).hexdigest()
    apply_connect(client="claude", config_path=config_path, server="primary", fixture_root=tmp_path,
        proxy_config=proxy_profile, agent_token_file=primary_token, expected_sha256=first_digest)
    second_digest = __import__("hashlib").sha256(config_path.read_bytes()).hexdigest()
    apply_connect(client="claude", config_path=config_path, server="independent", fixture_root=tmp_path,
        proxy_config=proxy_profile, agent_token_file=sibling_token, expected_sha256=second_digest)
    connected = json.loads(config_path.read_text())["mcpServers"]

    def client_params(entry: dict):
        return StdioServerParameters(command=entry["command"], args=entry["args"],
            cwd=entry["cwd"], env={"PATH": os.environ["PATH"]})

    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(port)], cwd=tmp_path, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        for _ in range(100):
            if broker.poll() is not None:
                raise AssertionError("Broker exited before startup")
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=.3):
                    break
            except Exception:
                time.sleep(.02)
        else:
            raise AssertionError("Broker failed to start")

        async def exercise():
            async with Client(client_params(connected["primary"])) as client:
                before = await client.call_tool("write_document", {
                    "document_id": "connect-before", "content": "fixture actual SDK"})
                assert not before.is_error
                store.revoke(operator, primary["grant_id"], "connect_fixture_revoke")
                denied = await client.call_tool("write_document", {
                    "document_id": "connect-after", "content": "must be blocked"})
                assert denied.is_error
                assert "AUTHORITY_REVOKED" in denied.content[0].text
            async with Client(client_params(connected["independent"])) as client:
                sibling_result = await client.call_tool("append_note", {
                    "topic": "connect", "note": "independent survives"})
                assert not sibling_result.is_error
        asyncio.run(exercise())
        rows = [json.loads(line) for line in sink.read_text().splitlines()]
        assert len(rows) == 2
        assert not any(row.get("document_id") == "connect-after" for row in rows)
    finally:
        broker.terminate()
        broker.wait(timeout=4)
