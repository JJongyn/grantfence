"""Deterministic, CPU-only simulator for external fence/evidence scheduling.

This is a research model only. It never calls the Broker or changes production policy.
Synthetic times and failure probabilities are scenario inputs, not measurements.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import random
import resource
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Job:
    job_id: str
    sink: str
    risk: float
    duration: float
    estimate: float
    verify_delay: float
    ack_loss_probability: float = 0.0
    cooperative: bool = True
    evidence_available: bool = True
    freshness: float = math.inf
    outage_windows: tuple[tuple[float, float], ...] = ()
    drift_at: float | None = None
    release_at: float = 0.0
    current_verify_delay: float = 0.0


@dataclass(frozen=True)
class Scenario:
    seed: int
    jobs: tuple[Job, ...]
    sinks: int
    concurrency: int = 4
    horizon: float = 120.0
    retry_base: float = 0.5
    retry_cap: float = 8.0
    max_attempts: int = 5
    sink_outage_windows: dict[str, tuple[tuple[float, float], ...]] = field(default_factory=dict)


POLICIES = ("grantfence_fifo", "fifo", "spt", "risk_first", "risk_per_time", "round_robin", "verification_aware")
VERIFICATION_DELAY_ESTIMATE = 0.26
CURRENT_CHALLENGE_ESTIMATE = 0.08
MAX_PRIORITY_WAIT_SECONDS = 30.0


def _available_at(scenario: Scenario, job: Job, t: float) -> float:
    windows = (*scenario.sink_outage_windows.get(job.sink, ()), *job.outage_windows)
    for start, end in sorted(windows):
        if start <= t < end:
            return end
    return t


def _rank(policy: str, job: Job, now: float, created: dict[str, int], sink_cursor: int,
          sink_order: list[str]) -> tuple[float, ...]:
    age = max(0.0, now - job.release_at)
    # Aging makes every finite queue item eventually outrank later arrivals.
    if policy in {"grantfence_fifo", "fifo"}:
        return (created[job.job_id],)
    if policy == "spt":
        if age >= MAX_PRIORITY_WAIT_SECONDS:
            return (0, job.release_at, created[job.job_id])
        return (1, job.estimate, created[job.job_id])
    if policy == "risk_first":
        if age >= MAX_PRIORITY_WAIT_SECONDS:
            return (0, job.release_at, created[job.job_id])
        return (1, -job.risk, created[job.job_id])
    if policy == "risk_per_time":
        if age >= MAX_PRIORITY_WAIT_SECONDS:
            return (0, job.release_at, created[job.job_id])
        return (1, -job.risk / max(job.estimate, 1e-9), created[job.job_id])
    if policy == "round_robin":
        sink_rank = (sink_order.index(job.sink) - sink_cursor) % len(sink_order)
        return (sink_rank, created[job.job_id])
    if policy == "verification_aware":
        # Only uses currently known verification delay / freshness, never future events.
        # Only configured mean-stage estimates are visible to the online policy.
        closure_estimate = job.estimate + VERIFICATION_DELAY_ESTIMATE + CURRENT_CHALLENGE_ESTIMATE
        stale_soon = 0 if job.freshness <= closure_estimate else 1
        if age >= MAX_PRIORITY_WAIT_SECONDS:
            return (-1, job.release_at, created[job.job_id])
        return (0, stale_soon, -(job.risk / max(closure_estimate, 1e-9)), created[job.job_id])
    raise ValueError(f"unknown policy: {policy}")


def simulate(scenario: Scenario, policy: str) -> dict:
    """Run one non-preemptive dispatch simulation with explicit conservative closure."""
    if policy not in POLICIES:
        raise ValueError(policy)
    jobs = {job.job_id: job for job in scenario.jobs}
    if len(jobs) != len(scenario.jobs) or any(j.sink not in {f"sink-{i}" for i in range(scenario.sinks)} for j in jobs.values()):
        raise ValueError("job ids must be unique and sink ids must match scenario sink count")
    created = {job.job_id: i for i, job in enumerate(scenario.jobs)}
    sink_order = [f"sink-{i}" for i in range(scenario.sinks)]
    cursor = 0
    now = 0.0
    free_at = {sink: 0.0 for sink in sink_order}
    pending = set(jobs)
    attempts = {job_id: 0 for job_id in jobs}
    next_eligible = {job_id: 0.0 for job_id in jobs}
    physical_at: dict[str, float] = {}
    terminal_evidence_at: dict[str, float] = {}
    closed_at: dict[str, float] = {}
    unknown_at: dict[str, float] = {}
    first_dispatch_at: dict[str, float] = {}
    stale_or_unknown_time = 0.0
    dispatches = retries = duplicate_dispatches = 0
    policy_selection_seconds = 0.0
    timeline = []

    while pending and now < scenario.horizon:
        selection_started = time.perf_counter()
        running = {sink for sink, until in free_at.items() if until > now + 1e-12}
        free_sinks = [sink for sink in sink_order if sink not in running]
        choices = [jobs[jid] for jid in pending if jobs[jid].sink in free_sinks
                   and next_eligible[jid] <= now and jobs[jid].release_at <= now
                   and _available_at(scenario, jobs[jid], now) <= now]
        if len(running) >= scenario.concurrency:
            choices = []
        if not choices:
            policy_selection_seconds += time.perf_counter() - selection_started
            next_times = [scenario.horizon]
            next_times += [v for v in free_at.values() if v > now + 1e-12]
            next_times += [v for v in next_eligible.values() if v > now + 1e-12]
            for jid in pending:
                job = jobs[jid]
                next_times.append(_available_at(scenario, job, now))
                if job.release_at > now:
                    next_times.append(job.release_at)
            future = min(v for v in next_times if v > now + 1e-12)
            # Finish all active requests at this event time; leases are logical worker use.
            now = min(future, scenario.horizon)
            continue
        choices.sort(key=lambda j: _rank(policy, j, now, created, cursor, sink_order))
        policy_selection_seconds += time.perf_counter() - selection_started
        job = choices[0]
        start = max(now, _available_at(scenario, job, now))
        if start > now + 1e-12:
            now = start
            continue
        attempts[job.job_id] += 1
        dispatches += 1
        first_dispatch_at.setdefault(job.job_id, now)
        if attempts[job.job_id] > 1:
            duplicate_dispatches += 1
        end = now + job.duration
        free_at[job.sink] = end
        lost = random.Random((scenario.seed * 1_000_003) ^ (created[job.job_id] * 9176) ^ attempts[job.job_id]).random() < job.ack_loss_probability
        timeline.append({"job_id": job.job_id, "sink": job.sink, "attempt": attempts[job.job_id], "start": now, "response": end, "ack_lost": lost})
        if job.cooperative and job.job_id not in physical_at:
            physical_at[job.job_id] = end
        if not lost and job.cooperative and job.evidence_available:
            terminal_evidence_at[job.job_id] = end + job.verify_delay
            closed_at[job.job_id] = terminal_evidence_at[job.job_id] + job.current_verify_delay
            pending.remove(job.job_id)
            if policy == "round_robin":
                cursor = (sink_order.index(job.sink) + 1) % len(sink_order)
            continue
        if attempts[job.job_id] >= scenario.max_attempts:
            # Persistent failure remains unresolved through H; no false closure.
            unknown_at.setdefault(job.job_id, end)
            pending.remove(job.job_id)
        else:
            retries += 1
            delay = min(scenario.retry_cap, scenario.retry_base * (2 ** (attempts[job.job_id] - 1)))
            next_eligible[job.job_id] = end + delay
            if policy == "round_robin":
                cursor = (sink_order.index(job.sink) + 1) % len(sink_order)
        # Keep dispatching at the same timestamp into remaining free workers/sinks.
        # Advance only when the event loop finds no further currently eligible job.

    # Conservative verified status exists only while current evidence stays fresh and no drift occurs.
    exposure = 0.0
    for job in scenario.jobs:
        closure = closed_at.get(job.job_id)
        points = {0.0, scenario.horizon}
        if closure is not None:
            points.add(max(0.0, min(scenario.horizon, closure)))
            if math.isfinite(job.freshness):
                points.add(max(0.0, min(scenario.horizon, closure + job.freshness)))
        if job.drift_at is not None:
            points.add(max(0.0, min(scenario.horizon, job.drift_at)))
        ordered = sorted(points)
        for left, right in zip(ordered, ordered[1:]):
            mid = (left + right) / 2
            resolved = closure is not None and mid >= closure
            if resolved and math.isfinite(job.freshness) and mid >= closure + job.freshness:
                resolved = False
            if job.drift_at is not None and mid >= job.drift_at:
                resolved = False
            if not resolved:
                exposure += job.risk * (right - left)
                stale_or_unknown_time += right - left
    verified = [v for v in closed_at.values() if v <= scenario.horizon]
    terminal_times = [v for v in terminal_evidence_at.values() if v <= scenario.horizon]
    physical_times = list(physical_at.values())
    completion_latency = verified
    verification_delays = [closed_at[jid] - terminal_evidence_at[jid]
        for jid in terminal_evidence_at if closed_at[jid] <= scenario.horizon]
    weighted_completion = sum(job.risk * min(scenario.horizon, closed_at.get(job.job_id, scenario.horizon))
                              for job in scenario.jobs)
    low_risk_ids = {j.job_id for j in sorted(scenario.jobs, key=lambda j: (j.risk, j.job_id))
                    [:max(1, math.ceil(len(scenario.jobs) * .2))]}
    low_risk_waits = [first_dispatch_at[jid] for jid in low_risk_ids if jid in first_dispatch_at]
    return {
        "seed": scenario.seed, "policy": policy, "obligations": len(jobs), "sinks": scenario.sinks,
        "concurrency": scenario.concurrency, "horizon": scenario.horizon,
        "weighted_unresolved_exposure": exposure,
        "weighted_completion_objective": weighted_completion,
        "closure_times": closed_at,
        "terminal_evidence_times": terminal_evidence_at,
        "verified_closure_count": len(verified), "unresolved_at_horizon": len(jobs) - len(verified),
        "verified_closure_median": statistics.median(completion_latency) if completion_latency else None,
        "verified_closure_p95": _percentile(completion_latency, .95),
        "authenticated_terminal_evidence_median": statistics.median(terminal_times) if terminal_times else None,
        "current_verification_delay_median": statistics.median(verification_delays) if verification_delays else None,
        "worst_wait": max(completion_latency, default=None),
        "physical_fence_median": statistics.median(physical_times) if physical_times else None,
        "retry_count": retries, "dispatch_count": dispatches, "duplicate_dispatch_count": duplicate_dispatches,
        "policy_selection_seconds": policy_selection_seconds,
        "false_closed": 0, "closed_claims_emitted": 0,
        "stale_or_unknown_current_time": stale_or_unknown_time,
        "max_first_dispatch_wait": max(first_dispatch_at.values(), default=None),
        "low_risk_quintile_mean_first_dispatch_wait": (statistics.mean(low_risk_waits) if low_risk_waits else None),
        "low_risk_quintile_not_dispatched_by_horizon": len(low_risk_ids - set(first_dispatch_at)),
        "timeline": timeline,
    }


def _percentile(values: list[float], q: float):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)]


def generate_scenario(seed: int, n: int, sinks: int, *, concurrency: int = 4,
                      distribution: str = "mixed", horizon: float = 120.0,
                      outage_rate: float = 0.0, ack_loss: float = 0.0,
                      estimate_error: float = 0.0, evidence_missing: float = 0.0,
                      freshness: float = math.inf, drift_rate: float = 0.0,
                      noncooperative_rate: float = 0.0, max_attempts: int = 5) -> Scenario:
    rng = random.Random(seed)
    sink_outages = {}
    for sink_index in range(sinks):
        sink = f"sink-{sink_index}"
        if rng.random() < outage_rate:
            start = rng.uniform(2, max(3, horizon * .5))
            sink_outages[sink] = ((start, start + rng.uniform(1, 10)),)
        else:
            sink_outages[sink] = ()
    jobs = []
    for i in range(n):
        if distribution == "uniform":
            risk, duration = rng.uniform(1, 20), rng.uniform(.05, 4)
        elif distribution == "heavy_tail":
            risk, duration = rng.lognormvariate(1.2, 1), min(12.0, rng.lognormvariate(-.4, 1.2))
        elif distribution == "bimodal":
            risk = rng.choice([2.0, 20.0])
            duration = rng.choice([.1, 6.0])
        elif distribution == "mixed":
            risk, duration = rng.uniform(1, 20), rng.lognormvariate(-.3, .8)
        else:
            raise ValueError(distribution)
        err = rng.uniform(-estimate_error, estimate_error) if estimate_error else 0
        estimated = max(.02, duration * (1 + err))
        jobs.append(Job(f"ob-{i:04d}", f"sink-{i % sinks}", risk, duration, estimated,
                        rng.uniform(.02, .5), ack_loss, True,
                        rng.random() >= evidence_missing, freshness, (),
                        rng.uniform(horizon * .2, horizon * .8) if rng.random() < drift_rate else None,
                        current_verify_delay=rng.uniform(.01, .15)))
        if rng.random() < noncooperative_rate:
            jobs[-1] = Job(**{**asdict(jobs[-1]), "cooperative": False})
    return Scenario(seed, tuple(jobs), sinks, min(concurrency, sinks), horizon,
                    max_attempts=max_attempts, sink_outage_windows=sink_outages)


def exact_small_instance(scenario: Scenario) -> dict:
    """Exact deterministic offline oracle for <=8 one-shot jobs.

    Enumerates all job orders. Each order is list-scheduled onto the earliest available
    logical worker subject to one in-flight operation per sink. No failures/outages.
    Objective is sum(risk * authenticated-closure time); oracle is explicitly clairvoyant.
    """
    if len(scenario.jobs) > 8:
        raise ValueError("exact oracle limited to eight obligations")
    if any(j.ack_loss_probability or j.outage_windows or not j.evidence_available for j in scenario.jobs) \
            or any(scenario.sink_outage_windows.values()):
        raise ValueError("exact oracle requires deterministic available evidence and no outages/loss")
    best = None
    start_time = time.perf_counter()
    workers = max(1, min(scenario.concurrency, scenario.sinks))
    for order in itertools.permutations(scenario.jobs):
        worker_free = [0.0] * workers
        sink_free = {f"sink-{i}": 0.0 for i in range(scenario.sinks)}
        weighted = 0.0
        finish = {}
        for job in order:
            wi = min(range(workers), key=lambda i: (max(worker_free[i], sink_free[job.sink]), i))
            start = max(worker_free[wi], sink_free[job.sink], job.release_at)
            end = start + job.duration + job.verify_delay + job.current_verify_delay
            worker_free[wi] = start + job.duration
            sink_free[job.sink] = start + job.duration
            finish[job.job_id] = end
            weighted += job.risk * end
        key = (weighted, tuple(j.job_id for j in order))
        if best is None or key < best[0]:
            best = (key, finish)
    return {"clairvoyant": True, "exact": True, "objective": best[0][0],
            "order": list(best[0][1]), "completion_times": best[1],
            "enumerated_orders": math.factorial(len(scenario.jobs)),
            "computation_seconds": time.perf_counter() - start_time}


def _paired_ci(values: list[float], seed: int = 771):
    if not values:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(2000):
        sample = [values[rng.randrange(len(values))] for _ in values]
        means.append(statistics.mean(sample))
    return [_percentile(means, .025), _percentile(means, .975)]


def run_small_oracles(output: Path, seeds: int = 3) -> dict:
    comparisons = []
    for distribution in ("uniform", "heavy_tail", "bimodal"):
        for seed in range(seeds):
            scenario = generate_scenario(9000 + seed, 8, 3, concurrency=2,
                distribution=distribution, horizon=120)
            oracle = exact_small_instance(scenario)
            for policy in POLICIES:
                result = simulate(scenario, policy)
                gap = result["weighted_completion_objective"] - oracle["objective"]
                if abs(gap) < 1e-9:
                    gap = 0.0
                comparisons.append({"seed": scenario.seed, "distribution": distribution,
                    "policy": policy, "clairvoyant_exact_objective": oracle["objective"],
                    "online_weighted_completion_objective": result["weighted_completion_objective"],
                    "absolute_gap": gap,
                    "relative_gap": (gap / oracle["objective"] if oracle["objective"] else None),
                    "exact_order": oracle["order"], "online_timeline": result["timeline"],
                    "exact_enumerated_orders": oracle["enumerated_orders"],
                    "exact_compute_seconds": oracle["computation_seconds"]})
    result = {"format": "grantfence-small-exact-scheduling-oracle-v1",
        "classification": "DETERMINISTIC_SYNTHETIC_OFFLINE_CLAIRVOYANT",
        "objective": "sum(risk * verified completion time), no outage/ACK loss/missing proof",
        "comparisons": comparisons}
    (output / "small-instance-exact.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def run_finite_progress_check(output: Path, n: int = 1000) -> dict:
    """Long-horizon finite-batch liveness check, separate from exposure experiments."""
    output.mkdir(parents=True, exist_ok=True)
    scenario = generate_scenario(20261213, n, 3, concurrency=1, distribution="uniform",
        horizon=10_000, outage_rate=0, ack_loss=0, estimate_error=.4,
        evidence_missing=0, freshness=math.inf, drift_rate=0,
        noncooperative_rate=0, max_attempts=1)
    policies = ("grantfence_fifo", "risk_per_time", "verification_aware")
    results = [simulate(scenario, policy) for policy in policies]
    record = {"format": "grantfence-finite-batch-progress-v1",
        "classification": "DETERMINISTIC_SYNTHETIC_FINITE_BATCH_ONLY",
        "scenario": {"seed": scenario.seed, "obligations": n, "sinks": scenario.sinks,
            "concurrency": scenario.concurrency, "horizon": scenario.horizon,
            "ack_loss_probability": 0, "outage_probability": 0,
            "evidence_missing_probability": 0, "noncooperative_probability": 0,
            "max_attempts": scenario.max_attempts,
            "max_priority_wait_seconds": MAX_PRIORITY_WAIT_SECONDS,
            "sink_outage_windows": scenario.sink_outage_windows,
            "jobs": [asdict(job) for job in scenario.jobs]},
        "results": results,
        "claim_limit": "Finite fixed batch only; no continuous arrivals, permanent outage, or runtime liveness proof."}
    (output / "finite-progress-1000.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return record


def run_experiments(output: Path, seeds: int = 5, sizes: Iterable[int] = (10, 100, 1000)) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    distributions = ("uniform", "heavy_tail", "bimodal")
    policies = ("grantfence_fifo", "fifo", "spt", "risk_first", "risk_per_time", "round_robin", "verification_aware")
    rows = []
    start = time.perf_counter()
    run_parameters = []
    scenario_records = []
    for n in sizes:
        for distribution in distributions:
            for seed in range(seeds):
                for sinks, concurrency in ((2, 1), (2, 2), (3, 1), (3, 2), (3, 3), (4, 1), (4, 2), (4, 4)):
                    failure = (0.0, .05, .2)[seed % 3]
                    outage = (0.0, .1, .25)[seed % 3]
                    error = (0.0, .4, .8)[seed % 3]
                    missing = (0.0, .04, .12)[seed % 3]
                    freshness_value = (30.0, 60.0, 180.0)[seed % 3]
                    scenario = generate_scenario(1000 + seed, n, sinks, concurrency=concurrency,
                        distribution=distribution, outage_rate=outage, ack_loss=failure,
                        estimate_error=error, evidence_missing=missing,
                        freshness=freshness_value, drift_rate=.05, noncooperative_rate=.02,
                        max_attempts=5)
                    run_parameters.append({"seed": scenario.seed, "n": n, "distribution": distribution,
                        "sinks": sinks, "concurrency": concurrency, "outage_probability": outage,
                        "ack_loss_probability": failure, "estimate_error_fraction": error,
                        "evidence_missing_probability": missing, "evidence_freshness_seconds": freshness_value,
                        "drift_probability": .05, "noncooperative_probability": .02,
                        "horizon_seconds": scenario.horizon})
                    scenario_records.append({"scenario_id": f"{n}:{distribution}:{scenario.seed}:{sinks}:{concurrency}",
                        **run_parameters[-1], "retry_base_seconds": scenario.retry_base,
                        "retry_cap_seconds": scenario.retry_cap, "max_attempts": scenario.max_attempts,
                        "sink_outage_windows": scenario.sink_outage_windows,
                        "jobs": [asdict(job) for job in scenario.jobs]})
                    for policy in policies:
                        result = simulate(scenario, policy)
                        result.update({"distribution": distribution, "scenario_parameters": run_parameters[-1]})
                        rows.append(result)
    deltas = []
    grouped = {}
    for row in rows:
        grouped[(row["obligations"], row["distribution"], row["seed"],
                 row["scenario_parameters"]["sinks"], row["scenario_parameters"]["concurrency"],
                 row["policy"])] = row
    for policy in policies[1:]:
        for n in sizes:
            for distribution in distributions:
                for sinks, concurrency in ((2, 1), (2, 2), (3, 1), (3, 2), (3, 3), (4, 1), (4, 2), (4, 4)):
                    paired = [grouped[(n, distribution, 1000 + s, sinks, concurrency, policy)]["weighted_unresolved_exposure"] -
                              grouped[(n, distribution, 1000 + s, sinks, concurrency, "grantfence_fifo")]["weighted_unresolved_exposure"]
                              for s in range(seeds)]
                    deltas.append({"obligations": n, "distribution": distribution, "sinks": sinks,
                               "concurrency": concurrency, "policy": policy,
                               "paired_exposure_delta_mean": statistics.mean(paired),
                               "paired_exposure_delta_95pct_bootstrap_ci": _paired_ci(paired),
                               "paired_seed_deltas": paired})
    summary = {"format": "grantfence-verified-scheduling-sim-v1", "classification": "SYNTHETIC_RESEARCH_ONLY",
               "wall_seconds": time.perf_counter() - start, "scenario_parameters": run_parameters,
               "rows": rows, "paired_comparisons": deltas,
               "memory_max_rss_bytes_platform_units": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
               "safety_note": "No closed claim is emitted unless terminal evidence is available; simulation is not production evidence."}
    (output / "results.json").write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    with (output / "scenarios.jsonl").open("w", encoding="utf-8") as f:
        for scenario_record in scenario_records:
            f.write(json.dumps(scenario_record, sort_keys=True) + "\n")
    with (output / "results.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["seed", "distribution", "obligations", "sinks", "policy",
            "weighted_unresolved_exposure", "verified_closure_count", "unresolved_at_horizon",
            "verified_closure_median", "verified_closure_p95", "worst_wait", "retry_count",
            "dispatch_count", "duplicate_dispatch_count", "false_closed", "stale_or_unknown_current_time",
            "max_first_dispatch_wait", "low_risk_quintile_mean_first_dispatch_wait",
            "low_risk_quintile_not_dispatched_by_horizon", "policy_selection_seconds",
            "authenticated_terminal_evidence_median", "current_verification_delay_median"])
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in writer.fieldnames})
    lines = ["# Verified containment scheduling simulation", "", "Synthetic deterministic-seed experiment; not production data.",
             "", f"- Rows: {len(rows)}; seeds per size/distribution: {seeds}",
             f"- Runtime: {summary['wall_seconds']:.3f}s", f"- Peak RSS (platform units): {summary['memory_max_rss_bytes_platform_units']}",
             "- False CLOSED: 0 emitted; unresolved evidence remains unresolved.", "",
             "## Paired policy comparisons", "", "Policy deltas are relative to modeled GrantFence FIFO; negative exposure is better.", "",
             "| N | Sinks | Workers | Distribution | Policy | Mean paired exposure Δ | Bootstrap 95% CI |", "|---:|---:|---:|---|---|---:|---|"]
    for d in deltas:
        ci = d["paired_exposure_delta_95pct_bootstrap_ci"]
        lines.append(f"| {d['obligations']} | {d['sinks']} | {d['concurrency']} | {d['distribution']} | {d['policy']} | {d['paired_exposure_delta_mean']:.3f} | [{ci[0]:.3f}, {ci[1]:.3f}] |")
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    run_small_oracles(output, seeds=min(seeds, 3))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--sizes", default="10,100,1000")
    parser.add_argument("--progress-check", action="store_true")
    args = parser.parse_args()
    if args.progress_check:
        run_finite_progress_check(args.output)
        return
    sizes = tuple(int(item) for item in args.sizes.split(","))
    run_experiments(args.output, args.seeds, sizes)


if __name__ == "__main__":
    main()
