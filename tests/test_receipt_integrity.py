from __future__ import annotations

import json
import sqlite3

import pytest

from grantfence.store import verify_receipt_file


def test_receipt_is_versioned_immutable_and_offline_verifiable(env, tmp_path):
    store, operator, root = env["store"], env["operator"], env["root"]
    receipt = store.revoke(operator, root["grant_id"])
    anchor = store.export_anchor(operator, receipt["integrity"]["event_chain_seq"])
    assert verify_receipt_file(receipt, anchor)["valid"] is True
    assert store.verify_event_chain(operator, anchor)["valid"] is True
    assert verify_receipt_file(receipt)["live_closure_verified"] is False

    exported = store.export_receipt(operator, receipt["revocation_id"], 1)
    assert exported == receipt
    tampered = json.loads(json.dumps(receipt))
    tampered["outcome"] = "CLOSED" if receipt["outcome"] != "CLOSED" else "UNKNOWN"
    assert verify_receipt_file(tampered)["error"] == "RECEIPT_DIGEST_MISMATCH"
    bad_anchor = {**anchor, "head_hash": "f" * 64}
    assert verify_receipt_file(receipt, bad_anchor)["error"] == "ANCHOR_MISMATCH"
    assert verify_receipt_file([])["error"] == "INVALID_DOCUMENT"

    # Receipt rows and earlier revisions are immutable; evidence only adds revisions.
    db = sqlite3.connect(store.path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE receipts SET outcome='UNKNOWN' WHERE revocation_id=?",
                       (receipt["revocation_id"],))
        rows = db.execute("SELECT revision,body_json FROM receipts WHERE revocation_id=?",
                          (receipt["revocation_id"],)).fetchall()
    finally:
        db.close()
    assert len(rows) == 1
    assert json.loads(rows[0][1])["integrity"]["receipt_digest"] == receipt["integrity"]["receipt_digest"]


def test_event_hash_chain_detects_mutation_and_truncation_with_anchor(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    store.revoke(operator, root["grant_id"])
    anchor = store.export_anchor(operator)
    db = sqlite3.connect(store.path)
    try:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET payload_json='{}' WHERE seq=1")
        db.commit()
    finally:
        db.close()
    assert store.verify_event_chain(operator, anchor)["error"] == "EVENT_CHAIN_MISMATCH"
    assert anchor["sequence"] > 0


def test_independent_anchor_detects_event_chain_truncation(env):
    store, operator, root = env["store"], env["operator"], env["root"]
    store.revoke(operator, root["grant_id"])
    anchor = store.export_anchor(operator)
    db = sqlite3.connect(store.path)
    try:
        db.execute("DROP TRIGGER events_no_delete")
        db.execute("DELETE FROM events WHERE seq=?", (anchor["sequence"],))
        db.commit()
    finally:
        db.close()
    result = store.verify_event_chain(operator, anchor)
    assert result["valid"] is False
    assert result["error"] == "ANCHOR_SEQUENCE_MISSING"


def test_v2_event_rows_are_backfilled_on_schema_upgrade(env):
    store, operator = env["store"], env["operator"]
    principal = store.enroll_agent(operator, "pre-migration-event")
    db = sqlite3.connect(store.path)
    try:
        for trigger in ("events_no_update", "events_no_delete", "receipts_no_update", "receipts_no_delete"):
            db.execute(f"DROP TRIGGER {trigger}")
        db.execute("ALTER TABLE events DROP COLUMN event_hash")
        db.execute("ALTER TABLE events DROP COLUMN previous_hash")
        db.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
        db.commit()
    finally:
        db.close()
    migrated = type(store)(store.path, operator)
    assert migrated.ready()["database_schema_version"] == 10
    assert migrated.verify_event_chain(operator)["valid"] is True
    db = migrated._connect()
    try:
        profile = db.execute("SELECT display_name FROM principal_profiles WHERE principal_id=?",
                              (principal,)).fetchone()
        assert profile[0] == "pre-migration-event"
    finally:
        db.close()
