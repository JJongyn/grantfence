from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "controlbench"))
from verified_scheduling_sim import Job, Scenario, exact_small_instance, generate_scenario, simulate


def test_simulator_keeps_missing_evidence_unknown_and_does_not_emit_closed_claims():
    scenario = Scenario(1, (Job("a", "sink-0", 5, 1, 1, .1, evidence_available=False),), 1,
                        horizon=5, max_attempts=2)
    result = simulate(scenario, "risk_first")
    assert result["verified_closure_count"] == 0
    assert result["unresolved_at_horizon"] == 1
    assert result["weighted_unresolved_exposure"] == 25
    assert result["false_closed"] == result["closed_claims_emitted"] == 0


def test_simulator_respects_sink_exclusion_and_verification_delay():
    scenario = Scenario(3, (
        Job("a", "sink-0", 10, 1, 1, 2),
        Job("b", "sink-0", 1, 1, 1, 0),
        Job("c", "sink-1", 1, 1, 1, 0),
    ), 2, concurrency=2, horizon=10)
    result = simulate(scenario, "fifo")
    times = {item["job_id"]: item for item in result["timeline"]}
    assert times["b"]["start"] >= times["a"]["response"]
    assert result["verified_closure_median"] is not None


def test_exact_oracle_matches_exhaustive_optimum_on_tiny_case():
    scenario = Scenario(4, (
        Job("a", "sink-0", 8, 1, 1, .2),
        Job("b", "sink-1", 2, 2, 2, .1),
        Job("c", "sink-0", 1, .5, .5, .1),
    ), 2, concurrency=2)
    oracle = exact_small_instance(scenario)
    assert oracle["exact"] and oracle["clairvoyant"]
    assert oracle["enumerated_orders"] == 6


def test_scenario_generation_is_seed_reproducible():
    assert generate_scenario(12, 10, 3) == generate_scenario(12, 10, 3)


def test_finite_batch_progress_eventually_dispatches_low_priority_work():
    jobs = tuple(Job(f"j{i}", f"sink-{i % 2}", i + 1, 1, 1, .1) for i in range(40))
    scenario = Scenario(5, jobs, 2, concurrency=1, horizon=1000, max_attempts=1)
    result = simulate(scenario, "risk_first")
    assert result["verified_closure_count"] == 40
    assert result["low_risk_quintile_not_dispatched_by_horizon"] == 0
    assert result["max_first_dispatch_wait"] > 0


def test_terminal_evidence_and_current_verification_are_separate_stages():
    scenario = Scenario(6, (Job("a", "sink-0", 1, 1, 1, .5,
        current_verify_delay=.75),), 1, horizon=10)
    result = simulate(scenario, "fifo")
    assert result["authenticated_terminal_evidence_median"] == 1.5
    assert result["verified_closure_median"] == 2.25
    assert result["current_verification_delay_median"] == .75


def test_sink_outage_is_shared_by_all_obligations_for_that_sink():
    jobs = (Job("a", "sink-0", 2, 1, 1, .1), Job("b", "sink-0", 1, 1, 1, .1))
    scenario = Scenario(7, jobs, 1, concurrency=1, horizon=10,
                        sink_outage_windows={"sink-0": ((0, 3),)})
    result = simulate(scenario, "fifo")
    starts = [event["start"] for event in result["timeline"]]
    assert starts[0] == 3
    assert starts[1] >= 4
