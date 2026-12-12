# LangChain integration (tested subset)

The optional `langchain` extra pins LangChain 1.6.0. GrantFence uses its public `create_agent` and
`AgentMiddleware.awrap_tool_call` APIs. The framework-neutral async client lives in
`grantfence.sdk`; the adapter turns an operator-supplied descriptor into a LangChain schema and sends
tool calls to the existing authenticated Broker API. It does not contain policy or an operator
credential.

The tested profile uses a transactional local tool (`demo.document.write`). The provided local
handler is intentionally a sentinel that raises if invoked. GrantFence middleware intercepts every
tool call, checks the exact configured tool name, and returns a ToolMessage carrying the original
tool-call ID. Unknown names are denied; there is no call-through fallback. The SDK distinguishes
`succeeded`, `denied`, and `unknown`. It does not retry after timeout. `unknown` means the local
HTTP worker may still finish; it is not evidence that work was cancelled.

## Minimal wiring

```python
from grantfence.langchain_adapter import broker_tools
from grantfence.sdk import GrantFenceClient
from langchain.agents import create_agent

client = GrantFenceClient("http://127.0.0.1:8765", enrolled_agent_token)
tools, grantfence_middleware = broker_tools(
    client, approved_descriptors,
    logical_operation_namespace="stable-host-owned-invocation-id",
)
agent = create_agent(model, tools=tools, middleware=[grantfence_middleware])
result = await agent.ainvoke({"messages": [{"role": "user", "content": "..."}]})
```

Supply the enrolled agent token from the trusted application context, in memory only. Do not put
it in prompts, tool arguments, model context, checkpoints, or traces. Operator enrollment and
revocation remain separate operations (`grantfence run create` and `grantfence revoke`). The adapter does
not create grants or elevate scopes. For a local operation, the approved route identifier and
arguments must match the Broker's registered tool schema.

## Executed offline example

`tests/test_langchain_adapter.py` starts an isolated local Broker and uses LangChain's actual
`create_agent` loop with a deterministic fake chat model. It observes one successful effect,
preserves the framework tool-call ID, revokes the grant, observes `AUTHORITY_REVOKED`, then
executes a separate agent with an independent grant. The local sentinel function is present in
the agent's tool registry and would raise if the middleware delegated to it. No model provider,
API key, network service, or user configuration is involved.

Reproduce with:

```bash
uv run --extra dev --extra langchain pytest -q tests/test_langchain_adapter.py
```

## Scope and limits

This tested adapter covers async `create_agent` tool calls routed to the existing local
transactional sink. It is not a generic wrapper for all framework tools and does not control
Python code, shell, direct HTTP, hosted tools, middleware bypasses, or another process using the
same OS account. The MCP route bridge, direct LangGraph integration, and OpenAI Agents SDK integration are tested separately in selected scenarios; see [adapter matrix](adapters.md). Framework timeout/cancellation ambiguity is not exhaustively exercised in this adapter. Do not use this
adapter with a tool set containing unprotected effects unless those paths are independently
controlled.
