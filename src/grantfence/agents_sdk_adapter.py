"""OpenAI Agents SDK function-tool adapter (optional extra, no model provider)."""

from __future__ import annotations

import json
import os
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from typing import Any, Mapping

from grantfence.adapters import AdapterManifest, resolve_logical_operation_id
from grantfence.sdk import GrantFenceClient


@dataclass(frozen=True)
class GrantFenceRunContext:
    """Trusted host context; contains only a persisted logical invocation namespace."""

    logical_operation_namespace: str
    logical_operations: Mapping[str, str] = field(default_factory=dict)


def create_function_tools(client: GrantFenceClient, descriptors: list[dict[str, Any]]):
    """Return official SDK FunctionTools which dispatch only through the Broker client."""
    from agents import FunctionTool

    tools = []
    seen: set[str] = set()
    for row in descriptors:
        descriptor, route_id = row["descriptor"], row["tool_id"]
        name = descriptor["name"]
        if name in seen:
            raise ValueError("Duplicate protected tool names are not permitted.")
        seen.add(name)

        async def invoke(tool_context: Any, raw_arguments: str, *,
                         _route_id: str = route_id, _name: str = name) -> str:
            run_context = tool_context.context
            namespace = getattr(run_context, "logical_operation_namespace", None)
            call_id = getattr(tool_context, "tool_call_id", None)
            if not isinstance(namespace, str) or not namespace or not call_id:
                return json.dumps({"status": "denied", "code": "MISSING_TRUSTED_CONTEXT"})
            logical_id = resolve_logical_operation_id(run_context, call_id)
            if logical_id is None:
                return json.dumps({"status": "denied", "code": "MISSING_TRUSTED_OPERATION_ID"})
            try:
                arguments = json.loads(raw_arguments)
            except (TypeError, json.JSONDecodeError):
                return json.dumps({"status": "denied", "code": "INVALID_ARGUMENTS"})
            if not isinstance(arguments, dict):
                return json.dumps({"status": "denied", "code": "INVALID_ARGUMENTS"})
            outcome = await client.call_local(_route_id, arguments,
                operation_id=f"agents/v1/{namespace}/{_name}/{logical_id}")
            return client.encode(outcome)

        tools.append(FunctionTool(name=name,
            description=descriptor.get("description", "Broker-protected GrantFence tool."),
            params_json_schema=descriptor.get("inputSchema", {"type": "object"}),
            on_invoke_tool=invoke, strict_json_schema=False))
    return tools


def create_mcp_relay_function_tools(descriptors: list[dict[str, Any]]):
    """Create official Agents SDK FunctionTools that call only the bound MCP relay.

    The runtime has no Broker token and the Agent cannot select a Grant or route. Each
    operation uses the model tool-call ID as its stable logical operation suffix.
    """
    from agents import FunctionTool

    tools = []
    seen: set[str] = set()
    for descriptor in descriptors:
        if not isinstance(descriptor, dict):
            raise ValueError("MCP route descriptors must be objects.")
        name = descriptor.get("name")
        schema = descriptor.get("inputSchema")
        if (not isinstance(name, str) or not name or len(name) > 128
                or not isinstance(schema, dict) or name in seen):
            raise ValueError("MCP route descriptor is invalid or duplicated.")
        seen.add(name)

        async def invoke(tool_context: Any, raw_arguments: str, *, _name: str = name) -> str:
            try:
                arguments = json.loads(raw_arguments)
            except (TypeError, json.JSONDecodeError):
                return json.dumps({"is_error": True, "code": "INVALID_ARGUMENTS"})
            if not isinstance(arguments, dict):
                return json.dumps({"is_error": True, "code": "INVALID_ARGUMENTS"})
            endpoint = os.environ.get("GRANTFENCE_MCP_URL")
            capability = os.environ.get("GRANTFENCE_MCP_CAPABILITY")
            runtime_id = os.environ.get("GRANTFENCE_RUNTIME_ID")
            call_id = getattr(tool_context, "tool_call_id", None)
            try:
                endpoint_parts = urlsplit(endpoint or "")
                endpoint_valid = (endpoint_parts.scheme == "http"
                    and endpoint_parts.hostname == "127.0.0.1"
                    and endpoint_parts.port is None
                    and endpoint_parts.path == "/mcp" and not endpoint_parts.username
                    and not endpoint_parts.password and not endpoint_parts.query
                    and not endpoint_parts.fragment
                    and endpoint == "http://127.0.0.1/mcp")
            except ValueError:
                endpoint_valid = False
            if not isinstance(endpoint, str) or not endpoint_valid:
                return json.dumps({"is_error": True, "code": "INVALID_MCP_ENDPOINT"})
            if not isinstance(capability, str) or len(capability) < 32:
                return json.dumps({"is_error": True, "code": "INVALID_MCP_CAPABILITY"})
            if not isinstance(runtime_id, str) or not runtime_id:
                return json.dumps({"is_error": True, "code": "INVALID_RUNTIME_ID"})
            if not isinstance(call_id, str) or not call_id or len(call_id) > 96:
                return json.dumps({"is_error": True, "code": "INVALID_TOOL_CALL_ID"})
            logical_id = f"agents-sdk/v1/{runtime_id}/{_name}/{call_id}"
            if len(logical_id) > 160:
                return json.dumps({"is_error": True, "code": "LOGICAL_OPERATION_ID_TOO_LONG"})
            try:
                from mcp import Client
                from mcp.client.streamable_http import httpx2, streamable_http_client

                if os.environ.get("GRANTFENCE_MCP_TRANSPORT") != "unix":
                    return json.dumps({"is_error": True, "code": "UNSUPPORTED_RELAY_TRANSPORT"})
                socket_path = os.environ.get("GRANTFENCE_MCP_SOCKET")
                if socket_path != "/run/grantfence/mcp.sock":
                    return json.dumps({"is_error": True, "code": "UNSUPPORTED_RELAY_SOCKET"})
                headers = {"Authorization": f"Bearer {capability}"}
                transport = httpx2.AsyncHTTPTransport(uds=socket_path, trust_env=False)
                async with httpx2.AsyncClient(transport=transport, headers=headers,
                                              timeout=20, trust_env=False) as http:
                    async with Client(streamable_http_client(endpoint, http_client=http),
                                      read_timeout_seconds=25) as client:
                        result = await client.call_tool(_name, arguments,
                            meta={"grantfenceOperationId": logical_id})
                values = [item.text for item in result.content
                    if getattr(item, "type", None) == "text"]
                response_text = "\n".join(values)
                if len(response_text.encode("utf-8")) > 64 * 1024:
                    return json.dumps({"is_error": True, "code": "RELAY_RESULT_TOO_LARGE"})
                return json.dumps({"is_error": bool(result.is_error),
                    "model_tool_call_id": call_id, "logical_operation_id": logical_id,
                    "result": response_text}, separators=(",", ":"), sort_keys=True)
            except Exception:
                # Avoid returning endpoints, credentials, or transport exception details.
                return json.dumps({"is_error": True, "code": "RELAY_CALL_UNKNOWN"})

        tools.append(FunctionTool(name=name,
            description=descriptor.get("description", "Broker-protected MCP function."),
            params_json_schema=schema, on_invoke_tool=invoke, strict_json_schema=True))
    return tools


class OpenAIAgentsAdapter:
    def manifest(self) -> AdapterManifest:
        return AdapterManifest(1, "grantfence.openai-agents", "1", "OpenAI Agents SDK", "0.27.0",
            ("async",), ("local_transactional",), "registered FunctionTools via Runner",
            False, True, True, False, "unsupported", True, "same_database_local_sink_only",
            ("hosted tools", "native handoffs", "direct Python/shell/network"), "tested",
            ("offline scripted model", "FunctionTool via Runner"),
            ("permitted local call", "revoke denial", "independent grant", "completed replay dedupe"))

    def bind(self, client: GrantFenceClient, routes: list[dict[str, Any]]):
        return create_function_tools(client, routes)
