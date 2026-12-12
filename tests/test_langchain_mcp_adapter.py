from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp")
pytest.importorskip("langchain")

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from mcp import Client, StdioServerParameters

from grantfence.mcp_config import load_config
from grantfence.adapters import GrantFenceOperationContext
from grantfence.mcp_framework_adapter import MCPProxySession, langchain_tools
from grantfence.mcp_proxy import discover_descriptors
from grantfence.store import AuthorityStore, new_operator_token


class DeterministicToolCallModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _invoke(tools, middleware, name: str, args: dict, call_id: str, logical_id: str):
    model = DeterministicToolCallModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
            ),
            AIMessage(content="done"),
        ]
    )
    agent = create_agent(model, tools=tools, middleware=[middleware],
                         context_schema=GrantFenceOperationContext)
    return await agent.ainvoke({"messages": [{"role": "user", "content": "do it"}]},
        context=GrantFenceOperationContext({call_id: logical_id}))


def test_langchain_actual_mcp_proxy_route_effect_then_revoke_and_independent(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    sink = tmp_path / "effect-sink.jsonl"
    env = {
        "GRANTFENCE_EFFECT_PATH": str(sink),
        "PATH": os.environ["PATH"],
    }
    config_path = tmp_path / "proxy.toml"
    env_table = ", ".join(f"{json.dumps(key)} = {json.dumps(value)}" for key, value in env.items())
    config_path.write_text(
        "\n".join(
            [
                "schema_version = 1",
                "",
                "[broker]",
                'endpoint = "http://127.0.0.1:8765"',
                "",
                "[upstream]",
                'id = "lc-mcp-fixture"',
                'transport = "stdio"',
                "timeout_seconds = 0.5",
                f"command = {json.dumps(sys.executable)}",
                'args = ["-m", "grantfence.mcp_test_server"]',
                f"cwd = {json.dumps(str(tmp_path))}",
                f"env = {{ {env_table} }}",
                "",
                "[[tools]]",
                'id = "lc.remote.write"',
                'name = "write_document"',
                'effect = "write"',
                'coverage = "dispatch_only"',
                "",
                "[[tools]]",
                'id = "lc.remote.note"',
                'name = "append_note"',
                'effect = "write"',
                'coverage = "dispatch_only"',
                "",
            ]
        )
    )
    config_path.chmod(0o600)
    config = load_config(config_path)
    descriptors = asyncio.run(discover_descriptors(config))
    for route_id, name, effect in (
        ("lc.remote.write", "write_document", "write"),
        ("lc.remote.note", "append_note", "write"),
    ):
        descriptor = next(item for item in descriptors if item["name"] == name)
        store.register_mcp_tool(operator, route_id, config.upstream_id, effect, descriptor)
    primary_id = store.enroll_agent(operator, "lc-mcp-primary")
    primary = store.create_run(operator, primary_id, ["lc.remote.write"], time.time() + 600)
    sibling_id = store.enroll_agent(operator, "lc-mcp-sibling")
    sibling = store.create_run(operator, sibling_id, ["lc.remote.note"], time.time() + 600)
    primary_file = tmp_path / "primary.token"
    primary_file.write_text(primary["agent_token"] + "\n")
    primary_file.chmod(0o600)
    sibling_file = tmp_path / "sibling.token"
    sibling_file.write_text(sibling["agent_token"] + "\n")
    sibling_file.chmod(0o600)
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    # Patch the fixture's broker endpoint into a private proxy profile for this process.
    raw = config_path.read_text().replace("http://127.0.0.1:8765", endpoint)
    config_path.write_text(raw)
    broker = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "grantfence.cli",
            "serve",
            "--state-dir",
            str(state),
            "--port",
            str(port),
        ],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )

    def parameters(token_file: Path):
        return StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "grantfence.cli",
                "mcp-proxy",
                "--config",
                str(config_path),
                "--agent-token-file",
                str(token_file),
            ],
            env={"PATH": os.environ["PATH"]},
            cwd=str(tmp_path),
        )

    try:
        for _ in range(100):
            if broker.poll() is not None:
                raise AssertionError("broker exited before startup")
            try:
                import urllib.request

                with urllib.request.urlopen(endpoint + "/healthz", timeout=0.3):
                    break
            except Exception:
                time.sleep(0.02)
        else:
            raise AssertionError("broker failed to start")

        async def exercise():
            nonlocal broker
            async with Client(parameters(primary_file)) as mcp_client:
                session = MCPProxySession(mcp_client)
                listed = await session.discover()
                assert [tool.name for tool in listed] == ["write_document"]
                tools, middleware = langchain_tools(
                    session, listed, logical_operation_namespace="lc-run-primary"
                )
                before = await create_agent(
                    DeterministicToolCallModel(
                        responses=[
                            AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "name": "write_document",
                                        "args": {
                                            "document_id": "lc-mcp-before",
                                            "content": "fixture",
                                        },
                                        "id": "lc-mcp-call-before",
                                        "type": "tool_call",
                                    }
                                ],
                            ),
                            AIMessage(content="done"),
                        ]
                    ),
                    tools=tools,
                    middleware=[middleware],
                    context_schema=GrantFenceOperationContext,
                ).ainvoke({"messages": [{"role": "user", "content": "write"}]},
                    context=GrantFenceOperationContext({"lc-mcp-call-before": "step-a"}))
                before_msg = next(
                    m
                    for m in before["messages"]
                    if getattr(m, "tool_call_id", None) == "lc-mcp-call-before"
                )
                assert before_msg.status == "success", before_msg.content
                sink_rows = [json.loads(line) for line in sink.read_text().splitlines()]
                assert any(row.get("document_id") == "lc-mcp-before" for row in sink_rows)

                second_step = await _invoke(tools, middleware, "write_document", {
                    "document_id": "lc-mcp-before", "content": "fixture"},
                    "lc-mcp-call-before", "step-b")
                second_msg = next(m for m in second_step["messages"]
                                  if getattr(m, "tool_call_id", None) == "lc-mcp-call-before")
                assert second_msg.status == "success"
                assert len(sink.read_text().splitlines()) == 2

                replay_step = await _invoke(tools, middleware, "write_document", {
                    "document_id": "lc-mcp-before", "content": "fixture"},
                    "lc-mcp-replay-id", "step-a")
                replay_msg = next(m for m in replay_step["messages"]
                                  if getattr(m, "tool_call_id", None) == "lc-mcp-replay-id")
                assert replay_msg.tool_call_id == "lc-mcp-replay-id"
                assert len(sink.read_text().splitlines()) == 2

                conflict_step = await _invoke(tools, middleware, "write_document", {
                    "document_id": "lc-mcp-conflict", "content": "changed"},
                    "lc-mcp-conflict-id", "step-a")
                conflict_msg = next(m for m in conflict_step["messages"]
                                    if getattr(m, "tool_call_id", None) == "lc-mcp-conflict-id")
                assert conflict_msg.status == "error"
                assert len(sink.read_text().splitlines()) == 2

                async def timeout_call():
                    return await create_agent(
                        DeterministicToolCallModel(
                            responses=[
                                AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "write_document",
                                            "args": {
                                                "document_id": "timeout-after-effect-framework",
                                                "content": "sink committed",
                                            },
                                            "id": "lc-mcp-timeout-call",
                                            "type": "tool_call",
                                        }
                                    ],
                                ),
                                AIMessage(content="done"),
                            ]
                        ),
                        tools=tools,
                        middleware=[middleware],
                        context_schema=GrantFenceOperationContext,
                    ).ainvoke({"messages": [{"role": "user", "content": "timeout after effect"}]},
                        context=GrantFenceOperationContext({"lc-mcp-timeout-call": "timeout-step"}))

                timeout_result = await timeout_call()
                timeout_message = next(
                    m
                    for m in timeout_result["messages"]
                    if getattr(m, "tool_call_id", None) == "lc-mcp-timeout-call"
                )
                assert timeout_message.status == "error"
                assert "UPSTREAM_OUTCOME_UNKNOWN" in timeout_message.content
                sink_rows = [json.loads(line) for line in sink.read_text().splitlines()]
                assert (
                    sum(
                        row.get("document_id") == "timeout-after-effect-framework"
                        for row in sink_rows
                    )
                    == 1
                )
                db = store._connect()
                try:
                    ambiguous = db.execute(
                        "SELECT count(*) FROM remote_dispatches WHERE state='AMBIGUOUS' "
                        "AND arguments_json LIKE '%timeout-after-effect-framework%'"
                    ).fetchone()[0]
                    assert ambiguous == 1
                finally:
                    db.close()
                # Replay the same host logical operation on the same authenticated MCP session.
                replay_timeout = await timeout_call()
                assert (
                    next(
                        m
                        for m in replay_timeout["messages"]
                        if getattr(m, "tool_call_id", None) == "lc-mcp-timeout-call"
                    ).status
                    == "error"
                )
                sink_rows = [json.loads(line) for line in sink.read_text().splitlines()]
                assert (
                    sum(
                        row.get("document_id") == "timeout-after-effect-framework"
                        for row in sink_rows
                    )
                    == 1
                )
                db = store._connect()
                try:
                    ambiguous = db.execute(
                        "SELECT count(*) FROM remote_dispatches WHERE state='AMBIGUOUS' "
                        "AND arguments_json LIKE '%timeout-after-effect-framework%'"
                    ).fetchone()[0]
                    assert ambiguous == 1
                finally:
                    db.close()

                store.revoke(operator, primary["grant_id"], "langchain_mcp_proxy_test")
                broker.terminate()
                broker.wait(timeout=4)
                outage = await _invoke(tools, middleware, "write_document", {
                    "document_id": "lc-mcp-broker-offline", "content": "must not dispatch"},
                    "lc-mcp-outage-call", "outage-step")
                outage_msg = next(m for m in outage["messages"]
                                  if getattr(m, "tool_call_id", None) == "lc-mcp-outage-call")
                assert outage_msg.status == "error"
                assert len(sink.read_text().splitlines()) == 3
                broker = subprocess.Popen(
                    [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state),
                     "--port", str(port)], cwd=tmp_path, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
                for _ in range(100):
                    try:
                        import urllib.request
                        with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                            break
                    except Exception:
                        if broker.poll() is not None:
                            raise AssertionError("Broker failed to restart with durable state")
                        await asyncio.sleep(0.02)
                else:
                    raise AssertionError("Broker restart did not become ready")
                registry_request = urllib.request.Request(
                    endpoint + "/v1/agent/mcp-tools",
                    headers={"Authorization": f"Bearer {primary['agent_token']}"})
                try:
                    with urllib.request.urlopen(registry_request, timeout=1) as response:
                        raise AssertionError(f"revoked credential exposed routes: {response.status}")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 403
                # The pre-restart external reservation stays ambiguous; restart does not retry it.
                replay_after_restart = await timeout_call()
                restarted_timeout_msg = next(
                    m for m in replay_after_restart["messages"]
                    if getattr(m, "tool_call_id", None) == "lc-mcp-timeout-call")
                assert restarted_timeout_msg.status == "error"
                assert len(sink.read_text().splitlines()) == 3
                after = await create_agent(
                    DeterministicToolCallModel(
                        responses=[
                            AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "name": "write_document",
                                        "args": {
                                            "document_id": "lc-mcp-after",
                                            "content": "must deny",
                                        },
                                        "id": "lc-mcp-call-after",
                                        "type": "tool_call",
                                    }
                                ],
                            ),
                            AIMessage(content="done"),
                        ]
                    ),
                    tools=tools,
                    middleware=[middleware],
                    context_schema=GrantFenceOperationContext,
                ).ainvoke({"messages": [{"role": "user", "content": "write"}]},
                    context=GrantFenceOperationContext({"lc-mcp-call-after": "step-after"}))
                after_msg = next(
                    m
                    for m in after["messages"]
                    if getattr(m, "tool_call_id", None) == "lc-mcp-call-after"
                )
                assert after_msg.status == "error"
                assert "AUTHORITY_REVOKED" in after_msg.content

            # A fresh real MCP Client/proxy session sees durable revocation after broker restart.
            async with Client(parameters(primary_file)) as mcp_client:
                session = MCPProxySession(mcp_client)
                listed = await session.discover()
                tools, middleware = langchain_tools(
                    session, listed, logical_operation_namespace="lc-run-primary")
                denied_after_restart = await _invoke(
                    tools, middleware, "write_document",
                    {"document_id": "lc-mcp-after-restart", "content": "must deny"},
                    "lc-mcp-restart-call", "restart-step")
                restarted_msg = next(
                    m for m in denied_after_restart["messages"]
                    if getattr(m, "tool_call_id", None) == "lc-mcp-restart-call")
                assert restarted_msg.status == "error"
                assert "TOOL_NOT_REGISTERED" in restarted_msg.content
                assert not any(row.get("document_id") == "lc-mcp-after-restart"
                               for row in (json.loads(line) for line in sink.read_text().splitlines()))

            sibling_registry_request = urllib.request.Request(
                endpoint + "/v1/agent/mcp-tools",
                headers={"Authorization": f"Bearer {sibling['agent_token']}"})
            assert broker.poll() is None, "restarted broker exited before sibling runtime call"
            with urllib.request.urlopen(sibling_registry_request, timeout=1) as response:
                assert any(row["tool_id"] == "lc.remote.note"
                           for row in json.loads(response.read())["tools"])
            async with Client(parameters(sibling_file)) as mcp_client:
                session = MCPProxySession(mcp_client)
                listed = await session.discover()
                assert [tool.name for tool in listed] == ["append_note"]
                tools, middleware = langchain_tools(
                    session, listed, logical_operation_namespace="lc-run-primary"
                )
                result = await create_agent(
                    DeterministicToolCallModel(
                        responses=[
                            AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "name": "append_note",
                                        "args": {"topic": "independent", "note": "still active"},
                                        "id": "lc-mcp-call-sibling",
                                        "type": "tool_call",
                                    }
                                ],
                            ),
                            AIMessage(content="done"),
                        ]
                    ),
                    tools=tools,
                    middleware=[middleware],
                    context_schema=GrantFenceOperationContext,
                ).ainvoke({"messages": [{"role": "user", "content": "append"}]},
                    context=GrantFenceOperationContext({"lc-mcp-call-sibling": "step-a"}))
                msg = next(
                    m
                    for m in result["messages"]
                    if getattr(m, "tool_call_id", None) == "lc-mcp-call-sibling"
                )
                assert msg.status == "success"

        asyncio.run(exercise())
        sink_rows = [json.loads(line) for line in sink.read_text().splitlines()]
        assert not any(row.get("document_id") == "lc-mcp-after" for row in sink_rows)
        assert not any(row.get("document_id") == "lc-mcp-after-restart" for row in sink_rows)
        assert len(sink_rows) == 4
    finally:
        broker.terminate()
        broker.wait(timeout=4)
