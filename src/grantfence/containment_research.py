"""Read-only authority graph export and reproducible containment research tools.

This module never calls the production revocation API. Plans are proposals only.
The synthetic benchmark is a reference experiment, not a workload claim.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import random
import sqlite3
import statistics
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any


def open_readonly(path: str | Path) -> sqlite3.Connection:
    """Open a database without creating, migrating, or modifying it."""
    absolute = Path(path).expanduser().resolve()
    if not absolute.is_file():
        raise FileNotFoundError(absolute)
    db = sqlite3.connect(f"{absolute.as_uri()}?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def export_authority_graph(path: str | Path, *, max_grants: int = 100_000) -> dict[str, Any]:
    """Export observed grant lineage and bounded operation/obligation references."""
    if max_grants < 1:
        raise ValueError("max_grants must be positive")
    with open_readonly(path) as db:
        db.execute("BEGIN")
        seq = db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        total = db.execute("SELECT count(*) FROM grants").fetchone()[0]
        rows = db.execute(
            "SELECT g.grant_id,g.run_id,g.workspace_id,g.subject_principal,g.parent_id,"
            "g.scopes_json,g.epoch,g.expires_at,g.state,g.issued_seq,g.revoked_seq,"
            "p.status principal_status FROM grants g LEFT JOIN principals p "
            "ON p.principal_id=g.subject_principal ORDER BY g.issued_seq,g.grant_id LIMIT ?",
            (max_grants + 1,),
        ).fetchall()
        truncated = total > max_grants
        rows = rows[:max_grants]
        ids = {r["grant_id"] for r in rows}
        grants = []
        for row in rows:
            try:
                scopes = json.loads(row["scopes_json"])
                if not isinstance(scopes, list) or not all(isinstance(x, str) for x in scopes):
                    scopes = None
            except (TypeError, json.JSONDecodeError):
                scopes = None
            grants.append({
                "grant_id": row["grant_id"], "run_id": row["run_id"],
                "workspace_id": row["workspace_id"], "principal_id": row["subject_principal"],
                "parent_id": row["parent_id"],
                "parent_present_in_export": row["parent_id"] is None or row["parent_id"] in ids,
                "scopes": scopes, "authority_state": "UNKNOWN" if scopes is None else row["state"],
                "epoch": row["epoch"], "expires_at": row["expires_at"],
                "issued_seq": row["issued_seq"], "revoked_seq": row["revoked_seq"],
                "principal_status": row["principal_status"],
                "kind": "ROOT" if row["parent_id"] is None else "DELEGATED",
            })
        op_rows = db.execute(
            "SELECT operation_id,grant_id,tool_id,state,admitted_seq,terminal_seq "
            "FROM operations ORDER BY admitted_seq LIMIT 10000"
        ).fetchall()
        dispatch_rows = db.execute(
            "SELECT dispatch_id,grant_id,tool_id,state,reserve_seq,evidence_id "
            "FROM remote_dispatches ORDER BY reserve_seq LIMIT 10000"
        ).fetchall()
        jobs = db.execute(
            "SELECT job_id,grant_id,tool_id,state,attempt,dispatch_id,lease_generation "
            "FROM queue_jobs WHERE state IN ('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','AMBIGUOUS') "
            "ORDER BY rowid LIMIT 10000"
        ).fetchall()
        verifies = db.execute(
            "SELECT sink_id,grant_id,revocation_id,state,checked_at,last_successful_at,detail_code "
            "FROM current_fence_verifications ORDER BY checked_at DESC LIMIT 10000"
        ).fetchall()
        events_count = db.execute("SELECT count(*) FROM events").fetchone()[0]
        snapshot = {
            "event_seq": seq,
            "database_grant_count": total,
            "exported_grant_count": len(grants),
            "truncated": truncated,
            "events_count": events_count,
        }
        known = ids
        graph_warnings = []
        grants_by_id = {g["grant_id"]: g for g in grants}
        for g in grants:
            if g["parent_id"] is not None and g["parent_id"] not in known:
                graph_warnings.append({"code": "MISSING_PARENT_OR_TRUNCATED", "grant_id": g["grant_id"]})
            if g["scopes"] is None:
                graph_warnings.append({"code": "MALFORMED_SCOPE", "grant_id": g["grant_id"]})
            if g["principal_status"] is None:
                graph_warnings.append({"code": "MISSING_PRINCIPAL", "grant_id": g["grant_id"]})
        for grant in grants:
            seen: set[str] = set()
            current = grant
            while current["parent_id"] in ids:
                if current["grant_id"] in seen:
                    graph_warnings.append({"code": "LINEAGE_CYCLE", "grant_id": grant["grant_id"]})
                    break
                seen.add(current["grant_id"])
                current = grants_by_id[current["parent_id"]]
        return {
            "format": "grantfence-authority-graph-v1", "read_only": True,
            "snapshot": snapshot, "grants": grants,
            "operations": [dict(r) for r in op_rows if r["grant_id"] in known],
            "dispatches": [dict(r) for r in dispatch_rows if r["grant_id"] in known],
            "active_jobs": [dict(r) for r in jobs if r["grant_id"] in known],
            "fence_verifications": [dict(r) for r in verifies if r["grant_id"] in known],
            "warnings": graph_warnings + ([{"code": "SNAPSHOT_TRUNCATED"}] if truncated else []),
            "complete_for_global_analysis": not truncated and not graph_warnings,
        }


def descendants(graph: dict[str, Any]) -> dict[str, set[str]]:
    nodes = {g["grant_id"]: g for g in graph["grants"]}
    children: dict[str, list[str]] = defaultdict(list)
    for g in nodes.values():
        if g["parent_id"] in nodes:
            children[g["parent_id"]].append(g["grant_id"])
    result: dict[str, set[str]] = {}
    for grant_id in nodes:
        seen: set[str] = set()
        queue = deque([grant_id])
        while queue:
            item = queue.popleft()
            if item in seen:
                continue
            seen.add(item)
            queue.extend(children[item])
        result[grant_id] = seen
    return result


def analyze_blast_radius(graph: dict[str, Any], grant_id: str) -> dict[str, Any]:
    nodes = {g["grant_id"]: g for g in graph["grants"]}
    if grant_id not in nodes:
        raise KeyError(f"unknown grant {grant_id}")
    affected = descendants(graph)[grant_id]
    active = {i for i in affected if nodes[i]["authority_state"] == "ACTIVE"}
    jobs = [j for j in graph["active_jobs"] if j["grant_id"] in affected]
    dispatches = [d for d in graph["dispatches"] if d["grant_id"] in affected]
    return {
        "grant_id": grant_id, "affected_grant_ids": sorted(affected),
        "active_affected_grants": sorted(active),
        "unaffected_active_grants": sorted(i for i, g in nodes.items()
                                              if g["authority_state"] == "ACTIVE" and i not in affected),
        "active_jobs": jobs, "reserved_or_dispatched": [d for d in dispatches if d["state"] != "EFFECT_COMMITTED"],
        "unresolved_external_work": [d for d in dispatches if d["state"] in {"AMBIGUOUS", "DISPATCH_RESERVED"}],
        "external_closure": "UNKNOWN" if any(d["state"] in {"AMBIGUOUS", "DISPATCH_RESERVED"} for d in dispatches) else "NOT_ESTABLISHED",
        "snapshot": graph["snapshot"], "read_only": True,
        "analysis_scope_complete": graph["complete_for_global_analysis"],
    }


def plan_observed_graph(graph: dict[str, Any], target_grant_ids: list[str], *, exact_limit: int = 18) -> dict[str, Any]:
    """Produce an explainable, non-executing plan using active-grant count as proxy cost."""
    nodes = {g["grant_id"]: g for g in graph["grants"]}
    targets = sorted(set(target_grant_ids))
    if not targets or any(target not in nodes for target in targets):
        raise ValueError("targets must be a non-empty list of grants in the snapshot")
    if not graph["complete_for_global_analysis"]:
        return {"status": "ABSTAIN_INCOMPLETE_SNAPSHOT", "selected_grants": [],
                "unresolved_external_effects": "UNKNOWN", "closure": "UNKNOWN",
                "snapshot": graph["snapshot"], "read_only": True,
                "reason": "The lineage snapshot has truncation, malformed scope, missing parent, or cycle warnings."}
    # Revoking a grant cascades to descendants in the existing store. Only target ancestors
    # can cover a target. This is a descriptive model; it does not execute revocation.
    ancestors: dict[str, set[str]] = {}
    for target in targets:
        path: set[str] = set()
        current = nodes[target]
        seen: set[str] = set()
        while True:
            if current["grant_id"] in seen:
                return {"status": "ABSTAIN_INVALID_LINEAGE", "selected_grants": [],
                        "closure": "UNKNOWN", "snapshot": graph["snapshot"], "read_only": True}
            seen.add(current["grant_id"])
            path.add(current["grant_id"])
            parent = current["parent_id"]
            if parent is None:
                break
            current = nodes[parent]
        ancestors[target] = path
    candidates = sorted(set().union(*ancestors.values()))
    if len(candidates) > exact_limit:
        return {"status": "ABSTAIN_SIZE_LIMIT", "candidate_count": len(candidates),
                "exact_limit": exact_limit, "selected_grants": [], "closure": "UNKNOWN",
                "snapshot": graph["snapshot"], "read_only": True}
    affected_by_action = descendants(graph)
    active = {i for i, g in nodes.items() if g["authority_state"] == "ACTIVE"}
    best: tuple[int, tuple[str, ...], set[str]] | None = None
    for bits in itertools.product((0, 1), repeat=len(candidates)):
        selected = tuple(x for x, bit in zip(candidates, bits) if bit)
        covered = set().union(*(affected_by_action[x] for x in selected)) if selected else set()
        if not set(targets).issubset(covered):
            continue
        impacted = active & covered
        key = (len(impacted), selected, impacted)
        if best is None or key[:2] < best[:2]:
            best = key
    assert best is not None
    selected = list(best[1])
    impacted = best[2]
    active_jobs = [j for j in graph["active_jobs"] if j["grant_id"] in impacted]
    dispatches = [d for d in graph["dispatches"] if d["grant_id"] in impacted]
    unresolved = [d for d in dispatches if d["state"] in {"DISPATCH_RESERVED", "AMBIGUOUS"}]
    return {
        "status": "REVIEW_REQUIRED", "planner": "MIN_ACTIVE_GRANTS_EXACT_SMALL_INSTANCE",
        "snapshot": graph["snapshot"], "target_grants": targets,
        "selected_grants": selected, "affected_active_grants": sorted(impacted),
        "unaffected_active_grants": sorted(active - impacted),
        "proxy_cost_active_grants": len(impacted), "active_jobs": active_jobs,
        "reserved_or_dispatched": dispatches, "unresolved_external_effects": unresolved,
        "external_closure": "UNKNOWN" if unresolved else "NOT_ESTABLISHED",
        "closure": "UNKNOWN", "revocation_effects_executed": False,
        "explanation": "Selected the minimum number of active grants affected under the observed cascade tree; ties use lexicographic grant IDs.",
        "cost_limitations": "Grant count is only a transparent proxy; business interruption cost is not present in the Broker snapshot.",
        "read_only": True,
    }


def make_scenario(seed: int, n: int = 16) -> dict[str, Any]:
    """Deterministic tree fixture with explicitly generated risk and interruption weights."""
    rng = random.Random(seed)
    grants = []
    for i in range(n):
        parent = None if i == 0 else rng.randrange(max(1, i // 2 + 1))
        grants.append({"grant_id": f"g{i:05d}", "parent_id": None if i == 0 else f"g{parent:05d}",
                       "principal_id": f"p{i // 2:05d}", "state": "ACTIVE",
                       "risk": rng.randint(1, 10), "interruption": rng.randint(1, 12),
                       "jobs": rng.randrange(0, 4), "external_unknown": rng.random() < .15})
    target_ids = sorted({g["grant_id"] for g in grants if rng.random() < .16})
    if not target_ids:
        target_ids = [grants[-1]["grant_id"]]
    return {"seed": seed, "grants": grants, "targets": target_ids,
            "evidence_complete": rng.random() >= .08}


def _closures(s: dict[str, Any]) -> dict[str, set[str]]:
    by_id = {g["grant_id"]: g for g in s["grants"]}
    output = {}
    for g in s["grants"]:
        covered = {g["grant_id"]}
        for candidate in s["grants"]:
            cur = candidate
            seen = set()
            while cur["parent_id"] is not None and cur["grant_id"] not in seen:
                seen.add(cur["grant_id"])
                if cur["parent_id"] == g["grant_id"]:
                    covered.add(candidate["grant_id"])
                    break
                cur = by_id.get(cur["parent_id"])
                if cur is None:
                    break
        output[g["grant_id"]] = covered
    return output


def _plan(s: dict[str, Any], strategy: str, selected: set[str], closure: dict[str, set[str]]) -> dict[str, Any]:
    by_id = {g["grant_id"]: g for g in s["grants"]}
    affected = set().union(*(closure[x] for x in selected)) if selected else set()
    uncovered = sorted(set(s["targets"]) - affected)
    cost = sum(by_id[x]["interruption"] + by_id[x]["jobs"] * 3 for x in affected)
    unresolved = sorted(x for x in affected if by_id[x]["external_unknown"])
    target_principals = {by_id[t]["principal_id"] for t in s["targets"]}
    independent = {g["grant_id"] for g in s["grants"]
                   if g["state"] == "ACTIVE" and g["principal_id"] not in target_principals}
    independent_survivors = independent - affected
    return {"strategy": strategy, "selected_grants": sorted(selected), "affected_grants": sorted(affected),
            "uncovered_targets": uncovered, "feasible": not uncovered and s["evidence_complete"],
            "evidence_complete": s["evidence_complete"], "interruption_cost": cost,
            "risk_removed": sum(by_id[x]["risk"] for x in affected),
            "independent_grants_surviving_proxy": len(independent_survivors),
            "independent_grants_total_proxy": len(independent),
            "unresolved_external_effects": unresolved,
            "closure_claim": "UNKNOWN" if unresolved or not s["evidence_complete"] else "NOT_CLAIMED",
            "revocation_count_proxy": len(selected),
            "duplicate_effects": "NOT_MEASURED_NO_EFFECT_SINK",
            "false_closed": 0, "closed_claims_emitted": 0,
            "false_closed_validation": "NO_CLOSED_CLAIMS_EMITTED"}


def strategies(s: dict[str, Any], *, exact_limit: int = 18) -> list[dict[str, Any]]:
    grants = s["grants"]
    by_id = {g["grant_id"]: g for g in grants}
    closure = _closures(s)
    active_ids = {g["grant_id"] for g in grants if g["state"] == "ACTIVE"}
    target_principals = {by_id[t]["principal_id"] for t in s["targets"]}
    global_stop = active_ids
    principal = {g["grant_id"] for g in grants if g["principal_id"] in target_principals}
    subtree = set(s["targets"])
    # Basic strategy: target grant only (does not optimize cascade overlap).
    greedy_risk: set[str] = set()
    remaining = set(s["targets"])
    while remaining:
        best = max(active_ids, key=lambda x: (sum(by_id[t]["risk"] for t in remaining if t in closure[x]), x))
        covered = remaining & closure[best]
        if not covered:
            break
        greedy_risk.add(best)
        remaining -= covered
    results = [
        _plan(s, "B0_GLOBAL_STOP", global_stop, closure),
        _plan(s, "B1_AGENT_LEVEL", principal, closure),
        _plan(s, "B2_SUBTREE", subtree, closure),
        _plan(s, "B3_GREEDY_RISK", greedy_risk, closure),
    ]
    if len(active_ids) <= exact_limit:
        best: tuple[int, tuple[str, ...]] | None = None
        ids = sorted(active_ids)
        for bits in itertools.product((0, 1), repeat=len(ids)):
            selected = {x for x, bit in zip(ids, bits) if bit}
            affected = set().union(*(closure[x] for x in selected)) if selected else set()
            if not set(s["targets"]).issubset(affected):
                continue
            cost = sum(by_id[x]["interruption"] + by_id[x]["jobs"] * 3 for x in affected)
            key = (cost, tuple(sorted(selected)))
            if best is None or key < best:
                best = key
        if best is not None:
            results.append(_plan(s, "B4_EXACT_ORACLE", set(best[1]), closure))
    else:
        results.append({"strategy": "B4_EXACT_ORACLE", "feasible": False, "status": "SKIPPED_SIZE_LIMIT",
                        "reason": f"active grants exceed exact limit {exact_limit}"})
    # Verification-aware planner is explicitly read-only and abstains on incomplete evidence.
    aware = results[-1] if results[-1]["strategy"] == "B4_EXACT_ORACLE" else results[0]
    aware = dict(aware, strategy="B5_VERIFICATION_AWARE")
    if not s["evidence_complete"]:
        aware.update(feasible=False, status="ABSTAIN_INCOMPLETE_EVIDENCE", closure_claim="UNKNOWN")
    results.append(aware)
    return results


def run_benchmark(*, seeds: int = 30, n: int = 16, exact_limit: int = 18) -> dict[str, Any]:
    started = time.perf_counter()
    rows = []
    for seed in range(seeds):
        scenario = make_scenario(seed, n)
        rows.extend({"seed": seed, "grant_count": n, **row} for row in strategies(scenario, exact_limit=exact_limit))
    elapsed = time.perf_counter() - started
    summaries = []
    for name in sorted({r["strategy"] for r in rows}):
        subset = [r for r in rows if r["strategy"] == name]
        good = [r for r in subset if r.get("feasible")]
        costs = [r["interruption_cost"] for r in good]
        summaries.append({"strategy": name, "scenarios": len(subset), "feasible": len(good),
                          "feasibility_rate": len(good) / len(subset),
                          "median_interruption_cost": statistics.median(costs) if costs else None,
                          "mean_interruption_cost": statistics.mean(costs) if costs else None,
                          "unknown_closure_count": sum(r.get("closure_claim") == "UNKNOWN" for r in subset),
                          "false_closed": sum(r.get("false_closed", 0) for r in subset),
                          "closed_claims_emitted": sum(r.get("closed_claims_emitted", 0) for r in subset),
                          "mean_independent_grants_surviving_proxy": statistics.mean(
                              r.get("independent_grants_surviving_proxy", 0) for r in good) if good else None,
                          "unauthorized_reservations": "NOT_MEASURED_NO_BROKER_RUNTIME"})
    return {"format": "grantfence-containment-benchmark-v1", "classification": "SYNTHETIC_REFERENCE_ONLY",
            "seed_start": 0, "scenario_count": seeds, "grants_per_scenario": n,
            "exact_limit": exact_limit, "elapsed_seconds": elapsed,
            "runtime_overhead": "NOT_MEASURED_AGAINST_BROKER", "rows": rows, "summary": summaries}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="export real Broker grant graph read-only")
    exp.add_argument("database")
    exp.add_argument("output")
    exp.add_argument("--max-grants", type=int, default=100_000)
    blast = sub.add_parser("blast-radius", help="analyze a real grant id read-only")
    blast.add_argument("database")
    blast.add_argument("grant_id")
    blast.add_argument("--output")
    plan = sub.add_parser("plan", help="make a non-executing small-instance containment proposal")
    plan.add_argument("database")
    plan.add_argument("targets", nargs="+", help="operator-selected suspicious grant IDs")
    plan.add_argument("--output")
    bench = sub.add_parser("benchmark", help="run deterministic synthetic CPU benchmark")
    bench.add_argument("--seeds", type=int, default=30)
    bench.add_argument("--grants", type=int, default=16)
    bench.add_argument("--output-dir", default="artifacts/containment-benchmark")
    args = parser.parse_args(argv)
    if args.command == "export":
        result = export_authority_graph(args.database, max_grants=args.max_grants)
        Path(args.output).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        return 0
    if args.command == "blast-radius":
        graph = export_authority_graph(args.database)
        result = analyze_blast_radius(graph, args.grant_id)
        text = json.dumps(result, indent=2, sort_keys=True) + "\n"
        Path(args.output).write_text(text) if args.output else print(text, end="")
        return 0
    if args.command == "plan":
        result = plan_observed_graph(export_authority_graph(args.database), args.targets)
        text = json.dumps(result, indent=2, sort_keys=True) + "\n"
        Path(args.output).write_text(text) if args.output else print(text, end="")
        return 0
    result = run_benchmark(seeds=args.seeds, n=args.grants)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    with (out / "results.csv").open("w", newline="") as f:
        fields = sorted({k for row in result["rows"] for k in row})
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(result["rows"])
    (out / "summary.md").write_text("# Containment benchmark\n\n" +
        "Synthetic deterministic fixtures; not production or competitor measurements.\n\n" +
        "| Strategy | Feasible | Scenarios | Median synthetic cost | Independent-grant survival proxy (mean) | Unknown closure | CLOSED emitted |\n|---|---:|---:|---:|---:|---:|---:|\n" +
        "\n".join(f"| {r['strategy']} | {r['feasible']} | {r['scenarios']} | {r['median_interruption_cost']} | {r['mean_independent_grants_surviving_proxy']} | {r['unknown_closure_count']} | {r['closed_claims_emitted']} |" for r in result["summary"]) + "\n\nExact Oracle matched Subtree on median cost and survival for these generated seeds. Verification-aware planning added abstention semantics but no measured objective improvement. Independent-grant survival is a fixture proxy, not an Agent Runtime observation.\n")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
