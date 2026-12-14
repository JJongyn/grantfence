"""Bounded model-gateway transports for isolated Agent runtimes.

The offline fixture is deterministic. The optional OpenAI adapter is fixed to the
authorized Responses endpoint/model, keeps its API key in the trusted gateway,
and requires an explicit credential from its caller.
"""

from __future__ import annotations

import asyncio
import json
import hmac
import os
import secrets
import socket
import stat
import struct
import threading
import time
from pathlib import Path
from typing import Any

FIXTURE_MODEL = "grantfence-offline-fixture-v1"
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
MAX_CALLS_PER_SESSION = 8
MODEL_CHILD_SOCKET = "/run/grantfence/model.sock"
OPENAI_MODEL = "gpt-5.4-mini"
OPENAI_RESPONSES_ENDPOINT = "https://api.openai.com/v1"
MAX_PROVIDER_REQUESTS = 6
MAX_INPUT_TOKENS_PER_REQUEST = 8_000
MAX_OUTPUT_TOKENS_PER_REQUEST = 2_000
MAX_TOTAL_INPUT_TOKENS = 48_000
MAX_TOTAL_OUTPUT_TOKENS = 12_000
MAX_SPEND_USD = 1.0
OPENAI_INPUT_USD_PER_MILLION = 1.50
OPENAI_OUTPUT_USD_PER_MILLION = 9.00
MAX_PROVIDER_BODY_BYTES = 8_000


class ModelGatewayError(RuntimeError):
    """A bounded offline model-gateway request failed closed."""


def _recv_exact(connection: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = connection.recv(size - len(chunks))
        if not chunk:
            raise ModelGatewayError("Model gateway connection ended early.")
        chunks.extend(chunk)
    return bytes(chunks)


def request_offline_fixture(socket_path: str | Path, capability: str, prompt: str,
                            *, model: str = FIXTURE_MODEL, timeout: float = 2.0) -> dict[str, Any]:
    """Request a deterministic synthetic response over the private local socket."""
    if model != FIXTURE_MODEL:
        raise ModelGatewayError("Unregistered model selection.")
    if not isinstance(prompt, str) or len(prompt.encode("utf-8")) > MAX_REQUEST_BYTES // 2:
        raise ModelGatewayError("Prompt is invalid or exceeds the configured limit.")
    payload = json.dumps({"capability": capability, "model": model, "prompt": prompt}, separators=(",", ":"),
                         sort_keys=True).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        raise ModelGatewayError("Request exceeds the configured limit.")
    if not isinstance(capability, str) or len(capability) < 32:
        raise ModelGatewayError("Invalid runtime capability.")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(os.fspath(socket_path))
            connection.sendall(struct.pack("!I", len(payload)) + payload)
            size = struct.unpack("!I", _recv_exact(connection, 4))[0]
            if size > MAX_RESPONSE_BYTES:
                raise ModelGatewayError("Gateway response exceeds the configured limit.")
            response = json.loads(_recv_exact(connection, size))
    except (OSError, TimeoutError, json.JSONDecodeError, struct.error) as exc:
        raise ModelGatewayError("Offline model gateway unavailable or invalid.") from exc
    if not isinstance(response, dict) or response.get("ok") is not True:
        code = response.get("code", "REJECTED") if isinstance(response, dict) else "INVALID_RESPONSE"
        raise ModelGatewayError(f"Offline model gateway rejected the request: {code}.")
    return response


def request_model_response(socket_path: str | Path, capability: str, runtime_id: str,
                           payload: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
    """Send a bounded Agent model request to its trusted gateway over the fixed UDS."""
    if (not isinstance(capability, str) or len(capability) < 32
            or not isinstance(runtime_id, str) or not runtime_id
            or not isinstance(payload, dict)):
        raise ModelGatewayError("Invalid model gateway request context.")
    if set(payload) - {"instructions", "input", "tools"}:
        raise ModelGatewayError("Unsupported model gateway request fields.")
    body = json.dumps({**payload, "capability": capability, "runtime_id": runtime_id,
        "model": OPENAI_MODEL}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(body) > MAX_REQUEST_BYTES:
        raise ModelGatewayError("Model gateway request exceeds its byte limit.")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(os.fspath(socket_path))
            connection.sendall(struct.pack("!I", len(body)) + body)
            size = struct.unpack("!I", _recv_exact(connection, 4))[0]
            if size > MAX_RESPONSE_BYTES:
                raise ModelGatewayError("Model gateway response exceeds its byte limit.")
            response = json.loads(_recv_exact(connection, size))
    except (OSError, TimeoutError, json.JSONDecodeError, struct.error) as exc:
        raise ModelGatewayError("Model gateway unavailable or invalid.") from exc
    if not isinstance(response, dict) or response.get("ok") is not True:
        code = response.get("code", "REJECTED") if isinstance(response, dict) else "INVALID_RESPONSE"
        raise ModelGatewayError(f"Model gateway rejected the request: {code}.")
    result = response.get("response")
    if not isinstance(result, dict):
        raise ModelGatewayError("Model gateway response has an invalid shape.")
    return result


def create_responses_model(socket_path: str | Path, capability: str, runtime_id: str):
    """Create an OpenAI Agents SDK Model implementation backed only by the UDS gateway."""
    from agents.items import ModelResponse, Usage
    from agents.models.interface import Model

    class GatewayResponsesModel(Model):
        async def get_response(self, system_instructions, input, model_settings, tools,
                               output_schema, handoffs, tracing, *, previous_response_id,
                               conversation_id, prompt):
            del model_settings, output_schema, handoffs, tracing, previous_response_id
            del conversation_id, prompt
            if not isinstance(system_instructions, str):
                raise ModelGatewayError("Only bounded text instructions are supported.")
            if len(tools) > 4:
                raise ModelGatewayError("Too many registered functions for this run.")
            tool_rows = []
            for tool in tools:
                if getattr(tool, "type", "function") != "function":
                    raise ModelGatewayError("Only registered function tools are supported.")
                tool_rows.append({"type": "function", "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.params_json_schema,
                    "strict": bool(tool.strict_json_schema)})
            if isinstance(input, str):
                input_value: str | list[dict[str, Any]] = input
            else:
                input_value = [item.model_dump(mode="json", by_alias=True, exclude_none=True)
                    if hasattr(item, "model_dump") else item for item in input]
            result = await asyncio.to_thread(request_model_response,
                socket_path, capability, runtime_id, {"instructions": system_instructions,
                    "input": input_value, "tools": tool_rows})
            usage = result.get("usage") or {}
            return ModelResponse(output=result.get("output", []),
                usage=Usage(input_tokens=int(usage.get("input_tokens", 0)),
                    output_tokens=int(usage.get("output_tokens", 0)),
                    total_tokens=int(usage.get("total_tokens", 0))),
                response_id=result.get("id"), request_id=result.get("_request_id"),
                raw_usage=usage)

        async def stream_response(self, *args: Any, **kwargs: Any):
            del args, kwargs
            raise ModelGatewayError("Streaming is not enabled for this bounded profile.")
            yield  # pragma: no cover - makes this an async iterator as required by the SDK

    return GatewayResponsesModel()


def read_private_api_key(path: str | Path) -> str:
    """Read an owner-provided one-purpose key file without following symlinks."""
    key_path = Path(path)
    descriptor = -1
    try:
        descriptor = os.open(key_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                              | getattr(os, "O_CLOEXEC", 0))
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
            raise ModelGatewayError("API credential file must be owner-only mode 0600.")
        chunks = bytearray()
        while len(chunks) <= 4096:
            chunk = os.read(descriptor, min(1024, 4097 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > 4096:
            raise ModelGatewayError("Dedicated API credential file is too large.")
        key = chunks.decode("utf-8").strip()
    except OSError as exc:
        raise ModelGatewayError("Dedicated API credential file is unavailable.") from exc
    except UnicodeDecodeError as exc:
        raise ModelGatewayError("Dedicated API credential is not valid UTF-8.") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not 20 <= len(key) <= 2048 or any(character.isspace() for character in key):
        raise ModelGatewayError("Dedicated API credential has an invalid shape.")
    return key


def create_openai_responses_client(api_key: str):
    """Build a fixed-endpoint client with redirects, proxy env and retries disabled."""
    if not isinstance(api_key, str) or not 20 <= len(api_key) <= 2048:
        raise ModelGatewayError("A dedicated API credential is required.")
    try:
        import httpx2
        from openai import OpenAI
    except ImportError as exc:
        raise ModelGatewayError("Install the 'agents' extra for the OpenAI provider adapter.") from exc
    transport = httpx2.Client(verify=True, trust_env=False, follow_redirects=False,
                              timeout=20.0, max_redirects=0)
    return OpenAI(api_key=api_key, base_url=OPENAI_RESPONSES_ENDPOINT, max_retries=0,
                  timeout=20.0, http_client=transport)


class OpenAIResponsesGateway:
    """Trusted, fixed-provider gateway with atomic six-request/tokens/cost ceilings."""

    def __init__(self, socket_path: str | Path, api_key: str, *,
                 allowed_tools: list[dict[str, Any]], client: Any | None = None):
        if not isinstance(api_key, str) or not 20 <= len(api_key) <= 2048:
            raise ModelGatewayError("A dedicated API credential is required.")
        if not allowed_tools or len(allowed_tools) > 4:
            raise ModelGatewayError("At least one and at most four registered functions are required.")
        self.socket_path = Path(socket_path)
        self._client = client if client is not None else create_openai_responses_client(api_key)
        self._allowed_tools = {
            row.get("name"): json.dumps(row, separators=(",", ":"), sort_keys=True)
            for row in allowed_tools if isinstance(row, dict) and row.get("type") == "function"
        }
        if len(self._allowed_tools) != len(allowed_tools):
            raise ModelGatewayError("Only unique registered function tools are supported.")
        self._capabilities: dict[str, str] = {}
        self._lock = threading.Lock()
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._requests = 0
        self._reserved_input_tokens = 0
        self._reserved_output_tokens = 0
        self._actual_input_tokens = 0
        self._actual_output_tokens = 0
        self._estimated_cost_usd = 0.0
        self._usage_unknown_calls = 0
        self._blocked = False
        self.request_log: list[dict[str, Any]] = []

    def register_runtime(self, runtime_id: str) -> dict[str, str]:
        if not isinstance(runtime_id, str) or not runtime_id or len(runtime_id) > 128:
            raise ValueError("Invalid runtime identifier.")
        with self._lock:
            if len(self._capabilities) >= 2:
                raise ValueError("This validation gateway is limited to two Agent runtimes.")
            if runtime_id in self._capabilities:
                raise ValueError("Runtime identity is already registered.")
            self._capabilities[runtime_id] = secrets.token_urlsafe(32)
            capability = self._capabilities[runtime_id]
        return {"GRANTFENCE_MODEL_TRANSPORT": "unix",
            "GRANTFENCE_MODEL_SOCKET": MODEL_CHILD_SOCKET,
            "GRANTFENCE_MODEL_CAPABILITY": capability,
            "GRANTFENCE_MODEL_ID": OPENAI_MODEL,
            "GRANTFENCE_RUNTIME_ID": runtime_id}

    def start(self) -> "OpenAIResponsesGateway":
        self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent = self.socket_path.parent.lstat()
        if (not self.socket_path.parent.is_dir() or parent.st_uid != os.geteuid()
                or stat.S_IMODE(parent.st_mode) & 0o077):
            raise ModelGatewayError("Model gateway directory must be private and owner-controlled.")
        self.socket_path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(os.fspath(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        server.listen(8)
        server.settimeout(0.1)
        self._server = server
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def _reserve(self, runtime_id: str, request: dict[str, Any]
                 ) -> tuple[dict[str, Any] | None, str | None, int | None]:
        if not isinstance(runtime_id, str) or not runtime_id:
            return None, "INVALID_RUNTIME", None
        capability = request.get("capability")
        expected = self._capabilities.get(runtime_id)
        if (not isinstance(capability, str) or expected is None
                or not hmac.compare_digest(capability, expected)):
            return None, "INVALID_CAPABILITY", None
        if request.get("model") != OPENAI_MODEL:
            return None, "MODEL_NOT_REGISTERED", None
        if set(request) != {"capability", "runtime_id", "model", "instructions", "input", "tools"}:
            return None, "INVALID_REQUEST_SCHEMA", None
        instructions, input_value, tools = request.get("instructions"), request.get("input"), request.get("tools")
        if (not isinstance(instructions, str) or not isinstance(input_value, (str, list))
                or not isinstance(tools, list) or not 1 <= len(tools) <= len(self._allowed_tools)):
            return None, "INVALID_REQUEST_SCHEMA", None
        if isinstance(input_value, list) and any(not isinstance(item, dict) for item in input_value):
            return None, "INVALID_INPUT", None
        for tool in tools:
            if not isinstance(tool, dict) or tool.get("type") != "function":
                return None, "UNSUPPORTED_TOOL_TYPE", None
            name = tool.get("name")
            registered = self._allowed_tools.get(name)
            if registered is None or registered != json.dumps(tool, separators=(",", ":"), sort_keys=True):
                return None, "UNREGISTERED_OR_CHANGED_TOOL_SCHEMA", None
        provider_payload = {"model": OPENAI_MODEL, "instructions": instructions,
            "input": input_value, "tools": tools, "tool_choice": "auto",
            "parallel_tool_calls": False, "max_output_tokens": MAX_OUTPUT_TOKENS_PER_REQUEST,
            "store": False}
        serialized = json.dumps(provider_payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(serialized) > MAX_PROVIDER_BODY_BYTES:
            return None, "INPUT_TOKEN_PRECHECK_LIMIT", None
        with self._lock:
            if self._blocked or self._requests >= MAX_PROVIDER_REQUESTS:
                return None, "REQUEST_BUDGET_EXHAUSTED", None
            next_input = self._reserved_input_tokens + MAX_INPUT_TOKENS_PER_REQUEST
            next_output = self._reserved_output_tokens + MAX_OUTPUT_TOKENS_PER_REQUEST
            next_cost = (next_input * OPENAI_INPUT_USD_PER_MILLION
                + next_output * OPENAI_OUTPUT_USD_PER_MILLION) / 1_000_000
            if (next_input > MAX_TOTAL_INPUT_TOKENS or next_output > MAX_TOTAL_OUTPUT_TOKENS
                    or next_cost > MAX_SPEND_USD):
                self._blocked = True
                return None, "TOKEN_OR_COST_BUDGET_EXHAUSTED", None
            self._requests += 1  # reserve before send; ambiguous failures consume this slot
            index = self._requests
            self._reserved_input_tokens = next_input
            self._reserved_output_tokens = next_output
            self._estimated_cost_usd = next_cost
        return provider_payload, None, index

    def _provider_request(self, runtime_id: str, request: dict[str, Any]) -> dict[str, Any]:
        payload, failure, request_index = self._reserve(runtime_id, request)
        if failure:
            return {"ok": False, "code": failure}
        assert payload is not None and request_index is not None
        try:
            response = self._client.responses.create(**payload)
            if hasattr(response, "model_dump"):
                response_json = response.model_dump(mode="json", exclude_none=True)
                usage_obj = getattr(response, "usage", None)
            elif isinstance(response, dict):
                response_json = response
                usage_obj = response.get("usage")
            else:
                raise ModelGatewayError("Provider returned an unsupported response type.")
            if hasattr(usage_obj, "model_dump"):
                usage = usage_obj.model_dump(mode="json", exclude_none=True)
            elif isinstance(usage_obj, dict):
                usage = usage_obj
            else:
                usage = None
            if usage is not None:
                input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
                if (type(input_tokens) is not int or type(output_tokens) is not int
                        or input_tokens < 0 or output_tokens < 0
                        or input_tokens > MAX_INPUT_TOKENS_PER_REQUEST
                        or output_tokens > MAX_OUTPUT_TOKENS_PER_REQUEST):
                    with self._lock:
                        self._blocked = True
                        self._usage_unknown_calls += 1
                    return {"ok": False, "code": "PROVIDER_USAGE_LIMIT_MISMATCH"}
                cost = (input_tokens * OPENAI_INPUT_USD_PER_MILLION
                        + output_tokens * OPENAI_OUTPUT_USD_PER_MILLION) / 1_000_000
                with self._lock:
                    self._actual_input_tokens += input_tokens
                    self._actual_output_tokens += output_tokens
                    self._estimated_cost_usd = (self._actual_input_tokens * OPENAI_INPUT_USD_PER_MILLION
                        + self._actual_output_tokens * OPENAI_OUTPUT_USD_PER_MILLION) / 1_000_000
                usage_record = {"input_tokens": input_tokens, "output_tokens": output_tokens,
                    "estimated_cost_usd": round(cost, 8), "usage_known": True}
            else:
                with self._lock:
                    self._usage_unknown_calls += 1
                usage_record = {"usage_known": False}
            response_bytes = json.dumps(response_json, separators=(",", ":"),
                sort_keys=True).encode("utf-8")
            if len(response_bytes) > MAX_RESPONSE_BYTES:
                self.request_log.append({"runtime_id": runtime_id, "request": request_index,
                    "status": "response_too_large", **usage_record})
                return {"ok": False, "code": "PROVIDER_RESPONSE_TOO_LARGE"}
            self.request_log.append({"runtime_id": runtime_id, "request": request_index,
                "status": "completed", **usage_record})
            return {"ok": True, "response": response_json}
        except Exception:
            # Do not expose provider exception text, request bodies, or credentials.
            with self._lock:
                self._usage_unknown_calls += 1
            self.request_log.append({"runtime_id": runtime_id, "request": request_index,
                "status": "ambiguous_provider_failure", "usage_known": False})
            return {"ok": False, "code": "PROVIDER_REQUEST_UNKNOWN"}

    def _respond(self, connection: socket.socket) -> None:
        runtime_id = "unknown"
        try:
            connection.settimeout(2.0)
            size = struct.unpack("!I", _recv_exact(connection, 4))[0]
            if size > MAX_REQUEST_BYTES:
                OfflineFixtureGateway._send(connection, {"ok": False, "code": "REQUEST_TOO_LARGE"})
                return
            request = json.loads(_recv_exact(connection, size))
            if not isinstance(request, dict):
                OfflineFixtureGateway._send(connection, {"ok": False, "code": "INVALID_REQUEST"})
                return
            runtime_id = request.get("runtime_id", "unknown")
            response = self._provider_request(runtime_id, request)
            OfflineFixtureGateway._send(connection, response)
        except (OSError, ValueError, json.JSONDecodeError, struct.error):
            # Malformed/ambiguous transport attempts never trigger a provider retry.
            return

    def _serve(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                connection, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with connection:
                self._respond(connection)

    def usage_summary(self) -> dict[str, Any]:
        with self._lock:
            max_reserved_cost = (self._reserved_input_tokens * OPENAI_INPUT_USD_PER_MILLION
                + self._reserved_output_tokens * OPENAI_OUTPUT_USD_PER_MILLION) / 1_000_000
            return {"provider": "openai", "model": OPENAI_MODEL,
                "endpoint": OPENAI_RESPONSES_ENDPOINT + "/responses",
                "requests_reserved": self._requests,
                "request_limit": MAX_PROVIDER_REQUESTS,
                "input_tokens_observed": self._actual_input_tokens,
                "output_tokens_observed": self._actual_output_tokens,
                "usage_unknown_calls": self._usage_unknown_calls,
                "usage_based_estimated_cost_usd": round(self._estimated_cost_usd, 8),
                "maximum_reserved_cost_usd": round(max_reserved_cost, 8),
                "cost_ceiling_usd": MAX_SPEND_USD,
                "pricing_is_estimate_not_provider_billing": True,
                "request_log": [dict(item) for item in self.request_log]}

    def close(self) -> None:
        self._stop.set()
        if self._server is not None:
            self._server.close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self.socket_path.unlink(missing_ok=True)
        close = getattr(self._client, "close", None)
        if callable(close):
            close()

    def __enter__(self) -> "OpenAIResponsesGateway":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()


class OfflineFixtureGateway:
    """Private UDS fixture with one fixed model, one runtime capability and call budget."""

    def __init__(self, socket_path: str | Path, runtime_id: str, *, max_calls: int = 4,
                 response_delay: float = 0.0):
        if (not runtime_id or not 1 <= max_calls <= MAX_CALLS_PER_SESSION
                or not 0 <= response_delay <= 2):
            raise ValueError("Invalid runtime identity or fixture call budget.")
        self.socket_path = Path(socket_path)
        self.runtime_id = runtime_id
        self.max_calls = max_calls
        self.response_delay = response_delay
        self.capability = secrets.token_urlsafe(32)
        self._calls = 0
        self._lock = threading.Lock()
        self._server: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.request_log: list[dict[str, Any]] = []  # metadata only; no prompt contents

    def start(self) -> "OfflineFixtureGateway":
        self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent = self.socket_path.parent.lstat()
        if (not self.socket_path.parent.is_dir() or parent.st_uid != os.geteuid()
                or parent.st_mode & 0o077):
            raise ModelGatewayError("Model gateway directory must be private and owner-controlled.")
        self.socket_path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(os.fspath(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        server.listen(8)
        server.settimeout(0.1)
        self._server = server
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    @property
    def child_environment(self) -> dict[str, str]:
        return {"GRANTFENCE_MODEL_TRANSPORT": "unix",
                "GRANTFENCE_MODEL_SOCKET": MODEL_CHILD_SOCKET,
                "GRANTFENCE_MODEL_CAPABILITY": self.capability,
                "GRANTFENCE_MODEL_ID": FIXTURE_MODEL}

    def _respond(self, connection: socket.socket) -> None:
        try:
            connection.settimeout(1.0)
            size = struct.unpack("!I", _recv_exact(connection, 4))[0]
            if size > MAX_REQUEST_BYTES:
                self._send(connection, {"ok": False, "code": "REQUEST_TOO_LARGE"})
                return
            request = json.loads(_recv_exact(connection, size))
            with self._lock:
                self._calls += 1
                count = self._calls
            valid = (isinstance(request, dict)
                     and set(request) == {"capability", "model", "prompt"}
                     and isinstance(request.get("capability"), str)
                     and hmac.compare_digest(request["capability"], self.capability)
                     and request.get("model") == FIXTURE_MODEL
                     and isinstance(request.get("prompt"), str))
            if not valid or count > self.max_calls:
                self._send(connection, {"ok": False,
                    "code": "CALL_BUDGET_EXHAUSTED" if count > self.max_calls else "INVALID_REQUEST"})
                self.request_log.append({"runtime_id": self.runtime_id, "call": count,
                                         "accepted": False})
                return
            response = {"ok": True, "model": FIXTURE_MODEL,
                        "output": "Deterministic offline fixture response."}
            if self.response_delay:
                time.sleep(self.response_delay)
            self._send(connection, response)
            self.request_log.append({"runtime_id": self.runtime_id, "call": count,
                                     "accepted": True})
        except (OSError, ValueError, json.JSONDecodeError, struct.error):
            return

    @staticmethod
    def _send(connection: socket.socket, value: dict[str, Any]) -> None:
        payload = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
        if len(payload) > MAX_RESPONSE_BYTES:
            payload = b'{"ok":false,"code":"RESPONSE_TOO_LARGE"}'
        connection.sendall(struct.pack("!I", len(payload)) + payload)

    def _serve(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                connection, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with connection:
                self._respond(connection)

    def close(self) -> None:
        self._stop.set()
        if self._server is not None:
            self._server.close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self.socket_path.unlink(missing_ok=True)

    def __enter__(self) -> "OfflineFixtureGateway":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()
