"""Run real framework integration tests and emit a conservative adapter matrix.

This runner delegates to the repository's pytest integration tests; it does not call adapter
callbacks itself or infer untested capabilities from a manifest.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROFILES: dict[str, dict[str, Any]] = {
    "sdk": {
        "version": "framework-neutral GrantFence SDK",
        "nodeids": [
            "tests/test_adapters.py::test_framework_neutral_sdk_real_broker_route_replay_revoke_and_scope",
            "tests/test_adapters.py::test_adapter_manifest_distinguishes_claims_from_observations",
        ],
        "cases": ["AC01", "AC02", "AC04", "AC05", "AC06", "AC12"],
        "not_applicable": {"AC07": "The framework-neutral SDK has no model/tool-call correlation ID; it accepts a host logical operation ID directly."},
    },
    "langchain": {
        "version": "LangChain 1.6.0",
        "nodeids": [
            "tests/test_langchain_adapter.py::test_real_langchain_agent_mediates_local_tool_and_revoke_isolation",
            "tests/test_langchain_mcp_adapter.py::test_langchain_actual_mcp_proxy_route_effect_then_revoke_and_independent",
            "tests/test_langchain_adapter.py::test_langchain_actual_runtime_timeout_and_cancel_keep_committed_effect_unknown_no_retry",
        ],
        "cases": ["AC01", "AC02", "AC03", "AC07", "AC09", "AC10", "AC11"],
    },
    "langchain_mcp": {
        "version": "LangChain 1.6.0 / MCP SDK 2.2.0",
        "nodeids": [
            "tests/test_langchain_mcp_adapter.py::test_langchain_actual_mcp_proxy_route_effect_then_revoke_and_independent",
        ],
        "cases": ["AC01", "AC02", "AC03", "AC07", "AC08", "AC09", "AC11"],
    },
    "langgraph": {
        "version": "LangGraph 1.3.2",
        "nodeids": [
            "tests/test_langgraph_adapter.py::test_direct_langgraph_toolnode_revoke_interrupt_replay_and_context_isolation",
            "tests/test_langgraph_adapter.py::test_langgraph_toolnode_timeout_and_cancel_after_commit_remain_unknown_and_replay_safe",
        ],
        "cases": ["AC01", "AC02", "AC03", "AC04", "AC05", "AC06", "AC07", "AC09", "AC10", "AC11"],
    },
    "agents": {
        "version": "OpenAI Agents SDK 0.27.0",
        "nodeids": [
            "tests/test_agents_sdk_adapter.py::test_openai_agents_runner_offline_function_tool_revoke_and_replay",
            "tests/test_agents_sdk_adapter.py::test_agents_runner_timeout_and_cancel_after_local_commit_reconcile_without_replay",
        ],
        "cases": ["AC01", "AC02", "AC03", "AC05", "AC07", "AC08", "AC09", "AC10", "AC11"],
    },
    "mcp": {
        "version": "MCP SDK 2.2.0 / LangChain 1.6.0",
        "nodeids": [
            "tests/test_mcp_stdio.py::test_official_mcp_stdio_proxy_enforces_revoke_with_independent_effect_sink",
            "tests/test_langchain_mcp_adapter.py::test_langchain_actual_mcp_proxy_route_effect_then_revoke_and_independent",
        ],
        "cases": ["AC01", "AC02", "AC03", "AC07", "AC08", "AC09", "AC10", "AC11", "AC12"],
    },
}

NOT_COVERED: dict[str, str] = {}


def run(profile: str, output: Path) -> dict[str, Any]:
    names = list(PROFILES) if profile == "all" else [profile]
    results: list[dict[str, Any]] = []
    for name in names:
        spec = PROFILES[name]
        started = time.monotonic()
        command = [sys.executable, "-m", "pytest", "-q", *spec["nodeids"]]
        proc = subprocess.run(
            command,
            cwd=ROOT,
            text=True,
            capture_output=True,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        )
        elapsed = time.monotonic() - started
        passed = proc.returncode == 0 and " passed" in proc.stdout
        for case_id in spec["cases"]:
            results.append(
                {
                    "profile": name,
                    "framework_version": spec["version"],
                    "case_id": case_id,
                    "status": "PASS" if passed else "FAIL",
                    "test_nodeids": spec["nodeids"],
                    "elapsed_seconds": round(elapsed, 3),
                    "return_code": proc.returncode,
                    "independent_effect_evidence": "see test node artifacts",
                    "stdout": proc.stdout.strip(),
                    "stderr": proc.stderr.strip(),
                }
            )
        for case_id, reason in spec.get("not_applicable", {}).items():
            results.append({"profile": name, "framework_version": spec["version"],
                            "case_id": case_id, "status": "NOT_APPLICABLE", "reason": reason})
    for case_id, reason in NOT_COVERED.items():
        results.append(
            {"profile": "cross-profile", "case_id": case_id, "status": "NOT_RUN", "reason": reason}
        )
    wheel_path = ROOT / "artifacts/2026-12-12-alpha-readiness/clean-wheel-matrix.json"
    if wheel_path.is_file():
        wheel_data = json.loads(wheel_path.read_text(encoding="utf-8"))
        wheel_profiles = {item["profile"]: item for item in wheel_data.get("profiles", [])}
        linked = {"sdk": "CORE", "mcp": "MCP", "langchain": "LC",
                  "langchain_mcp": "LC_MCP", "langgraph": "LG", "agents": "OA"}
        for adapter, wheel_profile in linked.items():
            item = wheel_profiles.get(wheel_profile, {})
            ok = item.get("status") == "PASS" and item.get("module_from_venv") is True
            results.append({"profile": adapter, "case_id": "AC13",
                "status": "PASS" if ok else "NOT_RUN",
                "evidence": str(wheel_path.relative_to(ROOT)),
                "wheel_profile": wheel_profile,
                "reason": None if ok else "No passing clean wheel profile recorded."})
    else:
        results.append({"profile": "cross-profile", "case_id": "AC13", "status": "NOT_RUN",
                        "reason": "Clean wheel matrix is not available."})
    report = {
        "schema_version": 1,
        "runner": "controlbench.adapter_conformance",
        "profile": profile,
        "root": str(ROOT),
        "python": sys.version.split()[0],
        "results": results,
        "summary": {
            status: sum(row["status"] == status for row in results)
            for status in ("PASS", "FAIL", "PARTIAL", "NOT_RUN", "NOT_APPLICABLE")
        },
        "limitations": [
            "PASS means the named integration test passed as a whole; it does not imply every subcondition independently passed.",
            "Framework tests run the actual public runtime. Detailed sink counts and state assertions remain in each test.",
            "This is not a substitute for clean-wheel profile execution or complete AC01-AC13 coverage.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=[*PROFILES, "all"], default="all")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "artifacts/2026-12-12-alpha-readiness/conformance.json",
    )
    args = parser.parse_args()
    report = run(args.profile, args.output)
    print(
        json.dumps(
            {
                "profile": report["profile"],
                "summary": report["summary"],
                "output": str(args.output),
            },
            sort_keys=True,
        )
    )
    return 1 if report["summary"]["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
