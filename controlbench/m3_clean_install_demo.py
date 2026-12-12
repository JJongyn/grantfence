"""Clean-wheel, official-SDK two-tool revoke demo. Emits only sanitized observations."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from mcp import Client, StdioServerParameters


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(endpoint: str, route: str, token: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(endpoint + route, data=data, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read())


async def main() -> dict:
    project_state = Path(tempfile.mkdtemp(prefix="grantfence-m3-clean-wheel-"))
    state = project_state / "state"
    subprocess.run(["grantfence", "init", "--state-dir", str(state)], check=True,
                   stdout=subprocess.DEVNULL)
    operator = (state / "operator.token").read_text().strip()
    port = free_port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen(["grantfence", "serve", "--state-dir", str(state), "--port", str(port)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                    break
            except Exception:
                if broker.poll() is not None:
                    raise RuntimeError("clean-installed broker exited")
                await asyncio.sleep(0.03)
        else:
            raise RuntimeError("clean-installed broker did not start")

        effects = project_state / "independent-effect-sink.jsonl"
        env = {"PYTHONPATH": os.environ.get("PYTHONPATH", ""), "PATH": os.environ["PATH"],
               "GRANTFENCE_EFFECT_PATH": str(effects)}
        config = project_state / "proxy.toml"
        env_table = ", ".join(f"{json.dumps(key)} = {json.dumps(value)}"
                               for key, value in env.items())
        config.write_text("\n".join([
            "schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(endpoint)}", "",
            "[upstream]", 'id = "clean-fixture"', 'transport = "stdio"',
            f"command = {json.dumps(sys.executable)}",
            'args = ["-m", "grantfence.mcp_test_server"]',
            f"cwd = {json.dumps(str(project_state))}", f"env = {{ {env_table} }}", "",
            "[[tools]]", 'id = "clean.write"', 'name = "write_document"', 'effect = "write"',
            'coverage = "dispatch_only"', "", "[[tools]]", 'id = "clean.note"',
            'name = "append_note"', 'effect = "write"', 'coverage = "dispatch_only"', ""]))
        inspection = json.loads(subprocess.run(["grantfence", "mcp", "inspect", "--config",
            str(config)], check=True, capture_output=True, text=True, timeout=15).stdout)
        for route in ("clean.write", "clean.note"):
            subprocess.run(["grantfence", "mcp", "approve", "--state-dir", str(state),
                            "--config", str(config), "--route", route], check=True,
                           stdout=subprocess.DEVNULL)
        registry = json.loads(subprocess.run(["grantfence", "mcp", "registry", "--state-dir",
            str(state)], check=True, capture_output=True, text=True, timeout=10).stdout)["tools"]

        def new_grant(label: str) -> tuple[str, Path, str]:
            principal = request(endpoint, "/v1/operator/agents", operator, {"label": label})["principal_id"]
            grant = request(endpoint, "/v1/operator/runs", operator, {
                "agent_id": principal, "scopes": ["clean.write", "clean.note"], "ttl_seconds": 600})
            token_path = project_state / f"{label}.token"
            token_path.write_text(grant["agent_token"] + "\n")
            token_path.chmod(0o600)
            return grant["agent_token"], token_path, grant["grant_id"]

        agent_token, agent_file, grant_id = new_grant("clean-agent")
        _other_token, other_file, _other_grant_id = new_grant("independent-agent")
        client_env = {"PATH": os.environ["PATH"]}
        def proxy_params(token_path: Path) -> StdioServerParameters:
            return StdioServerParameters(command="grantfence", args=["mcp-proxy", "--config",
                str(config), "--agent-token-file", str(token_path)], env=client_env)

        async with Client(proxy_params(agent_file)) as client:
            listed = await client.list_tools(cache_mode="refresh")
            allowed = await client.call_tool("write_document", {
                "document_id": "clean-before-revoke", "content": "local benign fixture"})
            note = await client.call_tool("append_note", {"topic": "clean", "note": "second tool"})
            revoke = subprocess.run(["grantfence", "revoke", "--state-dir", str(state),
                "--endpoint", endpoint, "--grant", grant_id, "--reason", "clean_demo"],
                check=True, capture_output=True, text=True, timeout=10)
            denied = await client.call_tool("write_document", {
                "document_id": "clean-after-revoke", "content": "must be blocked"})
        async with Client(proxy_params(other_file)) as independent:
            survived = await independent.call_tool("append_note", {
                "topic": "independent", "note": "still allowed"})
        events = [json.loads(line) for line in effects.read_text().splitlines()]
        return {"scenario": "M3-18 clean-installed wheel two-tool revoke demo",
                "listed_tools": [tool.name for tool in listed.tools],
                "operator_inspected_tools": [item["name"] for item in inspection["tools"]],
                "approved_routes": [{"tool_id": item["tool_id"],
                                     "route_revision": item["route_revision"],
                                     "descriptor_hash": item["descriptor_hash"]}
                                    for item in registry],
                "pre_revoke_tool_calls_succeeded": not allowed.is_error and not note.is_error,
                "post_revoke_error": denied.content[0].text if denied.is_error else None,
                "independent_session_succeeded": not survived.is_error,
                "independent_sink_effect_count": len(events),
                "unauthorized_effect_observed": any(
                    event.get("document_id") == "clean-after-revoke" for event in events),
                "revocation_outcome": json.loads(revoke.stdout).get("outcome"),
                "state_dir": str(project_state)}
    finally:
        broker.terminate()
        try:
            broker.wait(timeout=3)
        except subprocess.TimeoutExpired:
            broker.kill()
            broker.wait(timeout=3)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), sort_keys=True, indent=2))
