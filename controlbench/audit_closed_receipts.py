"""Independent read-only audit of CLOSED receipts in preserved pytest SQLite fixtures."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

PENDING_QUEUE = ("QUEUED", "LEASED", "DISPATCH_RESERVED", "IN_FLIGHT", "AMBIGUOUS")


def audit(root: Path) -> dict[str, Any]:
    databases = 0
    claims: list[dict[str, Any]] = []
    files = []
    for current, directories, filenames in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories if not (Path(current) / name).is_symlink()]
        files.extend(Path(current) / name for name in filenames if name.endswith(".sqlite3"))
    for path in files:
        db = sqlite3.connect(path)
        try:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipts'").fetchone()
            if not exists:
                continue
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            required = {"receipts", "grants", "operations", "effects", "remote_dispatches",
                        "queue_jobs", "evidence_conflicts"}
            if not required.issubset(tables):
                continue
            databases += 1
            for receipt_id, revocation_id, outcome, raw in db.execute(
                "SELECT receipt_id,revocation_id,outcome,body_json FROM receipts ORDER BY created_seq"
            ):
                if outcome != "CLOSED":
                    continue
                body = json.loads(raw)
                scope = body.get("scope", {})
                lineage = [scope.get("grant_id"), *scope.get("descendants", [])]
                lineage = [item for item in lineage if isinstance(item, str)]
                if not lineage:
                    claims.append({"receipt_id": receipt_id, "false_closed": True,
                                   "reason": "missing_lineage"})
                    continue
                marks = ",".join("?" for _ in lineage)
                cutoff = int(body.get("cutoff_seq", -1))
                active = db.execute(
                    f"SELECT count(*) FROM grants WHERE grant_id IN ({marks}) AND state='ACTIVE'", lineage
                ).fetchone()[0]
                late_local = db.execute(
                    f"SELECT count(*) FROM effects e JOIN operations o USING(operation_id) "
                    f"WHERE o.grant_id IN ({marks}) AND e.committed_seq>?", (*lineage, cutoff)
                ).fetchone()[0]
                remote = db.execute(
                    f"SELECT count(*) FROM remote_dispatches WHERE grant_id IN ({marks})", lineage
                ).fetchone()[0]
                queue_marks = ",".join("?" for _ in PENDING_QUEUE)
                queue = db.execute(
                    f"SELECT count(*) FROM queue_jobs WHERE grant_id IN ({marks}) "
                    f"AND state IN ({queue_marks})", (*lineage, *PENDING_QUEUE)
                ).fetchone()[0]
                conflict = db.execute(
                    f"SELECT count(*) FROM evidence_conflicts WHERE dispatch_id IN "
                    f"(SELECT dispatch_id FROM remote_dispatches WHERE grant_id IN ({marks}))", lineage
                ).fetchone()[0]
                later_unknown = db.execute(
                    "SELECT count(*) FROM receipts WHERE revocation_id=? AND revision>? AND outcome<>'CLOSED'",
                    (revocation_id, body.get("revision", 0)),
                ).fetchone()[0]
                reasons = []
                if active:
                    reasons.append("active_lineage")
                if late_local:
                    reasons.append("post_cutoff_local_effect")
                if remote:
                    reasons.append("remote_dispatch")
                if queue:
                    reasons.append("pending_queue")
                if conflict:
                    reasons.append("evidence_conflict")
                if later_unknown:
                    reasons.append("later_contradictory_revision")
                claims.append({"receipt_id": receipt_id, "revocation_id": revocation_id,
                    "revision": body.get("revision"), "false_closed": bool(reasons),
                    "reasons": reasons, "oracle_counts": {"active_lineage": active,
                    "post_cutoff_local_effects": late_local, "remote_dispatches": remote,
                    "pending_queue_jobs": queue, "evidence_conflicts": conflict,
                    "later_contradictory_revisions": later_unknown}})
        finally:
            db.close()
    return {"schema_version": 1, "preserved_test_databases": databases,
            "closed_receipts_audited": len(claims),
            "false_closed": sum(bool(item["false_closed"]) for item in claims),
            "false_closed_denominator": len(claims), "claims": claims,
            "limitations": ["Audit uses local SQLite rows and the separately observed fixture sinks.",
                "It does not prove absence of host bypasses or malicious same-UID database rewriting."]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit(args.root)
    payload = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return 1 if result["false_closed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
