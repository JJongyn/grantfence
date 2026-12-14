"""Authenticated loopback server for the built, read-only Control Center."""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import mimetypes
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

STATIC_ROOT = Path(__file__).with_name("static")
MAX_SNAPSHOT_BYTES = 512 * 1024
MAX_ASSET_BYTES = 3 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def serve_console(*, broker_endpoint: str, operator_token: str, port: int = 0,
                  enable_revocation_controls: bool = False) -> None:
    parsed = urlsplit(broker_endpoint)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Console requires a plain HTTP loopback broker endpoint.")
    if not 0 <= port <= 65535:
        raise ValueError("Console port must be between 0 and 65535.")
    index = STATIC_ROOT / "index.html"
    if not index.is_file():
        raise RuntimeError("Control Center assets are missing; reinstall a complete GrantFence build.")
    login_code = secrets.token_urlsafe(32)
    login_digest = hashlib.sha256(login_code.encode()).digest()
    login_consumed = False
    sessions: dict[str, float] = {}
    control_code = secrets.token_urlsafe(32) if enable_revocation_controls else None
    control_digest = hashlib.sha256(control_code.encode()).digest() if control_code else None
    control_consumed = False
    control_sessions: dict[str, tuple[float, bytes]] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "GrantFenceConsole"
        sys_version = ""

        def log_message(self, *_args: Any) -> None:
            return

        def setup(self) -> None:
            self.request.settimeout(5)
            super().setup()

        def _headers(self, status: int, body: bytes, content_type: str,
                     *, cache: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; font-src 'self'; connect-src 'self'; form-action 'self'; "
                "base-uri 'none'; frame-ancestors 'none'; object-src 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()
            self.wfile.write(body)

        def _plain(self, status: int, message: str) -> None:
            self._headers(status, message.encode(), "text/plain; charset=utf-8")

        def _json(self, status: int, value: dict[str, Any]) -> None:
            self._headers(status, json.dumps(value, separators=(",", ":")).encode(),
                          "application/json; charset=utf-8")

        def valid_local(self) -> bool:
            return (self.client_address[0] in {"127.0.0.1", "::1"}
                    and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}")

        def session_valid(self) -> bool:
            raw = self.headers.get("Cookie", "")
            cookie = next((part.strip()[11:] for part in raw.split(";")
                           if part.strip().startswith("gf_session=")), "")
            expiry = sessions.get(cookie, 0)
            if expiry <= time.time():
                sessions.pop(cookie, None)
                return False
            return bool(cookie)

        def control_session(self) -> tuple[str, bytes] | None:
            raw = self.headers.get("Cookie", "")
            cookie = next((part.strip()[19:] for part in raw.split(";")
                           if part.strip().startswith("gf_control_session=")), "")
            value = control_sessions.get(cookie)
            if not cookie or value is None or value[0] <= time.time():
                control_sessions.pop(cookie, None)
                return None
            return cookie, value[1]

        def do_GET(self) -> None:
            if not self.valid_local():
                self._plain(403, "forbidden")
                return
            if self.path == "/api/snapshot":
                expected_origin = f"http://127.0.0.1:{self.server.server_port}"
                if (not self.session_valid()
                        or self.headers.get("Origin") not in (None, expected_origin)):
                    self._json(401, {"error": "session required"})
                    return
                request = urllib.request.Request(
                    broker_endpoint + "/v1/operator/console-snapshot",
                    headers={"Authorization": f"Bearer {operator_token}",
                             "Accept": "application/json"})
                try:
                    opener = urllib.request.build_opener(_NoRedirect)
                    with opener.open(request, timeout=3) as response:
                        body = response.read(MAX_SNAPSHOT_BYTES + 1)
                    if len(body) > MAX_SNAPSHOT_BYTES:
                        self._json(502, {"error": "broker snapshot exceeds size limit"})
                        return
                    snapshot = json.loads(body)
                    if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
                        self._json(502, {"error": "broker snapshot schema is not supported"})
                        return
                    self._json(200, snapshot)
                except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
                    self._json(503, {"error": "broker unavailable or snapshot invalid"})
                return
            if self.path == "/api/capabilities":
                if not self.session_valid():
                    self._json(401, {"error": "session required"})
                    return
                self._json(200, {"revocation_controls": enable_revocation_controls})
                return
            if self.path in {"/", "/index.html"}:
                path = index
                cache = "no-store"
            elif self.path.startswith("/assets/") and "?" not in self.path:
                relative = self.path.removeprefix("/assets/")
                if not relative or any(part in {"", ".", ".."} for part in relative.split("/")):
                    self._plain(404, "not found")
                    return
                asset_root = (STATIC_ROOT / "assets").resolve()
                path = (asset_root / relative).resolve()
                if not path.is_relative_to(asset_root):
                    self._plain(404, "not found")
                    return
                cache = "public, max-age=31536000, immutable"
            else:
                self._plain(404, "not found")
                return
            try:
                if not path.is_file() or path.stat().st_size > MAX_ASSET_BYTES:
                    self._plain(404, "not found")
                    return
                content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                self._headers(200, path.read_bytes(), content_type, cache=cache)
            except OSError:
                self._plain(404, "not found")

        def do_POST(self) -> None:
            nonlocal login_consumed, control_consumed
            expected_origin = f"http://127.0.0.1:{self.server.server_port}"
            if not self.valid_local() or self.headers.get("Origin") != expected_origin:
                self._plain(403, "forbidden")
                return
            if self.path == "/api/control-session":
                current = self.control_session()
                if current is None:
                    self._json(401, {"error": "control session required"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                    if length < 0 or length > 2 or self.rfile.read(length) != b"{}":
                        raise ValueError
                except ValueError:
                    self._json(400, {"error": "invalid request"})
                    return
                csrf = secrets.token_urlsafe(32)
                control_sessions[current[0]] = (control_sessions[current[0]][0], hashlib.sha256(csrf.encode()).digest())
                self._json(200, {"csrf_token": csrf, "expires_in": max(0, int(control_sessions[current[0]][0] - time.time()))})
                return
            if self.path == "/api/revocations":
                current = self.control_session()
                csrf = self.headers.get("X-CSRF-Token", "")
                if (current is None or not csrf or not hmac.compare_digest(
                        current[1], hashlib.sha256(csrf.encode()).digest())):
                    self._json(403, {"error": "mutation session and CSRF token required"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                    if length < 0 or length > 2048:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if (set(body) != {"grant_id", "reason", "expected_snapshot_seq"}
                            or not isinstance(body["grant_id"], str)
                            or not isinstance(body["reason"], str)
                            or isinstance(body["expected_snapshot_seq"], bool)
                            or not isinstance(body["expected_snapshot_seq"], int)):
                        raise ValueError
                except (ValueError, json.JSONDecodeError, AttributeError):
                    self._json(400, {"error": "invalid request"})
                    return
                payload = json.dumps(body, separators=(",", ":")).encode()
                request = urllib.request.Request(
                    broker_endpoint + "/v1/operator/revocations", data=payload,
                    headers={"Authorization": f"Bearer {operator_token}",
                             "Content-Type": "application/json", "Accept": "application/json"})
                opener = urllib.request.build_opener(_NoRedirect)
                try:
                    with opener.open(request, timeout=5) as response:
                        result = json.loads(response.read(MAX_SNAPSHOT_BYTES))
                        self._json(response.status, result)
                except urllib.error.HTTPError as exc:
                    try:
                        result = json.loads(exc.read(4096))
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        result = {"error": "Broker rejected the request."}
                    self._json(exc.code, result)
                except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                    self._json(503, {"error": "Broker unavailable; revocation outcome requires refresh."})
                return
            if self.path != "/session":
                self._plain(404, "not found")
                return
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if length < 0 or length > 256:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                code = body.get("code", "")
                mode = body.get("mode", "read")
                if not isinstance(code, str) or mode not in {"read", "control"}:
                    raise ValueError
                candidate = hashlib.sha256(code.encode()).digest()
            except (ValueError, json.JSONDecodeError, AttributeError):
                self._json(400, {"error": "invalid request"})
                return
            now = time.time()
            for key, expiry in list(sessions.items()):
                if expiry <= now:
                    del sessions[key]
            if len(sessions) >= 32:
                self._json(429, {"error": "too many sessions"})
                return
            if mode == "read":
                if login_consumed or not hmac.compare_digest(login_digest, candidate):
                    self._json(401, {"error": "unauthorized"})
                    return
                session = secrets.token_urlsafe(32)
                sessions[session] = now + 300
                login_consumed = True
                self.send_response(204)
                self.send_header("Set-Cookie", f"gf_session={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age=300")
            else:
                if (not self.session_valid() or not enable_revocation_controls or control_consumed or control_digest is None
                        or not hmac.compare_digest(control_digest, candidate)):
                    self._json(401, {"error": "unauthorized"})
                    return
                if len(control_sessions) >= 32:
                    self._json(429, {"error": "too many control sessions"})
                    return
                session = secrets.token_urlsafe(32)
                csrf = secrets.token_urlsafe(32)
                control_sessions[session] = (now + 300, hashlib.sha256(csrf.encode()).digest())
                control_consumed = True
                payload = json.dumps({"csrf_token": csrf, "expires_in": 300}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Set-Cookie", f"gf_control_session={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age=300")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()

        def do_PUT(self) -> None:
            self._plain(405, "read-only console")

        def do_DELETE(self) -> None:
            self._plain(405, "read-only console")

        def do_OPTIONS(self) -> None:
            self._plain(405, "read-only console")

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    server.timeout = 1
    label = "GrantFence operator console" if enable_revocation_controls else "GrantFence read-only console"
    print(f"{label}: http://127.0.0.1:{server.server_port}/", flush=True)
    print(f"One-time browser session code (expires with this process): {login_code}", flush=True)
    if control_code:
        print(f"One-time mutation control code (expires with this process): {control_code}", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
