"""Direct LangGraph StateGraph/ToolNode adapter (optional extra)."""

from __future__ import annotations

from typing import Any

from grantfence.adapters import AdapterManifest, resolve_logical_operation_id
from grantfence.sdk import GrantFenceClient


def create_tool_node(client: GrantFenceClient, descriptors: list[dict[str, Any]], *,
                     logical_operation_namespace: str):
    """Build public LangGraph ToolNode with fail-closed async Broker interception."""
    if not logical_operation_namespace:
        raise ValueError("A trusted logical_operation_namespace is required.")
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import StructuredTool
    from pydantic import Field, create_model
    from langgraph.prebuilt import ToolNode

    routes: dict[str, str] = {}
    tools = []
    types = {"string": str, "integer": int, "number": float, "boolean": bool,
             "object": dict, "array": list}
    for row in descriptors:
        desc, route_id = row["descriptor"], row["tool_id"]
        name = desc["name"]
        if name in routes:
            raise ValueError("Duplicate protected tool names are not permitted.")
        routes[name] = route_id
        schema = desc.get("inputSchema", {})
        required = set(schema.get("required", []))
        fields = {key: (types.get(item.get("type"), Any),
                        Field(...) if key in required else None)
                  for key, item in schema.get("properties", {}).items()}
        args_model = create_model(f"GrantFenceGraph_{name}_Args", **fields)

        def forbidden(**_kwargs: Any) -> str:
            raise RuntimeError("Protected tool bypassed the GrantFence ToolNode interceptor.")

        tools.append(StructuredTool.from_function(forbidden, name=name,
            description=desc.get("description", "Broker-protected GrantFence tool."),
            args_schema=args_model))

    async def intercept(request: Any, _handler: Any) -> ToolMessage:
        call = request.tool_call
        call_id = call.get("id", "")
        name = call.get("name", "")
        route_id = routes.get(name)
        if not route_id:
            return ToolMessage(content='{"status":"denied","code":"TOOL_NOT_REGISTERED"}',
                               tool_call_id=call_id or "missing", name=name, status="error")
        if not call_id:
            return ToolMessage(content='{"status":"denied","code":"MISSING_TOOL_CALL_ID"}',
                               tool_call_id="missing", name=name, status="error")
        logical_id = resolve_logical_operation_id(request.runtime.context, call_id)
        if logical_id is None:
            return ToolMessage(content='{"status":"denied","code":"MISSING_TRUSTED_OPERATION_ID"}',
                               tool_call_id=call_id, name=name, status="error")
        outcome = await client.call_local(route_id, call.get("args", {}),
            operation_id=f"langgraph/v1/{logical_operation_namespace}/{logical_id}")
        return ToolMessage(content=client.encode(outcome), tool_call_id=call_id, name=name,
                           status="success" if outcome.status == "succeeded" else "error")

    return ToolNode(tools, awrap_tool_call=intercept)


class LangGraphAdapter:
    def __init__(self, *, logical_operation_namespace: str):
        self.logical_operation_namespace = logical_operation_namespace

    def manifest(self) -> AdapterManifest:
        return AdapterManifest(1, "grantfence.langgraph", "1", "LangGraph", "1.3.2",
            ("async",), ("local_transactional",), "registered ToolNode calls intercepted",
            False, True, True, False, "application checkpoint supported; authority rebound per call",
            True, "same_database_local_sink_only",
            ("unregistered tools", "hosted tools", "direct Python/shell/network"), "tested",
            ("StateGraph ToolNode interception", "InMemorySaver resume"),
            ("permitted local call", "revoke denial", "interrupt/revoke/resume",
             "completed replay dedupe", "payload conflict", "independent grant", "forged token deny"))

    def bind(self, client: GrantFenceClient, routes: list[dict[str, Any]]):
        return create_tool_node(client, routes,
            logical_operation_namespace=self.logical_operation_namespace)
