"""LangChain 1.x tool mediation; protected tool bodies never execute locally."""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from pydantic import Field, create_model

from grantfence.adapters import AdapterManifest, resolve_logical_operation_id
from grantfence.sdk import GrantFenceClient


def _python_type(schema: dict[str, Any]) -> type:
    return {"string": str, "integer": int, "number": float, "boolean": bool,
            "object": dict, "array": list}.get(schema.get("type"), Any)


def broker_tools(client: GrantFenceClient, descriptors: list[dict[str, Any]], *,
                 logical_operation_namespace: str) -> tuple[list[StructuredTool], "GrantFenceMiddleware"]:
    """Create visible LangChain schemas and a fail-closed middleware for exact route IDs."""
    if not isinstance(logical_operation_namespace, str) or not logical_operation_namespace.strip():
        raise ValueError("A trusted logical_operation_namespace is required.")
    routes: dict[str, str] = {}
    tools: list[StructuredTool] = []
    for row in descriptors:
        route_id, descriptor = row["tool_id"], row["descriptor"]
        name = descriptor["name"]
        if name in routes:
            raise ValueError("Duplicate LangChain tool names are not permitted.")
        routes[name] = route_id
        input_schema = descriptor.get("inputSchema", {})
        props = input_schema.get("properties", {})
        required = set(input_schema.get("required", []))
        fields: dict[str, tuple[type, Any]] = {}
        for key, spec in props.items():
            if key not in required:
                fields[key] = (_python_type(spec), None)
            else:
                fields[key] = (_python_type(spec), Field(...))
        model = create_model(f"GrantFence_{name}_Arguments", **fields)

        def blocked_local_handler(**_kwargs: Any) -> str:
            raise RuntimeError("Protected tool reached the local handler; mediation failed.")

        tools.append(StructuredTool.from_function(
            blocked_local_handler, name=name,
            description=descriptor.get("description", "Broker-protected GrantFence tool."),
            args_schema=model))
    return tools, GrantFenceMiddleware(client, routes, logical_operation_namespace)


class GrantFenceMiddleware(AgentMiddleware):
    """Async tool-call interceptor with no retry or local fallback."""

    def __init__(self, client: GrantFenceClient, routes: dict[str, str],
                 logical_operation_namespace: str):
        self.client, self.routes = client, dict(routes)
        self.logical_operation_namespace = logical_operation_namespace

    def manifest(self) -> AdapterManifest:
        return AdapterManifest(1, "grantfence.langchain", "1", "LangChain", "1.6.0",
            ("async",), ("local_transactional",), "registered tools intercepted by middleware",
            False, True, True, False, "unsupported", True, "same_database_local_sink_only",
            ("unregistered tools", "hosted tools", "direct Python/shell/network", "checkpoint auth"),
            "tested", ("async tool-call interception", "local transactional route",),
            ("create_agent run", "revoke denial", "independent grant", "ToolMessage ID"))

    async def awrap_tool_call(self, request: Any, handler: Any) -> ToolMessage:
        call = request.tool_call
        name, call_id = call.get("name", ""), call.get("id", "")
        route_id = self.routes.get(name)
        if route_id is None:
            return ToolMessage(content='{"status":"denied","code":"TOOL_NOT_REGISTERED"}',
                               tool_call_id=call_id, status="error")
        if not call_id:
            return ToolMessage(content='{"status":"denied","code":"MISSING_TOOL_CALL_ID"}',
                               tool_call_id="missing", name=name, status="error")
        logical_id = resolve_logical_operation_id(request.runtime.context, call_id)
        if logical_id is None:
            return ToolMessage(content='{"status":"denied","code":"MISSING_TRUSTED_OPERATION_ID"}',
                               tool_call_id=call_id, name=name, status="error")
        outcome = await self.client.call_local(route_id, call.get("args", {}),
            operation_id=f"langchain/v1/{self.logical_operation_namespace}/{logical_id}")
        return ToolMessage(content=self.client.encode(outcome), tool_call_id=call_id,
                           name=name, status="success" if outcome.status == "succeeded" else "error")


class LangChainAdapter:
    def __init__(self, *, logical_operation_namespace: str):
        self.logical_operation_namespace = logical_operation_namespace

    def manifest(self) -> AdapterManifest:
        return AdapterManifest(1, "grantfence.langchain", "1", "LangChain", "1.6.0",
            ("async",), ("local_transactional",), "registered tools intercepted by middleware",
            False, True, True, False, "unsupported", True, "same_database_local_sink_only",
            ("unregistered tools", "hosted tools", "direct Python/shell/network", "checkpoint auth"),
            "tested", ("async tool-call interception", "local transactional route"),
            ("create_agent run", "revoke denial", "independent grant", "ToolMessage ID"))

    def bind(self, client: GrantFenceClient, routes: list[dict[str, Any]]):
        return broker_tools(client, routes,
            logical_operation_namespace=self.logical_operation_namespace)
