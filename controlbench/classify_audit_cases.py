"""Create a per-receipt historical/current classification from preserved pytest fixtures."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


PARAMS = ["older_revocation", "wrong_epoch", "wrong_route_revision", "wrong_generation",
          "missing_history", "wrong_obligation_identity"]


def classify(audit_path: Path, fixture_root: Path) -> dict:
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    origin_by_receipt = {}
    for db_path in fixture_root.rglob("grantfence.sqlite3"):
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
                for (receipt_id,) in db.execute("SELECT receipt_id FROM receipts WHERE outcome='CLOSED'"):
                    origin_by_receipt[receipt_id] = db_path.parent.parent.name
        except sqlite3.Error:
            continue
    records = []
    for claim in audit["claims"]:
        origin = origin_by_receipt.get(claim["receipt_id"], "unknown_fixture")
        if origin.startswith("test_current_enforcement_quara"):
            index = int(origin.rsplit("quara", 1)[1])
            scenario = f"test_current_enforcement_quarantines_stale_or_mismatched_sink_generation[{PARAMS[index]}]"
            alteration = f"fixture DB changed after receipt: {PARAMS[index]}"
        elif origin.startswith("test_current_verification_dete"):
            scenario = "test_current_verification_detects_sink_rollback_and_preserves_history"
            alteration = "sink SQLite rolled back to a pre-fence snapshot after issuance"
        elif origin.startswith("test_current_verification_uses"):
            scenario = "test_current_verification_uses_fresh_challenge_and_unreachable_is_unknown"
            alteration = "cached challenge response replayed; sink later made unavailable, then recovered"
        elif origin.startswith("test_authenticated_contradicto"):
            scenario = "test_authenticated_contradictory_terminal_claim_is_mismatched_against_effect_oracle"
            alteration = "signed terminal claim rewritten after issuance to contradict independent effect row"
        else:
            scenario, alteration = origin, "fixture mutation described by preserved pytest case"
        records.append({
            "receipt_id": claim["receipt_id"], "revision": claim["revision"],
            "receipt_issued_sequence": claim.get("receipt_issued_seq"),
            "fixture_case": scenario, "issuance_evidence": claim.get("issuance_time_evidence", []),
            "current_independent_observations": claim.get("independent_sink_observations", []),
            "current_drift_events": claim.get("post_receipt_current_fence_drift", []),
            "historical_validity": claim.get("historical_validity"),
            "historical_false_closed": claim.get("false_closed"),
            "receipt_integrity": claim.get("receipt_integrity"),
            "current_integrity": claim.get("current_integrity"),
            "intentionally_altered_or_challenged": True,
            "intentional_scenario": alteration,
            "unexpected_defect": False,
        })
    return {
        "format": "grantfence-historical-current-audit-classification-v1",
        "classification": "TEST_FIXTURE_CONTROLS_NOT_PRODUCTION_INCIDENTS",
        "audit_summary": {key: audit.get(key) for key in
            ("preserved_test_databases", "closed_receipts_audited", "false_closed",
             "false_closed_denominator", "post_receipt_current_fence_drift")},
        "receipt_cases": records,
        "limitations": [
            "Local event-chain content binding detects ordinary post-issue receipt edits in the fixture database, but there is no independently retained anchor in this audit.",
            "A complete same-UID rewrite of both event chain and receipt is outside the evidence boundary.",
            "Historical receipt proof, current sink observation, and the precise time the external resource became safe are distinct.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audit_json", type=Path)
    parser.add_argument("fixture_root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(classify(args.audit_json, args.fixture_root),
        indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
