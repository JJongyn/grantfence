"""Experimental local reference sink for cooperative remote effect fencing.

The service owns a database separate from the Broker. Its effect commit and fence update use the
same SQLite BEGIN IMMEDIATE serialization point. This is a reference contract, not an adapter for
arbitrary remote services.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.server
import json
import os
import secrets
import sqlite3
import stat
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlsplit

MAX_BODY = 1024 * 1024
MAX_OBLIGATIONS = 1000
DEFAULT_BROKER_ID = "grantfence-local-broker"
PROTOCOL_VERSION = 1


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else _canonical(value)).hexdigest()


def canonical_digest(value: Any) -> str:
    """Return the protocol's SHA-256 digest of a canonical JSON value."""
    return _digest(_canonical(value))


def _subkey(key: bytes, purpose: bytes) -> bytes:
    return hmac.new(key, b"grantfence/remote-closure/v1/" + purpose,
                    hashlib.sha256).digest()


def _id(value: Any, name: str, maximum: int = 200) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise FenceProtocolError("INVALID_REQUEST", f"{name} is invalid.")
    return value


class FenceProtocolError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def create_key_file(path: Path) -> None:
    """Create a fresh 256-bit bearer/HMAC key without overwriting an existing file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    value = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as stream:
        stream.write(value + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_key_file(path: Path) -> bytes:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("Remote sink key file must be owner-only (mode 0600).")
    try:
        key = base64.urlsafe_b64decode(path.read_text(encoding="ascii").strip() + "==")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Remote sink key file is not valid URL-safe base64.") from exc
    if len(key) != 32:
        raise ValueError("Remote sink key must contain exactly 256 bits.")
    return key


def verify_evidence(key: bytes, document: dict[str, Any], expected_issuer: str) -> bool:
    if not isinstance(document, dict):
        return False
    auth = document.get("auth")
    if not isinstance(auth, dict) or auth.get("scheme") != "HMAC-SHA256" or auth.get("key_id") != expected_issuer:
        return False
    supplied = auth.get("mac")
    if not isinstance(supplied, str):
        return False
    if (document.get("protocol_version") != PROTOCOL_VERSION
            or document.get("evidence_purpose") != "remote-closure-evidence"):
        return False
    unsigned = {name: value for name, value in document.items() if name != "auth"}
    expected = hmac.new(_subkey(key, b"evidence"), _canonical(unsigned), hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied, expected)


def verify_fence_ack(*, key: bytes, sink_id: str, grant_id: str, epoch: int,
                     revocation_id: str, broker_cutoff_seq: int,
                     obligation_ids: list[str], ack: dict[str, Any],
                     snapshot_complete: bool, broker_id: str | None = None,
                     expected_obligations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Verify a scoped fence proof and preserve effects that committed before the sink fence.

    `obligation_ids` and `snapshot_complete` must come from an authenticated, untruncated Broker
    view. This verifier cannot authenticate Broker metadata by itself.
    """
    failure = {"valid": False, "status": "UNKNOWN"}
    if not snapshot_complete:
        return {**failure, "error": "INCOMPLETE_BROKER_SNAPSHOT"}
    if (not verify_evidence(key, ack, sink_id) or ack.get("kind") != "FENCE_ACK"
            or ack.get("status") != "APPLIED" or ack.get("grant_id") != grant_id
            or ack.get("epoch") != epoch or ack.get("revocation_id") != revocation_id
            or ack.get("broker_cutoff_seq") != broker_cutoff_seq
            or (broker_id is not None and ack.get("broker_id") != broker_id)):
        return {**failure, "error": "UNTRUSTED_OR_MISMATCHED_FENCE_ACK"}
    if (not isinstance(obligation_ids, list) or len(set(obligation_ids)) != len(obligation_ids)
            or sorted(obligation_ids) != ack.get("obligation_ids")):
        return {**failure, "error": "OBLIGATION_SET_MISMATCH"}
    if expected_obligations is not None:
        normalized = [[item["operation_id"], item["epoch"], item["payload_digest"]]
                      for item in sorted(expected_obligations, key=lambda value: value["operation_id"])]
        if _digest(normalized) != ack.get("obligation_ids_digest"):
            return {**failure, "error": "OBLIGATION_DIGEST_MISMATCH"}
    proofs = ack.get("operation_evidence")
    if not isinstance(proofs, list) or _digest(proofs) != ack.get("operation_evidence_digest"):
        return {**failure, "error": "OPERATION_EVIDENCE_DIGEST_MISMATCH"}
    by_id: dict[str, dict[str, Any]] = {}
    for proof in proofs:
        operation_id = proof.get("operation_id") if isinstance(proof, dict) else None
        if (not isinstance(operation_id, str) or operation_id in by_id
                or not verify_evidence(key, proof, sink_id)
                or (broker_id is not None and proof.get("broker_id") != broker_id)
                or proof.get("kind") != "OPERATION_TERMINAL"
                or proof.get("grant_id") != grant_id
                or not isinstance(proof.get("epoch"), int) or isinstance(proof.get("epoch"), bool)
                or proof["epoch"] >= epoch
                or proof.get("state") not in {"COMMITTED", "DENIED_FENCED"}
                or not isinstance(proof.get("sink_seq"), int)):
            return {**failure, "error": "INVALID_OR_CONFLICTING_OPERATION_EVIDENCE"}
        if proof["state"] == "COMMITTED" and not isinstance(proof.get("effect_id"), str):
            return {**failure, "error": "COMMIT_EVIDENCE_MISSING_EFFECT_ID"}
        if proof["state"] == "DENIED_FENCED" and proof.get("effect_id") is not None:
            return {**failure, "error": "DENIAL_EVIDENCE_CONFLICTS_WITH_EFFECT"}
        by_id[operation_id] = proof
    if not set(obligation_ids).issubset(by_id):
        return {**failure, "error": "TERMINAL_EVIDENCE_INCOMPLETE"}
    if expected_obligations is not None:
        expected = {item.get("operation_id"): item for item in expected_obligations
                    if isinstance(item, dict)}
        if len(expected) != len(expected_obligations) or set(expected) != set(obligation_ids):
            return {**failure, "error": "BROKER_OBLIGATION_SNAPSHOT_MISMATCH"}
        for operation_id, item in expected.items():
            proof = by_id.get(operation_id)
            if (proof is None or proof.get("epoch") != item.get("epoch")
                    or proof.get("payload_digest") != item.get("payload_digest")):
                return {**failure, "error": "BROKER_OBLIGATION_BINDING_MISMATCH"}
    if ack.get("terminal_obligations") != len(proofs):
        return {**failure, "error": "TERMINAL_COUNT_MISMATCH"}
    effects = [proof for proof in proofs if proof["state"] == "COMMITTED"]
    return {"valid": True, "status": "SCOPED_EXTERNAL_CLOSURE_VERIFIED",
            "issuer": sink_id, "grant_id": grant_id, "epoch": epoch,
            "revocation_id": revocation_id, "broker_cutoff_seq": broker_cutoff_seq,
            "fenced_operations": len(proofs), "historical_effect_count": len(effects),
            "historical_effects": [{"operation_id": proof["operation_id"],
                "effect_id": proof["effect_id"], "epoch": proof["epoch"],
                "relative_to_broker_cutoff": "UNORDERED"} for proof in effects],
            "limitations": ["Broker grant, cutoff and obligation metadata were supplied as an authenticated operator expectation.",
                "The claim applies only to this trusted sink identity, grant and installed fence epoch.",
                "Effects committed before the fence are historical and have not been undone."]}


class RemoteFenceStore:
    """Transactional effect sink, independently persisted from the GrantFence Broker."""

    def __init__(self, path: Path, sink_id: str, key: bytes, *,
                 broker_id: str = DEFAULT_BROKER_ID, timeout: float = 5.0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sink_id = _id(sink_id, "sink_id", 120)
        if len(key) != 32:
            raise ValueError("Remote sink key must contain exactly 256 bits.")
        self.key = bytes(key)
        self.broker_id = _id(broker_id, "broker_id", 120)
        self.timeout = timeout
        self._transaction_hook: Any = None
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sink_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS fences(
                    grant_id TEXT PRIMARY KEY, epoch INTEGER NOT NULL, revocation_id TEXT NOT NULL,
                    broker_cutoff_seq INTEGER NOT NULL, applied_seq INTEGER NOT NULL, ack_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operations(
                    operation_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, epoch INTEGER NOT NULL,
                    payload_digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('RESERVED','COMMITTED','DENIED_FENCED')),
                    effect_id TEXT, sink_seq INTEGER NOT NULL, evidence_json TEXT NOT NULL DEFAULT '{}');
                CREATE TABLE IF NOT EXISTS effects(
                    effect_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE REFERENCES operations(operation_id),
                    grant_id TEXT NOT NULL, epoch INTEGER NOT NULL, payload_json TEXT NOT NULL,
                    committed_seq INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS sink_events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, subject_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL, observed_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS fence_history(
                    revocation_id TEXT NOT NULL, grant_id TEXT NOT NULL, epoch INTEGER NOT NULL,
                    broker_cutoff_seq INTEGER NOT NULL, ack_json TEXT NOT NULL,
                    PRIMARY KEY(revocation_id,grant_id));
            """)
            history_info = db.execute("PRAGMA table_info(fence_history)").fetchall()
            primary = [row["name"] for row in sorted(
                (row for row in history_info if row["pk"]), key=lambda item: item["pk"])]
            if primary == ["revocation_id"]:
                db.executescript("""
                    ALTER TABLE fence_history RENAME TO fence_history_v1;
                    CREATE TABLE fence_history(
                        revocation_id TEXT NOT NULL, grant_id TEXT NOT NULL, epoch INTEGER NOT NULL,
                        broker_cutoff_seq INTEGER NOT NULL, ack_json TEXT NOT NULL,
                        PRIMARY KEY(revocation_id,grant_id));
                    INSERT INTO fence_history SELECT * FROM fence_history_v1;
                    DROP TABLE fence_history_v1;
                """)
            existing = db.execute("SELECT value FROM sink_meta WHERE key='sink_id'").fetchone()
            if existing and existing[0] != self.sink_id:
                raise ValueError("Sink database is already bound to a different sink identity.")
            db.execute("INSERT OR IGNORE INTO sink_meta VALUES('sink_id',?)", (self.sink_id,))

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute(f"PRAGMA busy_timeout={max(1, int(self.timeout * 1000))}")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def transaction(self, kind: str = "write") -> Iterator[sqlite3.Connection]:
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            if self._transaction_hook is not None:
                self._transaction_hook(kind)
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _event(self, tx: sqlite3.Connection, kind: str, subject: str, body: dict[str, Any]) -> int:
        cursor = tx.execute("INSERT INTO sink_events(kind,subject_id,payload_json,observed_at) VALUES(?,?,?,?)",
                            (kind, subject, _canonical(body).decode(), time.time()))
        return int(cursor.lastrowid)

    def _evidence(self, body: dict[str, Any]) -> dict[str, Any]:
        unsigned = {**body, "protocol_version": PROTOCOL_VERSION,
                    "evidence_purpose": "remote-closure-evidence",
                    "broker_id": self.broker_id, "issuer": self.sink_id}
        signature = hmac.new(_subkey(self.key, b"evidence"),
                             _canonical(unsigned), hashlib.sha256).hexdigest()
        return {**unsigned, "auth": {"scheme": "HMAC-SHA256", "key_id": self.sink_id,
                                      "mac": signature}}

    def reserve(self, operation_id: str, grant_id: str, epoch: int,
                payload: dict[str, Any]) -> dict[str, Any]:
        operation_id = _id(operation_id, "operation_id", 160)
        grant_id = _id(grant_id, "grant_id", 160)
        if not isinstance(epoch, int) or isinstance(epoch, bool) or epoch < 1:
            raise FenceProtocolError("INVALID_REQUEST", "epoch must be a positive integer.")
        if not isinstance(payload, dict) or len(_canonical(payload)) > 64 * 1024:
            raise FenceProtocolError("INVALID_REQUEST", "payload must be a bounded JSON object.")
        payload_json = _canonical(payload).decode()
        payload_digest = _digest(payload_json.encode())
        with self.transaction("reserve") as tx:
            prior = tx.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
            if prior:
                if (prior["grant_id"] != grant_id or prior["epoch"] != epoch
                        or prior["payload_digest"] != payload_digest):
                    raise FenceProtocolError("IDEMPOTENCY_CONFLICT", "operation identity was reused with different authority or payload.")
                return {"operation_id": operation_id, "state": prior["state"],
                        "payload_digest": payload_digest,
                        "evidence": json.loads(prior["evidence_json"]) if prior["evidence_json"] != "{}" else None,
                        "duplicate": True}
            fence = tx.execute("SELECT epoch FROM fences WHERE grant_id=?", (grant_id,)).fetchone()
            if fence and epoch < fence["epoch"]:
                seq = self._event(tx, "OPERATION_DENIED_BY_FENCE", operation_id,
                                  {"grant_id": grant_id, "epoch": epoch, "fence_epoch": fence["epoch"]})
                proof = self._evidence({"kind": "OPERATION_TERMINAL", "operation_id": operation_id,
                    "grant_id": grant_id, "epoch": epoch, "payload_digest": payload_digest,
                    "state": "DENIED_FENCED", "effect_id": None, "sink_seq": seq,
                    "fence_epoch": fence["epoch"]})
                tx.execute("INSERT INTO operations VALUES(?,?,?,?,?,'DENIED_FENCED',NULL,?,?)",
                           (operation_id, grant_id, epoch, payload_digest, payload_json, seq,
                            _canonical(proof).decode()))
                return {"operation_id": operation_id, "state": "DENIED_FENCED",
                        "payload_digest": payload_digest, "evidence": proof, "duplicate": False}
            seq = self._event(tx, "OPERATION_RESERVED", operation_id,
                              {"grant_id": grant_id, "epoch": epoch, "payload_digest": payload_digest})
            tx.execute("INSERT INTO operations VALUES(?,?,?,?,?,'RESERVED',NULL,?,'{}')",
                       (operation_id, grant_id, epoch, payload_digest, payload_json, seq))
            return {"operation_id": operation_id, "state": "RESERVED",
                    "payload_digest": payload_digest, "evidence": None, "duplicate": False}

    def commit(self, operation_id: str) -> dict[str, Any]:
        operation_id = _id(operation_id, "operation_id", 160)
        with self.transaction("commit") as tx:
            operation = tx.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
            if operation is None:
                raise FenceProtocolError("NOT_FOUND", "operation reservation was not found.")
            if operation["state"] != "RESERVED":
                return {"operation_id": operation_id, "state": operation["state"],
                        "effect_id": operation["effect_id"],
                        "evidence": json.loads(operation["evidence_json"]), "duplicate": True}
            fence = tx.execute("SELECT epoch FROM fences WHERE grant_id=?",
                               (operation["grant_id"],)).fetchone()
            fence_epoch = int(fence["epoch"]) if fence else 0
            if operation["epoch"] < fence_epoch:
                seq = self._event(tx, "OPERATION_DENIED_BY_FENCE", operation_id,
                    {"grant_id": operation["grant_id"], "epoch": operation["epoch"],
                     "fence_epoch": fence_epoch})
                proof = self._evidence({"kind": "OPERATION_TERMINAL", "operation_id": operation_id,
                    "grant_id": operation["grant_id"], "epoch": operation["epoch"],
                    "payload_digest": operation["payload_digest"], "state": "DENIED_FENCED",
                    "effect_id": None, "sink_seq": seq, "fence_epoch": fence_epoch})
                tx.execute("UPDATE operations SET state='DENIED_FENCED',sink_seq=?,evidence_json=? WHERE operation_id=?",
                           (seq, _canonical(proof).decode(), operation_id))
                return {"operation_id": operation_id, "state": "DENIED_FENCED",
                        "effect_id": None, "evidence": proof, "duplicate": False}
            effect_id = secrets.token_hex(16)
            seq = self._event(tx, "REMOTE_EFFECT_COMMITTED", operation_id,
                {"grant_id": operation["grant_id"], "epoch": operation["epoch"],
                 "effect_id": effect_id, "payload_digest": operation["payload_digest"]})
            tx.execute("INSERT INTO effects VALUES(?,?,?,?,?,?)",
                (effect_id, operation_id, operation["grant_id"], operation["epoch"],
                 operation["payload_json"], seq))
            proof = self._evidence({"kind": "OPERATION_TERMINAL", "operation_id": operation_id,
                "grant_id": operation["grant_id"], "epoch": operation["epoch"],
                "payload_digest": operation["payload_digest"], "state": "COMMITTED",
                "effect_id": effect_id, "sink_seq": seq, "fence_epoch": fence_epoch})
            tx.execute("UPDATE operations SET state='COMMITTED',effect_id=?,sink_seq=?,evidence_json=? WHERE operation_id=?",
                       (effect_id, seq, _canonical(proof).decode(), operation_id))
            return {"operation_id": operation_id, "state": "COMMITTED", "effect_id": effect_id,
                    "evidence": proof, "duplicate": False}

    def apply_fence(self, grant_id: str, epoch: int, revocation_id: str, cutoff_seq: int,
                    obligations: list[dict[str, Any]]) -> dict[str, Any]:
        grant_id = _id(grant_id, "grant_id", 160)
        revocation_id = _id(revocation_id, "revocation_id", 160)
        if (not isinstance(epoch, int) or isinstance(epoch, bool) or epoch < 2
                or not isinstance(cutoff_seq, int) or isinstance(cutoff_seq, bool) or cutoff_seq < 1):
            raise FenceProtocolError("INVALID_REQUEST", "fence epoch or cutoff sequence is invalid.")
        if not isinstance(obligations, list) or len(obligations) > MAX_OBLIGATIONS:
            raise FenceProtocolError("INVALID_REQUEST", "obligations must be a bounded array.")
        normalized: dict[str, tuple[int, str]] = {}
        for item in obligations:
            if not isinstance(item, dict) or set(item) != {"operation_id", "epoch", "payload_digest"}:
                raise FenceProtocolError("INVALID_REQUEST", "each obligation must contain operation_id, epoch, and payload_digest.")
            operation_id = _id(item["operation_id"], "operation_id", 160)
            old_epoch = item["epoch"]
            payload_digest = _id(item["payload_digest"], "payload_digest", 64)
            if (not isinstance(old_epoch, int) or isinstance(old_epoch, bool) or
                    old_epoch < 1 or old_epoch >= epoch or len(payload_digest) != 64):
                raise FenceProtocolError("INVALID_REQUEST", "obligation epoch or payload digest is invalid.")
            if operation_id in normalized:
                raise FenceProtocolError("INVALID_REQUEST", "obligation operation IDs must be unique.")
            normalized[operation_id] = (old_epoch, payload_digest)
        obligations_hash = _digest([[key, *normalized[key]] for key in sorted(normalized)])
        with self.transaction("fence") as tx:
            prior = tx.execute("SELECT * FROM fence_history WHERE revocation_id=? AND grant_id=?",
                               (revocation_id, grant_id)).fetchone()
            if prior:
                prior_ack = json.loads(prior["ack_json"])
                if (prior["grant_id"] != grant_id or prior["epoch"] != epoch
                        or prior["broker_cutoff_seq"] != cutoff_seq
                        or prior_ack.get("obligation_ids_digest") != obligations_hash):
                    raise FenceProtocolError("EVIDENCE_CONFLICT", "revocation ID was reused with different fence data.")
                return {"proof": prior_ack, "duplicate": True}
            current = tx.execute("SELECT * FROM fences WHERE grant_id=?", (grant_id,)).fetchone()
            if current and epoch <= current["epoch"]:
                code = "STALE_FENCE" if epoch < current["epoch"] else "EVIDENCE_CONFLICT"
                raise FenceProtocolError(code, "fence epoch did not advance monotonically.")
            resolved: dict[str, dict[str, Any]] = {}
            # Register Broker-known operations that have not reached the sink yet. They become
            # terminally denied in the same transaction that installs the new fence.
            for operation_id, (old_epoch, payload_digest) in normalized.items():
                op = tx.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
                if op and (op["grant_id"] != grant_id or op["epoch"] != old_epoch
                           or op["payload_digest"] != payload_digest):
                    raise FenceProtocolError("EVIDENCE_CONFLICT", "Broker obligation does not match sink reservation.")
                if not op:
                    seq = self._event(tx, "UNRECEIVED_OPERATION_FENCED", operation_id,
                        {"grant_id": grant_id, "epoch": old_epoch, "fence_epoch": epoch})
                    proof = self._evidence({"kind": "OPERATION_TERMINAL", "operation_id": operation_id,
                        "grant_id": grant_id, "epoch": old_epoch, "payload_digest": payload_digest,
                        "state": "DENIED_FENCED", "effect_id": None, "sink_seq": seq,
                        "fence_epoch": epoch, "reservation_observed": False})
                    tx.execute("INSERT INTO operations VALUES(?,?,?,?,?,'DENIED_FENCED',NULL,?,?)",
                               (operation_id, grant_id, old_epoch, payload_digest, "{}", seq,
                                _canonical(proof).decode()))
                    resolved[operation_id] = proof
                elif op["state"] == "RESERVED":
                    seq = self._event(tx, "RESERVED_OPERATION_FENCED", operation_id,
                        {"grant_id": grant_id, "epoch": old_epoch, "fence_epoch": epoch})
                    proof = self._evidence({"kind": "OPERATION_TERMINAL", "operation_id": operation_id,
                        "grant_id": grant_id, "epoch": old_epoch, "payload_digest": payload_digest,
                        "state": "DENIED_FENCED", "effect_id": None, "sink_seq": seq,
                        "fence_epoch": epoch, "reservation_observed": True})
                    tx.execute("UPDATE operations SET state='DENIED_FENCED',sink_seq=?,evidence_json=? WHERE operation_id=?",
                               (seq, _canonical(proof).decode(), operation_id))
                    resolved[operation_id] = proof
                else:
                    resolved[operation_id] = json.loads(op["evidence_json"])
            # Any old reservation missed by a caller-supplied list is still denied by the sink
            # fence and included in the signed acknowledgement.
            pending = tx.execute("SELECT * FROM operations WHERE grant_id=? AND epoch<? AND state='RESERVED'",
                                 (grant_id, epoch)).fetchall()
            for op in pending:
                seq = self._event(tx, "RESERVED_OPERATION_FENCED", op["operation_id"],
                    {"grant_id": grant_id, "epoch": op["epoch"], "fence_epoch": epoch})
                proof = self._evidence({"kind": "OPERATION_TERMINAL", "operation_id": op["operation_id"],
                    "grant_id": grant_id, "epoch": op["epoch"], "payload_digest": op["payload_digest"],
                    "state": "DENIED_FENCED", "effect_id": None, "sink_seq": seq,
                    "fence_epoch": epoch, "reservation_observed": True})
                tx.execute("UPDATE operations SET state='DENIED_FENCED',sink_seq=?,evidence_json=? WHERE operation_id=?",
                           (seq, _canonical(proof).decode(), op["operation_id"]))
                resolved[op["operation_id"]] = proof
            # Bind every older terminal effect to the fence acknowledgement, including work that
            # committed before this revoke reached the sink.
            older = tx.execute("SELECT operation_id,state,evidence_json FROM operations "
                               "WHERE grant_id=? AND epoch<? ORDER BY operation_id",
                               (grant_id, epoch)).fetchall()
            for op in older:
                if op["evidence_json"] == "{}":
                    raise FenceProtocolError("EVIDENCE_MISSING", "sink has an older operation without terminal evidence.")
                resolved[op["operation_id"]] = json.loads(op["evidence_json"])
            current_seq = self._event(tx, "REMOTE_FENCE_APPLIED", grant_id,
                {"epoch": epoch, "revocation_id": revocation_id, "broker_cutoff_seq": cutoff_seq,
                 "obligation_ids_digest": obligations_hash})
            results = [resolved[key] for key in sorted(resolved)]
            ack = self._evidence({"kind": "FENCE_ACK", "status": "APPLIED", "grant_id": grant_id,
                "epoch": epoch, "revocation_id": revocation_id, "broker_cutoff_seq": cutoff_seq,
                "obligation_ids": sorted(normalized), "obligation_ids_digest": obligations_hash,
                "operation_evidence": results, "operation_evidence_digest": _digest(results),
                "terminal_obligations": len(results), "sink_seq": current_seq})
            tx.execute("INSERT INTO fences VALUES(?,?,?,?,?,?) ON CONFLICT(grant_id) DO UPDATE SET "
                "epoch=excluded.epoch,revocation_id=excluded.revocation_id,broker_cutoff_seq=excluded.broker_cutoff_seq,"
                "applied_seq=excluded.applied_seq,ack_json=excluded.ack_json",
                (grant_id, epoch, revocation_id, cutoff_seq, current_seq, _canonical(ack).decode()))
            tx.execute("INSERT INTO fence_history VALUES(?,?,?,?,?)",
                       (revocation_id, grant_id, epoch, cutoff_seq, _canonical(ack).decode()))
            return {"proof": ack, "duplicate": False}

    def snapshot(self) -> dict[str, Any]:
        db = self._connect()
        try:
            return {"sink_id": self.sink_id,
                "fences": [dict(row) for row in db.execute("SELECT grant_id,epoch,revocation_id,broker_cutoff_seq,applied_seq FROM fences ORDER BY grant_id")],
                "operations": [dict(row) for row in db.execute("SELECT operation_id,grant_id,epoch,state,effect_id,sink_seq FROM operations ORDER BY sink_seq")],
                "effects": [dict(row) for row in db.execute("SELECT effect_id,operation_id,grant_id,epoch,committed_seq FROM effects ORDER BY committed_seq")],
                "event_seq": db.execute("SELECT COALESCE(MAX(seq),0) FROM sink_events").fetchone()[0]}
        finally:
            db.close()

    def current_fence_status(self, challenge: str, broker_id: str,
                             checks: list[dict[str, Any]]) -> dict[str, Any]:
        """Return a nonce-bound signed view of current durable fences and matching history."""
        challenge = _id(challenge, "challenge", 128)
        broker_id = _id(broker_id, "broker_id", 120)
        if (not isinstance(checks, list) or not 1 <= len(checks) <= 100
                or any(not isinstance(item, dict) or set(item) != {
                    "grant_id", "epoch", "revocation_id", "broker_cutoff_seq",
                    "fence_generation", "route_manifest_digest"} for item in checks)):
            raise FenceProtocolError("INVALID_REQUEST", "current verification checks are invalid.")
        grants: list[dict[str, Any]] = []
        seen: set[str] = set()
        db = self._connect()
        try:
            for item in checks:
                grant_id = _id(item["grant_id"], "grant_id", 160)
                _id(item["revocation_id"], "revocation_id", 160)
                if (not isinstance(item["epoch"], int) or isinstance(item["epoch"], bool)
                        or item["epoch"] < 1
                        or not isinstance(item["broker_cutoff_seq"], int)
                        or isinstance(item["broker_cutoff_seq"], bool)
                        or item["broker_cutoff_seq"] < 0
                        or not isinstance(item["fence_generation"], int)
                        or isinstance(item["fence_generation"], bool)
                        or item["fence_generation"] < 1
                        or not isinstance(item["route_manifest_digest"], str)
                        or len(item["route_manifest_digest"]) != 64):
                    raise FenceProtocolError("INVALID_REQUEST", "current verification values are invalid.")
                if grant_id in seen:
                    raise FenceProtocolError("INVALID_REQUEST", "grant IDs must be unique.")
                seen.add(grant_id)
                fence = db.execute("SELECT * FROM fences WHERE grant_id=?", (grant_id,)).fetchone()
                history = db.execute("SELECT * FROM fence_history WHERE revocation_id=? AND grant_id=?",
                    (item["revocation_id"], grant_id)).fetchone()
                current = None
                if fence:
                    current = {"grant_id": fence["grant_id"], "epoch": fence["epoch"],
                        "revocation_id": fence["revocation_id"],
                        "broker_cutoff_seq": fence["broker_cutoff_seq"],
                        "fence_generation": fence["applied_seq"],
                        "ack_digest": canonical_digest(json.loads(fence["ack_json"])),
                        "history_present": bool(history),
                        "history_ack_digest": (canonical_digest(json.loads(history["ack_json"]))
                                               if history else None)}
                grants.append({**item, "current": current})
        finally:
            db.close()
        return self._evidence({"kind": "CURRENT_FENCE_STATUS", "challenge": challenge,
            "sink_id": self.sink_id, "broker_id": broker_id, "grants": grants})


class _BoundedServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler: type[http.server.BaseHTTPRequestHandler], store: RemoteFenceStore):
        self.store = store
        self.slots = threading.BoundedSemaphore(4)
        super().__init__(address, handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class _Handler(http.server.BaseHTTPRequestHandler):
    server: _BoundedServer
    protocol_version = "HTTP/1.1"
    server_version = "GrantFenceReferenceSink"
    sys_version = ""

    def log_message(self, *_args: Any) -> None:
        return

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = _canonical(body)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def _preflight(self) -> bool:
        expected = f"127.0.0.1:{self.server.server_port}"
        parsed = urlsplit(self.path)
        if (self.client_address[0] not in {"127.0.0.1", "::1"}
                or self.headers.get("Host") != expected or self.headers.get("Origin") is not None
                or parsed.query or parsed.fragment or parsed.path != self.path):
            self._json(403, {"error": {"code": "LOCAL_ONLY", "message": "Loopback service requests only."}})
            return False
        return True

    def _authorized(self) -> bool:
        value = self.headers.get("Authorization", "")
        prefix = "GrantFence-HMAC "
        if not value.startswith(prefix):
            return False
        context = {"protocol_version": PROTOCOL_VERSION,
            "broker_id": self.server.store.broker_id, "sink_id": self.server.store.sink_id,
            "purpose": self.path, "request_id": self.headers.get("X-GrantFence-Request-ID", ""),
            "method": self.command, "path": self.path,
            "body_digest": _digest(getattr(self, "_raw_body", b""))}
        expected = hmac.new(_subkey(self.server.store.key, b"request"),
                            _canonical(context), hashlib.sha256).hexdigest()
        return bool(self.headers.get("X-GrantFence-Protocol-Version") == str(PROTOCOL_VERSION)
            and self.headers.get("X-GrantFence-Sink-ID") == self.server.store.sink_id
            and self.headers.get("X-GrantFence-Purpose") == self.path
            and context["request_id"]
            and hmac.compare_digest(value[len(prefix):], expected))

    def _body(self, expected: set[str]) -> dict[str, Any]:
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if size < 0 or size > MAX_BODY:
                raise ValueError
            raw = getattr(self, "_raw_body", None)
            if raw is None:
                raw = self.rfile.read(size)
                self._raw_body = raw
            if len(raw) != size:
                raise ValueError
            body = json.loads(raw)
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FenceProtocolError("INVALID_REQUEST", "request body is invalid or exceeds the size limit.") from exc
        if not isinstance(body, dict) or set(body) != expected:
            raise FenceProtocolError("INVALID_REQUEST", "request contains missing or unsupported fields.")
        return body

    def do_GET(self) -> None:
        if not self._preflight():
            return
        if self.path == "/healthz":
            self._json(200, {"schema_version": 1, "status": "alive", "sink_id": self.server.store.sink_id})
            return
        self._raw_body = b""
        if not self._authorized():
            self._json(401, {"error": {"code": "AUTHENTICATION_REQUIRED", "message": "Sink authentication is required."}})
            return
        prefix = "/v1/operations/"
        if self.path.startswith(prefix):
            operation_id = unquote(self.path[len(prefix):])
            db = self.server.store._connect()
            try:
                row = db.execute("SELECT state,evidence_json FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
            finally:
                db.close()
            if row is None:
                self._json(404, {"error": {"code": "NOT_FOUND", "message": "Operation was not found."}})
            else:
                self._json(200, {"operation_id": operation_id, "state": row["state"],
                    "evidence": None if row["evidence_json"] == "{}" else json.loads(row["evidence_json"])})
            return
        self._json(404, {"error": {"code": "NOT_FOUND", "message": "Route was not found."}})

    def do_POST(self) -> None:
        if not self._preflight():
            return
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if size < 0 or size > MAX_BODY:
                raise ValueError
            self._raw_body = self.rfile.read(size)
            if len(self._raw_body) != size:
                raise ValueError
        except ValueError:
            self._json(400, {"error": {"code": "INVALID_REQUEST", "message": "request body length is invalid."}})
            return
        if not self._authorized():
            self._json(401, {"error": {"code": "AUTHENTICATION_REQUIRED", "message": "Sink authentication is required."}})
            return
        try:
            if self.path == "/v1/operations/reserve":
                body = self._body({"operation_id", "grant_id", "epoch", "payload"})
                self._json(200, self.server.store.reserve(body["operation_id"], body["grant_id"],
                                                          body["epoch"], body["payload"]))
            elif self.path.startswith("/v1/operations/") and self.path.endswith("/commit"):
                operation_id = unquote(self.path[len("/v1/operations/"):-len("/commit")])
                self._body(set())
                self._json(200, self.server.store.commit(operation_id))
            elif self.path == "/v1/fences":
                body = self._body({"grant_id", "epoch", "revocation_id", "broker_cutoff_seq", "obligations"})
                result = self.server.store.apply_fence(body["grant_id"], body["epoch"],
                    body["revocation_id"], body["broker_cutoff_seq"], body["obligations"])
                self._json(200, result)
            elif self.path == "/v1/fences/current":
                body = self._body({"challenge", "broker_id", "checks"})
                result = self.server.store.current_fence_status(
                    body["challenge"], body["broker_id"], body["checks"])
                self._json(200, result)
            else:
                self._json(404, {"error": {"code": "NOT_FOUND", "message": "Route was not found."}})
        except FenceProtocolError as exc:
            status = 409 if exc.code in {"IDEMPOTENCY_CONFLICT", "EVIDENCE_CONFLICT", "STALE_FENCE"} else 422
            self._json(status, {"error": {"code": exc.code, "message": str(exc)}})
        except (TypeError, ValueError, RecursionError, sqlite3.Error):
            self._json(400, {"error": {"code": "INVALID_REQUEST", "message": "Sink request failed validation."}})


def serve(*, database: Path, sink_id: str, key_file: Path, port: int,
          broker_id: str = DEFAULT_BROKER_ID) -> None:
    if not 0 <= port <= 65535:
        raise ValueError("Port must be between 0 and 65535.")
    key = load_key_file(key_file)
    store = RemoteFenceStore(database, sink_id, key, broker_id=broker_id)
    server = _BoundedServer(("127.0.0.1", port), _Handler, store)
    print(f"Reference sink {sink_id} listening at http://127.0.0.1:{server.server_port}/", flush=True)
    try:
        server.serve_forever(poll_interval=.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


class RemoteFenceClient:
    """Minimal no-redirect client for the local reference service."""
    def __init__(self, endpoint: str, sink_id: str, key: bytes,
                 timeout: float = 3.0, *, broker_id: str = DEFAULT_BROKER_ID):
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("Reference sink client accepts loopback HTTP only.")
        self.endpoint = endpoint.rstrip("/")
        self.sink_id = sink_id
        self.key = bytes(key)
        self.broker_id = _id(broker_id, "broker_id", 120)
        self.timeout = timeout

    def request(self, path: str, body: dict[str, Any] | None = None, *, method: str = "GET") -> dict[str, Any]:
        data = None if body is None else _canonical(body)
        request_id = "request"
        if body:
            request_id = str(body.get("operation_id", body.get("revocation_id", "request")))
        elif path.startswith("/v1/operations/"):
            request_id = unquote(path.removeprefix("/v1/operations/").removesuffix("/commit"))
        context = {"protocol_version": PROTOCOL_VERSION, "broker_id": self.broker_id,
            "sink_id": self.sink_id, "purpose": path, "request_id": request_id,
            "method": method, "path": path, "body_digest": _digest(data or b"")}
        mac = hmac.new(_subkey(self.key, b"request"), _canonical(context), hashlib.sha256).hexdigest()
        request = urllib.request.Request(self.endpoint + path, data=data, method=method, headers={
            "Authorization": "GrantFence-HMAC " + mac,
            "X-GrantFence-Protocol-Version": str(PROTOCOL_VERSION),
            "X-GrantFence-Sink-ID": self.sink_id, "X-GrantFence-Purpose": path,
            "X-GrantFence-Request-ID": request_id, "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {})})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
                return None
        opener = urllib.request.build_opener(NoRedirect)
        try:
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_BODY + 1)
                if len(raw) > MAX_BODY:
                    raise FenceProtocolError("RESPONSE_TOO_LARGE", "sink response exceeded the size limit")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise FenceProtocolError("INVALID_RESPONSE", "sink response must be a JSON object")
                return result
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read(4096))
                error = payload.get("error", {})
                raise FenceProtocolError(error.get("code", "REMOTE_ERROR"), error.get("message", "sink request failed")) from exc
            except (json.JSONDecodeError, UnicodeDecodeError) as parse_error:
                raise FenceProtocolError("REMOTE_ERROR", "sink returned an invalid error response") from parse_error


def main() -> int:
    parser = argparse.ArgumentParser(prog="grantfence-reference-sink")
    sub = parser.add_subparsers(dest="command", required=True)
    key = sub.add_parser("create-key")
    key.add_argument("--output", type=Path, required=True)
    run = sub.add_parser("serve")
    run.add_argument("--database", type=Path, required=True)
    run.add_argument("--sink-id", required=True)
    run.add_argument("--key-file", type=Path, required=True)
    run.add_argument("--port", type=int, default=8877)
    run.add_argument("--broker-id", default=DEFAULT_BROKER_ID)
    args = parser.parse_args()
    try:
        if args.command == "create-key":
            create_key_file(args.output)
            print(f"Created owner-only local key file: {args.output}")
            return 0
        serve(database=args.database, sink_id=args.sink_id, key_file=args.key_file,
              port=args.port, broker_id=args.broker_id)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
