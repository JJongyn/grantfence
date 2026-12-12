"""Framework-neutral async client for broker-backed local operations."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Any

from grantfence.cli import _request
from grantfence.errors import BrokerResponseError


@dataclass(frozen=True)
class ToolOutcome:
    """A result that keeps denial and uncertainty distinct from success."""

    status: str
    value: dict[str, Any] | None = None
    code: str | None = None


class GrantFenceClient:
    """Small agent-side client; it never holds operator credentials."""

    def __init__(self, endpoint: str, agent_token: str, *, timeout: float = 5.0):
        if not agent_token or len(agent_token) > 256:
            raise ValueError("A valid enrolled agent token is required.")
        if not 0.1 <= timeout <= 30:
            raise ValueError("timeout must be between 0.1 and 30 seconds")
        self.endpoint, self._token, self.timeout = endpoint, agent_token, timeout

    async def call_local(self, tool_id: str, arguments: dict[str, Any], *,
                         operation_id: str) -> ToolOutcome:
        """Execute through the existing transactional local Broker sink."""
        if not isinstance(tool_id, str) or not tool_id or len(tool_id) > 160:
            return ToolOutcome("denied", code="INVALID_ROUTE")
        if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 256:
            return ToolOutcome("denied", code="LOGICAL_OPERATION_ID_REQUIRED")
        try:
            canonical_args = json.dumps(arguments, sort_keys=True, separators=(",", ":"),
                                        ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return ToolOutcome("denied", code="INVALID_ARGUMENTS")
        if len(canonical_args.encode("utf-8")) > 96 * 1024:
            return ToolOutcome("denied", code="ARGUMENTS_TOO_LARGE")
        # Broker uniqueness is also scoped by grant and route. Hash here so keys stay bounded,
        # deterministic across checkpoint replay, and reveal neither token nor logical label.
        key_material = json.dumps([hashlib.sha256(self._token.encode()).hexdigest(), tool_id,
                                   operation_id], separators=(",", ":"), ensure_ascii=False)
        key = "grantfence:v1:" + hashlib.sha256(key_material.encode()).hexdigest()
        try:
            response = await asyncio.wait_for(asyncio.to_thread(
                _request, self.endpoint, "/v1/agent/operations", token=self._token,
                body={"tool_id": tool_id, "arguments": arguments,
                      "idempotency_key": f"sdk:{key}"}, method="POST"), self.timeout)
            return ToolOutcome("succeeded", response)
        except BrokerResponseError as exc:
            return ToolOutcome("denied", code=exc.code)
        except (TimeoutError, OSError):
            # The synchronous HTTP worker may still be in flight after this coroutine times out.
            return ToolOutcome("unknown", code="BROKER_OUTCOME_UNKNOWN")

    async def tools(self) -> list[dict[str, Any]]:
        try:
            payload = await asyncio.wait_for(asyncio.to_thread(
                _request, self.endpoint, "/v1/agent/mcp-tools", token=self._token,
                method="GET"), self.timeout)
        except Exception:
            return []
        return payload["tools"]

    @staticmethod
    def encode(outcome: ToolOutcome) -> str:
        return json.dumps({"status": outcome.status, "code": outcome.code,
                           "value": outcome.value}, sort_keys=True, ensure_ascii=False)
