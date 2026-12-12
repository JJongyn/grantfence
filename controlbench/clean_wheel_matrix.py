"""Sequential clean-wheel profile smoke matrix; all environments live in owned temp dirs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
UV = shutil.which("uv")
WHEEL = next((ROOT / "dist").glob("grantfence-*.whl"))
REPO_TESTS = ROOT / "tests"
PROFILES = {
    "CORE": [],
    "MCP": ["mcp"],
    "LC": ["langchain"],
    "LC_MCP": ["langchain", "mcp"],
    "LG": ["langgraph"],
    "OA": ["agents"],
    "CONNECT": ["connect", "mcp"],
    "ALL": ["mcp", "langchain", "langgraph", "agents", "connect"],
}


def invoke(
    command: list[str], *, cwd: Path, env: dict[str, str], timeout: int = 180
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout, check=False
    )


def _run_pytest(
    py: Path, env: dict[str, str], cwd: Path, nodes: list[str]
) -> subprocess.CompletedProcess[str]:
    code = (
        "import grantfence,sys,pytest; "
        "print('GRANTFENCE_MODULE='+grantfence.__file__); "
        f"raise SystemExit(pytest.main(['-q','--import-mode=importlib',{','.join(repr(str(REPO_TESTS / n)) for n in nodes)}]))"
    )
    return invoke([str(py), "-c", code], cwd=cwd, env=env, timeout=240)


def run() -> dict[str, Any]:
    if not UV or not WHEEL.is_file():
        raise RuntimeError("uv or built wheel not found")
    digest = hashlib.sha256(WHEEL.read_bytes()).hexdigest()
    results: list[dict[str, Any]] = []
    for name, extras in PROFILES.items():
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=f"grantfence-wheel-{name.lower()}-") as td:
            work = Path(td).resolve()
            venv = work / "venv"
            venv_result = invoke(
                [UV, "venv", str(venv), "--python", "3.12.14", "--managed-python"],
                cwd=work,
                env={**os.environ, "PYTHONPATH": ""},
            )
            if venv_result.returncode:
                results.append(
                    {
                        "profile": name,
                        "status": "BLOCKED",
                        "stage": "venv",
                        "stderr": venv_result.stderr[-2000:],
                    }
                )
                continue
            py = venv / "bin" / "python"
            script = venv / "bin" / "grantfence"
            dist = str(WHEEL) + (f"[{','.join(extras)}]" if extras else "")
            install = invoke(
                [UV, "pip", "install", "--python", str(py), dist],
                cwd=work,
                env={**os.environ, "PYTHONPATH": ""},
                timeout=240,
            )
            if install.returncode:
                results.append(
                    {
                        "profile": name,
                        "status": "FAIL",
                        "stage": "install",
                        "stderr": install.stderr[-3000:],
                    }
                )
                continue
            dev_install = None
            if name in {"CORE", "LC_MCP", "LG", "OA", "CONNECT", "ALL"}:
                dev_install = invoke(
                    [UV, "pip", "install", "--python", str(py), "pytest==9.0.3"],
                    cwd=work,
                    env={**os.environ, "PYTHONPATH": ""},
                    timeout=120,
                )
                if dev_install.returncode:
                    results.append(
                        {
                            "profile": name,
                            "status": "FAIL",
                            "stage": "pytest-install",
                            "stderr": dev_install.stderr[-2000:],
                        }
                    )
                    continue
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"PYTHONPATH", "VIRTUAL_ENV", "CONDA_PREFIX"}
            }
            env["PATH"] = str(venv / "bin") + os.pathsep + env.get("PATH", "")
            env["PYTHONPATH"] = ""
            info = invoke(
                [
                    str(py),
                    "-c",
                    "import grantfence,sys,json; print(json.dumps({'module':grantfence.__file__,'prefix':sys.prefix,'python':sys.version.split()[0]}))",
                ],
                cwd=work,
                env=env,
            )
            module = json.loads(info.stdout) if info.returncode == 0 else {}
            installed = str(module.get("module", "")).startswith(str(venv))
            cli = invoke([str(script), "--help"], cwd=work, env=env)
            record: dict[str, Any] = {
                "profile": name,
                "extras": extras,
                "status": "PASS",
                "wheel": str(WHEEL),
                "wheel_sha256": digest,
                "interpreter": str(py),
                "python": module.get("python"),
                "module_path": module.get("module"),
                "module_from_venv": installed,
                "prefix": module.get("prefix"),
                "install_return_code": install.returncode,
                "cli_help_return_code": cli.returncode,
                "elapsed_seconds": round(time.monotonic() - started, 2),
                "versions": {},
            }
            if dev_install is not None:
                record["versions"]["pytest"] = "9.0.3"
            packages = {
                "mcp": "mcp",
                "langchain": "langchain",
                "langgraph": "langgraph",
                "agents": "openai-agents",
                "connect": "tomlkit",
            }
            for extra, package in packages.items():
                if extra in extras or name == "ALL":
                    v = invoke(
                        [
                            str(py),
                            "-c",
                            f"import importlib.metadata as m; print(m.version({package!r}))",
                        ],
                        cwd=work,
                        env=env,
                    )
                    if v.returncode == 0:
                        record["versions"][package] = v.stdout.strip()
            if not installed or cli.returncode:
                record.update(
                    {"status": "FAIL", "stage": "import-or-cli", "stdout": cli.stdout[-1000:]}
                )
            elif name == "CORE":
                sdk_test = _run_pytest(py, env, work, ["test_adapters.py"])
                record["sdk_runtime_test_return_code"] = sdk_test.returncode
                record["sdk_runtime_test_output"] = sdk_test.stdout[-1000:]
                if sdk_test.returncode:
                    record.update({"status":"FAIL", "stage":"sdk-runtime",
                                   "stderr":sdk_test.stderr[-1500:]})
                state = work / "state"
                demo = invoke(
                    [str(script), "demo", "--state-dir", str(state), "--json"],
                    cwd=work,
                    env=env,
                    timeout=45,
                )
                if demo.returncode:
                    record.update(
                        {"status": "FAIL", "stage": "core-demo", "stderr": demo.stderr[-2000:]}
                    )
                else:
                    data = json.loads(demo.stdout)
                    record["demo"] = {
                        "root_denied": data["observations"]["root_denied_after_revoke"],
                        "independent_survives": data["observations"][
                            "independent_grant_allowed_after_revoke"
                        ],
                        "local_receipt": data["receipt"]["outcome"],
                        "remote_receipt": data["remote_receipt"]["outcome"],
                    }
                    shutil.rmtree(state, ignore_errors=True)
            elif name == "MCP":
                result = invoke(
                    [str(py), str(ROOT / "controlbench/m3_clean_install_demo.py")],
                    cwd=work,
                    env=env,
                    timeout=60,
                )
                record["demo_return_code"] = result.returncode
                if result.returncode:
                    record.update(
                        {"status": "FAIL", "stage": "mcp-demo", "stderr": result.stderr[-2000:]}
                    )
                else:
                    d = json.loads(result.stdout)
                    record["demo"] = {
                        "pre_revoke_succeeded": d["pre_revoke_tool_calls_succeeded"],
                        "post_revoke": d["post_revoke_error"],
                        "independent": d["independent_session_succeeded"],
                        "effect_count": d["independent_sink_effect_count"],
                    }
            elif name == "LC":
                result = invoke(
                    [str(py), str(ROOT / "controlbench/m4_langchain_demo.py")],
                    cwd=work,
                    env=env,
                    timeout=60,
                )
                record["demo_return_code"] = result.returncode
                if result.returncode:
                    record.update(
                        {
                            "status": "FAIL",
                            "stage": "langchain-demo",
                            "stderr": result.stderr[-2000:],
                        }
                    )
                else:
                    d = json.loads(result.stdout)
                    record["demo"] = {
                        "model_api_calls": d["model_api_calls"],
                        "before": d["before_revoke"]["content"]["status"],
                        "after": d["after_revoke"]["content"]["code"],
                        "independent": d["independent"]["content"]["status"],
                    }
            elif name == "LC_MCP":
                result = _run_pytest(py, env, work, ["test_langchain_mcp_adapter.py"])
                record["runtime_test_return_code"] = result.returncode
                record["runtime_test_output"] = result.stdout[-1500:]
                if result.returncode:
                    record.update({"status":"FAIL", "stage":"langchain-mcp-runtime",
                                   "stderr":result.stderr[-2000:]})
            elif name == "LG":
                result = _run_pytest(py, env, work, ["test_langgraph_adapter.py"])
                record["runtime_test_return_code"] = result.returncode
                record["runtime_test_output"] = result.stdout[-1500:]
                if result.returncode:
                    record.update(
                        {
                            "status": "FAIL",
                            "stage": "langgraph-runtime",
                            "stderr": result.stderr[-2000:],
                        }
                    )
            elif name == "OA":
                result = _run_pytest(py, env, work, ["test_agents_sdk_adapter.py"])
                record["runtime_test_return_code"] = result.returncode
                record["runtime_test_output"] = result.stdout[-1500:]
                if result.returncode:
                    record.update(
                        {
                            "status": "FAIL",
                            "stage": "agents-runtime",
                            "stderr": result.stderr[-2000:],
                        }
                    )
            elif name == "CONNECT":
                result = _run_pytest(
                    py, env, work, ["test_connect.py", "test_doctor.py", "test_connect_mcp_e2e.py"]
                )
                record["runtime_test_return_code"] = result.returncode
                record["runtime_test_output"] = result.stdout[-1500:]
                if result.returncode:
                    record.update(
                        {
                            "status": "FAIL",
                            "stage": "connect-runtime",
                            "stderr": result.stderr[-2000:],
                        }
                    )
            elif name == "ALL":
                result = _run_pytest(
                    py,
                    env,
                    work,
                    [
                        "test_adapters.py",
                        "test_langchain_adapter.py",
                        "test_langchain_mcp_adapter.py",
                        "test_langgraph_adapter.py",
                        "test_agents_sdk_adapter.py",
                        "test_connect.py",
                        "test_doctor.py",
                        "test_connect_mcp_e2e.py",
                    ],
                )
                record["runtime_test_return_code"] = result.returncode
                record["runtime_test_output"] = result.stdout[-1500:]
                if result.returncode:
                    record.update(
                        {"status": "FAIL", "stage": "all-runtime", "stderr": result.stderr[-2000:]}
                    )
            results.append(record)
    report = {
        "schema_version": 1,
        "wheel_sha256": digest,
        "python_requested": "3.12.14 managed",
        "profiles": results,
        "summary": {
            "PASS": sum(r.get("status") == "PASS" for r in results),
            "FAIL": sum(r.get("status") == "FAIL" for r in results),
            "BLOCKED": sum(r.get("status") == "BLOCKED" for r in results),
        },
    }
    return report


def main() -> int:
    report = run()
    output = ROOT / "artifacts/2026-12-12-grantfence-final/clean-wheel-matrix.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"summary": report["summary"], "output": str(output)}, sort_keys=True))
    return 1 if report["summary"]["FAIL"] or report["summary"]["BLOCKED"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
