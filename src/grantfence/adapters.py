"""Versioned, framework-neutral adapter contract and capability description."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping, Protocol, runtime_checkable

from grantfence.sdk import GrantFenceClient


@dataclass(frozen=True)
class AdapterManifest:
    schema_version: int
    adapter_id: str
    adapter_version: str
    framework: str
    tested_framework_version: str | None
    execution_modes: tuple[str, ...]
    supported_route_kinds: tuple[str, ...]
    mediation_scope: str
    sync: bool
    async_: bool
    stable_replay_keys: bool
    explicit_delegation: bool
    checkpoint_support: str
    broker_required: bool
    closure_scope: str
    unsupported_paths: tuple[str, ...]
    evidence_class: str
    declared_capabilities: tuple[str, ...] = ()
    observed_capabilities: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key, value in data.items():
            if isinstance(value, tuple):
                data[key] = list(value)
        data["async"] = data.pop("async_")
        return data


@runtime_checkable
class FrameworkAdapter(Protocol):
    """Adapter contract; authorization stays in Broker and never belongs here."""

    def manifest(self) -> AdapterManifest: ...

    def bind(self, client: GrantFenceClient, routes: list[dict[str, Any]]) -> Any: ...


@dataclass(frozen=True)
class GrantFenceOperationContext:
    """Trusted host mapping from framework correlation IDs to logical operation IDs.

    Framework/model call IDs are lookup keys only. They never become authorization or replay
    identity by themselves. The host must create this context outside model-controlled input.
    """

    logical_operations: Mapping[str, str]


def resolve_logical_operation_id(context: Any, model_call_id: str) -> str | None:
    """Resolve a call correlation ID through trusted host context; fail closed if absent."""
    if not isinstance(model_call_id, str) or not model_call_id:
        return None
    mapping = getattr(context, "logical_operations", None)
    if mapping is None and isinstance(context, Mapping):
        mapping = context.get("grantfence_logical_operations")
    if not isinstance(mapping, Mapping):
        return None
    operation_id = mapping.get(model_call_id)
    if not isinstance(operation_id, str) or not operation_id.strip() or len(operation_id) > 256:
        return None
    return operation_id


def sdk_manifest() -> AdapterManifest:
    return AdapterManifest(1, "grantfence.python.async", "1", "GrantFence SDK", None,
        ("async" ,), ("local_transactional",), "explicit broker calls only", False, True,
        True, False, "not_applicable", True, "same_database_local_sink_only",
        ("direct Python", "shell", "network outside broker"), "declared",
        ("async local operation calls", "typed outcome distinction", "no automatic retry"), ())


class RouteClient:
    """Route-limited facade for direct framework-neutral SDK use."""

    def __init__(self, client: GrantFenceClient, routes: list[dict[str, Any]]):
        self._client = client
        self._routes = {row["tool_id"] for row in routes}

    async def call(self, tool_id: str, arguments: dict[str, Any], *,
                   logical_operation_id: str):
        from grantfence.sdk import ToolOutcome
        if tool_id not in self._routes:
            return ToolOutcome("denied", code="TOOL_NOT_REGISTERED")
        return await self._client.call_local(tool_id, arguments,
                                             operation_id=logical_operation_id)


class PythonSDKAdapter:
    def manifest(self) -> AdapterManifest:
        return sdk_manifest()

    def bind(self, client: GrantFenceClient, routes: list[dict[str, Any]]) -> RouteClient:
        return RouteClient(client, routes)
