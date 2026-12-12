"""Strict operator-authored configuration and canonical MCP route fingerprints."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_CONFIG_BYTES = 64 * 1024
MAX_TOOLS = 64
MAX_SCHEMA_DEPTH = 32
MAX_SCHEMA_NODES = 10_000
ROUTE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
SECRET_ENV_PARTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "CREDENTIAL", "AUTHORIZATION")


@dataclass(frozen=True)
class ToolRoute:
    route_id: str
    name: str
    effect: str
    coverage: str


@dataclass(frozen=True)
class MCPConfig:
    path: Path
    endpoint: str
    upstream_id: str
    command: str
    args: tuple[str, ...]
    cwd: str
    env: dict[str, str]
    timeout_seconds: float
    tools: tuple[ToolRoute, ...]


def _object(value: Any, allowed: set[str], required: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed or required - set(value):
        raise ValueError(f"{label} has missing or unsupported fields.")
    return value


def load_config(path: str | Path, *, require_trusted_permissions: bool = True) -> MCPConfig:
    path = Path(path)
    info = path.stat()
    if require_trusted_permissions and stat.S_IMODE(info.st_mode) & 0o022:
        raise ValueError("MCP config must not be group/world writable.")
    if info.st_size > MAX_CONFIG_BYTES:
        raise ValueError("MCP config exceeds 64 KiB.")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    root = _object(raw, {"schema_version", "broker", "upstream", "tools"},
                   {"schema_version", "broker", "upstream", "tools"}, "root")
    if root["schema_version"] != 1:
        raise ValueError("Unsupported MCP config schema_version.")
    broker = _object(root["broker"], {"endpoint"}, {"endpoint"}, "broker")
    endpoint = broker["endpoint"]
    parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
    if (parsed is None or parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or
            parsed.username or parsed.password or parsed.path not in {"", "/"} or
            parsed.query or parsed.fragment):
        raise ValueError("broker.endpoint must be a local 127.0.0.1 HTTP origin.")

    upstream = _object(root["upstream"],
                       {"id", "transport", "command", "args", "cwd", "env", "timeout_seconds"},
                       {"id", "transport", "command", "args", "cwd", "env"}, "upstream")
    if upstream["transport"] != "stdio":
        raise ValueError("Only the explicitly tested stdio upstream transport is supported.")
    upstream_id, command = upstream["id"], upstream["command"]
    if not isinstance(upstream_id, str) or not ROUTE_ID.fullmatch(upstream_id):
        raise ValueError("upstream.id is invalid.")
    if not isinstance(command, str) or not Path(command).is_absolute() or not Path(command).is_file():
        raise ValueError("upstream.command must be an existing absolute executable path.")
    if not os.access(command, os.X_OK):
        raise ValueError("upstream.command is not executable.")
    args, cwd, env = upstream["args"], upstream["cwd"], upstream["env"]
    if (not isinstance(args, list) or len(args) > 32 or
            any(not isinstance(item, str) or len(item) > 4096 or "\x00" in item for item in args)):
        raise ValueError("upstream.args must be a bounded string array.")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        raise ValueError("upstream.cwd must be an existing absolute directory.")
    if not isinstance(env, dict) or len(env) > 32:
        raise ValueError("upstream.env must be a bounded string map.")
    safe_env: dict[str, str] = {}
    for key, value in env.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or
                not isinstance(value, str) or len(value) > 4096 or "\x00" in value):
            raise ValueError("upstream.env contains an invalid entry.")
        if any(part in key.upper() for part in SECRET_ENV_PARTS):
            raise ValueError("upstream.env cannot name credential-bearing variables.")
        safe_env[key] = value
    timeout = upstream.get("timeout_seconds", 10.0)
    if (not isinstance(timeout, (float, int)) or isinstance(timeout, bool) or
            not 0.05 <= timeout <= 60):
        raise ValueError("upstream.timeout_seconds must be from 0.05 to 60.")

    raw_tools = root["tools"]
    if not isinstance(raw_tools, list) or not 1 <= len(raw_tools) <= MAX_TOOLS:
        raise ValueError("tools must contain 1 to 64 explicit routes.")
    routes: list[ToolRoute] = []
    ids: set[str] = set()
    names: set[str] = set()
    for raw_tool in raw_tools:
        tool = _object(raw_tool, {"id", "name", "effect", "coverage"},
                       {"id", "name", "effect", "coverage"}, "tool")
        route_id, name, effect, coverage = (tool["id"], tool["name"], tool["effect"],
                                             tool["coverage"])
        if not isinstance(route_id, str) or not ROUTE_ID.fullmatch(route_id):
            raise ValueError("tool.id is invalid.")
        if not isinstance(name, str) or not name or len(name) > 200:
            raise ValueError("tool.name must contain 1 to 200 characters.")
        if effect not in {"read", "write"}:
            raise ValueError("tool.effect must be read or write.")
        if coverage != "dispatch_only":
            raise ValueError("Only dispatch_only MCP route coverage is supported.")
        if route_id in ids or name in names:
            raise ValueError("Duplicate route ID or ambiguous downstream tool name.")
        ids.add(route_id)
        names.add(name)
        routes.append(ToolRoute(route_id, name, effect, coverage))
    return MCPConfig(path, endpoint, upstream_id, command, tuple(args), cwd, safe_env,
                     float(timeout), tuple(routes))


def descriptor_fingerprint(route_id: str, upstream_id: str, revision: int,
                           descriptor: dict[str, Any]) -> str:
    payload = {"fingerprint_version": 1, "route_id": route_id,
               "upstream_id": upstream_id, "route_revision": revision,
               "descriptor": descriptor}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_schema_profile(schema: Any) -> None:
    """Accept bounded JSON Schema 2020-12 shapes without refs or executable formats."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:  # pragma: no cover - exercised by a core-only clean install
        raise ValueError("Install the optional MCP extra to validate MCP JSON schemas.") from exc
    if not isinstance(schema, dict):
        raise ValueError("Tool input schema must be an object.")
    nodes = 0

    def inspect(value: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if depth > MAX_SCHEMA_DEPTH or nodes > MAX_SCHEMA_NODES:
            raise ValueError("Tool schema exceeds depth or node limits.")
        if isinstance(value, dict):
            if any(key in value for key in ("$ref", "$dynamicRef", "$recursiveRef", "pattern", "format")):
                raise ValueError("External references, regex patterns and formats are unsupported.")
            for child in value.values():
                inspect(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                inspect(child, depth + 1)
        elif not isinstance(value, (str, int, float, bool, type(None))):
            raise ValueError("Tool schema contains a non-JSON value.")

    inspect(schema, 0)
    Draft202012Validator.check_schema(schema)
