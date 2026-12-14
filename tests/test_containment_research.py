from __future__ import annotations

import hashlib
import json
import sqlite3
import time

from grantfence.containment_research import (
    analyze_blast_radius,
    export_authority_graph,
    main,
    plan_observed_graph,
    run_benchmark,
    strategies,
)
from grantfence.store import TOOL_ID


def test_real_authority_export_is_read_only_and_reports_lineage(env, tmp_path):
    store = env["store"]
    child_principal = store.enroll_agent(env["operator"], "child")
    child = store.delegate(env["root"]["agent_token"], child_principal, [TOOL_ID], time.time() + 600)
    db_path = store.path
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()

    graph = export_authority_graph(db_path)
    after = hashlib.sha256(db_path.read_bytes()).hexdigest()

    assert before == after
    assert graph["read_only"] is True
    assert graph["complete_for_global_analysis"] is True
    root_id = env["root"]["grant_id"]
    child_id = child["grant_id"]
    by_id = {g["grant_id"]: g for g in graph["grants"]}
    assert by_id[root_id]["kind"] == "ROOT"
    assert by_id[child_id]["kind"] == "DELEGATED"
    assert by_id[child_id]["parent_id"] == root_id

    impact = analyze_blast_radius(graph, root_id)
    assert set(impact["affected_grant_ids"]) == {root_id, child_id}
    assert impact["external_closure"] == "NOT_ESTABLISHED"
    assert impact["read_only"] is True

    proposal = plan_observed_graph(graph, [child_id])
    assert proposal["status"] == "REVIEW_REQUIRED"
    assert proposal["selected_grants"] == [child_id]
    assert proposal["revocation_effects_executed"] is False
    assert proposal["closure"] == "UNKNOWN"


def test_export_marks_truncated_snapshot_incomplete(env):
    principal = env["store"].enroll_agent(env["operator"], "child")
    env["store"].delegate(env["root"]["agent_token"], principal, [TOOL_ID], time.time() + 600)
    graph = export_authority_graph(env["store"].path, max_grants=1)
    assert graph["snapshot"]["truncated"] is True
    assert graph["complete_for_global_analysis"] is False
    assert any(item["code"] == "SNAPSHOT_TRUNCATED" for item in graph["warnings"])
    # A zero-sized export is rejected, rather than silently describing no authority.
    try:
        export_authority_graph(env["store"].path, max_grants=0)
    except ValueError:
        pass
    else:
        raise AssertionError("max_grants=0 must be rejected")


def test_incomplete_authority_rows_are_not_silently_dropped(env):
    grant_id = env["root"]["grant_id"]
    with sqlite3.connect(env["store"].path) as db:
        db.execute("UPDATE grants SET subject_principal='missing-principal' WHERE grant_id=?", (grant_id,))
    graph = export_authority_graph(env["store"].path)
    assert graph["snapshot"]["exported_grant_count"] == 1
    assert graph["complete_for_global_analysis"] is False
    assert any(warning["code"] == "MISSING_PRINCIPAL" for warning in graph["warnings"])
    proposal = plan_observed_graph(graph, [grant_id])
    assert proposal["status"] == "ABSTAIN_INCOMPLETE_SNAPSHOT"


def test_exact_oracle_is_no_worse_than_fair_reference_baselines():
    from grantfence.containment_research import make_scenario

    scenario = make_scenario(seed=41, n=12)
    rows = {r["strategy"]: r for r in strategies(scenario, exact_limit=12)}
    oracle = rows["B4_EXACT_ORACLE"]
    assert oracle["feasible"]
    assert oracle["false_closed"] == 0
    for baseline in ("B0_GLOBAL_STOP", "B1_AGENT_LEVEL", "B2_SUBTREE", "B3_GREEDY_RISK"):
        assert oracle["interruption_cost"] <= rows[baseline]["interruption_cost"]


def test_actual_kernel_revoke_cascades_only_down_the_single_parent_subtree(env):
    store = env["store"]
    operator = env["operator"]
    child_principal = store.enroll_agent(operator, "containment-child")
    child = store.delegate(env["root"]["agent_token"], child_principal, [TOOL_ID], time.time() + 600)
    grand_principal = store.enroll_agent(operator, "containment-grandchild")
    grand = store.delegate(child["agent_token"], grand_principal, [TOOL_ID], time.time() + 300)
    independent_principal = store.enroll_agent(operator, "containment-independent")
    independent = store.create_run(operator, independent_principal, [TOOL_ID], time.time() + 600)

    store.revoke(operator, child["grant_id"])
    with sqlite3.connect(store.path) as db:
        state = dict(db.execute("SELECT grant_id,state FROM grants"))
    assert state[child["grant_id"]] == "REVOKED"
    assert state[grand["grant_id"]] == "REVOKED"
    assert state[env["root"]["grant_id"]] == "ACTIVE"
    assert state[independent["grant_id"]] == "ACTIVE"


def test_planner_abstains_when_input_evidence_is_incomplete():
    from grantfence.containment_research import make_scenario

    scenario = make_scenario(seed=2, n=8)
    scenario["evidence_complete"] = False
    aware = next(r for r in strategies(scenario) if r["strategy"] == "B5_VERIFICATION_AWARE")
    assert not aware["feasible"]
    assert aware["closure_claim"] == "UNKNOWN"
    assert aware["status"] == "ABSTAIN_INCOMPLETE_EVIDENCE"


def test_cpu_benchmark_is_deterministic_in_observations_and_keeps_unknown():
    first = run_benchmark(seeds=4, n=8)
    second = run_benchmark(seeds=4, n=8)
    assert first["classification"] == "SYNTHETIC_REFERENCE_ONLY"
    assert first["rows"] == second["rows"]
    assert all(r["false_closed"] == 0 for r in first["rows"])
    assert any(r.get("closure_claim") == "UNKNOWN" for r in first["rows"])


def test_standalone_export_and_plan_cli_are_read_only(env, tmp_path):
    database = env["store"].path
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    graph_path = tmp_path / "authority.json"
    plan_path = tmp_path / "plan.json"
    assert main(["export", str(database), str(graph_path)]) == 0
    assert main(["plan", str(database), env["root"]["grant_id"], "--output", str(plan_path)]) == 0
    after = hashlib.sha256(database.read_bytes()).hexdigest()
    graph = json.loads(graph_path.read_text())
    plan = json.loads(plan_path.read_text())
    assert before == after
    assert graph["read_only"] is True
    assert plan["read_only"] is True
    assert plan["revocation_effects_executed"] is False
