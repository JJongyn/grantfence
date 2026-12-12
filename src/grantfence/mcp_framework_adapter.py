"""LangChain bridge to an already-connected official MCP Client for an GrantFence proxy."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from grantfence.adapters import AdapterManifest, resolve_logical_operation_id


class MCPProxySession:
    """Thin call surface over an official MCP Client connected to an GrantFence stdio proxy."""

    def __init__(self, client: Any, *, timeout_seconds: float = 12.0):
        if not .1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 0.1 and 60")
        self._client = client
        self.timeout_seconds = timeout_seconds

    async def discover(self) -> list[Any]:
        result = await asyncio.wait_for(self._client.list_tools(cache_mode="refresh"),
                                        timeout=self.timeout_seconds)
        return list(result.tools)

    async def call(self, tool_name: str, arguments: dict[str, Any], operation_id: str) -> Any:
        # The GrantFence proxy owns authorization and reservation. The logical key is metadata only;
        # the proxy binds it to this authenticated MCP connection and canonical payload.
        return await asyncio.wait_for(self._client.call_tool(tool_name, arguments,
            meta={"grantfenceOperationId": operation_id}), timeout=self.timeout_seconds)


def langchain_tools(session: MCPProxySession, tools: list[Any], *,
                    logical_operation_namespace: str):
    """Wrap only discovered upstream descriptors; every call remains an MCP proxy call."""
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import StructuredTool
    from pydantic import Field, create_model

    if not logical_operation_namespace:
        raise ValueError("A trusted logical_operation_namespace is required.")
    types = {"string": str, "integer": int, "number": float, "boolean": bool,
             "object": dict, "array": list}
    by_name: dict[str, Any] = {}
    lc_tools = []
    for descriptor in tools:
        name = descriptor.name
        if name in by_name:
            raise ValueError("Duplicate MCP tool names cannot be exposed to LangChain.")
        by_name[name] = descriptor
        schema = descriptor.input_schema or {"type": "object"}
        required = set(schema.get("required", []))
        fields = {key: (types.get(value.get("type"), Any),
                        Field(...) if key in required else None)
                  for key, value in schema.get("properties", {}).items()}
        args_schema = create_model(f"GrantFenceMCP_{name}_Args", **fields)

        def forbidden(**_kwargs: Any) -> str:
            raise RuntimeError("MCP proxy protected tool bypassed the Client adapter.")

        lc_tools.append(StructuredTool.from_function(forbidden, name=name,
            description=descriptor.description or "GrantFence proxy protected MCP tool",
            args_schema=args_schema))

    class Middleware(AgentMiddleware):
        async def awrap_tool_call(self, request: Any, _handler: Any) -> ToolMessage:
            call = request.tool_call
            name, call_id = call.get("name", ""), call.get("id", "")
            if name not in by_name or not call_id:
                return ToolMessage(content='{"status":"denied","code":"TOOL_NOT_REGISTERED"}',
                    tool_call_id=call_id or "missing", name=name, status="error")
            logical_id = resolve_logical_operation_id(request.runtime.context, call_id)
            if logical_id is None:
                return ToolMessage(content='{"status":"denied","code":"MISSING_TRUSTED_OPERATION_ID"}',
                    tool_call_id=call_id, name=name, status="error")
            operation_id = f"langchain-mcp/v1/{logical_operation_namespace}/{logical_id}"
            try:
                result = await session.call(name, call.get("args", {}), operation_id)
                payload = result.model_dump(mode="json", by_alias=True, exclude_none=True)
                error = bool(result.is_error)
                return ToolMessage(content=json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    tool_call_id=call_id, name=name, status="error" if error else "success")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A timeout or lost response can follow an upstream effect; never retry or call
                # the local handler as a fallback.
                return ToolMessage(content=json.dumps({"status": "unknown",
                    "code": "UPSTREAM_OUTCOME_UNKNOWN", "failure_type": type(exc).__name__}),
                    tool_call_id=call_id, name=name, status="error")

        def manifest(self) -> AdapterManifest:
            return AdapterManifest(1, "grantfence.langchain.mcp", "1", "LangChain+MCP", "1.6.0",
                ("async",), ("mcp_stdio_proxy",), "ToolNode -> official MCP Client -> GrantFence proxy",
                False, True, True, False, "unsupported", True, "dispatch_only; external effect unknown",
                ("local framework tools", "hosted tools", "direct Python/shell/network"), "tested",
                ("MCP proxy is the sole reservation authority", "fresh discovery before wiring"),
                ("pre-revoke MCP effect", "post-revoke denial", "independent MCP grant"))

    return lc_tools, Middleware()


class LangChainMCPAdapter:
    def __init__(self, *, logical_operation_namespace: str):
        self.logical_operation_namespace = logical_operation_namespace

    def manifest(self) -> AdapterManifest:
        return AdapterManifest(1, "grantfence.langchain.mcp", "1", "LangChain+MCP", "1.6.0",
            ("async",), ("mcp_stdio_proxy",), "ToolNode -> official MCP Client -> GrantFence proxy",
            False, True, True, False, "unsupported", True, "dispatch_only; external effect unknown",
            ("local framework tools", "hosted tools", "direct Python/shell/network"), "declared",
            ("MCP proxy is the sole reservation authority", "fresh discovery before wiring"), ())

    def bind(self, session: MCPProxySession, tools: list[Any]):
        return langchain_tools(session, tools,
            logical_operation_namespace=self.logical_operation_namespace)
