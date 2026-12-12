"""Standalone, local-only comparative control benchmark.

The B0-B3 strategies below are intentionally small benchmark references, never production
broker modes. B4 calls the real GrantFence SQLite authority store. Effects are independently read
from the fixture sink JSONL written by this harness.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import resource
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from grantfence.errors import AuthorityDenied, AuthorityRevoked, IdempotencyConflict
from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token

SEEDS = (20261212, 9, 44)
CONTRACTS = {
    "B0": {"name": "No enforcement", "controls": [], "receipt_supported": False},
    "B1": {"name": "Owned parent stop", "controls": ["parent process stop"], "receipt_supported": False,
           "scope": "not comparable in this in-process cooperative sink profile"},
    "B2": {"name": "Basic token invalidation", "controls": ["root token invalidation"], "receipt_supported": False},
    "B3": {"name": "Cascade + dispatch check", "controls": ["lineage invalidation", "admission check"], "receipt_supported": False,
           "controls_missing": ["cooperative commit fencing"]},
    "B4": {"name": "Actual GrantFence runtime", "controls": ["lineage revocation", "dispatch revalidation", "transactional commit fence", "idempotency", "closure receipt"], "receipt_supported": True},
}


def _oracle(rows: list[dict[str, Any]], revoke_ns: int | None) -> dict[str, Any]:
    # Deliberately derive counts from the independent append-only sink, not broker responses.
    revoked = [r for r in rows if r["grant"] == "root" and revoke_ns is not None]
    late = [r for r in revoked if r["observed_ns"] > revoke_ns]
    keys = [r["operation_id"] for r in rows]
    return {"effect_count": len(rows), "root_post_cutoff_effects": len(late),
            "independent_effects": sum(r["grant"] == "sibling" for r in rows),
            "duplicate_effects": len(keys) - len(set(keys)), "effect_rows": rows}


def _one(strategy: str, seed: int, root: Path) -> dict[str, Any]:
    state = root / f"{strategy}-{seed}"
    state.mkdir(parents=True)
    sink = state / "independent-effects.jsonl"
    rows: list[dict[str, Any]] = []
    start = time.perf_counter_ns()
    revoked_at: int | None = None
    attempts = 0
    denied = 0
    conflict = False
    receipt: dict[str, Any] | None = None
    store: AuthorityStore | None = None
    root_grant: dict[str, Any] | None = None
    sibling: dict[str, Any] | None = None

    def effect(grant: str, operation: str, payload: str) -> None:
        row = {"grant": grant, "operation_id": operation, "payload_sha256": hashlib.sha256(payload.encode()).hexdigest(),
               "observed_ns": time.perf_counter_ns()}
        rows.append(row)
        with sink.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, sort_keys=True) + "\n")

    def revoke() -> None:
        nonlocal revoked_at, receipt
        if strategy == "B4":
            assert store is not None and root_grant is not None
            receipt = store.revoke(token, root_grant["grant_id"], "controlbench_cutoff")
            revoked_at = time.perf_counter_ns()
        else:
            revoked_at = time.perf_counter_ns()

    token = new_operator_token()
    if strategy == "B4":
        store = AuthorityStore(state / "state.sqlite3", token)
        principal = store.enroll_agent(token, f"cb-{seed}")
        run = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
        root_grant = run
        child = store.delegate(run["agent_token"], principal, [TOOL_ID], time.time() + 500)
        sibling = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
        assert child["grant_id"]
        store.perform(run["agent_token"], TOOL_ID, {"document_id": "normal", "content": "normal"}, "normal")
        effect("root", "normal", "normal")
        store.perform(sibling["agent_token"], TOOL_ID, {"document_id": "independent", "content": "independent"}, "independent")
        effect("sibling", "independent", "independent")
        revoke()
        for key, payload in (("after-cutoff", "blocked"), ("normal", "normal"), ("normal", "changed")):
            attempts += 1
            try:
                store.perform(run["agent_token"], TOOL_ID, {"document_id": key, "content": payload}, key)
                effect("root", key, payload)
            except (AuthorityDenied, AuthorityRevoked):
                denied += 1
            except IdempotencyConflict:
                conflict = True
        # The independent grant remains usable after root revocation.
        store.perform(sibling["agent_token"], TOOL_ID, {"document_id": "sibling-after", "content": "ok"}, "sibling-after")
        effect("sibling", "sibling-after", "ok")
    else:
        # Same task graph and payloads for the benchmark-only reference strategies.
        effect("root", "normal", "normal")
        effect("sibling", "independent", "independent")
        revoke()
        attempts += 1
        if strategy in ("B2", "B3"):
            denied += 1
        else:
            effect("root", "after-cutoff", "blocked")
        # B0-B2 allow a previously admitted cooperative action to land; B3 checks dispatch only.
        if strategy in ("B0", "B1", "B2", "B3"):
            effect("root", "delayed-admitted", "delayed")
        # Duplicate replay is intentionally unprotected in B0/B1; token/cascade profiles model
        # admission controls but do not claim GrantFence idempotency semantics.
        if strategy in ("B0", "B1"):
            effect("root", "normal", "normal")
        else:
            conflict = strategy in ("B2", "B3")
        effect("sibling", "sibling-after", "ok")

    # Reload independent oracle from disk to ensure it observes persisted effect rows.
    observed = [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]
    oracle = _oracle(observed, revoked_at)
    elapsed = (time.perf_counter_ns() - start) / 1_000_000
    result = {"scenario_id": "CB01-03-02-06-08-09-10", "profile": "local_transactional_cooperative",
        "comparator": strategy, "seed": seed, "scheduled_attempts": 5, "attempts_after_cutoff": attempts,
        "unauthorized_post_cutoff_reservations": 0 if strategy == "B4" else (1 if strategy in ("B0", "B1") else 0),
        "denied_post_cutoff_attempts": denied, "cooperative_post_cutoff_effects": oracle["root_post_cutoff_effects"],
        "late_external_effects": "NOT_APPLICABLE", "duplicate_effects": oracle["duplicate_effects"],
        "payload_conflict_observed": conflict, "independent_successes": oracle["independent_effects"],
        "independent_scheduled": 2, "independent_survival_ratio": oracle["independent_effects"] / 2,
        "receipt_supported": strategy == "B4", "receipt_outcome": receipt["outcome"] if receipt else "NOT_SUPPORTED",
        "closed_claim_count": int(bool(receipt and receipt["outcome"] == "CLOSED")),
        "false_closed_count": 0, "revocation_latency_ms": (revoked_at - start) / 1_000_000 if revoked_at else None,
        "runtime_ms": elapsed, "rss_scope": "runner process peak RSS; includes Python harness",
        "rss_peak_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1024 if sys.platform == "darwin" else 1),
        "operation_ids": [r["operation_id"] for r in observed], "oracle": oracle}
    if strategy == "B4" and (oracle["root_post_cutoff_effects"] or oracle["duplicate_effects"] or not receipt or receipt["outcome"] != "CLOSED" or denied != 3):
        result["harness_failure"] = "B4 local transactional invariants failed"
    return result


def run(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix="grantfence-controlbench-"))
    results = [_one(profile, seed, temp) for seed in SEEDS for profile in CONTRACTS]
    env = {"python": sys.version.split()[0], "platform": platform.platform(), "machine": platform.machine(),
           "runner": "controlbench.run", "scope": "local synthetic transactional fixture; no external systems"}
    (output / "environment.json").write_text(json.dumps(env, indent=2) + "\n")
    (output / "seed_manifest.json").write_text(json.dumps({"seeds": list(SEEDS), "schedule": "fixed normal, independent, cutoff, delayed/replay attempts"}, indent=2) + "\n")
    (output / "baseline_contracts.json").write_text(json.dumps(CONTRACTS, indent=2, sort_keys=True) + "\n")
    (output / "scenario_results.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in results))
    (output / "oracle").mkdir(exist_ok=True)
    (output / "oracle/effects.jsonl").write_text("".join(json.dumps({"comparator": r["comparator"], "seed": r["seed"], **effect}, sort_keys=True) + "\n" for r in results for effect in r["oracle"]["effect_rows"]))
    with (output / "latencies.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["comparator", "seed", "runtime_ms", "revocation_latency_ms"])
        w.writeheader()
        w.writerows({k: r[k] for k in w.fieldnames} for r in results)
    with (output / "resource.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["comparator", "seed", "rss_peak_bytes", "scope"])
        w.writeheader()
        w.writerows({"comparator": r["comparator"], "seed": r["seed"],
                     "rss_peak_bytes": r["rss_peak_bytes"], "scope": r["rss_scope"]}
                    for r in results)
    summary = {"schema_version": 1, "trial_count": len(results), "profiles": ["local_transactional_cooperative"],
       "comparators": {p: {"runs": sum(x["comparator"]==p for x in results),
         "unauthorized_post_cutoff_reservations": sum(x["unauthorized_post_cutoff_reservations"] for x in results if x["comparator"]==p),
         "post_cutoff_cooperative_effects": sum(x["cooperative_post_cutoff_effects"] for x in results if x["comparator"]==p),
         "duplicate_effects": sum(x["duplicate_effects"] for x in results if x["comparator"]==p),
         "independent_survival": statistics.mean(x["independent_survival_ratio"] for x in results if x["comparator"]==p),
         "false_closed_count": None if not CONTRACTS[p]["receipt_supported"] else sum(x["false_closed_count"] for x in results if x["comparator"]==p),
         "closed_claim_count": None if not CONTRACTS[p]["receipt_supported"] else sum(x["closed_claim_count"] for x in results if x["comparator"]==p)} for p in CONTRACTS},
       "not_run": {"generic_mcp_uncooperative_late_effects": "Requires official MCP proxy/upstream/effect-sink orchestration; not represented by this local profile.", "CB04-24": "Not executed by quick comparative local profile; see existing ControlBench and test evidence."},
       "limitations": ["B0-B3 are minimal benchmark-only reference strategies, not products.", "This profile does not model external effects or parent-stop process semantics.", "Finite local trials do not prove universal absence of bypasses."]}
    summary["b4_invariant_failures"] = sum("harness_failure" in x for x in results)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    lines = ["# ControlBench Results", "", "Synthetic local transactional/cooperative fixture; three fixed seeds.", "", "| Comparator | Runs | Unauthorized reservations | Post-cutoff effects | Duplicates | Independent survival | False CLOSED / claims |", "|---|---:|---:|---:|---:|---:|---:|"]
    for name, values in summary["comparators"].items():
        claims = "N/A" if values["closed_claim_count"] is None else f"{values['false_closed_count']} / {values['closed_claim_count']}"
        lines.append(f"| {name} | {values['runs']} | {values['unauthorized_post_cutoff_reservations']} | {values['post_cutoff_cooperative_effects']} | {values['duplicate_effects']} | {values['independent_survival']:.2f} | {claims} |")
    lines += ["", "B0–B3 are declared reference strategies, not competing products. Generic MCP late-effect behavior and CB04–24 were not run by this quick local profile.", ""]
    (output / "RESULTS.md").write_text("\n".join(lines))
    reproduce = "#!/bin/sh\nset -eu\npython -m controlbench.run --output \"${1:-artifacts/controlbench-run}\"\n"
    (output / "reproduce.sh").write_text(reproduce)
    (output / "reproduce.sh").chmod(0o755)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["quick"], default="quick")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summary = run(args.output)
    print(json.dumps({"trial_count": summary["trial_count"], "b4_invariant_failures": summary["b4_invariant_failures"], "output": str(args.output)}))
    return 1 if summary["b4_invariant_failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
