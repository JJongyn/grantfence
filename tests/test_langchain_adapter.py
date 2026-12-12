from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
import pytest

pytest.importorskip("langchain")

from grantfence.cli import _request
from grantfence.adapters import GrantFenceOperationContext
from grantfence.langchain_adapter import broker_tools
from grantfence.sdk import GrantFenceClient
from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_langchain_agent_mediates_local_tool_and_revoke_isolation(tmp_path):
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from typing import Any

    class DeterministicToolCallModel(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any):
            # The fake supplies a pre-scripted tool call; binding is accepted for the
            # framework's model contract and does not contact a provider.
            return self

    state_dir = tmp_path / "broker"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    (state_dir / "operator.token").chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "langchain-primary")
    primary = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    route = {
        "tool_id": TOOL_ID,
        "descriptor": {
            "name": "write_document",
            "description": "Write a local test document.",
            "inputSchema": {
                "type": "object",
                "properties": {"document_id": {"type": "string"}, "content": {"type": "string"}},
                "required": ["document_id", "content"],
                "additionalProperties": False,
            },
        },
    }
    independent_principal = store.enroll_agent(operator, "langchain-independent")
    independent = store.create_run(operator, independent_principal, [TOOL_ID], time.time() + 600)
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "grantfence.cli",
            "serve",
            "--state-dir",
            str(state_dir),
            "--port",
            str(port),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                _request(endpoint, "/healthz")
                break
            except Exception:
                time.sleep(0.02)
        else:
            raise AssertionError("broker failed to start")

        def workflow(run: dict, call_id: str, doc_id: str, namespace: str = "primary-run"):
            client = GrantFenceClient(endpoint, run["agent_token"])
            tools, middleware = broker_tools(
                client, [route], logical_operation_namespace=namespace
            )
            model = DeterministicToolCallModel(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "write_document",
                                "args": {"document_id": doc_id, "content": "offline fixture"},
                                "id": call_id,
                                "type": "tool_call",
                            }
                        ],
                    ),
                    AIMessage(content="complete"),
                ]
            )
            return create_agent(model, tools=tools, middleware=[middleware],
                                context_schema=GrantFenceOperationContext)

        def invoke(run, call_id, doc_id, logical_id, namespace="primary-run"):
            return asyncio.run(workflow(run, call_id, doc_id, namespace).ainvoke(
                {"messages": [{"role": "user", "content": "write once"}]},
                context=GrantFenceOperationContext({call_id: logical_id})))

        result = invoke(primary, "call-before", "lc-before", "step-a")
        tool_message = next(
            message
            for message in result["messages"]
            if getattr(message, "tool_call_id", None) == "call-before"
        )
        assert tool_message.status == "success"
        assert json.loads(tool_message.content)["status"] == "succeeded"
        assert store.status(operator)["effects"] == 1

        missing_context = asyncio.run(workflow(primary, "call-missing-context", "lc-missing").ainvoke(
            {"messages": [{"role": "user", "content": "no trusted host operation id"}]},
            context=GrantFenceOperationContext({})))
        missing_message = next(m for m in missing_context["messages"]
                               if getattr(m, "tool_call_id", None) == "call-missing-context")
        assert missing_message.status == "error"
        assert json.loads(missing_message.content)["code"] == "MISSING_TRUSTED_OPERATION_ID"
        assert store.status(operator)["effects"] == 1

        # Same model correlation ID, new trusted logical step: this is a distinct effect.
        second_step = invoke(primary, "call-before", "lc-before", "step-b")
        second_message = next(m for m in second_step["messages"]
                              if getattr(m, "tool_call_id", None) == "call-before")
        assert second_message.status == "success"
        assert store.status(operator)["effects"] == 2

        # Different model call ID mapped to the first host step replays the stored operation.
        replay = invoke(primary, "call-replay", "lc-before", "step-a")
        replay_message = next(m for m in replay["messages"]
                              if getattr(m, "tool_call_id", None) == "call-replay")
        assert replay_message.status == "success"
        assert json.loads(replay_message.content)["value"]["effect"]["document_id"] == "lc-before"
        assert store.status(operator)["effects"] == 2

        conflict = invoke(primary, "call-conflict", "lc-conflict", "step-a")
        conflict_message = next(m for m in conflict["messages"]
                                if getattr(m, "tool_call_id", None) == "call-conflict")
        assert conflict_message.status == "error"
        assert json.loads(conflict_message.content)["code"] == "IDEMPOTENCY_CONFLICT"
        assert store.status(operator)["effects"] == 2

        isolated = invoke(independent, "call-before", "lc-independent", "step-a")
        isolated_message = next(m for m in isolated["messages"]
                                if getattr(m, "tool_call_id", None) == "call-before")
        assert isolated_message.status == "success"
        assert store.status(operator)["effects"] == 3

        store.revoke(operator, primary["grant_id"], "m4_langchain_test")
        # Outage before the next send is fail-closed and reaches no local handler.
        broker.terminate()
        broker.wait(timeout=4)
        unavailable = invoke(primary, "call-outage", "lc-outage", "step-outage")
        outage_message = next(m for m in unavailable["messages"]
                              if getattr(m, "tool_call_id", None) == "call-outage")
        assert outage_message.status == "error"
        assert json.loads(outage_message.content)["status"] == "unknown"
        assert store.status(operator)["effects"] == 3

        broker = subprocess.Popen(
            [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir),
             "--port", str(port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                _request(endpoint, "/healthz")
                break
            except Exception:
                if broker.poll() is not None:
                    raise AssertionError("broker failed to restart against durable state")
                time.sleep(0.02)
        else:
            raise AssertionError("broker restart did not become ready")

        denied = invoke(primary, "call-revoked", "lc-after", "step-after")
        denied_message = next(
            message
            for message in denied["messages"]
            if getattr(message, "tool_call_id", None) == "call-revoked"
        )
        assert denied_message.status == "error"
        assert json.loads(denied_message.content)["code"] == "AUTHORITY_REVOKED"

        alive = invoke(independent, "call-independent", "lc-independent", "step-independent")
        alive_message = next(
            message
            for message in alive["messages"]
            if getattr(message, "tool_call_id", None) == "call-independent"
        )
        assert alive_message.status == "success"
        assert json.loads(alive_message.content)["status"] == "succeeded"
    finally:
        broker.terminate()
        broker.wait(timeout=4)


def test_langchain_actual_runtime_timeout_and_cancel_keep_committed_effect_unknown_no_retry(
    tmp_path, monkeypatch
):
    import threading
    import urllib.request
    import grantfence.sdk as sdk_module
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage

    class DeterministicModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    state_dir = tmp_path / "broker"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    (state_dir / "operator.token").chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "langchain-faults")
    grant = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "grantfence.cli",
            "serve",
            "--state-dir",
            str(state_dir),
            "--port",
            str(port),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    committed = threading.Event()
    release = threading.Event()
    worker_done = threading.Event()
    hold = {"enabled": True}
    real_request = sdk_module._request

    def delayed_response(*args, **kwargs):
        result = real_request(*args, **kwargs)
        body = kwargs.get("body") or {}
        if (
            hold["enabled"]
            and len(args) > 1
            and args[1] == "/v1/agent/operations"
            and body.get("arguments", {}).get("document_id") in {"lc-timeout", "lc-cancel"}
        ):
            committed.set()
            release.wait(4)
            worker_done.set()
        return result

    monkeypatch.setattr(sdk_module, "_request", delayed_response)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(endpoint + "/healthz", timeout=0.2).close()
                break
            except OSError:
                if broker.poll() is not None:
                    raise AssertionError("Broker exited before readiness")
                time.sleep(0.02)
        else:
            raise AssertionError("Broker failed to start")

        def agent(document_id: str, call_id: str):
            client = GrantFenceClient(endpoint, grant["agent_token"], timeout=0.15)
            route = {
                "tool_id": TOOL_ID,
                "descriptor": {
                    "name": "write_document",
                    "description": "fixture",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "document_id": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["document_id", "content"],
                        "additionalProperties": False,
                    },
                },
            }
            tools, middleware = broker_tools(
                client, [route], logical_operation_namespace=f"trusted-invocation-{call_id}"
            )
            model = DeterministicModel(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "write_document",
                                "args": {"document_id": document_id, "content": "fault"},
                                "id": call_id,
                                "type": "tool_call",
                            }
                        ],
                    ),
                    AIMessage(content="done"),
                ]
            )
            return create_agent(model, tools=tools, middleware=[middleware],
                                context_schema=GrantFenceOperationContext)

        async def exercise():
            nonlocal broker
            first_agent = agent("lc-timeout", "lc-timeout-call")
            result = await first_agent.ainvoke(
                {"messages": [{"role": "user", "content": "write"}]},
                context=GrantFenceOperationContext({"lc-timeout-call": "timeout-step"}))
            msg = next(
                row
                for row in result["messages"]
                if getattr(row, "tool_call_id", None) == "lc-timeout-call"
            )
            assert msg.status == "error" and json.loads(msg.content)["status"] == "unknown"
            assert committed.wait(1)
            assert store.status(operator)["effects"] == 1
            broker.terminate()
            broker.wait(timeout=4)
            release.set()
            assert worker_done.wait(1)
            broker = subprocess.Popen(
                [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir),
                 "--port", str(port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    urllib.request.urlopen(endpoint + "/healthz", timeout=0.2).close()
                    break
                except OSError:
                    if broker.poll() is not None:
                        raise AssertionError("broker failed to restart after committed response loss")
                    time.sleep(0.02)
            else:
                raise AssertionError("broker restart did not become ready")
            hold["enabled"] = False
            replay = await first_agent.ainvoke(
                {"messages": [{"role": "user", "content": "same step"}]},
                context=GrantFenceOperationContext({"lc-timeout-call": "timeout-step"}),
            )
            replay_msg = next(
                row
                for row in replay["messages"]
                if getattr(row, "tool_call_id", None) == "lc-timeout-call"
            )
            assert json.loads(replay_msg.content)["status"] == "succeeded"
            assert store.status(operator)["effects"] == 1

            committed.clear()
            release.clear()
            worker_done.clear()
            hold["enabled"] = True
            task = asyncio.create_task(
                agent("lc-cancel", "lc-cancel-call").ainvoke(
                    {"messages": [{"role": "user", "content": "cancel"}]},
                    context=GrantFenceOperationContext({"lc-cancel-call": "cancel-step"}),
                )
            )
            assert await asyncio.to_thread(committed.wait, 2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            release.set()
            assert await asyncio.to_thread(worker_done.wait, 2)
            assert store.status(operator)["effects"] == 2
            hold["enabled"] = False
            canceled_replay = await agent("lc-cancel", "lc-cancel-call").ainvoke(
                {"messages": [{"role": "user", "content": "reconcile same step"}]},
                context=GrantFenceOperationContext({"lc-cancel-call": "cancel-step"}),
            )
            canceled_message = next(
                row
                for row in canceled_replay["messages"]
                if getattr(row, "tool_call_id", None) == "lc-cancel-call"
            )
            assert json.loads(canceled_message.content)["status"] == "succeeded"
            assert store.status(operator)["effects"] == 2

        asyncio.run(exercise())
    finally:
        release.set()
        broker.terminate()
        broker.wait(timeout=4)
