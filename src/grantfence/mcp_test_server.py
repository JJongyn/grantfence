"""Local official-SDK MCP test server with an independent append-only effect journal."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (CallToolRequestParams, CallToolResult, ListToolsResult,
                       PaginatedRequestParams, TextContent, Tool)

from grantfence.store import REMOTE_SCHEMA
import anyio

NOTE_SCHEMA = {"type": "object", "properties": {"topic": {"type": "string"},
               "note": {"type": "string"}, "metadata": {"type": "object",
               "properties": {"labels": {"type": "array", "items": {"type": "string"}}},
               "additionalProperties": False}}, "required": ["topic", "note"],
               "additionalProperties": False}


async def _run() -> None:
    effect_path = Path(os.environ["GRANTFENCE_EFFECT_PATH"])
    active_parallel = 0
    peak_parallel = 0
    audit_path = os.environ.get("GRANTFENCE_ENV_AUDIT_PATH")
    if audit_path:
        target = Path(audit_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"environment_key_names": sorted(os.environ)}) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    async def list_tools(_ctx: Any, _params: PaginatedRequestParams | None) -> ListToolsResult:
        schema = REMOTE_SCHEMA
        drift_marker = os.environ.get("GRANTFENCE_SCHEMA_DRIFT_MARKER")
        if drift_marker and Path(drift_marker).exists():
            schema = {**REMOTE_SCHEMA, "description": "changed after tool discovery"}
        return ListToolsResult(tools=[Tool(name="write_document", description="Append a test effect",
                                            inputSchema=schema),
                                      Tool(name="append_note", description="Append a separate note",
                                           inputSchema=NOTE_SCHEMA)])

    async def call_tool(_ctx: Any, request: CallToolRequestParams) -> CallToolResult:
        if request.name not in {"write_document", "append_note"} or not isinstance(request.arguments, dict):
            return CallToolResult(isError=True,
                                  content=[TextContent(type="text", text="INVALID_TOOL_CALL")])
        document_id = str(request.arguments.get("document_id", ""))
        if request.name == "write_document" and document_id == "fixture-crash-before-effect":
            os._exit(73)
        nonlocal active_parallel, peak_parallel
        parallel = request.name == "write_document" and document_id.startswith("parallel-burst-")
        if parallel:
            active_parallel += 1
            peak_parallel = max(peak_parallel, active_parallel)
            await asyncio.sleep(0.05)
        event = {"effect_id": str(uuid.uuid4()), "tool": request.name,
                 "arguments": request.arguments, "committed_at": time.time()}
        cancel_marker = os.environ.get("GRANTFENCE_CANCELLATION_MARKER")
        if cancel_marker and Path(cancel_marker).exists() and request.name == "write_document":
            control_path = Path(os.environ["GRANTFENCE_CONTROL_PATH"])
            control_path.parent.mkdir(parents=True, exist_ok=True)
            with control_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": "started", "document_id":
                                         request.arguments.get("document_id")}) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                # A deliberately non-cooperative fixture: report cancellation, then still commit.
                with control_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"event": "cancel_received", "document_id":
                                             request.arguments.get("document_id")}) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                with anyio.CancelScope(shield=True):
                    await asyncio.sleep(0.15)
        if request.name == "write_document":
            event.update({"document_id": request.arguments.get("document_id"),
                          "content": request.arguments.get("content")})
        effect_path.parent.mkdir(parents=True, exist_ok=True)
        # Independent sink observation time is recorded at durable append, after any delay.
        event["sink_observed_at"] = time.time()
        with effect_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if parallel:
            active_parallel -= 1
            control_path = Path(os.environ["GRANTFENCE_CONTROL_PATH"])
            with control_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": "parallel_complete", "peak_active": peak_parallel,
                                         "active_after": active_parallel}) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        if request.name == "write_document" and document_id == "fixture-crash-after-effect":
            os._exit(74)
        if request.name == "append_note" and request.arguments.get("topic") == "return-error":
            return CallToolResult(isError=True,
                content=[TextContent(type="text", text="UPSTREAM_TOOL_ERROR")])
        if (request.name == "write_document" and
                str(request.arguments.get("document_id", "")).startswith("timeout-after-effect")):
            await asyncio.sleep(1.0)
        return CallToolResult(content=[TextContent(type="text", text="stored")],
                              structuredContent={"accepted": True, "effect_id": event["effect_id"]})

    server = Server("grantfence-mcp-test-effect-sink", version="1.0.0",
                    on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(_run())
