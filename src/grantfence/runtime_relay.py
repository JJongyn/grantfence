"""A per-runtime MCP relay that keeps the Broker Agent capability outside the sandbox."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import socket
import stat
import threading
import time
from typing import Any
from pathlib import Path


MAX_RELAY_REQUEST_BYTES = 256 * 1024
MAX_RELAY_CONCURRENCY = 4


class RuntimeRelayError(RuntimeError):
    """The runtime-bound relay could not be started or bound safely."""


class RuntimeMcpRelay:
    """Loopback MCP endpoint with one fixed Broker Agent capability and one fixed Grant.

    The child receives only a relay capability. The Broker Agent token remains in this trusted
    host-side object and is presented to the existing Broker for every authority-sensitive call.
    Only cooperative routes are exposed; arbitrary HTTP forwarding and Operator methods are absent.
    """

    def __init__(self, broker_endpoint: str, agent_token: str, *,
                 expected_grant_id: str, expected_principal_id: str,
                 unix_socket_path: Path | None = None,
                 child_unix_socket_path: str | None = None) -> None:
        from grantfence.cli import _request

        identity = _request(broker_endpoint, "/v1/agent/identity", token=agent_token)
        if (identity.get("grant_id") != expected_grant_id or
                identity.get("principal_id") != expected_principal_id or
                identity.get("state") != "ACTIVE"):
            raise RuntimeRelayError("Agent capability identity does not match the selected active Grant.")
        self.broker_endpoint = broker_endpoint
        self._agent_token = agent_token
        self.grant_id = expected_grant_id
        self.principal_id = expected_principal_id
        self.runtime_id = secrets.token_hex(16)
        self.unix_socket_path = unix_socket_path
        self.child_unix_socket_path = child_unix_socket_path or (
            str(unix_socket_path) if unix_socket_path is not None else None)
        self._capability = secrets.token_urlsafe(32)
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._listener: socket.socket | None = None
        self._routes: dict[str, dict[str, Any]] = {}
        self._slots = asyncio.Semaphore(MAX_RELAY_CONCURRENCY)
        self._endpoint: str | None = None
        self._app: Any = None
        self._load_routes()

    @property
    def endpoint(self) -> str:
        if self._endpoint is None:
            raise RuntimeRelayError("Runtime relay has not been started.")
        return self._endpoint

    @property
    def base_url(self) -> str:
        return self.endpoint.rsplit("/", 1)[0]

    @property
    def child_environment(self) -> dict[str, str]:
        if self._endpoint is None:
            raise RuntimeRelayError("Runtime relay has not been started.")
        environment = {
            "GRANTFENCE_MCP_URL": self._endpoint,
            "GRANTFENCE_MCP_CAPABILITY": self._capability,
            "GRANTFENCE_RUNTIME_ID": self.runtime_id,
        }
        if self.unix_socket_path is not None:
            environment["GRANTFENCE_MCP_TRANSPORT"] = "unix"
            environment["GRANTFENCE_MCP_SOCKET"] = self.child_unix_socket_path or ""
        return environment

    def _load_routes(self) -> dict[str, dict[str, Any]]:
        from grantfence.cli import _request

        result = _request(self.broker_endpoint, "/v1/agent/mcp-tools", token=self._agent_token)
        routes = {
            row["name"]: row for row in result.get("tools", [])
            if isinstance(row, dict) and isinstance(row.get("name"), str)
            and row.get("cooperative_sink_id")
        }
        self._routes = routes
        return routes

    def _build_app(self) -> Any:
        from mcp.server import Server
        from mcp.server.transport_security import TransportSecuritySettings
        from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response
        from uvicorn import Config, Server as UvicornServer

        async def list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
            try:
                routes = await asyncio.to_thread(self._load_routes)
                return ListToolsResult(tools=[Tool.model_validate(row["descriptor"])
                                              for row in routes.values()])
            except Exception:
                return ListToolsResult(tools=[])

        async def call_tool(ctx: Any, request: Any) -> CallToolResult:
            async with self._slots:
                route = self._routes.get(request.name)
                if route is None:
                    return _tool_error("TOOL_NOT_REGISTERED_OR_NOT_COOPERATIVELY_PROTECTED")
                if not isinstance(request.arguments, dict):
                    return _tool_error("INVALID_ARGUMENTS")
                try:
                    encoded = json.dumps(request.arguments, separators=(",", ":")).encode("utf-8")
                except (TypeError, ValueError):
                    return _tool_error("INVALID_ARGUMENTS")
                if len(encoded) > MAX_RELAY_REQUEST_BYTES:
                    return _tool_error("REQUEST_TOO_LARGE")
                meta = request.meta
                if hasattr(meta, "model_dump"):
                    meta = meta.model_dump(by_alias=True, exclude_none=True)
                operation_id = (meta.get("grantfenceOperationId") if isinstance(meta, dict) else None)
                if operation_id is not None and (
                    not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 160
                ):
                    return _tool_error("INVALID_LOGICAL_OPERATION_ID")
                request_id = getattr(ctx, "request_id", None)
                logical_id = operation_id or str(request_id or secrets.token_hex(16))
                idempotency_key = f"grantfence:{self.grant_id}:op:{logical_id}"
                job_id: str | None = None
                dispatch_id: str | None = None
                try:
                    from grantfence.cli import _request

                    queued = await asyncio.wait_for(asyncio.to_thread(
                        _request, self.broker_endpoint, "/v1/agent/remote-dispatches",
                        token=self._agent_token,
                        body={"tool_id": route["tool_id"],
                              "descriptor_hash": route["descriptor_hash"],
                              "arguments": request.arguments,
                              "idempotency_key": idempotency_key},
                        method="POST"), timeout=7)
                    job_id = queued["job_id"]
                    if "cooperative_terminal" in queued:
                        return _tool_result(queued["cooperative_terminal"],
                                            queued.get("effect_id"), job_id, route["cooperative_sink_id"])
                    reserved = await asyncio.wait_for(asyncio.to_thread(
                        _request, self.broker_endpoint,
                        f"/v1/agent/remote-dispatches/jobs/{job_id}/reserve",
                        token=self._agent_token, body={}, method="POST"), timeout=7)
                    dispatch_id = reserved["dispatch_id"]
                    await asyncio.wait_for(asyncio.to_thread(
                        _request, self.broker_endpoint,
                        f"/v1/agent/remote-dispatches/jobs/{job_id}/inflight",
                        token=self._agent_token,
                        body={"dispatch_id": dispatch_id}, method="POST"), timeout=7)
                    terminal = await asyncio.wait_for(asyncio.to_thread(
                        _request, self.broker_endpoint,
                        f"/v1/agent/remote-dispatches/jobs/{job_id}/cooperative-commit",
                        token=self._agent_token,
                        body={"dispatch_id": dispatch_id}, method="POST"), timeout=7)
                    return _tool_result(terminal.get("state", "UNKNOWN"),
                                        terminal.get("effect_id"), job_id, route["cooperative_sink_id"])
                except asyncio.CancelledError:
                    if job_id and dispatch_id:
                        asyncio.create_task(self._mark_ambiguous(job_id, dispatch_id, "cancelled"))
                    raise
                except Exception as exc:
                    code = getattr(exc, "code", "RUNTIME_RELAY_FAILURE")
                    if job_id and dispatch_id:
                        await self._mark_ambiguous(job_id, dispatch_id, "transport_failure")
                    return _tool_error(str(code))

        def _tool_error(code: str) -> CallToolResult:
            return CallToolResult(isError=True, content=[TextContent(type="text", text=code)])

        def _tool_result(state: str, effect_id: str | None, job_id: str,
                         sink_id: str) -> CallToolResult:
            return CallToolResult(isError=state != "COMMITTED", content=[TextContent(
                type="text", text=json.dumps({"state": state, "effect_id": effect_id,
                    "operation_id": job_id, "sink_id": sink_id}, sort_keys=True))])

        mcp_server = Server("grantfence-runtime-relay", version="0.0.1a0",
                            on_list_tools=list_tools, on_call_tool=call_tool)
        app = mcp_server.streamable_http_app(
            streamable_http_path="/mcp", json_response=True, stateless_http=True,
            max_request_body_size=MAX_RELAY_REQUEST_BYTES,
            max_sessions=MAX_RELAY_CONCURRENCY, session_idle_timeout=30,
            host="127.0.0.1",
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=["127.0.0.1", "localhost", "127.0.0.1:*", "localhost:*"],
            ),
        )

        class RelayAuthMiddleware(BaseHTTPMiddleware):
            def __init__(self, app: Any, capability: str) -> None:
                super().__init__(app)
                self.capability = capability

            async def dispatch(self, request: Request, call_next: Any) -> Any:
                if request.url.path != "/mcp":
                    return JSONResponse({"error": "NOT_FOUND"}, status_code=404)
                presented = request.headers.get("authorization", "")
                expected = f"Bearer {self.capability}"
                if not hmac.compare_digest(presented, expected):
                    return Response(status_code=401)
                return await call_next(request)

        app.add_middleware(RelayAuthMiddleware, capability=self._capability)

        if self.unix_socket_path is not None:
            socket_path = self.unix_socket_path
            if len(os.fsencode(socket_path)) >= 104:
                raise RuntimeRelayError("Runtime relay Unix socket path is too long.")
            if not socket_path.parent.exists():
                socket_path.parent.mkdir(parents=True, mode=0o700)
            parent_info = socket_path.parent.lstat()
            if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.geteuid()
                    or stat.S_IMODE(parent_info.st_mode) & 0o077):
                raise RuntimeRelayError("Runtime relay socket directory must be private and owner-controlled.")
            try:
                existing = socket_path.lstat()
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.geteuid():
                    raise RuntimeRelayError("Refusing to replace an unexpected relay socket path.")
                socket_path.unlink()
            self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._listener.bind(str(socket_path))
            os.chmod(socket_path, 0o600)
            self._endpoint = "http://127.0.0.1/mcp"
        else:
            self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._listener.bind(("127.0.0.1", 0))
            self._endpoint = f"http://127.0.0.1:{self._listener.getsockname()[1]}/mcp"
        self._listener.listen(16)
        config = Config(app, host="127.0.0.1", port=0,
                        log_level="critical", access_log=False, lifespan="on",
                        limit_concurrency=MAX_RELAY_CONCURRENCY + 2,
                        timeout_keep_alive=2, h11_max_incomplete_event_size=MAX_RELAY_REQUEST_BYTES)
        self._server = UvicornServer(config)
        return app

    async def _mark_ambiguous(self, job_id: str, dispatch_id: str, reason: str) -> None:
        from grantfence.cli import _request

        try:
            await asyncio.wait_for(asyncio.to_thread(
                _request, self.broker_endpoint,
                f"/v1/agent/remote-dispatches/jobs/{job_id}/ambiguous",
                token=self._agent_token,
                body={"dispatch_id": dispatch_id, "reason": reason}, method="POST"), timeout=3)
        except Exception:
            return

    def start(self) -> "RuntimeMcpRelay":
        if self._thread is not None:
            raise RuntimeRelayError("Runtime relay is already started.")
        self._build_app()

        def serve() -> None:
            assert self._server is not None and self._listener is not None
            self._server.run(sockets=[self._listener])

        self._thread = threading.Thread(target=serve, name="grantfence-runtime-relay", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self._server and self._server.started:
                return self
            if self._thread and not self._thread.is_alive():
                break
            time.sleep(0.01)
        self.close()
        raise RuntimeRelayError("Runtime MCP relay failed to become ready.")

    def close(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3)
            if self._thread.is_alive() and self._server is not None:
                self._server.force_exit = True
                self._thread.join(timeout=1)
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
        if self.unix_socket_path is not None:
            try:
                info = self.unix_socket_path.lstat()
                if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                    self.unix_socket_path.unlink()
            except FileNotFoundError:
                pass
        self._server = None
        self._thread = None
        self._listener = None

    def __enter__(self) -> "RuntimeMcpRelay":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()
