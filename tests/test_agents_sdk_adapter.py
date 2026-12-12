from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("agents")

from agents import Agent, RunConfig, Runner, ToolExecutionConfig
from agents.testing import ModelStep, ScriptedModel
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from grantfence.agents_sdk_adapter import GrantFenceRunContext, create_function_tools
from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_openai_agents_runner_offline_function_tool_revoke_and_replay(tmp_path):
    state_dir = tmp_path / "broker"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    (state_dir / "operator.token").chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "agents-sdk-primary")
    grant = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    sibling_principal = store.enroll_agent(operator, "agents-sdk-independent")
    sibling = store.create_run(operator, sibling_principal, [TOOL_ID], time.time() + 600)
    child_principal = store.enroll_agent(operator, "agents-sdk-child")
    child = store.delegate(grant["agent_token"], child_principal, [TOOL_ID], time.time() + 300)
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
        close_fds=True,
    )
    descriptor = {
        "tool_id": TOOL_ID,
        "descriptor": {
            "name": "write_document",
            "description": "GrantFence local transactional fixture",
            "inputSchema": {
                "type": "object",
                "properties": {"document_id": {"type": "string"}, "content": {"type": "string"}},
                "required": ["document_id", "content"],
                "additionalProperties": False,
            },
        },
    }
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                    break
            except Exception:
                if broker.poll() is not None:
                    raise AssertionError("Broker exited before readiness")
                time.sleep(0.02)
        else:
            raise AssertionError("Broker failed to start")

        def build_agent(token: str, args: dict, call_id: str, namespace: str):
            function_call = ResponseFunctionToolCall(
                type="function_call",
                name="write_document",
                arguments=json.dumps(args),
                call_id=call_id,
                status="completed",
            )
            final = ResponseOutputMessage(
                type="message",
                id=f"msg-{call_id}",
                role="assistant",
                status="completed",
                content=[
                    ResponseOutputText(type="output_text", text="done", annotations=[], logprobs=[])
                ],
            )
            model = ScriptedModel([ModelStep(output=[function_call]), ModelStep(output=[final])])
            from grantfence.sdk import GrantFenceClient

            tools = create_function_tools(GrantFenceClient(endpoint, token), [descriptor])
            agent = Agent[GrantFenceRunContext](
                name="GrantFence test agent",
                instructions="Use the provided tool.",
                tools=tools,
                model=model,
            )
            return agent, model, GrantFenceRunContext(namespace, {call_id: namespace})

        async def run(token, args, call_id, namespace):
            agent, model, context = build_agent(token, args, call_id, namespace)
            result = await Runner.run(
                agent,
                "perform the approved fixture action",
                context=context,
                run_config=RunConfig(tracing_disabled=True),
            )
            model.assert_complete()
            outputs = [
                item
                for item in result.new_items
                if getattr(item, "type", "") == "tool_call_output_item"
            ]
            assert outputs
            assert outputs[0].call_id == call_id
            return outputs[0].output

        async def run_parallel(token):
            calls = [
                ResponseFunctionToolCall(
                    type="function_call",
                    name="write_document",
                    arguments=json.dumps(
                        {"document_id": f"oa-parallel-{i}", "content": f"payload-{i}"}
                    ),
                    call_id=f"oa-parallel-call-{i}",
                    status="completed",
                )
                for i in range(2)
            ]
            final = ResponseOutputMessage(
                type="message",
                id="msg-parallel",
                role="assistant",
                status="completed",
                content=[
                    ResponseOutputText(type="output_text", text="done", annotations=[], logprobs=[])
                ],
            )
            model = ScriptedModel([ModelStep(output=calls), ModelStep(output=[final])])
            from grantfence.agents_sdk_adapter import GrantFenceRunContext
            from grantfence.sdk import GrantFenceClient

            agent = Agent[GrantFenceRunContext](
                name="GrantFence parallel test",
                instructions="Use tools.",
                tools=create_function_tools(GrantFenceClient(endpoint, token), [descriptor]),
                model=model,
            )
            result = await Runner.run(
                agent,
                "write both",
                context=GrantFenceRunContext("parallel-task", {
                    "oa-parallel-call-0": "parallel-step-0",
                    "oa-parallel-call-1": "parallel-step-1",
                }),
                run_config=RunConfig(
                    tracing_disabled=True,
                    tool_execution=ToolExecutionConfig(max_function_tool_concurrency=2),
                ),
            )
            model.assert_complete()
            outputs = [
                json.loads(item.output)
                for item in result.new_items
                if getattr(item, "type", "") == "tool_call_output_item"
            ]
            assert len(outputs) == 2
            assert {item.call_id for item in result.new_items
                    if getattr(item, "type", "") == "tool_call_output_item"} == {
                "oa-parallel-call-0", "oa-parallel-call-1"}
            assert all(row["status"] == "succeeded" for row in outputs)
            assert {row["value"]["effect"]["document_id"] for row in outputs} == {
                "oa-parallel-0",
                "oa-parallel-1",
            }

        async def exercise():
            nonlocal broker
            args = {"document_id": "oa-before", "content": "offline"}
            output = json.loads(await run(grant["agent_token"], args, "oa-call-1", "logical-oa-1"))
            assert output["status"] == "succeeded"
            assert store.status(operator)["effects"] == 1

            # A reused model call ID is distinct when the trusted host step changes.
            second_step = json.loads(await run(
                grant["agent_token"], args, "oa-call-1", "logical-oa-step-2"))
            assert second_step["status"] == "succeeded"
            assert store.status(operator)["effects"] == 2

            # A different model call ID mapped to the original trusted step is a replay.
            replay = json.loads(await run(
                grant["agent_token"], args, "oa-call-replay", "logical-oa-1"))
            assert replay["status"] == "succeeded"
            assert replay["value"]["effect"]["document_id"] == "oa-before"
            assert store.status(operator)["effects"] == 2

            changed = json.loads(await run(
                grant["agent_token"], {"document_id": "oa-changed", "content": "offline"},
                "oa-call-conflict", "logical-oa-1"))
            assert changed["code"] == "IDEMPOTENCY_CONFLICT"
            assert store.status(operator)["effects"] == 2

            child_output = json.loads(
                await run(
                    child["agent_token"],
                    {"document_id": "oa-child", "content": "narrow delegated scope"},
                    "oa-child-call",
                    "logical-child",
                )
            )
            assert child_output["status"] == "succeeded"
            assert store.status(operator)["effects"] == 3

            store.revoke(operator, grant["grant_id"], "openai_agents_test")
            broker.terminate()
            broker.wait(timeout=4)
            outage = json.loads(await run(grant["agent_token"],
                {"document_id": "oa-outage", "content": "must not fall back"},
                "oa-outage-call", "logical-outage"))
            assert outage["status"] == "unknown"
            assert store.status(operator)["effects"] == 3
            broker = subprocess.Popen(
                [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir),
                 "--port", str(port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                        break
                except OSError:
                    if broker.poll() is not None:
                        raise AssertionError("Broker restart exited before readiness")
                    time.sleep(0.02)
            else:
                raise AssertionError("Broker restart did not become ready")
            denied = json.loads(
                await run(
                    grant["agent_token"],
                    {"document_id": "oa-after", "content": "blocked"},
                    "oa-call-2",
                    "logical-oa-2",
                )
            )
            assert denied["code"] == "AUTHORITY_REVOKED"
            assert store.status(operator)["effects"] == 3
            child_denied = json.loads(
                await run(
                    child["agent_token"],
                    {"document_id": "oa-child-after", "content": "blocked by parent revoke"},
                    "oa-child-call-2",
                    "logical-child-2",
                )
            )
            assert child_denied["code"] in {"AUTHORITY_REVOKED", "AUTHORITY_DENIED"}
            assert store.status(operator)["effects"] == 3

            independent = json.loads(
                await run(
                    sibling["agent_token"],
                    {"document_id": "oa-sibling", "content": "still allowed"},
                    "oa-call-1",
                    "logical-oa-1",
                )
            )
            assert independent["status"] == "succeeded"
            assert store.status(operator)["effects"] == 4
            await run_parallel(sibling["agent_token"])
            assert store.status(operator)["effects"] == 6

        asyncio.run(exercise())
    finally:
        broker.terminate()
        broker.wait(timeout=4)


def test_agents_runner_timeout_and_cancel_after_local_commit_reconcile_without_replay(
    tmp_path, monkeypatch
):
    import threading
    import urllib.request
    import grantfence.sdk as sdk_module
    from agents import Agent, RunConfig, Runner
    from agents.testing import ModelStep, ScriptedModel
    from openai.types.responses import (
        ResponseFunctionToolCall,
        ResponseOutputMessage,
        ResponseOutputText,
    )

    state_dir = tmp_path / "broker"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    (state_dir / "operator.token").chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "agents-faults")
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
    committed, release, worker_done = threading.Event(), threading.Event(), threading.Event()
    hold = {"enabled": True}
    real_request = sdk_module._request

    def delayed_response(*args, **kwargs):
        result = real_request(*args, **kwargs)
        body = kwargs.get("body") or {}
        if (
            hold["enabled"]
            and len(args) > 1
            and args[1] == "/v1/agent/operations"
            and body.get("arguments", {}).get("document_id") in {"oa-timeout", "oa-cancel"}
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

        descriptor = {
            "tool_id": TOOL_ID,
            "descriptor": {
                "name": "write_document",
                "description": "fault fixture",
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

        def build(document_id: str, call_id: str, namespace: str):
            from grantfence.agents_sdk_adapter import GrantFenceRunContext, create_function_tools
            from grantfence.sdk import GrantFenceClient

            function_call = ResponseFunctionToolCall(
                type="function_call",
                name="write_document",
                arguments=json.dumps({"document_id": document_id, "content": "offline fault"}),
                call_id=call_id,
                status="completed",
            )
            final = ResponseOutputMessage(
                type="message",
                id=f"msg-{call_id}",
                role="assistant",
                status="completed",
                content=[
                    ResponseOutputText(type="output_text", text="done", annotations=[], logprobs=[])
                ],
            )
            model = ScriptedModel([ModelStep(output=[function_call]), ModelStep(output=[final])])
            agent = Agent[GrantFenceRunContext](
                name="fault test",
                instructions="Use tool",
                tools=create_function_tools(
                    GrantFenceClient(endpoint, grant["agent_token"], timeout=0.15), [descriptor]
                ),
                model=model,
            )
            return agent, GrantFenceRunContext(namespace, {call_id: namespace}), model

        async def invoke(document_id, call_id, namespace):
            agent, context, model = build(document_id, call_id, namespace)
            result = await Runner.run(
                agent,
                "do approved fixture action",
                context=context,
                run_config=RunConfig(tracing_disabled=True),
            )
            model.assert_complete()
            output = next(
                item.output
                for item in result.new_items
                if getattr(item, "type", "") == "tool_call_output_item"
            )
            return json.loads(output)

        async def exercise():
            nonlocal broker
            first_task = asyncio.create_task(invoke("oa-timeout", "oa-timeout-call", "oa-task-1"))
            first = await first_task
            assert first["status"] == "unknown"
            assert await asyncio.to_thread(committed.wait, 1)
            assert store.status(operator)["effects"] == 1
            broker.terminate()
            broker.wait(timeout=4)
            release.set()
            assert await asyncio.to_thread(worker_done.wait, 1)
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
                        raise AssertionError("Broker failed restart after response loss")
                    time.sleep(0.02)
            else:
                raise AssertionError("Broker restart did not become ready")
            hold["enabled"] = False
            replay = await invoke("oa-timeout", "oa-timeout-call", "oa-task-1")
            assert replay["status"] == "succeeded" and store.status(operator)["effects"] == 1

            committed.clear()
            release.clear()
            worker_done.clear()
            hold["enabled"] = True
            cancel_task = asyncio.create_task(invoke("oa-cancel", "oa-cancel-call", "oa-task-2"))
            assert await asyncio.to_thread(committed.wait, 2)
            cancel_task.cancel()
            try:
                await cancel_task
            except asyncio.CancelledError:
                pass
            release.set()
            assert await asyncio.to_thread(worker_done.wait, 1)
            assert store.status(operator)["effects"] == 2
            hold["enabled"] = False
            reconciled = await invoke("oa-cancel", "oa-cancel-call", "oa-task-2")
            assert reconciled["status"] == "succeeded"
            assert store.status(operator)["effects"] == 2

        asyncio.run(exercise())
    finally:
        release.set()
        broker.terminate()
        broker.wait(timeout=4)
