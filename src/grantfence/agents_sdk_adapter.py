"""OpenAI Agents SDK function-tool adapter (optional extra, no model provider)."""

from __future__ import annotations

import json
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
