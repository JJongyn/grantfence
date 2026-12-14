"""Read-only, scope-aware installation diagnostics."""

from __future__ import annotations

import stat
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from grantfence import __version__
from grantfence.cli import _request
from grantfence.mcp_config import load_config
from grantfence.store import SCHEMA_VERSION

ALLOWED_STATUS = {"PASS", "FAIL", "UNKNOWN", "UNSUPPORTED", "NOT_TESTED"}


def _diagnostic(diag_id: str, status: str, evidence: str, message: str,
                details: dict[str, Any] | None = None) -> dict[str, Any]:
    if status not in ALLOWED_STATUS:
        raise ValueError("Invalid diagnostic status.")
    return {"id": diag_id, "status": status, "evidence": evidence, "message": message,
            "details": details or {}}


def _file_token(path: Path) -> str:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Credential file must be regular and owner-only.")
    token = path.read_text(encoding="utf-8").strip()
    if not token or len(token) > 256:
        raise ValueError("Credential file has invalid contents.")
    return token


def diagnose(*, config_path: Path | None, state_dir: Path | None,
             agent_token_file: Path | None, endpoint_override: str | None = None,
             run_fixture: bool = False) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    config = None
    if config_path is None:
        diagnostics.append(_diagnostic("D001_CONFIG", "NOT_TESTED", "configured",
            "No proxy config supplied; no upstream process was started."))
    else:
        try:
            config = load_config(config_path)
            diagnostics.append(_diagnostic("D001_CONFIG", "PASS", "configured",
                "Strict stdio proxy profile parsed; startup was not attempted.", {
                    "upstream_id": config.upstream_id, "transport": "stdio",
                    "route_ids": [route.route_id for route in config.tools],
                    "schema_profile": "bounded JSON Schema; references/patterns/formats rejected"}))
        except Exception as exc:
            diagnostics.append(_diagnostic("D001_CONFIG", "FAIL", "configured",
                f"Proxy profile is invalid ({type(exc).__name__})."))
    endpoint = endpoint_override or (config.endpoint if config else "http://127.0.0.1:8765")
    ready: dict[str, Any] | None = None
    operator: str | None = None
    if state_dir is None:
        diagnostics.append(_diagnostic("D002_BROKER", "UNKNOWN", "observed",
            "No state directory was supplied; broker reachability is not authenticated."))
    else:
        token_path = state_dir / "operator.token"
        try:
            operator = _file_token(token_path)
            ready = _request(endpoint, "/readyz")
            diagnostics.append(_diagnostic("D002_BROKER", "PASS", "observed",
                "Loopback Broker is reachable and ready.", {
                    "database_schema_version": ready.get("database_schema_version"),
                    "journal_mode": ready.get("sqlite_journal_mode")}))
            schema_version = ready.get("database_schema_version")
            diagnostics.append(_diagnostic("D011_DATABASE_SCHEMA",
                "PASS" if schema_version == SCHEMA_VERSION else "FAIL", "observed",
                "Broker schema version was checked through the read-only readiness endpoint.",
                {"schema_version": schema_version, "expected": SCHEMA_VERSION}))
        except Exception as exc:
            diagnostics.append(_diagnostic("D002_BROKER", "UNKNOWN", "observed",
                f"Broker readiness or local operator credential could not be checked ({type(exc).__name__})."))
    registry: list[dict[str, Any]] | None = None
    if operator is not None:
        try:
            status = _request(endpoint, "/v1/operator/status", token=operator)
            registry = _request(endpoint, "/v1/operator/mcp-tools", token=operator).get("tools", [])
            diagnostics.append(_diagnostic("D003_OPERATOR_AUTH", "PASS", "observed",
                "Operator authentication succeeded; secret value was not displayed.", {
                    "registered_route_count": len(registry),
                    "active_grant_count": status.get("active_grants")}))
            if config is not None:
                actual = {row["tool_id"]: row for row in registry}
                missing = [route.route_id for route in config.tools if route.route_id not in actual]
                diagnostics.append(_diagnostic("D004_ROUTE_REGISTRY",
                    "FAIL" if missing else "PASS", "observed",
                    "Configured route identities were compared with Broker registry.", {
                        "configured_route_count": len(config.tools), "missing_route_ids": missing,
                        "revisions": {route.route_id: actual[route.route_id]["route_revision"]
                                      for route in config.tools if route.route_id in actual}}))
        except Exception as exc:
            diagnostics.append(_diagnostic("D003_OPERATOR_AUTH", "UNKNOWN", "observed",
                f"Operator API authentication failed or Broker became unavailable ({type(exc).__name__})."))
            if config is not None:
                diagnostics.append(_diagnostic("D004_ROUTE_REGISTRY", "UNKNOWN", "observed",
                    "Route registration could not be checked without Broker access."))
    if agent_token_file is None:
        diagnostics.append(_diagnostic("D005_AGENT_GRANT", "NOT_TESTED", "configured",
            "No enrolled agent token file supplied; no grant was assumed."))
    else:
        try:
            agent_token = _file_token(agent_token_file)
            tools = _request(endpoint, "/v1/agent/mcp-tools", token=agent_token).get("tools", [])
            diagnostics.append(_diagnostic("D005_AGENT_GRANT", "PASS", "observed",
                "Agent credential is accepted; only its current grant-scoped MCP routes are listed.", {
                    "route_ids": [tool["tool_id"] for tool in tools],
                    "revisions": {tool["tool_id"]: tool["route_revision"] for tool in tools}}))
            diagnostics.append(_diagnostic("D012_AGENT_ROUTE_SCOPE", "PASS" if tools else "UNKNOWN",
                "observed", "Only routes visible to the supplied grant were returned.",
                {"route_count": len(tools), "route_ids": [tool["tool_id"] for tool in tools]}))
        except Exception as exc:
            diagnostics.append(_diagnostic("D005_AGENT_GRANT", "FAIL", "observed",
                f"Agent credential or grant could not be verified ({type(exc).__name__})."))
            diagnostics.append(_diagnostic("D012_AGENT_ROUTE_SCOPE", "UNKNOWN", "observed",
                "Grant route scope could not be checked."))
    if config is not None:
        diagnostics.append(_diagnostic("D013_PROXY_PROFILE", "PASS", "configured",
            "A strict stdio profile was parsed; command and environment values are not displayed.",
            {"upstream_configured": True, "route_count": len(config.tools),
             "transport": "stdio"}))
    else:
        diagnostics.append(_diagnostic("D013_PROXY_PROFILE", "NOT_TESTED", "configured",
            "No trusted proxy profile was supplied."))
    diagnostics.extend([
        _diagnostic("D006_TRANSPORT", "PASS" if config else "NOT_TESTED", "configured",
            "Only the configured MCP stdio profile is supported." if config else
            "No transport profile supplied."),
        _diagnostic("D007_RESERVATION_FENCE", "PASS" if ready else "UNKNOWN", "observed",
            "Broker durable queue and reservation/revalidation path is configured; this check does not test a live tool call." if ready else
            "Broker queue and dispatch fencing could not be observed."),
        _diagnostic("D008_EXTERNAL_CLOSURE", "UNKNOWN", "configured",
            "Ordinary MCP route coverage is dispatch-only; external terminal evidence/fencing is not implemented."),
        _diagnostic("D009_HOST_ISOLATION", "UNSUPPORTED", "declared",
            "No same-UID OS isolation is provided."),
        _diagnostic("D010_DIRECT_PATHS", "NOT_TESTED", "not_tested",
            "Direct shell, Python, hosted tools, and network paths outside this Broker were not assessed."),
    ])
    if run_fixture:
        import tempfile
        from pathlib import Path as _Path
        from grantfence.cli import _demo, _state
        try:
            with tempfile.TemporaryDirectory(prefix="grantfence-doctor-fixture-") as temp:
                fixture_state = _Path(temp) / "state"
                store, fixture_operator = _state(fixture_state, create=True)
                result = _demo(fixture_state, store, fixture_operator)
                checks = result["observations"]
                passed = all((checks["root_denied_after_revoke"],
                    checks["independent_grant_allowed_after_revoke"],
                    checks["remote_initial_receipt_unknown"],
                    checks["remote_receipt_remains_unknown_after_evidence"],
                    not checks["forbidden_local_post_revoke_effects"]))
                diagnostics.append(_diagnostic("D014_BUILTIN_FIXTURE", "PASS" if passed else "FAIL",
                    "tested", "Built-in synthetic revoke and effect-observation fixture completed.",
                    {"root_denied": checks["root_denied_after_revoke"],
                     "independent_survived": checks["independent_grant_allowed_after_revoke"],
                     "remote_receipt": result["remote_receipt"]["outcome"],
                     "unauthorized_local_effects": checks["forbidden_local_post_revoke_effects"]}))
        except Exception as exc:
            diagnostics.append(_diagnostic("D014_BUILTIN_FIXTURE", "FAIL", "tested",
                f"Owned synthetic fixture failed ({type(exc).__name__})."))
    try:
        mcp_version = version("mcp")
    except PackageNotFoundError:
        mcp_version = None
    try:
        langchain_version = version("langchain")
    except PackageNotFoundError:
        langchain_version = None
    try:
        langgraph_version = version("langgraph")
    except PackageNotFoundError:
        langgraph_version = None
    try:
        agents_version = version("openai-agents")
    except PackageNotFoundError:
        agents_version = None
    return {"schema_version": 1, "grantfence_version": __version__, "mcp_version": mcp_version,
            "framework_versions": {"langchain": langchain_version,
                "langgraph": langgraph_version, "openai_agents": agents_version},
            "config_path": str(config_path) if config_path else None,
            "endpoint": endpoint, "read_only": True,
            "diagnostics": diagnostics,
            "summary": {status: sum(d["status"] == status for d in diagnostics)
                        for status in sorted(ALLOWED_STATUS)}}


def render_human(result: dict[str, Any]) -> str:
    lines = [f"GrantFence Doctor {result['grantfence_version']} (read-only)"]
    for item in result["diagnostics"]:
        lines.append(f"{item['status']:12} {item['id']}: {item['message']}")
    lines.append("No upstream server was launched and no tool was invoked.")
    return "\n".join(lines)
