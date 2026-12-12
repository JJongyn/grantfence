from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Annotated, Any, TypedDict

import pytest

pytest.importorskip("langgraph")

from langchain_core.messages import AIMessage, AnyMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from grantfence.langgraph_adapter import create_tool_node
from grantfence.adapters import GrantFenceOperationContext
from grantfence.sdk import GrantFenceClient
from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


class State(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _request(
    endpoint: str, route: str, token: str | None = None, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    if data:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(endpoint + route, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read())


def test_direct_langgraph_toolnode_revoke_interrupt_replay_and_context_isolation(tmp_path):
    StateGraph  # force actual public StateGraph API import for this integration test
    state_dir = tmp_path / "broker"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    (state_dir / "operator.token").chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "langgraph-primary")
    grant = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    sibling_principal = store.enroll_agent(operator, "langgraph-independent")
    sibling = store.create_run(operator, sibling_principal, [TOOL_ID], time.time() + 600)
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
            "description": "Local transactional fixture write",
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
                _request(endpoint, "/healthz")
                break
            except Exception:
                time.sleep(0.02)
        else:
            raise AssertionError("broker failed to start")

        def graph_for(
            token: str,
            namespace: str,
            call_id: str,
            doc_id: str,
            *,
            checkpointer: Any = None,
            interrupt: bool = False,
        ):
            client = GrantFenceClient(endpoint, token)
            node = create_tool_node(client, [descriptor], logical_operation_namespace=namespace)

            def model(state: State) -> dict[str, list[AnyMessage]]:
                last = state["messages"][-1]
                if getattr(last, "type", "") == "tool":
                    return {"messages": [AIMessage(content="finished")]}
                return {
                    "messages": [
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "write_document",
                                    "args": {"document_id": doc_id, "content": "graph fixture"},
                                    "id": call_id,
                                    "type": "tool_call",
                                }
                            ],
                        )
                    ]
                }

            builder = StateGraph(State, context_schema=GrantFenceOperationContext)
            builder.add_node("agent", model)
            builder.add_node("tools", node)
            builder.add_edge(START, "agent")
            builder.add_conditional_edges(
                "agent",
                lambda s: "tools" if getattr(s["messages"][-1], "tool_calls", None) else END,
            )
            builder.add_edge("tools", "agent")
            return builder.compile(
                checkpointer=checkpointer, interrupt_before=["tools"] if interrupt else None
            )

        async def exercise():
            nonlocal broker
            allowed_graph = graph_for(
                grant["agent_token"], "logical-job-before", "lg-before", "lg-before"
            )
            allowed = await allowed_graph.ainvoke(
                {"messages": [{"role": "user", "content": "go"}]},
                context=GrantFenceOperationContext({"lg-before": "graph-step-1"}))
            before_message = next(
                m for m in allowed["messages"] if getattr(m, "tool_call_id", None) == "lg-before"
            )
            assert before_message.status == "success"
            assert json.loads(before_message.content)["status"] == "succeeded"
            assert store.status(operator)["effects"] == 1

            # Re-execute the same trusted logical call from a separate graph invocation; Broker
            # returns the prior committed result without a second effect.
            replay = await allowed_graph.ainvoke(
                {"messages": [{"role": "user", "content": "retry"}]},
                context=GrantFenceOperationContext({"lg-before": "graph-step-1"}),
            )
            assert store.status(operator)["effects"] == 1
            replay_message = next(
                m for m in replay["messages"] if getattr(m, "tool_call_id", None) == "lg-before"
            )
            assert replay_message.status == "success"

            # Reuse the same model correlation ID for a distinct trusted host step.
            distinct_step = await allowed_graph.ainvoke(
                {"messages": [{"role": "user", "content": "another approved step"}]},
                context=GrantFenceOperationContext({"lg-before": "graph-step-2"}),
            )
            distinct_message = next(
                m for m in distinct_step["messages"]
                if getattr(m, "tool_call_id", None) == "lg-before"
            )
            assert distinct_message.status == "success"
            assert store.status(operator)["effects"] == 2

            # A new model call ID mapped to the old host step replays without another effect.
            replay_graph = graph_for(
                grant["agent_token"], "logical-job-before", "lg-replay", "lg-before"
            )
            replay_new_id = await replay_graph.ainvoke(
                {"messages": [{"role": "user", "content": "retry with new model ID"}]},
                context=GrantFenceOperationContext({"lg-replay": "graph-step-1"}),
            )
            mapped_message = next(
                m for m in replay_new_id["messages"]
                if getattr(m, "tool_call_id", None) == "lg-replay"
            )
            assert mapped_message.status == "success"
            assert store.status(operator)["effects"] == 2

            # Same stable logical key with altered payload conflicts and has no effect.
            changed_graph = graph_for(
                grant["agent_token"], "logical-job-before", "lg-before", "lg-payload-changed"
            )
            conflict = await changed_graph.ainvoke(
                {"messages": [{"role": "user", "content": "retry changed"}]},
                context=GrantFenceOperationContext({"lg-before": "graph-step-1"}),
            )
            conflict_message = next(
                m for m in conflict["messages"] if getattr(m, "tool_call_id", None) == "lg-before"
            )
            assert conflict_message.status == "error"
            assert json.loads(conflict_message.content)["code"] == "IDEMPOTENCY_CONFLICT"
            assert store.status(operator)["effects"] == 2

            memory = InMemorySaver()
            paused_graph = graph_for(
                grant["agent_token"],
                "logical-job-paused",
                "lg-paused",
                "lg-paused",
                checkpointer=memory,
                interrupt=True,
            )
            paused_config = {"configurable": {"thread_id": "pause-resume"}}
            pause = await paused_graph.ainvoke(
                {"messages": [{"role": "user", "content": "pause before tool"}]}, paused_config,
                context=GrantFenceOperationContext({"lg-paused": "graph-paused-step"}),
            )
            assert pause["messages"][-1].tool_calls
            assert store.status(operator)["effects"] == 2
            saved = memory.get_tuple(paused_config)
            serialized = json.dumps(saved.checkpoint, default=str)
            assert grant["agent_token"] not in serialized
            store.revoke(operator, grant["grant_id"], "langgraph_resume_test")
            resumed = await paused_graph.ainvoke(
                None, paused_config,
                context=GrantFenceOperationContext({"lg-paused": "graph-paused-step"}))
            resumed_message = next(
                m for m in resumed["messages"] if getattr(m, "tool_call_id", None) == "lg-paused"
            )
            assert resumed_message.status == "error"
            assert json.loads(resumed_message.content)["code"] == "AUTHORITY_REVOKED"
            assert store.status(operator)["effects"] == 2

            revoked_graph = graph_for(
                grant["agent_token"], "logical-new-after-revoke", "lg-new", "lg-new"
            )
            broker.terminate()
            broker.wait(timeout=4)
            unavailable = await revoked_graph.ainvoke(
                {"messages": [{"role": "user", "content": "broker offline"}]},
                context=GrantFenceOperationContext({"lg-new": "graph-offline-step"}),
            )
            unavailable_message = next(
                m for m in unavailable["messages"] if getattr(m, "tool_call_id", None) == "lg-new"
            )
            assert unavailable_message.status == "error"
            assert json.loads(unavailable_message.content)["status"] == "unknown"
            assert store.status(operator)["effects"] == 2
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
                        raise AssertionError("Broker failed to restart against same state")
                    time.sleep(0.02)
            else:
                raise AssertionError("Broker restart did not become ready")

            denied = await revoked_graph.ainvoke(
                {"messages": [{"role": "user", "content": "new call"}]},
                context=GrantFenceOperationContext({"lg-new": "graph-new-step"}),
            )
            denied_message = next(
                m for m in denied["messages"] if getattr(m, "tool_call_id", None) == "lg-new"
            )
            assert json.loads(denied_message.content)["code"] == "AUTHORITY_REVOKED"
            assert store.status(operator)["effects"] == 2

            sibling_graph = graph_for(
                sibling["agent_token"], "sibling-logical-job", "lg-sibling", "lg-sibling"
            )
            sibling_result = await sibling_graph.ainvoke(
                {"messages": [{"role": "user", "content": "independent"}]},
                context=GrantFenceOperationContext({"lg-sibling": "sibling-step"}),
            )
            sibling_message = next(
                m
                for m in sibling_result["messages"]
                if getattr(m, "tool_call_id", None) == "lg-sibling"
            )
            assert sibling_message.status == "success"
            assert store.status(operator)["effects"] == 3

            forged_graph = graph_for("forged-agent-token", "forged-context", "lg-forged", "forged")
            forged = await forged_graph.ainvoke(
                {"messages": [{"role": "user", "content": "forged"}]},
                context=GrantFenceOperationContext({"lg-forged": "forged-step"}),
            )
            forged_message = next(
                m for m in forged["messages"] if getattr(m, "tool_call_id", None) == "lg-forged"
            )
            assert forged_message.status == "error"
            assert json.loads(forged_message.content)["code"] in {
                "AUTHENTICATION_FAILED",
                "AUTHORITY_DENIED",
            }
            assert store.status(operator)["effects"] == 3

        asyncio.run(exercise())
    finally:
        broker.terminate()
        broker.wait(timeout=4)


def test_langgraph_toolnode_timeout_and_cancel_after_commit_remain_unknown_and_replay_safe(
    tmp_path, monkeypatch
):
    import threading
    import urllib.request
    import grantfence.sdk as sdk_module
    from langchain_core.messages import AIMessage

    state_dir = tmp_path / "broker"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    (state_dir / "operator.token").write_text(operator + "\n")
    (state_dir / "operator.token").chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "langgraph-faults")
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
            and body.get("arguments", {}).get("document_id") in {"lg-timeout", "lg-cancel"}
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

        def graph(document_id: str, call_id: str, namespace: str):
            client = GrantFenceClient(endpoint, grant["agent_token"], timeout=0.15)
            node = create_tool_node(client, [descriptor], logical_operation_namespace=namespace)

            def model(state: State):
                last = state["messages"][-1]
                if getattr(last, "type", "") == "tool":
                    return {"messages": [AIMessage(content="done")]}
                return {
                    "messages": [
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "write_document",
                                    "args": {
                                        "document_id": document_id,
                                        "content": "offline fault",
                                    },
                                    "id": call_id,
                                    "type": "tool_call",
                                }
                            ],
                        )
                    ]
                }

            builder = StateGraph(State, context_schema=GrantFenceOperationContext)
            builder.add_node("agent", model)
            builder.add_node("tools", node)
            builder.add_edge(START, "agent")
            builder.add_conditional_edges(
                "agent",
                lambda s: "tools" if getattr(s["messages"][-1], "tool_calls", None) else END,
            )
            builder.add_edge("tools", "agent")
            return builder.compile()

        async def invoke(document_id, call_id, namespace):
            result = await graph(document_id, call_id, namespace).ainvoke(
                {"messages": [{"role": "user", "content": "run"}]},
                context=GrantFenceOperationContext({call_id: namespace}),
            )
            message = next(
                m for m in result["messages"] if getattr(m, "tool_call_id", None) == call_id
            )
            return json.loads(message.content)

        async def exercise():
            nonlocal broker
            first = await invoke("lg-timeout", "lg-timeout-call", "lg-task-1")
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
                        raise AssertionError("Broker failed restart after committed response loss")
                    time.sleep(0.02)
            else:
                raise AssertionError("Broker restart did not become ready")
            hold["enabled"] = False
            replay = await invoke("lg-timeout", "lg-timeout-call", "lg-task-1")
            assert replay["status"] == "succeeded" and store.status(operator)["effects"] == 1

            committed.clear()
            release.clear()
            worker_done.clear()
            hold["enabled"] = True
            task = asyncio.create_task(invoke("lg-cancel", "lg-cancel-call", "lg-task-2"))
            assert await asyncio.to_thread(committed.wait, 2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            release.set()
            assert await asyncio.to_thread(worker_done.wait, 1)
            assert store.status(operator)["effects"] == 2
            hold["enabled"] = False
            reconciled = await invoke("lg-cancel", "lg-cancel-call", "lg-task-2")
            assert reconciled["status"] == "succeeded" and store.status(operator)["effects"] == 2

        asyncio.run(exercise())
    finally:
        release.set()
        broker.terminate()
        broker.wait(timeout=4)
