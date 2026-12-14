"""Small authenticated loopback broker runtime using only the Python standard library."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from grantfence.errors import (
    GrantFenceError,
    AuthenticationError,
    AuthorityDenied,
    IdempotencyConflict,
    InvalidRequest,
    NotFound,
    ResourceLimit,
)
from grantfence.store import AuthorityStore, MAX_SCOPES

MAX_BODY_BYTES = 128 * 1024
MAX_WORKERS = 4
REQUEST_TIMEOUT_SECONDS = 5


def acquire_daemon_lock(state_dir: Path) -> int:
    """Keep one broker daemon per state directory; the OS releases this lock on exit."""
    path = state_dir / "broker.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.chmod(path, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise RuntimeError("Another GrantFence broker already owns this state directory.") from None
    return fd


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler], store: AuthorityStore):
        self.store = store
        self._slots = threading.BoundedSemaphore(MAX_WORKERS)
        super().__init__(address, handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class BrokerRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "GrantFence"
    sys_version = ""
    server: _BoundedThreadingHTTPServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)

    def log_message(self, format: str, *args: Any) -> None:
        # Avoid writing agent-controlled paths or values to stdout/stderr.
        return

    def _write(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Pragma", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True

    def _preflight(self) -> bool:
        if not self.client_address or self.client_address[0] not in {"127.0.0.1", "::1"}:
            self._write(403, {"error": {"code": "LOOPBACK_ONLY", "message": "Loopback clients only."}})
            return False
        expected_host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected_host:
            self._write(400, {"error": {"code": "INVALID_HOST", "message": "Invalid Host header."}})
            return False
        if self.headers.get("Origin") is not None:
            self._write(403, {"error": {"code": "ORIGIN_REJECTED", "message": "Browser origins are not accepted."}})
            return False
        parsed = urlsplit(self.path)
        if parsed.query or parsed.fragment or parsed.path != self.path:
            self._write(400, {"error": {"code": "INVALID_PATH", "message": "Query and fragment are not supported."}})
            return False
        return True

    def _body(self, allowed: set[str]) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise InvalidRequest("Content-Length is required.")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise InvalidRequest("Content-Length is invalid.") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise InvalidRequest("Request body exceeds the configured limit.")
        payload = self.rfile.read(length)
        try:
            body = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidRequest("Request body must be valid JSON.") from exc
        if not isinstance(body, dict) or set(body) - allowed:
            raise InvalidRequest("Request body contains unsupported fields.")
        return body

    def _bearer(self) -> str:
        value = self.headers.get("Authorization", "")
        if not value.startswith("Bearer ") or len(value) > 256:
            raise AuthenticationError("Bearer authentication is required.")
        return value[7:]

    def _failure(self, exc: Exception) -> None:
        if isinstance(exc, AuthenticationError):
            status, code = 401, exc.code
        elif isinstance(exc, AuthorityDenied):
            status, code = 403, exc.code
        elif isinstance(exc, NotFound):
            status, code = 404, exc.code
        elif isinstance(exc, IdempotencyConflict):
            status, code = 409, exc.code
        elif isinstance(exc, InvalidRequest):
            status, code = 422, exc.code
        elif isinstance(exc, ResourceLimit):
            status, code = 429, exc.code
        elif isinstance(exc, GrantFenceError):
            status, code = 409, exc.code
        else:
            status, code = 500, "BROKER_INTERNAL_ERROR"
        message = str(exc) if isinstance(exc, GrantFenceError) else "Broker request failed."
        self._write(status, {"error": {"code": code, "message": message}})

    def do_GET(self) -> None:
        if not self._preflight():
            return
        if self.path == "/healthz":
            self._write(200, {"schema_version": 1, "status": "alive"})
            return
        try:
            if self.path == "/readyz":
                self._write(200, self.server.store.ready())
                return
            if self.path == "/v1/operator/status":
                self._write(200, self.server.store.status(self._bearer()))
                return
            if self.path == "/v1/operator/console-snapshot":
                self._write(200, self.server.store.console_snapshot(self._bearer()))
                return
            if self.path == "/v1/operator/mcp-tools":
                self._write(200, {"tools": self.server.store.mcp_tool_registry(self._bearer())})
                return
            if self.path == "/v1/operator/cooperative-sinks":
                self._write(200, {"sinks": self.server.store.trusted_sink_registry(self._bearer())})
                return
            if self.path == "/v1/agent/mcp-tools":
                self._write(200, {"tools": self.server.store.agent_mcp_tools(self._bearer())})
                return
            if self.path == "/v1/agent/identity":
                self._write(200, self.server.store.agent_identity(self._bearer()))
                return
            prefix = "/v1/operator/revocations/"
            if self.path.startswith(prefix) and len(self.path) > len(prefix):
                receipt = self.server.store.receipt(self._bearer(), self.path[len(prefix):])
                self._write(200, receipt)
                return
            self._write(404, {"error": {"code": "NOT_FOUND", "message": "Route was not found."}})
        except Exception as exc:
            self._failure(exc)

    def do_POST(self) -> None:
        if not self._preflight():
            return
        try:
            if self.path == "/v1/operator/agents":
                body = self._body({"label", "display_name", "description"})
                if "label" in body and "display_name" in body:
                    raise InvalidRequest("Use either label or display_name, not both.")
                principal_id = self.server.store.enroll_agent(
                    self._bearer(), body.get("display_name", body.get("label")),
                    body.get("description", ""),
                )
                self._write(201, {"schema_version": 1, "principal_id": principal_id})
                return
            if self.path == "/v1/operator/mcp-tools":
                body = self._body({"tool_id", "upstream_id", "effect", "descriptor"})
                result = self.server.store.register_mcp_tool(
                    self._bearer(), body.get("tool_id", ""), body.get("upstream_id", ""),
                    body.get("effect", ""), body.get("descriptor"),
                )
                self._write(201, result)
                return
            if self.path == "/v1/operator/cooperative-sinks":
                body = self._body({"sink_id", "endpoint", "key_file", "credential_id", "capability"})
                result = self.server.store.register_trusted_sink(
                    self._bearer(), body.get("sink_id", ""), body.get("endpoint", ""),
                    body.get("key_file", ""), body.get("credential_id", ""),
                    body.get("capability", "atomic_sqlite_v1"))
                self._write(201, result)
                return
            if self.path == "/v1/operator/cooperative-routes":
                body = self._body({"tool_id", "sink_id"})
                result = self.server.store.bind_cooperative_route(
                    self._bearer(), body.get("tool_id", ""), body.get("sink_id", ""))
                self._write(201, result)
                return
            if self.path == "/v1/operator/cooperative-fences/sync":
                body = self._body({"revocation_id", "limit", "force"})
                result = self.server.store.sync_cooperative_fences(
                    self._bearer(), body.get("revocation_id"), body.get("limit", 32),
                    force=body.get("force", True))
                self._write(200, result)
                return
            if self.path == "/v1/operator/current-enforcement/verify":
                body = self._body({"revocation_id"})
                result = self.server.store.verify_current_cooperative_fences(
                    self._bearer(), body.get("revocation_id"))
                self._write(200, result)
                return
            if self.path == "/v1/operator/runs":
                body = self._body({"agent_id", "scopes", "ttl_seconds"})
                scopes = body.get("scopes")
                ttl = body.get("ttl_seconds")
                if not isinstance(scopes, list) or len(scopes) > MAX_SCOPES:
                    raise InvalidRequest("Scopes must be a bounded array of exact tool IDs.")
                if not isinstance(ttl, int) or isinstance(ttl, bool) or not 1 <= ttl <= 30 * 24 * 3600:
                    raise InvalidRequest("ttl_seconds must be between 1 and 2592000.")
                result = self.server.store.create_run(
                    self._bearer(), body.get("agent_id", ""), scopes, time.time() + ttl
                )
                self._write(201, {"schema_version": 1, **result})
                return
            if self.path == "/v1/agent/delegations":
                body = self._body({"subject_principal", "scopes", "ttl_seconds"})
                scopes = body.get("scopes")
                ttl = body.get("ttl_seconds")
                if not isinstance(scopes, list) or len(scopes) > MAX_SCOPES:
                    raise InvalidRequest("Scopes must be a bounded array of exact tool IDs.")
                if not isinstance(ttl, int) or isinstance(ttl, bool) or not 1 <= ttl <= 30 * 24 * 3600:
                    raise InvalidRequest("ttl_seconds must be between 1 and 2592000.")
                result = self.server.store.delegate(
                    self._bearer(), body.get("subject_principal", ""), scopes, time.time() + ttl
                )
                self._write(201, {"schema_version": 1, **result})
                return
            if self.path == "/v1/agent/operations":
                body = self._body({"tool_id", "arguments", "idempotency_key"})
                result = self.server.store.perform(
                    self._bearer(), body.get("tool_id", ""), body.get("arguments"),
                    body.get("idempotency_key", ""),
                )
                self._write(200, {"schema_version": 1, **result})
                return
            if self.path == "/v1/agent/remote-dispatches":
                body = self._body({"arguments", "idempotency_key", "tool_id", "descriptor_hash"})
                result = self.server.store.reserve_remote(
                    self._bearer(), body.get("arguments"), body.get("idempotency_key", ""),
                    tool_id=body.get("tool_id", "mock.remote.document.write"),
                    descriptor_hash=body.get("descriptor_hash"),
                )
                self._write(201, {"schema_version": 1, **result})
                return
            prefix = "/v1/agent/remote-dispatches/jobs/"
            reserve_suffix = "/reserve"
            inflight_suffix = "/inflight"
            if self.path.startswith(prefix) and self.path.endswith(reserve_suffix):
                job_id = self.path[len(prefix):-len(reserve_suffix)]
                if not job_id or "/" in job_id:
                    raise NotFound("Queue job was not found.")
                body = self._body({"lease_seconds"})
                lease_seconds = body.get("lease_seconds", 5.0)
                lease = self.server.store.claim_remote_job(
                    self._bearer(), job_id, lease_seconds=lease_seconds
                )
                result = self.server.store.reserve_remote_dispatch(
                    self._bearer(), job_id, lease["lease_id"], lease["lease_generation"]
                )
                self._write(200, {"schema_version": 1, **result})
                return
            if self.path.startswith(prefix) and self.path.endswith(inflight_suffix):
                job_id = self.path[len(prefix):-len(inflight_suffix)]
                if not job_id or "/" in job_id:
                    raise NotFound("Queue job was not found.")
                body = self._body({"dispatch_id"})
                result = self.server.store.mark_remote_dispatch_inflight(
                    self._bearer(), job_id, body.get("dispatch_id", "")
                )
                self._write(200, {"schema_version": 1, **result})
                return
            cooperative_suffix = "/cooperative-commit"
            if self.path.startswith(prefix) and self.path.endswith(cooperative_suffix):
                job_id = self.path[len(prefix):-len(cooperative_suffix)]
                if not job_id or "/" in job_id:
                    raise NotFound("Queue job was not found.")
                body = self._body({"dispatch_id"})
                result = self.server.store.execute_cooperative_remote(
                    self._bearer(), job_id, body.get("dispatch_id", ""))
                self._write(200, {"schema_version": 1, **result})
                return
            ambiguous_suffix = "/ambiguous"
            if self.path.startswith(prefix) and self.path.endswith(ambiguous_suffix):
                job_id = self.path[len(prefix):-len(ambiguous_suffix)]
                if not job_id or "/" in job_id:
                    raise NotFound("Queue job was not found.")
                body = self._body({"dispatch_id", "reason"})
                result = self.server.store.mark_remote_dispatch_ambiguous(
                    self._bearer(), job_id, body.get("dispatch_id", ""), body.get("reason", ""))
                self._write(200, {"schema_version": 1, **result})
                return
            if self.path == "/v1/operator/revocations":
                body = self._body({"grant_id", "reason", "expected_snapshot_seq"})
                result = self.server.store.revoke(
                    self._bearer(), body.get("grant_id", ""), body.get("reason", "operator_request"),
                    body.get("expected_snapshot_seq"),
                )
                if self.server.store.pending_fence_count(self._bearer(), result["revocation_id"]):
                    self.server.store.sync_cooperative_fences(self._bearer(), result["revocation_id"])
                    result = self.server.store.receipt(self._bearer(), result["revocation_id"])
                self._write(201, result)
                return
            evidence_prefix = "/v1/operator/test/mock-remote/"
            evidence_suffix = "/evidence"
            if self.path.startswith(evidence_prefix) and self.path.endswith(evidence_suffix):
                dispatch_id = self.path[len(evidence_prefix):-len(evidence_suffix)]
                if not dispatch_id or "/" in dispatch_id:
                    raise NotFound("Mock dispatch was not found.")
                if self._body(set()):
                    raise InvalidRequest("Evidence route requires an empty JSON object.")
                result = self.server.store.record_mock_remote_evidence(self._bearer(), dispatch_id)
                self._write(200, result)
                return
            self._write(404, {"error": {"code": "NOT_FOUND", "message": "Route was not found."}})
        except Exception as exc:
            self._failure(exc)

    def do_PUT(self) -> None:
        if self._preflight():
            self._write(405, {"error": {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed."}})

    def do_DELETE(self) -> None:
        if self._preflight():
            self._write(405, {"error": {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed."}})

    def do_OPTIONS(self) -> None:
        if self._preflight():
            self._write(405, {"error": {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed."}})


def serve(store: AuthorityStore, port: int, *, operator_token: str | None = None) -> None:
    if not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("Port must be between 0 and 65535.")
    store.recover_queue_after_restart()
    server = _BoundedThreadingHTTPServer(("127.0.0.1", port), BrokerRequestHandler, store)
    stop_reconciler = threading.Event()
    reconciler: threading.Thread | None = None
    if operator_token:
        def reconcile_outbox() -> None:
            while not stop_reconciler.wait(1.0):
                try:
                    store.sync_cooperative_fences(operator_token, limit=8, force=False)
                    store.reconcile_cooperative_obligations(operator_token, limit=16)
                except Exception:
                    # Durable state stays pending; diagnostics never include credentials or payloads.
                    continue
        reconciler = threading.Thread(target=reconcile_outbox, name="grantfence-fence-outbox",
                                      daemon=True)
        reconciler.start()
    try:
        print(json.dumps({"event": "broker_ready", "host": "127.0.0.1",
                          "port": server.server_port}), file=sys.stdout, flush=True)
        server.serve_forever(poll_interval=0.1)
    finally:
        stop_reconciler.set()
        if reconciler is not None:
            reconciler.join(timeout=2.0)
        server.server_close()

