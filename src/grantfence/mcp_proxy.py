"""Configuration-bound, official-SDK MCP stdio proxy backed by the GrantFence Broker."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (CallToolRequestParams, CallToolResult, ListToolsResult,
                       PaginatedRequestParams, TextContent, Tool)

from grantfence.cli import _request
from grantfence.errors import BrokerResponseError
from grantfence.mcp_config import MCPConfig, descriptor_fingerprint, load_config
from grantfence.profile import record_elapsed, start_timer
from grantfence.store import AuthorityStore

MAX_CONCURRENT_CALLS = 4
MCP_REQUEST_TIMEOUT_CODE = -32001  # MCP SDK 2.2.0 response timeout error code.


def _token(path: Path) -> str:
    info = path.stat()
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Agent token file must be owner-only (mode 0600).")
    value = path.read_text(encoding="utf-8").strip()
    if not value or len(value) > 256:
        raise ValueError("Agent token file is empty or invalid.")
    return value


def _params(config: MCPConfig) -> StdioServerParameters:
    inherited = {key: value for key, value in os.environ.items()
                 if key in {"PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP"}}
    inherited.update(config.env)
    return StdioServerParameters(command=config.command, args=list(config.args), env=inherited,
                                 cwd=config.cwd)


def _descriptor(tool: Tool) -> dict[str, Any]:
    return tool.model_dump(mode="json", by_alias=True, exclude_none=True)


def _result_error(code: str) -> CallToolResult:
    return CallToolResult(isError=True, content=[TextContent(type="text", text=code)])


async def discover_descriptors(config: MCPConfig) -> list[dict[str, Any]]:
    """Operator-only discovery helper; the runtime proxy never registers routes itself."""
    async with Client(_params(config), read_timeout_seconds=config.timeout_seconds) as upstream:
        tools: list[Tool] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(16):
            result = await upstream.list_tools(cursor=cursor, cache_mode="refresh")
            tools.extend(result.tools)
            if len(tools) > 256:
                raise ValueError("Upstream registry exceeds 256 tools.")
            cursor = result.next_cursor
            if not cursor:
                break
            if cursor in seen:
                raise ValueError("Upstream returned a repeated pagination cursor.")
            seen.add(cursor)
        else:
            raise ValueError("Upstream tool pagination exceeded the bounded limit.")
        return [_descriptor(tool) for tool in tools]


def approve_route(config_path: Path, state_dir: Path, route_id: str) -> dict[str, Any]:
    config = load_config(config_path)
    route = next((item for item in config.tools if item.route_id == route_id), None)
    if route is None:
        raise ValueError("The requested route ID is not present in trusted config.")
    descriptors = asyncio.run(discover_descriptors(config))
    matches = [item for item in descriptors if item.get("name") == route.name]
    if len(matches) != 1:
        raise ValueError("Upstream discovery did not return exactly one matching tool.")
    operator_file = state_dir / "operator.token"
    if stat.S_IMODE(operator_file.stat().st_mode) & 0o077:
        raise ValueError("Operator token file must be owner-only (mode 0600).")
    operator = operator_file.read_text(encoding="utf-8").strip()
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    return store.register_mcp_tool(operator, route.route_id, config.upstream_id,
                                   route.effect, matches[0])


def inspect_config(config_path: Path) -> dict[str, Any]:
    """Launch the trusted configured server and list descriptors without granting authority."""
    config = load_config(config_path)
    descriptors = asyncio.run(discover_descriptors(config))
    return {"upstream_id": config.upstream_id,
            "tools": [{"name": item.get("name"), "descriptor": item,
                       "configured_routes": [{"route_id": route.route_id,
                           "proposed_fingerprint_revision": 0,
                           "proposed_fingerprint": descriptor_fingerprint(
                               route.route_id, config.upstream_id, 0, item)}
                           for route in config.tools if route.name == item.get("name")]}
                      for item in descriptors]}



def _profiled_broker_request(*args: Any, **kwargs: Any) -> dict[str, Any]:
    route = str(args[1]) if len(args) > 1 else "unknown"
    if route == "/v1/agent/mcp-tools":
        stage = "broker_route_registry_http"
    elif route == "/v1/agent/remote-dispatches":
        stage = "broker_queue_admission_http"
    elif route.endswith("/reserve"):
        stage = "broker_dispatch_reservation_http"
    elif route.endswith("/inflight"):
        stage = "broker_dispatch_inflight_http"
    elif route.endswith("/ambiguous"):
        stage = "broker_ambiguity_record_http"
    else:
        stage = "broker_other_http"
    started = start_timer()
    try:
        return _request(*args, **kwargs)
    finally:
        record_elapsed(stage, started)


def _broker_error(exc: BaseException) -> BrokerResponseError | None:
    if isinstance(exc, BrokerResponseError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            match = _broker_error(child)
            if match is not None:
                return match
    return None


async def run_proxy(config_path: Path, token_path: Path) -> None:
    config = load_config(config_path)
    token = _token(token_path)
    params = _params(config)
    slots = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
    session_id = secrets.token_hex(16)

    async with Client(params, read_timeout_seconds=config.timeout_seconds) as upstream:
        async def discover() -> tuple[list[Tool], dict[str, dict[str, Any]]]:
            listed: list[Tool] = []
            cursor: str | None = None
            seen: set[str] = set()
            discovery_started = start_timer()
            for _ in range(16):
                page = await upstream.list_tools(cursor=cursor, cache_mode="refresh")
                listed.extend(page.tools)
                if len(listed) > 256:
                    raise ValueError("Upstream tool registry exceeds the bounded limit.")
                cursor = page.next_cursor
                if not cursor:
                    break
                if cursor in seen:
                    raise ValueError("Upstream returned a repeated pagination cursor.")
                seen.add(cursor)
            else:
                raise ValueError("Upstream tool pagination exceeded the bounded limit.")
            record_elapsed("upstream_tool_discovery", discovery_started)
            registry = _profiled_broker_request(config.endpoint, "/v1/agent/mcp-tools",
                token=token, method="GET")["tools"]
            approved = {row["tool_id"]: row for row in registry}
            names: list[Tool] = []
            active: dict[str, dict[str, Any]] = {}
            by_name = {tool.name: tool for tool in listed}
            fingerprint_started = start_timer()
            for route in config.tools:
                record = approved.get(route.route_id)
                tool = by_name.get(route.name)
                if (record is None or record["upstream_id"] != config.upstream_id or
                        record["name"] != route.name or record["effect"] != route.effect or tool is None):
                    continue
                descriptor = _descriptor(tool)
                fingerprint = descriptor_fingerprint(route.route_id, config.upstream_id,
                                                     record["route_revision"], descriptor)
                if fingerprint != record["descriptor_hash"]:
                    continue
                names.append(tool)
                active[route.name] = {"tool_id": route.route_id, "descriptor_hash": fingerprint,
                                      "cooperative_sink_id": record.get("cooperative_sink_id")}
            record_elapsed("route_fingerprint_check", fingerprint_started)
            return names, active

        async def list_tools(_ctx: Any, _params_: PaginatedRequestParams | None) -> ListToolsResult:
            try:
                tools, _active = await discover()
                return ListToolsResult(tools=tools)
            except Exception as exc:
                status = getattr(exc, "code", None)
                suffix = f", http_status={status}" if isinstance(status, int) else ""
                reason = getattr(exc, "reason", None)
                if reason is not None:
                    suffix += f", transport_reason={type(reason).__name__}"
                print(f"GrantFence MCP discovery failed ({type(exc).__name__}{suffix}).",
                      file=sys.stderr)
                return ListToolsResult(tools=[])

        async def call_tool(ctx: Any, request: CallToolRequestParams) -> CallToolResult:
            async with slots:
                job_id: str | None = None
                dispatch_id: str | None = None
                async def mark_unknown(reason: str) -> None:
                    if job_id is None or dispatch_id is None:
                        return
                    try:
                        await asyncio.wait_for(asyncio.shield(asyncio.to_thread(
                            _profiled_broker_request, config.endpoint,
                            f"/v1/agent/remote-dispatches/jobs/{job_id}/ambiguous",
                            token=token, body={"dispatch_id": dispatch_id, "reason": reason},
                            method="POST")), timeout=2.0)
                    except Exception:
                        pass

                try:
                    _tools, active = await discover()
                    route = active.get(request.name)
                    if route is None:
                        return _result_error("TOOL_NOT_REGISTERED_OR_SCHEMA_CHANGED")
                    if not isinstance(request.arguments, dict):
                        return _result_error("INVALID_ARGUMENTS")
                    call_id = getattr(ctx, "request_id", None)
                    meta = request.meta or {}
                    operation_id = meta.get("grantfenceOperationId") if isinstance(meta, dict) else None
                    if isinstance(operation_id, str) and 1 <= len(operation_id) <= 160:
                        idempotency_key = f"mcp:{session_id}:op:{operation_id}"
                    else:
                        idempotency_key = (f"mcp:{session_id}:request:{call_id}"
                                           if call_id is not None else "mcp:" + secrets.token_hex(24))
                    queued = await asyncio.to_thread(
                        _profiled_broker_request, config.endpoint, "/v1/agent/remote-dispatches",
                        token=token,
                        body={"tool_id": route["tool_id"], "descriptor_hash": route["descriptor_hash"],
                              "arguments": request.arguments, "idempotency_key": idempotency_key},
                        method="POST")
                    job_id = queued["job_id"]
                    if "cooperative_terminal" in queued:
                        state = queued["cooperative_terminal"]
                        return CallToolResult(isError=state != "COMMITTED", content=[TextContent(
                            type="text", text=json.dumps({"state": state,
                                "effect_id": queued.get("effect_id"),
                                "operation_id": job_id,
                                "sink_id": route.get("cooperative_sink_id")}, sort_keys=True))])
                    reserved = await asyncio.to_thread(
                        _profiled_broker_request, config.endpoint,
                        f"/v1/agent/remote-dispatches/jobs/{queued['job_id']}/reserve",
                        token=token, body={}, method="POST")
                    dispatch_id = reserved["dispatch_id"]
                    await asyncio.to_thread(
                        _profiled_broker_request, config.endpoint,
                        f"/v1/agent/remote-dispatches/jobs/{queued['job_id']}/inflight",
                        token=token, body={"dispatch_id": reserved["dispatch_id"]}, method="POST")
                    if route.get("cooperative_sink_id"):
                        upstream_started = start_timer()
                        terminal = await asyncio.to_thread(
                            _profiled_broker_request, config.endpoint,
                            f"/v1/agent/remote-dispatches/jobs/{queued['job_id']}/cooperative-commit",
                            token=token, body={"dispatch_id": reserved["dispatch_id"]}, method="POST")
                        record_elapsed("cooperative_sink_execution", upstream_started)
                        state = terminal.get("state")
                        return CallToolResult(isError=state != "COMMITTED", content=[TextContent(
                            type="text", text=json.dumps({"state": state,
                                "effect_id": terminal.get("effect_id"),
                                "operation_id": queued["job_id"],
                                "sink_id": route["cooperative_sink_id"]}, sort_keys=True))])
                    upstream_started = start_timer()
                    try:
                        return await upstream.call_tool(request.name, request.arguments)
                    finally:
                        record_elapsed("upstream_tool_execution", upstream_started)
                except asyncio.CancelledError:
                    await mark_unknown("cancelled")
                    raise
                except Exception as exc:
                    broker_error = _broker_error(exc)
                    if broker_error is not None:
                        return _result_error(broker_error.code)
                    code = getattr(exc, "code", None)
                    timeout = isinstance(exc, TimeoutError) or code == MCP_REQUEST_TIMEOUT_CODE
                    await mark_unknown("timeout" if timeout else "transport_failure")
                    print(f"GrantFence MCP call failed ({type(exc).__name__}); outcome is unknown.",
                          file=sys.stderr)
                    return _result_error("UPSTREAM_OUTCOME_UNKNOWN")

        server = Server("grantfence-stdio-proxy", version="0.0.1a0",
                        on_list_tools=list_tools, on_call_tool=call_tool)
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="grantfence mcp-proxy")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--agent-token-file", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        asyncio.run(run_proxy(args.config, args.agent_token_file))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("GrantFence MCP proxy configuration or startup failed.", file=sys.stderr)
        print(f"Startup failure type: {type(exc).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
