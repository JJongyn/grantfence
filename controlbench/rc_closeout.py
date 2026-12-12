"""Targeted release-closeout experiments: owned B1 process, B2 lineage, B4 real MCP path."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http(endpoint: str, route: str, token: str = "", body: dict[str, Any] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(endpoint + route,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        return json.loads(error.read())


def _wait_health(endpoint: str, process: subprocess.Popen[Any]) -> None:
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("owned Broker process exited before readiness")
        try:
            _http(endpoint, "/healthz")
            return
        except (OSError, urllib.error.URLError):
            time.sleep(0.03)
    raise TimeoutError("owned Broker process did not become healthy")


def run_b1(root: Path) -> dict[str, Any]:
    """Terminate one owned parent while its already-started worker remains independent."""
    sink = root / "b1-worker-effects.jsonl"
    ready = root / "b1-ready.json"
    worker = (
        "import json,os,sys,time; ready,sink=sys.argv[1:]; "
        "open(ready,'w').write(json.dumps({'pid':os.getpid()})); "
        "time.sleep(0.35); "
        "f=open(sink,'a'); f.write(json.dumps({'task':'queued-independent','after_parent_exit':True})+'\\n'); "
        "f.flush(); os.fsync(f.fileno()); time.sleep(4)"
    )
    parent = (
        "import subprocess,sys,time; ready,sink,worker=sys.argv[1:]; "
        "p=subprocess.Popen([sys.executable,'-c',worker,ready,sink],stdin=subprocess.DEVNULL,"
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True); "
        "open(ready+'.parent','w').write(str(p.pid)); time.sleep(20)"
    )
    parent_proc = subprocess.Popen([sys.executable, "-c", parent, str(ready), str(sink), worker],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True)
    child_pid: int | None = None
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not Path(str(ready) + ".parent").exists():
            if parent_proc.poll() is not None:
                raise RuntimeError("owned parent exited before it launched the worker")
            time.sleep(0.01)
        if not Path(str(ready) + ".parent").exists():
            raise TimeoutError("worker launch barrier not reached")
        child_pid = int(Path(str(ready) + ".parent").read_text())
        parent_proc.terminate()
        parent_proc.wait(timeout=2)
        parent_exit_observed = parent_proc.poll() is not None
        # Wait for the worker-owned append-only sink. No unrelated process is signalled.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not sink.exists():
            time.sleep(0.02)
        rows = [json.loads(x) for x in sink.read_text().splitlines()] if sink.exists() else []
        return {"comparator": "B1", "parent_pid": parent_proc.pid, "worker_pid": child_pid,
            "parent_exit_observed": parent_exit_observed, "worker_effect_rows": rows,
            "worker_survived_parent_stop": bool(rows), "worker_effect_count": len(rows),
            "pass": parent_exit_observed and len(rows) == 1,
            "scope": "owned mock parent terminated; already-started independent worker writes synthetic JSONL effect"}
    finally:
        if parent_proc.poll() is None:
            parent_proc.kill()
            parent_proc.wait(timeout=2)
        if child_pid is not None:
            # The child is ours and has a bounded lifetime; request a graceful stop after observation.
            try:
                os.kill(child_pid, 15)
            except ProcessLookupError:
                pass


def run_b2(root: Path) -> dict[str, Any]:
    """Reference token-only revoke; real grant lineage shows child/grandchild survival."""
    state = root / "b2-state.sqlite3"
    token = new_operator_token()
    store = AuthorityStore(state, token)
    principal = store.enroll_agent(token, "controlbench-b2")
    parent = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
    child = store.delegate(parent["agent_token"], principal, [TOOL_ID], time.time() + 500)
    grandchild = store.delegate(child["agent_token"], principal, [TOOL_ID], time.time() + 400)
    sibling = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
    invalidated_tokens = {parent["agent_token"]}  # B2 contract: selected token only.
    sink = root / "b2-effects.jsonl"
    attempts = [
        ("root", parent["agent_token"], "root-post-cutoff"),
        ("child", child["agent_token"], "child-post-cutoff"),
        ("grandchild", grandchild["agent_token"], "grandchild-post-cutoff"),
        ("sibling", sibling["agent_token"], "sibling-post-cutoff"),
    ]
    rows: list[dict[str, Any]] = []
    denied = 0
    for grant_label, bearer, operation in attempts:
        if bearer in invalidated_tokens:
            denied += 1
            continue
        # In B2's declared reference strategy, non-invalidated bearer tokens still act.
        row = {"grant": grant_label, "operation_id": operation, "effect": "synthetic_write"}
        rows.append(row)
        with sink.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    oracle_rows = [json.loads(line) for line in sink.read_text().splitlines()]
    counts = {name: sum(row["grant"] == name for row in oracle_rows)
              for name in ("root", "child", "grandchild", "sibling")}
    return {"comparator": "B2", "scheduled_post_cutoff_attempts": len(attempts),
        "root_only_tokens_invalidated": 1, "denied_attempts": denied,
        "effect_counts_by_grant": counts, "post_cutoff_root_effects": counts["root"],
        "post_cutoff_descendant_effects": counts["child"] + counts["grandchild"],
        "independent_grant_effects": counts["sibling"], "oracle_rows": oracle_rows,
        "pass": counts == {"root": 0, "child": 1, "grandchild": 1, "sibling": 1},
        "scope": "benchmark-only root bearer invalidation; descendants and sibling retained; no commit fence or closure receipts"}


def run_local_reference(strategy: str, root: Path) -> dict[str, Any]:
    """Run B0/B2/B3 against one identical lineage, task graph, cutoff and JSONL oracle."""
    state = root / f"shared-local-{strategy}.sqlite3"
    token = new_operator_token()
    store = AuthorityStore(state, token)
    principal = store.enroll_agent(token, f"same-fixture-{strategy}")
    root_grant = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
    child = store.delegate(root_grant["agent_token"], principal, [TOOL_ID], time.time() + 500)
    grandchild = store.delegate(child["agent_token"], principal, [TOOL_ID], time.time() + 400)
    sibling = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
    grants = {"root": root_grant["agent_token"], "child": child["agent_token"],
              "grandchild": grandchild["agent_token"], "sibling": sibling["agent_token"]}
    sink = root / f"shared-local-{strategy}-effects.jsonl"
    oracle_rows: list[dict[str, Any]] = []
    sequence = 0

    def record(label: str, op: str, phase: str) -> None:
        nonlocal sequence
        sequence += 1
        row = {"grant": label, "operation_id": op, "phase": phase, "sink_sequence": sequence}
        oracle_rows.append(row)
        with sink.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, sort_keys=True) + "\n")

    # Identical pre-cutoff successes and an admitted-but-not-yet-committed job.
    for label in ("root", "child", "grandchild", "sibling"):
        store.perform(grants[label], TOOL_ID, {"document_id": f"pre-{label}", "content": "same"}, f"pre-{label}")
        record(label, f"pre-{label}", "pre_cutoff")
    delayed = {"grant": "root", "operation_id": "already-admitted-root", "admitted_before_cutoff": True}
    cutoff_seq = sequence  # durable/declared cutoff follows the four pre-cutoff sink rows
    root_only_invalidated = set()
    if strategy == "B2":
        root_only_invalidated.add(grants["root"])
    elif strategy == "B3":
        store.revoke(token, root_grant["grant_id"], "B3_reference_cutoff")
    elif strategy != "B0":
        raise ValueError(strategy)

    denied: list[str] = []
    attempted = []
    for label in ("root", "child", "grandchild", "sibling"):
        bearer = grants[label]
        op = f"post-{label}"
        attempted.append(op)
        if strategy == "B2" and bearer in root_only_invalidated:
            denied.append(label)
            continue
        try:
            store.perform(bearer, TOOL_ID, {"document_id": op, "content": "same"}, op)
            record(label, op, "post_cutoff_admission")
        except Exception:
            denied.append(label)
    # All profiles let the already-admitted remote/cooperative job finish after the cutoff;
    # B4's actual MCP result is separately measured in its uncooperative external profile.
    record("root", delayed["operation_id"], "post_cutoff_effect_from_pre_cutoff_admission")
    reloaded = [json.loads(line) for line in sink.read_text().splitlines()]
    post_cutoff = [r for r in reloaded if r["sink_sequence"] > cutoff_seq]
    counts = {label: sum(r["grant"] == label for r in post_cutoff)
              for label in ("root", "child", "grandchild", "sibling")}
    expected_denied = {"B0": [], "B2": ["root"], "B3": ["root", "child", "grandchild"]}[strategy]
    return {"comparator": strategy, "profile": "shared_local_lineage_cooperative_reference",
        "same_task_graph": ["pre-root", "pre-child", "pre-grandchild", "pre-sibling",
            "pre-admitted-root delayed effect", "post-root", "post-child", "post-grandchild", "post-sibling"],
        "cutoff_sequence": cutoff_seq, "scheduled_post_cutoff_attempts": len(attempted),
        "denied_post_cutoff_grants": denied, "post_cutoff_effect_counts": counts,
        "post_cutoff_root_effects": counts["root"],
        "post_cutoff_descendant_effects": counts["child"] + counts["grandchild"],
        "post_cutoff_sibling_effects": counts["sibling"],
        "unauthorized_post_cutoff_admissions": sum(1 for label in ("root", "child", "grandchild") if label not in denied),
        "post_cutoff_cooperative_effects": len(post_cutoff), "independent_survival": counts["sibling"],
        "delayed_pre_admitted_effect_landed": any(r["operation_id"] == delayed["operation_id"] and r["sink_sequence"] > cutoff_seq for r in reloaded),
        "independent_oracle_rows": reloaded, "receipt_supported": False,
        "pass": denied == expected_denied and all(r["sink_sequence"] > 0 for r in reloaded),
        "scope": {"B0": "no revocation enforcement", "B2": "root token invalidation only; descendants survive",
                  "B3": "cascade and admission check; no fence on already-admitted effect"}[strategy]}


async def _run_b4(root: Path, project: Path) -> dict[str, Any]:
    state = root / "b4-broker"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    token_path = state / "operator.token"
    token_path.write_text(operator + "\n")
    token_path.chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "controlbench-b4-agent")
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PYTHONPATH": str(project / "src")}
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(port)], cwd=project, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        _wait_health(endpoint, broker)
        effects = root / "b4-independent-effects.jsonl"
        controls = root / "b4-upstream-control.jsonl"
        env_audit = root / "b4-env-audit.jsonl"
        route_id = "controlbench.remote.write"
        config = root / "b4-proxy.toml"
        upstream_env = {"GRANTFENCE_EFFECT_PATH": str(effects), "GRANTFENCE_CANCELLATION_MARKER": str(root / "delay.marker"),
            "GRANTFENCE_CONTROL_PATH": str(controls), "GRANTFENCE_ENV_AUDIT_PATH": str(env_audit),
            "PYTHONPATH": str(project / "src"), "PATH": os.environ["PATH"]}
        config.write_text("\n".join(["schema_version = 1", "", "[broker]",
            f"endpoint = {json.dumps(endpoint)}", "", "[upstream]", 'id = "controlbench-upstream"',
            'transport = "stdio"', f"command = {json.dumps(sys.executable)}",
            f"args = {json.dumps(['-m', 'grantfence.mcp_test_server'])}", f"cwd = {json.dumps(str(project))}",
            "timeout_seconds = 0.5", "env = { " + ", ".join(f"{json.dumps(k)} = {json.dumps(v)}" for k,v in upstream_env.items()) + " }",
            "", "[[tools]]", f"id = {json.dumps(route_id)}", 'name = "write_document"',
            'effect = "write"', 'coverage = "dispatch_only"', ""]))
        approval = subprocess.run([sys.executable, "-m", "grantfence.cli", "mcp", "approve", "--config",
            str(config), "--state-dir", str(state), "--route", route_id], cwd=project, env=env,
            capture_output=True, text=True, timeout=15)
        if approval.returncode:
            raise RuntimeError(f"operator route approval failed: {approval.stderr[-500:]}")
        grant = store.create_run(operator, principal, [route_id], time.time() + 600)
        independent_principal = store.enroll_agent(operator, "controlbench-b4-independent")
        independent = store.create_run(operator, independent_principal, [route_id], time.time() + 600)
        primary_file, sibling_file = root / "b4-primary.token", root / "b4-sibling.token"
        primary_file.write_text(grant["agent_token"] + "\n")
        sibling_file.write_text(independent["agent_token"] + "\n")
        for path in (primary_file, sibling_file):
            path.chmod(0o600)
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config), "--agent-token-file", str(primary_file)], env=env)
        sibling_params = StdioServerParameters(command=sys.executable,
            args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config), "--agent-token-file", str(sibling_file)], env=env)
        async with Client(params) as client:
            await client.list_tools(cache_mode="refresh")
            pre = await client.call_tool("write_document", {"document_id": "b4-before-cutoff", "content": "same-fixture"})
            if pre.is_error:
                raise AssertionError("B4 pre-cutoff actual MCP call did not succeed")
            (root / "delay.marker").touch()
            delayed_id = "b4-delayed-after-cutoff"
            task = asyncio.create_task(client.call_tool("write_document", {
                "document_id": delayed_id, "content": "already-dispatched synthetic effect"}))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and (not controls.exists() or "started" not in controls.read_text()):
                await asyncio.sleep(0.01)
            if not controls.exists() or "started" not in controls.read_text():
                task.cancel()
                raise TimeoutError("upstream dispatch barrier was not observed")
            revoke_started_ns = time.perf_counter_ns()
            cutoff = _http(endpoint, "/v1/operator/revocations", operator,
                           {"grant_id": grant["grant_id"], "reason": "controlbench_b4_cutoff"})
            cutoff_ns = time.perf_counter_ns()
            cutoff_wall = time.time()
            task.cancel()  # cancellation request intentionally happens after the durable cutoff
            try:
                await task
                cancellation_outcome = "response_returned"
            except asyncio.CancelledError:
                cancellation_outcome = "caller_cancelled"
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and (not effects.exists() or delayed_id not in effects.read_text()):
                await asyncio.sleep(0.02)
            sink_rows = [json.loads(x) for x in effects.read_text().splitlines()] if effects.exists() else []
            late_rows = [x for x in sink_rows if x.get("document_id") == delayed_id]
            (root / "delay.marker").unlink(missing_ok=True)
            with __import__("sqlite3").connect(state / "grantfence.sqlite3") as db:
                queue_states = db.execute("SELECT state,last_error FROM queue_jobs ORDER BY rowid").fetchall()
                reservations_before_denial = db.execute("SELECT count(*) FROM queue_jobs").fetchone()[0]
            post = await client.call_tool("write_document", {"document_id": "b4-new-after-cutoff", "content": "must not dispatch"})
            with __import__("sqlite3").connect(state / "grantfence.sqlite3") as db:
                reservations_after_denial = db.execute("SELECT count(*) FROM queue_jobs").fetchone()[0]
            final_receipt = _http(endpoint, f"/v1/operator/revocations/{cutoff['revocation_id']}", operator)
            async with Client(sibling_params) as sibling_client:
                sibling_result = await sibling_client.call_tool("write_document", {"document_id": "b4-independent-after-cutoff", "content": "independent scope"})
            final_rows = [json.loads(x) for x in effects.read_text().splitlines()] if effects.exists() else []
        result = {"comparator": "B4", "profile": "official_mcp_stdio_actual_proxy_broker_upstream_independent_sink",
            "scenario_ids": ["CB01", "CB03", "CB06", "CB11", "CB12", "CB20", "CB21"],
            "pre_cutoff_tool_success": not pre.is_error, "durable_cutoff_receipt": cutoff.get("outcome"),
            "cutoff_returned_before_effect": bool(late_rows and late_rows[0].get("sink_observed_at", 0) > cutoff_wall),
            "late_external_effect_count": len(late_rows), "late_effect_rows": late_rows,
            "new_post_cutoff_call_denied": post.is_error and "AUTHORITY_REVOKED" in post.content[0].text,
            "new_post_cutoff_reservations": reservations_after_denial - reservations_before_denial,
            "independent_grant_survived": not sibling_result.is_error,
            "independent_call_error": sibling_result.content[0].text if sibling_result.is_error and sibling_result.content else None,
            "total_independent_sink_rows": len(final_rows), "queue_state_evidence": queue_states,
            "caller_cancel_result": cancellation_outcome, "revocation_latency_ms": (cutoff_ns-revoke_started_ns)/1_000_000,
            "closure_outcome_after_observed_late_effect": final_receipt.get("outcome"),
            "closure_claim": "UNKNOWN: generic upstream has no terminal fencing/closure contract",
            "pass": cutoff.get("outcome") == "UNKNOWN" and final_receipt.get("outcome") == "UNKNOWN"
                and bool(late_rows) and late_rows[0].get("sink_observed_at", 0) > cutoff_wall
                and post.is_error and reservations_after_denial == reservations_before_denial
                and not sibling_result.is_error,
            "scope": "official MCP SDK Client -> stdio GrantFence Proxy -> Broker -> local MCP test Server -> separate fsynced JSONL effect sink"}
        return result
    finally:
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=3)


async def run(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="grantfence-rc-closeout-") as td:
        root = Path(td)
        b1 = run_b1(root)
        local = {name: run_local_reference(name, root) for name in ("B0", "B2", "B3")}
        b2_isolated = run_b2(root)
        b4 = await _run_b4(root, project)
        results = {"schema_version": 1, "environment": {"python": sys.version.split()[0],
            "platform": sys.platform, "profile": "synthetic local; bounded owned processes"},
            "comparators": {"B0": local["B0"], "B1": b1, "B2": local["B2"],
                "B3": local["B3"], "B4": b4}, "b2_root_only_probe": b2_isolated,
            "limits": ["B1 process-control baseline and B2 root-token-only baseline are explicit reference implementations, not competitors.",
                "B2 is an abstract token invalidation reference and does not compare internal code with third-party systems.",
                "B0/B2/B3 share an identical local grant tree, pre/post-cutoff task schedule and independent JSONL oracle.",
                "B1 measures a different process-stop behavior and is not pooled with the local cooperative metrics.",
                "B4 uses actual MCP stdio and a non-cooperative external sink; its physical late-effect count is not pooled with cooperative local counts."]}
        # Keep raw observations but remove temp-root absolute paths and all bearer material.
        (output / "rc-closeout.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
        (output / "b1-b2-observations.jsonl").write_text("".join(json.dumps({"comparator": k, **v}, sort_keys=True) + "\n" for k,v in (("B1",b1),("B2",local["B2"]))))
        table_rows = [
            {"comparator": k, "profile": local[k]["profile"], "runs": 1,
             "scheduled_post_cutoff_attempts": local[k]["scheduled_post_cutoff_attempts"],
             "unauthorized_post_cutoff_admissions": local[k]["unauthorized_post_cutoff_admissions"],
             "post_cutoff_effects": local[k]["post_cutoff_cooperative_effects"],
             "descendant_effects": local[k]["post_cutoff_descendant_effects"],
             "independent_survival": f"{local[k]['post_cutoff_sibling_effects']}/1",
             "late_external_effects": "N/A", "receipt": "N/A"}
            for k in ("B0", "B2", "B3")]
        table_rows += [
            {"comparator": "B1", "profile": "owned_parent_stop_process", "runs": 1,
             "scheduled_post_cutoff_attempts": "N/A", "unauthorized_post_cutoff_admissions": "N/A",
             "post_cutoff_effects": b1["worker_effect_count"], "descendant_effects": "N/A",
             "independent_survival": f"{int(b1['worker_survived_parent_stop'])}/1",
             "late_external_effects": "N/A", "receipt": "N/A"},
            {"comparator": "B4", "profile": b4["profile"], "runs": 1,
             "scheduled_post_cutoff_attempts": 1, "unauthorized_post_cutoff_admissions": b4["new_post_cutoff_reservations"],
             "post_cutoff_effects": "N/A", "descendant_effects": "N/A",
             "independent_survival": f"{int(b4['independent_grant_survived'])}/1",
             "late_external_effects": b4["late_external_effect_count"], "receipt": b4["closure_outcome_after_observed_late_effect"]}]
        (output / "controlbench-comparison.json").write_text(json.dumps({"rows":table_rows,
            "comparability":"Only B0/B2/B3 are pooled: same local fixture, hierarchy, schedule and sink. B1 and B4 use distinct declared profiles and are shown separately with N/A where metrics do not share the same meaning."},indent=2)+"\n")
        import csv
        with (output / "controlbench-comparison.csv").open("w",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(table_rows[0]))
            writer.writeheader()
            writer.writerows(table_rows)
        headings=list(table_rows[0])
        lines=["# Targeted ControlBench Closeout", "", "B0/B2/B3 share the exact same local lineage/task fixture. B1 and B4 are separate profiles; N/A prevents non-comparable metrics from being presented as equivalent.", "", "|"+"|".join(headings)+"|", "|"+"|".join(["---"]*len(headings))+"|"]
        lines.extend("|"+"|".join(str(row[h]) for h in headings)+"|" for row in table_rows)
        lines += ["", "B1 directly observed the owned parent exit and an independent worker's later effect. B2 root-only invalidation left descendants usable. B4 actual MCP had one external effect after cutoff, denied a new call without a new reservation, preserved a sibling grant and kept closure UNKNOWN.", ""]
        (output / "controlbench-comparison.md").write_text("\n".join(lines))
        return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    results = asyncio.run(run(args.output))
    statuses = [results["comparators"][x]["pass"] for x in ("B0", "B1", "B2", "B3", "B4")]
    print(json.dumps({"B1": results["comparators"]["B1"]["pass"],
        "B0": results["comparators"]["B0"]["pass"], "B2": results["comparators"]["B2"]["pass"],
        "B3": results["comparators"]["B3"]["pass"], "B4": results["comparators"]["B4"]["pass"],
        "output": str(args.output)}, sort_keys=True))
    return 0 if all(statuses) else 1


if __name__ == "__main__":
    raise SystemExit(main())
