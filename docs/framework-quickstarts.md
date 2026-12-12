# Framework Quick Starts (tested local subsets)

All examples use the framework-neutral client and an already-created exact-scope agent grant.
The agent token must come from trusted application state, never model output. Supply a host-owned
stable logical operation ID per logical action. Do not automatically retry an unknown result.

Install one optional framework from the repository checkout:

```sh
uv sync --locked --python 3.12.14 --managed-python --extra dev --extra langchain
# or replace --extra langchain with --extra langgraph or --extra agents
```

The examples assume a local Broker at `http://127.0.0.1:8765`, a route already registered by the
operator, and a host-provided token. They illustrate the adapter call boundary; insert them into
your trusted application bootstrap and do not expose the token to model-visible state.

## Framework-neutral Python SDK

```python
from grantfence.sdk import GrantFenceClient

client = GrantFenceClient("http://127.0.0.1:8765", enrolled_agent_token)
outcome = await client.call_local(
    "demo.document.write",
    {"document_id": "quickstart", "content": "controlled"},
    operation_id="host-run-01/document-write-01",
)
if outcome.status == "unknown":
    # Reconcile the same operation; do not mint a new ID and resend blindly.
    ...
```

## LangChain

```python
from grantfence.langchain_adapter import broker_tools
from grantfence.sdk import GrantFenceClient
from langchain.agents import create_agent

client = GrantFenceClient("http://127.0.0.1:8765", enrolled_agent_token)
tools, middleware = broker_tools(
    client,
    [{"tool_id": "demo.document.write", "descriptor": approved_descriptor}],
    logical_operation_namespace="host-run-01",
)
agent = create_agent(existing_model, tools=tools, middleware=[middleware])
result = await agent.ainvoke({"messages": [{"role": "user", "content": "..."}]})
```

The handler is a deny-on-bypass sentinel. Only explicitly registered tool calls are intercepted.
`existing_model` is supplied by the application; no provider or API key is required to run GrantFence's
offline test profile (`uv run --extra dev --extra langchain pytest -q tests/test_langchain_adapter.py`).

## LangGraph `StateGraph` and `ToolNode`

```python
from grantfence.adapters import GrantFenceOperationContext
from grantfence.langgraph_adapter import create_tool_node
from grantfence.sdk import GrantFenceClient
from langgraph.graph import END, START, StateGraph

node = create_tool_node(
    GrantFenceClient("http://127.0.0.1:8765", enrolled_agent_token),
    [{"tool_id": "demo.document.write", "descriptor": approved_descriptor}],
    logical_operation_namespace="host-run-01",
)
builder = StateGraph(State, context_schema=GrantFenceOperationContext)
builder.add_node("agent", existing_agent_node)
builder.add_node("tools", node)
builder.add_edge(START, "agent")
builder.add_conditional_edges("agent", route_tool_calls_or_end)
builder.add_edge("tools", "agent")
graph = builder.compile(checkpointer=your_checkpointer)
result = await graph.ainvoke(input_state, context=GrantFenceOperationContext({"tool-call-id": "step-01"}))
```

Bind a renewed authority context on each resume. Checkpoints must not contain credentials. The
tested local profile covers selected ToolNode, revoke/resume, replay and in-memory checkpoint cases;
it does not certify arbitrary checkpoint backends. Run `uv run --extra dev --extra langgraph pytest
-q tests/test_langgraph_adapter.py`.

## OpenAI Agents SDK (offline model)

```python
from agents import Agent, Runner, RunConfig
from grantfence.agents_sdk_adapter import GrantFenceRunContext, create_function_tools
from grantfence.sdk import GrantFenceClient

tools = create_function_tools(
    GrantFenceClient("http://127.0.0.1:8765", enrolled_agent_token),
    [{"tool_id": "demo.document.write", "descriptor": approved_descriptor}],
)
agent = Agent[GrantFenceRunContext](name="controlled", instructions="Use the registered tool.",
                               tools=tools, model=offline_scripted_model)
result = await Runner.run(agent, "run the fixture action",
                          context=GrantFenceRunContext("host-run-01", {"tool-call-id": "step-01"}),
                          run_config=RunConfig(tracing_disabled=True))
```

Use a deterministic `ScriptedModel` to reproduce the offline integration test; no external model
API is needed. See `tests/test_agents_sdk_adapter.py`. Hosted tools, native handoffs and direct
shell/network calls are not mediated by this adapter.
