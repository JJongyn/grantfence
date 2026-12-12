"""Clean-wheel offline LangChain/Broker integration proof; no model API is used."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from grantfence.langchain_adapter import broker_tools
from grantfence.sdk import GrantFenceClient
from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage


class DeterministicToolCallModel(FakeMessagesListChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any):
        return self


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_agent(endpoint: str, grant: dict[str, Any], descriptor: dict[str, Any],
               call_id: str, doc_id: str):
    client = GrantFenceClient(endpoint, grant["agent_token"])
    tools, middleware = broker_tools(client, [descriptor],
        logical_operation_namespace=f"clean-demo-{call_id}")
    model = DeterministicToolCallModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "write_document",
            "args": {"document_id": doc_id, "content": "offline quickstart"},
            "id": call_id, "type": "tool_call"}]), AIMessage(content="complete")])
    # The host (not the model) supplies the stable logical ID for each model call.
    return create_agent(model, tools=tools, middleware=[middleware])


def invoke(agent: Any, call_id: str, logical_id: str) -> dict[str, Any]:
    return asyncio.run(agent.ainvoke(
        {"messages": [{"role": "user", "content": "write once"}]},
        context={"grantfence_logical_operations": {call_id: logical_id}},
    ))


def tool_message(result: dict[str, Any], call_id: str) -> dict[str, Any]:
    msg = next(message for message in result["messages"]
               if getattr(message, "tool_call_id", None) == call_id)
    return {"tool_call_id": msg.tool_call_id, "status": msg.status,
            "content": json.loads(msg.content)}


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="grantfence-m4-langchain-"))
    state = root / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    token_file = state / "operator.token"
    token_file.write_text(operator + "\n")
    token_file.chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    primary_id = store.enroll_agent(operator, "langchain-primary")
    primary = store.create_run(operator, primary_id, [TOOL_ID], time.time() + 600)
    independent_id = store.enroll_agent(operator, "langchain-independent")
    independent = store.create_run(operator, independent_id, [TOOL_ID], time.time() + 600)
    descriptor = {"tool_id": TOOL_ID, "descriptor": {"name": "write_document",
        "description": "Write a local test document.", "inputSchema": {
            "type": "object", "properties": {"document_id": {"type": "string"},
            "content": {"type": "string"}}, "required": ["document_id", "content"],
            "additionalProperties": False}}}
    port = free_port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(port)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        for _ in range(100):
            if broker.poll() is not None:
                raise RuntimeError("Broker exited before ready")
            try:
                import urllib.request
                with urllib.request.urlopen(endpoint + "/healthz", timeout=0.5):
                    break
            except Exception:
                time.sleep(0.03)
        else:
            raise RuntimeError("Broker did not become ready")
        before_id = "lc-clean-before"
        before = tool_message(invoke(make_agent(endpoint, primary, descriptor,
                                    before_id, "clean-before"), before_id, "operation-before"), before_id)
        receipt = store.revoke(operator, primary["grant_id"], "m4_clean_demo")
        after_id = "lc-clean-after"
        after = tool_message(invoke(make_agent(endpoint, primary, descriptor,
                                   after_id, "clean-after"), after_id, "operation-after"), after_id)
        sibling_id = "lc-clean-independent"
        sibling = tool_message(invoke(make_agent(endpoint, independent, descriptor,
                                     sibling_id, "clean-independent"), sibling_id,
                                     "operation-independent"), sibling_id)
        output = {"scenario": "clean wheel LangChain actual create_agent offline integration",
            "langchain": "1.6.0", "broker_sink": "same-database transactional local sink",
            "before_revoke": before, "after_revoke": after, "independent": sibling,
            "receipt_outcome": receipt["outcome"], "state_dir": str(state),
            "secrets_recorded": False, "model_api_calls": 0}
        print(json.dumps(output, sort_keys=True, indent=2))
        if (before["status"] != "success" or after["content"].get("code") != "AUTHORITY_REVOKED"
                or sibling["status"] != "success"):
            raise SystemExit(1)
    finally:
        broker.terminate()
        broker.wait(timeout=4)


if __name__ == "__main__":
    main()
