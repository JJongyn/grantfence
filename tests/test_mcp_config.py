from __future__ import annotations

import json
import sys

import pytest

from grantfence.mcp_config import load_config, validate_schema_profile


def _write_config(path, *, tools=None, env=None, transport="stdio", endpoint="http://127.0.0.1:8765",
                  coverage="dispatch_only"):
    routes = tools or [{"id": "notes.append", "name": "append_note", "effect": "write",
                       "coverage": "dispatch_only"}]
    lines = ["schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(endpoint)}", "",
             "[upstream]", 'id = "fixture"', f"transport = {json.dumps(transport)}",
             f"command = {json.dumps(sys.executable)}", 'args = []',
             f"cwd = {json.dumps(str(path.parent))}",
             "env = { " + ", ".join(f"{json.dumps(k)} = {json.dumps(v)}"
                                     for k, v in (env or {}).items()) + " }"]
    for route in routes:
        lines.extend(["", "[[tools]]", f"id = {json.dumps(route['id'])}",
                      f"name = {json.dumps(route['name'])}", f"effect = {json.dumps(route['effect'])}",
                      f"coverage = {json.dumps(coverage)}"])
    path.write_text("\n".join(lines))
    return path


def test_config_requires_explicit_unique_local_routes(tmp_path):
    valid = _write_config(tmp_path / "valid.toml")
    config = load_config(valid)
    assert config.tools[0].route_id == "notes.append"
    duplicate = _write_config(tmp_path / "duplicate.toml", tools=[
        {"id": "notes.first", "name": "append_note", "effect": "write"},
        {"id": "notes.second", "name": "append_note", "effect": "read"}])
    with pytest.raises(ValueError, match="Duplicate route"):
        load_config(duplicate)
    with pytest.raises(ValueError, match="127.0.0.1"):
        load_config(_write_config(tmp_path / "remote.toml", endpoint="http://example.com:80"))
    with pytest.raises(ValueError, match="dispatch_only"):
        load_config(_write_config(tmp_path / "unsupported-coverage.toml", coverage="terminal_fence"))


def test_config_rejects_credential_env_and_unverified_transport(tmp_path):
    with pytest.raises(ValueError, match="credential-bearing"):
        load_config(_write_config(tmp_path / "secret.toml", env={"MY_API_KEY": "never-print"}))
    with pytest.raises(ValueError, match="stdio"):
        load_config(_write_config(tmp_path / "http.toml", transport="streamable-http"))


def test_schema_profile_rejects_external_refs_and_unbounded_patterns():
    with pytest.raises(ValueError, match="references"):
        validate_schema_profile({"type": "object", "$ref": "https://example.invalid/schema"})
    with pytest.raises(ValueError, match="patterns"):
        validate_schema_profile({"type": "object", "pattern": "(a+)+$"})
