"""Independent read-only audit of CLOSED receipts in preserved pytest SQLite fixtures."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

PENDING_QUEUE = ("QUEUED", "LEASED", "DISPATCH_RESERVED", "IN_FLIGHT", "AMBIGUOUS")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _verify_sink_evidence(key: bytes, document: Any, issuer: str) -> bool:
    if not isinstance(document, dict):
        return False
    auth = document.get("auth")
    if (not isinstance(auth, dict) or auth.get("scheme") != "HMAC-SHA256"
            or auth.get("key_id") != issuer or document.get("issuer") != issuer
            or document.get("protocol_version") != 1
            or document.get("evidence_purpose") != "remote-closure-evidence"):
        return False
    unsigned = {name: value for name, value in document.items() if name != "auth"}
    evidence_key = hmac.new(key, b"grantfence/remote-closure/v1/evidence",
                            hashlib.sha256).digest()
    expected = hmac.new(evidence_key, _canonical(unsigned), hashlib.sha256).hexdigest()
    return isinstance(auth.get("mac"), str) and hmac.compare_digest(auth["mac"], expected)


def _issuance_evidence_status(receipt_fence: Any, *, key_file_path: str, sink_id: str,
                              broker_id: str, grant_id: str, revocation_id: str,
                              target_epoch: int, cutoff_seq: int) -> tuple[str, str | None]:
    """Validate only immutable evidence embedded in the receipt at issue time.

    Current sink databases are deliberately not consulted here. Their state is audited
    separately so a later rollback cannot rewrite historical receipt validity.
    """
    if not isinstance(receipt_fence, dict):
        return "UNKNOWN", "issuance_fence_missing"
    ack, obligations = receipt_fence.get("ack"), receipt_fence.get("obligations")
    if not isinstance(ack, dict) or not isinstance(obligations, list):
        return "UNKNOWN", "issuance_ack_or_obligations_missing"
    try:
        key_path = Path(key_file_path)
        stat = key_path.stat()
        if stat.st_mode & 0o077:
            return "INVALID", "insecure_sink_key_permissions"
        key = base64.urlsafe_b64decode(key_path.read_text(encoding="ascii").strip() + "==")
    except OSError:
        return "UNKNOWN", "sink_key_unavailable"
    except (ValueError, UnicodeError):
        return "INVALID", "malformed_sink_key"
    if len(key) != 32:
        return "INVALID", "invalid_sink_key_length"
    if not _verify_sink_evidence(key, ack, sink_id):
        return "INVALID", "invalid_issuance_ack_authentication"
    if (ack.get("kind") != "FENCE_ACK" or ack.get("status") != "APPLIED"
            or ack.get("broker_id") != broker_id or ack.get("grant_id") != grant_id
            or ack.get("epoch") != target_epoch or ack.get("revocation_id") != revocation_id
            or ack.get("broker_cutoff_seq") != cutoff_seq):
        return "INVALID", "issuance_ack_binding_mismatch"
    try:
        expected_ids = sorted(item["operation_id"] for item in obligations)
        normalized = [[item["operation_id"], item["epoch"], item["payload_digest"]]
                      for item in sorted(obligations, key=lambda item: item["operation_id"])]
    except (KeyError, TypeError):
        return "INVALID", "malformed_issuance_obligations"
    if ack.get("obligation_ids") != expected_ids:
        return "INVALID", "issuance_obligation_set_mismatch"
    if hashlib.sha256(_canonical(normalized)).hexdigest() != ack.get("obligation_ids_digest"):
        return "INVALID", "issuance_obligation_digest_mismatch"
    proofs = ack.get("operation_evidence")
    if (not isinstance(proofs, list)
            or hashlib.sha256(_canonical(proofs)).hexdigest() != ack.get("operation_evidence_digest")
            or ack.get("terminal_obligations") != len(proofs)):
        return "INVALID", "issuance_terminal_proofs_malformed"
    by_id = {}
    for proof in proofs:
        op_id = proof.get("operation_id") if isinstance(proof, dict) else None
        if (not isinstance(op_id, str) or op_id in by_id
                or not _verify_sink_evidence(key, proof, sink_id)
                or proof.get("broker_id") != broker_id or proof.get("grant_id") != grant_id
                or proof.get("kind") != "OPERATION_TERMINAL"
                or proof.get("state") not in {"COMMITTED", "DENIED_FENCED"}):
            return "INVALID", "invalid_issuance_terminal_proof"
        by_id[op_id] = proof
    for obligation in obligations:
        proof = by_id.get(obligation["operation_id"])
        if (not proof or proof.get("epoch") != obligation.get("epoch")
                or proof.get("payload_digest") != obligation.get("payload_digest")):
            return "INVALID", "issuance_terminal_proof_binding_mismatch"
    return "PROVEN", None


def _receipt_integrity_status(db: sqlite3.Connection, receipt_id: str, receipt_seq: int,
                              body: dict[str, Any]) -> tuple[str, str | None]:
    """Check receipt digest and the event-chain record binding its core content."""
    try:
        event = db.execute("SELECT event_id,kind,subject_id,payload_json,created_at,previous_hash,event_hash "
                           "FROM events WHERE seq=?", (receipt_seq,)).fetchone()
        if event is None or event[1] != "CLOSURE_RECEIPT_CREATED" or event[2] != receipt_id:
            return "UNKNOWN", "receipt_creation_event_missing"
        previous = "0" * 64
        for row in db.execute("SELECT seq,event_id,kind,subject_id,payload_json,created_at,previous_hash,event_hash "
                              "FROM events WHERE seq<=? ORDER BY seq", (receipt_seq,)):
            seq, event_id, kind, subject, payload, created_at, previous_hash, stored_hash = row
            encoded = _canonical({"seq": seq, "event_id": event_id, "kind": kind,
                "subject_id": subject, "payload_json": payload, "created_at": created_at,
                "previous_hash": previous})
            digest = hashlib.sha256(encoded).hexdigest()
            if previous_hash != previous or not hmac.compare_digest(stored_hash, digest):
                return "UNKNOWN", "event_chain_invalid_or_unanchored"
            previous = digest
        try:
            event_payload = json.loads(event[3])
        except (TypeError, json.JSONDecodeError):
            return "UNKNOWN", "receipt_creation_event_malformed"
        anchored = event_payload.get("receipt_content_digest") if isinstance(event_payload, dict) else None
        integrity = body.get("integrity")
        if not isinstance(anchored, str) or not isinstance(integrity, dict):
            return "UNKNOWN", "receipt_content_anchor_unavailable"
        if (integrity.get("event_chain_seq") != receipt_seq
                or integrity.get("event_chain_head") != event[6]
                or integrity.get("receipt_content_digest") != anchored):
            return "MODIFIED", "receipt_integrity_metadata_mismatch"
        supplied_digest = integrity.get("receipt_digest")
        unsigned_receipt = json.loads(_canonical(body))
        unsigned_receipt["integrity"].pop("receipt_digest", None)
        if not isinstance(supplied_digest, str) or not hmac.compare_digest(
                supplied_digest, hashlib.sha256(_canonical(unsigned_receipt)).hexdigest()):
            return "MODIFIED", "receipt_digest_mismatch"
        content = dict(body)
        content.pop("integrity", None)
        actual_content = hashlib.sha256(_canonical(content)).hexdigest()
        if not hmac.compare_digest(anchored, actual_content):
            return "MODIFIED", "receipt_content_digest_mismatch"
        return "LOCAL_CHAIN_MATCH", None
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        return "UNKNOWN", "receipt_integrity_check_unavailable"


def audit(root: Path, sink_root: Path | None = None) -> dict[str, Any]:
    root = root.expanduser().resolve()
    databases = 0
    claims: list[dict[str, Any]] = []
    files = []
    sink_root = (sink_root or root).expanduser().resolve()
    sink_by_id: dict[str, list[tuple[Path, sqlite3.Connection]]] = {}
    sink_files: list[Path] = []
    for current, directories, filenames in os.walk(sink_root, followlinks=False):
        directories[:] = [name for name in directories if not (Path(current) / name).is_symlink()]
        sink_files.extend(Path(current) / name for name in filenames if name.endswith(".sqlite3"))
    # Build independent, read-only observation handles for the reference sink databases.
    for path in sink_files:
        try:
            db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sink_meta'").fetchone()
            if not exists:
                db.close()
                continue
            row = db.execute("SELECT value FROM sink_meta WHERE key='sink_id'").fetchone()
            if row:
                sink_by_id.setdefault(row[0], []).append((path, db))
            else:
                db.close()
        except sqlite3.Error:
            continue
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
                        "queue_jobs", "evidence_conflicts", "tools", "cooperative_routes"}
            if not required.issubset(tables):
                continue
            databases += 1
            for receipt_id, revocation_id, outcome, raw, receipt_seq in db.execute(
                "SELECT receipt_id,revocation_id,outcome,body_json,created_seq FROM receipts ORDER BY created_seq"
            ):
                if outcome != "CLOSED":
                    continue
                body = json.loads(raw)
                receipt_integrity_status, receipt_integrity_detail = _receipt_integrity_status(
                    db, receipt_id, int(receipt_seq), body)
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
                scoped_tools: set[str] = set()
                for (scopes_json,) in db.execute(
                        f"SELECT scopes_json FROM grants WHERE grant_id IN ({marks})", lineage):
                    scoped_tools.update(json.loads(scopes_json))
                actual_cooperative: list[str] = []
                actual_unfenced_mcp: list[str] = []
                for tool_id in sorted(scoped_tools):
                    route = db.execute("SELECT route_kind FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
                    if route and route[0] == "mcp":
                        binding = db.execute("SELECT 1 FROM cooperative_routes WHERE tool_id=?",
                                             (tool_id,)).fetchone()
                        (actual_cooperative if binding else actual_unfenced_mcp).append(tool_id)
                outboxes = db.execute(
                    "SELECT o.sink_id,o.grant_id,o.target_epoch,o.cutoff_seq,o.obligations_json,"
                    "o.state,o.ack_json,s.key_file_path,s.broker_id "
                    "FROM fence_outbox o JOIN trusted_sinks s USING(sink_id) "
                    "WHERE o.revocation_id=? ORDER BY o.sink_id,o.grant_id",
                    (revocation_id,)).fetchall() if "fence_outbox" in tables else []
                cooperative_bad = 0
                sink_observation_errors: list[str] = []
                pending_remote_bad = 0
                sink_bad = 0
                issuance_evidence: list[dict[str, Any]] = []
                receipt_fences = body.get("cooperative_fences", [])
                receipt_fences_by_key = {
                    (item.get("sink_id"), item.get("grant_id")): item
                    for item in receipt_fences if isinstance(item, dict)
                } if isinstance(receipt_fences, list) else {}
                if remote:
                    if "cooperative_obligations" not in tables or not outboxes:
                        cooperative_bad = remote
                        pending_remote_bad = remote
                    else:
                        pending_remote = db.execute(
                            f"SELECT count(*) FROM remote_dispatches d LEFT JOIN cooperative_obligations c "
                            f"ON c.dispatch_id=d.dispatch_id WHERE d.grant_id IN ({marks}) "
                            "AND (c.job_id IS NULL OR c.state!='RESOLVED')", lineage).fetchone()[0]
                        cooperative_bad += pending_remote
                        pending_remote_bad += pending_remote
                for (sink_id, grant_id, target_epoch, cutoff_seq, raw_obligations, state,
                     raw_ack, key_file_path, broker_id) in outboxes:
                    receipt_fence = receipt_fences_by_key.get((sink_id, grant_id))
                    try:
                        issue_epoch, issue_cutoff = int(target_epoch), int(cutoff_seq)
                    except (TypeError, ValueError):
                        issue_epoch, issue_cutoff = -1, -1
                    if receipt_integrity_status == "LOCAL_CHAIN_MATCH":
                        issue_status, issue_detail = _issuance_evidence_status(
                            receipt_fence, key_file_path=key_file_path, sink_id=sink_id,
                            broker_id=broker_id, grant_id=grant_id, revocation_id=revocation_id,
                            target_epoch=issue_epoch, cutoff_seq=issue_cutoff)
                    else:
                        issue_status, issue_detail = "UNKNOWN", receipt_integrity_detail
                    issuance_evidence.append({"sink_id": sink_id, "grant_id": grant_id,
                        "status": issue_status, "detail_code": issue_detail})
                    if state != "ACKNOWLEDGED" or not raw_ack:
                        cooperative_bad += 1
                        sink_bad += 1
                        sink_observation_errors.append(f"{sink_id}:{grant_id}:fence_unacknowledged")
                        continue
                    sink_entries = sink_by_id.get(sink_id, [])
                    if not sink_entries:
                        cooperative_bad += 1
                        sink_bad += 1
                        sink_observation_errors.append(f"{sink_id}:{grant_id}:sink_db_missing")
                        continue
                    try:
                        obligations = json.loads(raw_obligations)
                        ack = json.loads(raw_ack)
                        if (not isinstance(receipt_fence, dict)
                                or receipt_fence.get("ack") != ack
                                or receipt_fence.get("obligations") != obligations):
                            raise ValueError("receipt_fence_evidence_mismatch")
                        key_path = Path(key_file_path)
                        key_stat = key_path.stat()
                        if key_stat.st_mode & 0o077:
                            raise ValueError("insecure_sink_key_permissions")
                        key = base64.urlsafe_b64decode(key_path.read_text(encoding="ascii").strip() + "==")
                        if len(key) != 32 or not _verify_sink_evidence(key, ack, sink_id):
                            raise ValueError("invalid_ack_authentication")
                        sink_entry = None
                        for candidate_path, candidate in sink_entries:
                            try:
                                candidate_row = candidate.execute(
                                    "SELECT ack_json FROM fence_history WHERE revocation_id=? AND grant_id=?",
                                    (revocation_id, grant_id)).fetchone()
                                if candidate_row and json.loads(candidate_row[0]) == ack:
                                    sink_entry = (candidate_path, candidate)
                                    break
                            except sqlite3.Error:
                                continue
                        if sink_entry is None:
                            raise ValueError("independent_sink_ack_not_observed")
                        sink_path, sink = sink_entry
                        if (ack.get("kind") != "FENCE_ACK" or ack.get("status") != "APPLIED"
                                or ack.get("broker_id") != broker_id or ack.get("grant_id") != grant_id
                                or ack.get("epoch") != target_epoch or ack.get("revocation_id") != revocation_id
                                or ack.get("broker_cutoff_seq") != cutoff_seq):
                            raise ValueError("ack_binding_mismatch")
                        expected_ids = sorted(item["operation_id"] for item in obligations)
                        if ack.get("obligation_ids") != expected_ids:
                            raise ValueError("ack_obligation_set_mismatch")
                        normalized = [[item["operation_id"], item["epoch"], item["payload_digest"]]
                                      for item in sorted(obligations, key=lambda item: item["operation_id"])]
                        if hashlib.sha256(_canonical(normalized)).hexdigest() != ack.get("obligation_ids_digest"):
                            raise ValueError("ack_obligation_digest_mismatch")
                        proofs = ack.get("operation_evidence")
                        if (not isinstance(proofs, list)
                                or hashlib.sha256(_canonical(proofs)).hexdigest()
                                   != ack.get("operation_evidence_digest")
                                or ack.get("terminal_obligations") != len(proofs)):
                            raise ValueError("ack_terminal_proofs_malformed")
                        proof_by_id = {}
                        for proof in proofs:
                            operation_id = proof.get("operation_id") if isinstance(proof, dict) else None
                            if (not isinstance(operation_id, str) or operation_id in proof_by_id
                                    or not _verify_sink_evidence(key, proof, sink_id)
                                    or proof.get("broker_id") != broker_id
                                    or proof.get("grant_id") != grant_id
                                    or proof.get("kind") != "OPERATION_TERMINAL"
                                    or proof.get("state") not in {"COMMITTED", "DENIED_FENCED"}):
                                raise ValueError("invalid_operation_proof")
                            proof_by_id[operation_id] = proof
                        for item in obligations:
                            proof = proof_by_id.get(item["operation_id"])
                            if (not proof or proof.get("epoch") != item["epoch"]
                                    or proof.get("payload_digest") != item["payload_digest"]):
                                raise ValueError("operation_proof_binding_mismatch")
                        fence = sink.execute("SELECT epoch,revocation_id FROM fences WHERE grant_id=?",
                                             (grant_id,)).fetchone()
                        if not fence or fence[0] < target_epoch or fence[1] != revocation_id:
                            cooperative_bad += 1
                            sink_bad += 1
                            sink_observation_errors.append(f"{sink_id}:{grant_id}:fence_mismatch")
                            continue
                        for item in obligations:
                            operation = sink.execute(
                                "SELECT state,grant_id,epoch,payload_digest,effect_id FROM operations "
                                "WHERE operation_id=?", (item["operation_id"],)).fetchone()
                            if (not operation or operation[0] not in {"COMMITTED", "DENIED_FENCED"}
                                    or operation[1] != grant_id or operation[2] != item["epoch"]
                                    or operation[3] != item["payload_digest"]):
                                cooperative_bad += 1
                                sink_bad += 1
                                sink_observation_errors.append(f"{sink_id}:{item['operation_id']}:terminal_mismatch")
                                continue
                            effect = sink.execute("SELECT count(*) FROM effects WHERE operation_id=?",
                                                  (item["operation_id"],)).fetchone()[0]
                            if (operation[0] == "COMMITTED") != (effect == 1):
                                cooperative_bad += 1
                                sink_bad += 1
                                sink_observation_errors.append(f"{sink_id}:{item['operation_id']}:effect_mismatch")
                        unresolved_sink_work = sink.execute(
                            "SELECT count(*) FROM operations WHERE grant_id=? AND epoch<? AND state='RESERVED'",
                            (grant_id, target_epoch)).fetchone()[0]
                        if unresolved_sink_work:
                            cooperative_bad += unresolved_sink_work
                            sink_bad += unresolved_sink_work
                            sink_observation_errors.append(f"{sink_id}:{grant_id}:unresolved_sink_operations")
                    except (sqlite3.Error, ValueError, KeyError, TypeError):
                        cooperative_bad += 1
                        sink_bad += 1
                        sink_observation_errors.append(f"{sink_id}:{grant_id}:oracle_error")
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
                post_receipt_drift = []
                for event_seq, subject_id, payload_raw in db.execute(
                    "SELECT seq,subject_id,payload_json FROM events "
                    "WHERE kind='CURRENT_FENCE_VERIFICATION_CHANGED' AND seq>? ORDER BY seq",
                    (receipt_seq,),
                ):
                    try:
                        payload = json.loads(payload_raw)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if (subject_id in lineage and isinstance(payload, dict)
                            and payload.get("state") in {"MISMATCH", "QUARANTINED"}):
                        post_receipt_drift.append({"event_seq": event_seq, "grant_id": subject_id,
                            "sink_id": payload.get("sink_id"), "state": payload.get("state"),
                            "detail_code": payload.get("detail_code")})
                late_sink_keys = {(item["sink_id"], item["grant_id"])
                                  for item in post_receipt_drift}
                late_sink_issue_count = sum(
                    1 for error in sink_observation_errors
                    if len(error.split(":")) >= 3
                    and (error.split(":", 2)[0], error.split(":", 2)[1]) in late_sink_keys
                )
                all_issue_proven = bool(issuance_evidence) and all(
                    item["status"] == "PROVEN" for item in issuance_evidence)
                fully_late_sink_drift = (bool(post_receipt_drift) and sink_bad > 0
                    and late_sink_issue_count == sink_bad and pending_remote_bad == 0
                    and all_issue_proven)
                reasons = []
                invalid_issue = [item for item in issuance_evidence if item["status"] == "INVALID"]
                unknown_issue = [item for item in issuance_evidence if item["status"] == "UNKNOWN"]
                if invalid_issue:
                    reasons.append("invalid_issuance_time_evidence")
                if unknown_issue:
                    reasons.append("issuance_time_evidence_unknown")
                coverage = body.get("route_coverage", {})
                if (coverage.get("cooperative", []) != actual_cooperative
                        or coverage.get("unfenced_mcp", []) != actual_unfenced_mcp):
                    reasons.append("route_coverage_mismatch")
                if actual_unfenced_mcp:
                    reasons.append("closed_with_unfenced_mcp_route")
                if active:
                    reasons.append("active_lineage")
                if late_local:
                    reasons.append("post_cutoff_local_effect")
                if cooperative_bad and not fully_late_sink_drift:
                    reasons.append("remote_dispatch")
                if queue:
                    reasons.append("pending_queue")
                if conflict:
                    reasons.append("evidence_conflict")
                if later_unknown:
                    reasons.append("later_contradictory_revision")
                historical_violations = []
                if invalid_issue:
                    historical_violations.append("invalid_issuance_time_evidence")
                for code, present in (
                    ("route_coverage_mismatch", coverage.get("cooperative", []) != actual_cooperative
                     or coverage.get("unfenced_mcp", []) != actual_unfenced_mcp),
                    ("closed_with_unfenced_mcp_route", bool(actual_unfenced_mcp)),
                    ("active_lineage", bool(active)),
                    ("post_cutoff_local_effect", bool(late_local)),
                    ("pending_queue", bool(queue)),
                    ("evidence_conflict", bool(conflict)),
                    ("later_contradictory_revision", bool(later_unknown)),
                ):
                    if present:
                        historical_violations.append(code)
                historical_validity = ("INVALID" if historical_violations else
                    ("UNKNOWN" if unknown_issue or receipt_integrity_status != "LOCAL_CHAIN_MATCH" else "PROVEN"))
                claims.append({"receipt_id": receipt_id, "revocation_id": revocation_id,
                    "revision": body.get("revision"), "receipt_issued_seq": receipt_seq,
                    "false_closed": historical_validity == "INVALID",
                    "historical_validity": historical_validity,
                    "historical_violations": historical_violations,
                    "receipt_integrity": receipt_integrity_status,
                    "receipt_integrity_detail": receipt_integrity_detail,
                    "issuance_time_evidence": issuance_evidence,
                    "reasons": reasons, "oracle_counts": {"active_lineage": active,
                    "post_cutoff_local_effects": late_local, "remote_dispatches": remote,
                    "pending_queue_jobs": queue, "evidence_conflicts": conflict,
                    "unfenced_mcp_routes": len(actual_unfenced_mcp),
                    "later_contradictory_revisions": later_unknown,
                    "unverified_cooperative_items": cooperative_bad},
                    "independent_sink_observations": sink_observation_errors,
                    "post_receipt_current_fence_drift": post_receipt_drift,
                    "current_fence_status": "DRIFTED_AFTER_RECEIPT" if post_receipt_drift
                        else ("UNVERIFIED" if sink_bad else "NO_LATER_MISMATCH_OBSERVED")})
                claims[-1]["current_integrity"] = (
                    "MODIFIED_AFTER_ISSUANCE" if receipt_integrity_status == "MODIFIED" else
                    "DRIFT_EVENT_OBSERVED" if post_receipt_drift else
                    ("MISMATCH" if any(term in " ".join(sink_observation_errors)
                        for term in ("fence_mismatch", "terminal_mismatch", "effect_mismatch",
                                     "obligation_mismatch", "oracle_error")) else
                    ("UNKNOWN" if sink_bad or sink_observation_errors else "VERIFIED")))
        finally:
            db.close()
    for entries in sink_by_id.values():
        for _path, sink in entries:
            sink.close()
    return {"schema_version": 2, "preserved_test_databases": databases,
            "closed_receipts_audited": len(claims),
            "false_closed": sum(bool(item["false_closed"]) for item in claims),
            "false_closed_denominator": len(claims), "claims": claims,
            "post_receipt_current_fence_drift": sum(bool(item.get("post_receipt_current_fence_drift"))
                for item in claims),
            "limitations": ["Audit uses local SQLite rows and the separately observed fixture sinks.",
                "A later current-fence mismatch is reported as post-receipt drift and does not retroactively rewrite an immutable historical receipt.",
            "The local event chain has no external anchor in this audit; a full same-UID rewrite can be undetectable.",
            "It does not prove absence of host bypasses or malicious same-UID database rewriting."]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sink-root", type=Path)
    args = parser.parse_args()
    result = audit(args.root, args.sink_root)
    payload = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return 1 if result["false_closed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
