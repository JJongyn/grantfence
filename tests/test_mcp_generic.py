from __future__ import annotations

import time
import math

import pytest

from grantfence.errors import IdempotencyConflict, InvalidRequest, ScopeDenied


def test_mcp_route_revision_invalidates_old_grant(env):
    store, operator = env["store"], env["operator"]
    principal = env["principal"]
    descriptor = {"name": "append_note", "inputSchema": {
        "type": "object", "properties": {"note": {"type": "string"}},
        "required": ["note"], "additionalProperties": False}}
    route = store.register_mcp_tool(operator, "test.notes.append", "fixture", "write", descriptor)
    grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
    changed = {**descriptor, "description": "newly approved semantics"}
    updated = store.register_mcp_tool(operator, "test.notes.append", "fixture", "write", changed)
    assert updated["route_revision"] == route["route_revision"] + 1
    assert updated["descriptor_hash"] != route["descriptor_hash"]
    with pytest.raises(ScopeDenied):
        store.reserve_remote(grant["agent_token"], {"note": "hello"}, "stable-op",
                             tool_id="test.notes.append", descriptor_hash=updated["descriptor_hash"])


def test_mcp_route_broker_validates_arguments_and_stable_idempotency(env):
    store, operator = env["store"], env["operator"]
    route_id = "test.notes.append"
    descriptor = {"name": "append_note", "inputSchema": {
        "type": "object", "properties": {"note": {"type": "string"}},
        "required": ["note"], "additionalProperties": False}}
    route = store.register_mcp_tool(operator, route_id, "fixture", "write", descriptor)
    grant = store.create_run(operator, env["principal"], [route_id], time.time() + 600)
    first = store.reserve_remote(grant["agent_token"], {"note": "안녕하세요"}, "stable-op",
                                 tool_id=route_id, descriptor_hash=route["descriptor_hash"])
    again = store.reserve_remote(grant["agent_token"], {"note": "안녕하세요"}, "stable-op",
                                 tool_id=route_id, descriptor_hash=route["descriptor_hash"])
    assert again["job_id"] == first["job_id"]
    with pytest.raises(InvalidRequest):
        store.reserve_remote(grant["agent_token"], {"note": 17}, "invalid-op",
                             tool_id=route_id, descriptor_hash=route["descriptor_hash"])
    with pytest.raises(InvalidRequest):
        store.reserve_remote(grant["agent_token"], {"note": math.nan}, "nonfinite-op",
                             tool_id=route_id, descriptor_hash=route["descriptor_hash"])
    with pytest.raises(IdempotencyConflict):
        store.reserve_remote(grant["agent_token"], {"note": "changed"}, "stable-op",
                             tool_id=route_id, descriptor_hash=route["descriptor_hash"])
