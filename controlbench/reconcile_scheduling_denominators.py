"""Reconcile v4 synthetic benchmark counts from raw scenario and policy-run files."""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "artifacts/2026-12-13-containment-research/scheduling-sim-v4"
OUT = ROOT / "artifacts/2026-12-13-containment-research/benchmark/denominator-reconciliation.json"
BASE_KEYS = ("n", "distribution", "sinks", "concurrency")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    scenarios_path = RUN / "scenarios.jsonl"
    results_path = RUN / "results.json"
    csv_path = RUN / "results.csv"
    scenarios = [json.loads(line) for line in scenarios_path.read_text().splitlines() if line]
    results = json.loads(results_path.read_text())
    with csv_path.open(newline="") as stream:
        csv_rows = list(csv.DictReader(stream))
    rows = results["rows"]
    policy_names = sorted({row["policy"] for row in rows})
    scenario_ids = {scenario["scenario_id"] for scenario in scenarios}
    base_to_seed = defaultdict(set)
    by_instance = defaultdict(list)
    for scenario in scenarios:
        base_to_seed[tuple(scenario[key] for key in BASE_KEYS)].add(scenario["seed"])
    for row in rows:
        parameters = row["scenario_parameters"]
        instance_key = tuple(parameters[key] for key in ("seed", *BASE_KEYS))
        by_instance[instance_key].append(row)
    paired = results["paired_comparisons"]
    paired_by_policy = Counter(row["policy"] for row in paired)
    exact = {
        "scenario_jsonl_rows": len(scenarios),
        "unique_scenario_ids": len(scenario_ids),
        "unique_primary_workload_cells": len(base_to_seed),
        "primary_workload_cell_dimensions": {"n": sorted({s["n"] for s in scenarios}),
            "distribution": sorted({s["distribution"] for s in scenarios}),
            "sink_worker_pairs": sorted({(s["sinks"], s["concurrency"]) for s in scenarios})},
        "seeds": sorted({scenario["seed"] for scenario in scenarios}),
        "seed_count_per_primary_cell": sorted({len(seeds) for seeds in base_to_seed.values()}),
        "full_scenario_records": len(scenarios),
        "policy_names": policy_names,
        "policy_run_json_rows": len(rows),
        "policy_run_csv_rows": len(csv_rows),
        "policy_run_rows_per_policy": dict(sorted(Counter(row["policy"] for row in rows).items())),
        "policy_runs_per_scenario_instance": sorted({len(items) for items in by_instance.values()}),
        "scenarios_with_all_policies": sum(len(items) == len(policy_names) for items in by_instance.values()),
        "aggregate_paired_scenario_denominator_per_nonbaseline_policy": len(scenario_ids),
        "stratified_pair_summary_rows": len(paired),
        "stratified_pair_summary_rows_per_nonbaseline_policy": dict(sorted(paired_by_policy.items())),
        "seed_pairs_per_stratified_summary": sorted({len(item["paired_seed_deltas"]) for item in paired}),
    }
    checks = {
        "scenario_records_match_policy_instance_count": len(scenarios) == len(scenario_ids) == len(by_instance),
        "three_seeds_per_primary_cell": exact["seed_count_per_primary_cell"] == [3],
        "seven_policy_runs_per_scenario": exact["policy_runs_per_scenario_instance"] == [7]
            and exact["scenarios_with_all_policies"] == len(scenarios),
        "json_csv_run_rows_match": len(rows) == len(csv_rows) == 1512,
        "six_contender_summaries_per_primary_cell": len(paired) == 6 * len(base_to_seed)
            and set(paired_by_policy) == set(policy_names) - {"grantfence_fifo"},
        "three_seed_pairs_per_stratified_summary": exact["seed_pairs_per_stratified_summary"] == [3],
    }
    result = {"format": "grantfence-scheduling-v4-denominator-reconciliation-v1",
        "classification": "DERIVED_FROM_PRESERVED_RAW_SCENARIO_AND_POLICY_RUNS",
        "input_sha256": {path.name: digest(path) for path in (scenarios_path, results_path, csv_path)},
        "counts": exact, "checks": checks, "all_checks_passed": all(checks.values()),
        "interpretation": [
            "A primary workload cell is n x duration distribution x sink/worker pair; there are 72 such cells.",
            "Three seeds produce 216 scenario instances. Seed-indexed failure/evidence parameters and random work/outage draws vary across those instances, so the JSONL has 216 distinct full scenario records.",
            "Each scenario instance is run under the same seven policy names, yielding 1512 policy-run rows in JSON and CSV.",
            "Each aggregate policy comparison pairs 216 scenario instances against GrantFence FIFO. The raw stratified file has six contender policies x 72 primary cells = 432 summaries, with three paired seed observations per summary.",
        ]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"counts": exact, "checks": checks}, indent=2))
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
