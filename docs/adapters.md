# Framework adapters

Every adapter calls the existing GrantFence Broker through the framework-neutral `GrantFenceClient`. An
adapter performs no authorization decision and never falls back to the protected local handler.
Logical operation IDs must be created by trusted host code and remain stable for a logical step;
unknown outcomes are not automatically retried.

## Capability contract

`grantfence.adapters.AdapterManifest` distinguishes declared capabilities from the subset exercised in
tests. It is a versioned report, not a security certification. Adapter route lists are explicit and
grant-scoped. Do not put credentials in prompts, model context, traces, or checkpoints.

| Integration | Tested runtime | Evidence scope | Known exclusions |
|---|---|---|---|
| Python SDK | async local HTTP client | local transactional SQLite sink | shell, direct Python/network, external sink closure |
| LangChain | 1.6.0 `create_agent` and async middleware | local sink; separate real MCP-proxy bridge | hosted/unregistered tools, framework timeout/cancel adversarial matrix incomplete |
| LangGraph | 1.3.2 `StateGraph`, `ToolNode`, `InMemorySaver` | local sink, revoke before resume, replay dedupe, independent grant | non-cooperative external timeout/effect, persistent checkpoint backend |
| OpenAI Agents SDK | 0.27.0 `Runner`, `FunctionTool`, `ScriptedModel` | offline local sink, parallel tools, parent revoke and independent grant | hosted tools, native handoffs, external timeout/cancel matrix |

Install only the integration you use, for example `uv sync --locked --python 3.12.14 --managed-python --extra dev --extra langgraph --extra mcp`.
The optional extras are pinned. Frameworks are not required by core GrantFence. See the corresponding
`docs/langchain.md`, `examples/`, and `tests/test_*_adapter.py` for executable evidence.

All nonlocal routes are dispatch-controlled. A Broker denial blocks new reservations after the
revocation cutoff; it does not establish that an already reserved upstream task stopped. Such work
remains UNKNOWN until a separately trusted sink terminal/fencing contract provides evidence.
