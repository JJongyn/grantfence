"""SQLite authority registry and transactionally fenced demo sink.

The single SQLite database is the serialization point for this local reference sink. No network
I/O occurs while a transaction is open. This module deliberately makes no remote-sink claim.
"""

from __future__ import annotations

import hashlib
import concurrent.futures
import hmac
import json
import math
import secrets
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

from grantfence import __version__
from grantfence.errors import (
    AuthenticationError,
    AuthorityDenied,
    AuthorityRevoked,
    IdempotencyConflict,
    InvalidRequest,
    NotFound,
    ResourceLimit,
    ScopeDenied,
    StaleSnapshot,
)
from grantfence.mcp_config import descriptor_fingerprint, validate_schema_profile
from grantfence.profile import record_elapsed, start_timer
from grantfence.remote_fence import (RemoteFenceClient, canonical_digest,
                                     load_key_file, verify_evidence, verify_fence_ack)

MAX_GRANT_DEPTH = 16
MAX_SCOPES = 64
MAX_CONTENT_BYTES = 65_536
MAX_ARGUMENT_BYTES = 64 * 1024
MAX_ARGUMENT_DEPTH = 32
MAX_ARGUMENT_NODES = 10_000
MAX_QUEUE_DEPTH = 1_000
MAX_QUEUE_PER_GRANT = 100
SCHEMA_VERSION = 10
FENCE_GLOBAL_CONCURRENCY = 4
FENCE_PER_SINK_CONCURRENCY = 1
FENCE_DELIVERY_LEASE_SECONDS = 15.0
FENCE_RETRY_BASE_SECONDS = 0.5
FENCE_RETRY_MAX_SECONDS = 8.0
CURRENT_FENCE_MAX_AGE_SECONDS = 60.0
TOOL_ID = "demo.document.write"
REMOTE_TOOL_ID = "mock.remote.document.write"
TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"document_id": {"type": "string"}, "content": {"type": "string"}},
    "required": ["document_id", "content"],
    "additionalProperties": False,
}
REMOTE_SCHEMA = TOOL_SCHEMA

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS principals (
    principal_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('operator','agent')),
    status TEXT NOT NULL CHECK(status IN ('ACTIVE','DISABLED'))
);
CREATE TABLE IF NOT EXISTS principal_profiles (
    principal_id TEXT PRIMARY KEY REFERENCES principals(principal_id) ON DELETE CASCADE,
    display_name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id TEXT PRIMARY KEY,
    boundary TEXT NOT NULL,
    config_version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    owner_principal TEXT NOT NULL REFERENCES principals(principal_id),
    status TEXT NOT NULL CHECK(status IN ('ACTIVE','REVOKED')),
    created_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tools (
    tool_id TEXT PRIMARY KEY,
    schema_json TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    effect_class TEXT NOT NULL,
    sink_kind TEXT NOT NULL,
    route_kind TEXT NOT NULL DEFAULT 'builtin',
    route_name TEXT NOT NULL DEFAULT '',
    upstream_id TEXT NOT NULL DEFAULT '',
    route_revision INTEGER NOT NULL DEFAULT 1,
    descriptor_json TEXT NOT NULL DEFAULT '{}',
    descriptor_hash TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS grant_tool_versions (
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    tool_id TEXT NOT NULL REFERENCES tools(tool_id),
    route_revision INTEGER NOT NULL,
    descriptor_hash TEXT NOT NULL,
    PRIMARY KEY(grant_id,tool_id)
);
CREATE TABLE IF NOT EXISTS grants (
    grant_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    subject_principal TEXT NOT NULL REFERENCES principals(principal_id),
    parent_id TEXT REFERENCES grants(grant_id),
    scopes_json TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK(epoch > 0),
    parent_epoch_at_issue INTEGER,
    expires_at REAL NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('ACTIVE','REVOKED')),
    issued_seq INTEGER NOT NULL,
    revoked_seq INTEGER
);
CREATE TABLE IF NOT EXISTS credentials (
    token_digest TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    principal_id TEXT NOT NULL REFERENCES principals(principal_id),
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    grant_epoch INTEGER NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ACTIVE','REVOKED'))
);
CREATE TABLE IF NOT EXISTS operations (
    operation_id TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    grant_epoch INTEGER NOT NULL,
    tool_id TEXT NOT NULL REFERENCES tools(tool_id),
    schema_hash TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('COMMITTED','FENCED')),
    admitted_seq INTEGER NOT NULL,
    terminal_seq INTEGER,
    UNIQUE(grant_id, tool_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS effects (
    effect_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE REFERENCES operations(operation_id),
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    document_id TEXT NOT NULL,
    content TEXT NOT NULL,
    committed_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS revocations (
    revocation_id TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL UNIQUE REFERENCES grants(grant_id),
    target_epoch INTEGER NOT NULL,
    cutoff_seq INTEGER NOT NULL,
    requested_at REAL NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_dispatches (
    dispatch_id TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    grant_epoch INTEGER NOT NULL,
    tool_id TEXT NOT NULL REFERENCES tools(tool_id),
    request_digest TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('DISPATCH_RESERVED','AMBIGUOUS','EFFECT_COMMITTED')),
    reserve_seq INTEGER NOT NULL,
    evidence_id TEXT,
    route_revision INTEGER NOT NULL DEFAULT 1,
    descriptor_hash TEXT NOT NULL DEFAULT '',
    UNIQUE(grant_id, tool_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS queue_jobs (
    job_id TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    grant_epoch INTEGER NOT NULL,
    tool_id TEXT NOT NULL REFERENCES tools(tool_id),
    request_digest TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    dispatch_id TEXT UNIQUE REFERENCES remote_dispatches(dispatch_id),
    state TEXT NOT NULL CHECK(state IN ('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','TERMINAL_CONFIRMED','AMBIGUOUS','FENCED')),
    attempt INTEGER NOT NULL DEFAULT 0,
    lease_id TEXT,
    lease_generation INTEGER NOT NULL DEFAULT 0,
    lease_until REAL,
    last_error TEXT,
    route_revision INTEGER NOT NULL DEFAULT 1,
    descriptor_hash TEXT NOT NULL DEFAULT '',
    UNIQUE(grant_id,tool_id,idempotency_key)
);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL UNIQUE REFERENCES remote_dispatches(dispatch_id),
    issuer TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    observed_seq INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence_conflicts (
    conflict_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL REFERENCES remote_dispatches(dispatch_id),
    previous_evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id),
    observed_digest TEXT NOT NULL,
    source TEXT NOT NULL,
    observed_at REAL NOT NULL,
    observed_json TEXT NOT NULL,
    UNIQUE(dispatch_id,observed_digest)
);
CREATE TABLE IF NOT EXISTS receipts (
    receipt_id TEXT PRIMARY KEY,
    revocation_id TEXT NOT NULL REFERENCES revocations(revocation_id),
    revision INTEGER NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('CLOSED','PARTIAL','UNKNOWN')),
    body_json TEXT NOT NULL,
    created_seq INTEGER NOT NULL,
    UNIQUE(revocation_id, revision)
);
CREATE TABLE IF NOT EXISTS trusted_sinks (
    sink_id TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    key_file_path TEXT NOT NULL,
    credential_id TEXT NOT NULL,
    broker_id TEXT NOT NULL,
    capability TEXT NOT NULL CHECK(capability='atomic_sqlite_v1'),
    registered_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cooperative_routes (
    tool_id TEXT PRIMARY KEY REFERENCES tools(tool_id),
    sink_id TEXT NOT NULL REFERENCES trusted_sinks(sink_id),
    route_revision INTEGER NOT NULL,
    descriptor_hash TEXT NOT NULL,
    registered_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cooperative_obligations (
    job_id TEXT PRIMARY KEY REFERENCES queue_jobs(job_id),
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    sink_id TEXT NOT NULL REFERENCES trusted_sinks(sink_id),
    tool_id TEXT NOT NULL REFERENCES tools(tool_id),
    grant_epoch INTEGER NOT NULL,
    route_revision INTEGER NOT NULL,
    payload_digest TEXT NOT NULL,
    dispatch_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('ADMITTED','DISPATCH_RESERVED','IN_FLIGHT',
       'FENCE_PENDING','RESOLVED','UNKNOWN')),
    terminal_state TEXT CHECK(terminal_state IN ('COMMITTED','DENIED_FENCED')),
    terminal_json TEXT,
    created_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fence_outbox (
    outbox_id TEXT PRIMARY KEY,
    revocation_id TEXT NOT NULL REFERENCES revocations(revocation_id),
    sink_id TEXT NOT NULL REFERENCES trusted_sinks(sink_id),
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    target_epoch INTEGER NOT NULL,
    cutoff_seq INTEGER NOT NULL,
    obligations_json TEXT NOT NULL,
    obligation_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('PENDING','ACKNOWLEDGED','FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5),
    last_error TEXT,
    ack_json TEXT,
    created_seq INTEGER NOT NULL,
    UNIQUE(revocation_id,sink_id,grant_id)
);
CREATE TABLE IF NOT EXISTS fence_delivery_slots (
    slot_id INTEGER PRIMARY KEY CHECK(slot_id BETWEEN 0 AND 3),
    outbox_id TEXT NOT NULL UNIQUE REFERENCES fence_outbox(outbox_id),
    sink_id TEXT NOT NULL UNIQUE REFERENCES trusted_sinks(sink_id),
    lease_token TEXT NOT NULL UNIQUE,
    lease_until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS current_fence_verifications (
    sink_id TEXT NOT NULL REFERENCES trusted_sinks(sink_id),
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    revocation_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('VERIFIED','UNKNOWN','MISMATCH','QUARANTINED')),
    checked_at REAL NOT NULL,
    last_successful_at REAL,
    fence_generation INTEGER,
    route_manifest_digest TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    detail_code TEXT NOT NULL,
    PRIMARY KEY(sink_id,grant_id)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    previous_hash TEXT NOT NULL DEFAULT '',
    event_hash TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS grants_parent_idx ON grants(parent_id);
CREATE INDEX IF NOT EXISTS operations_grant_idx ON operations(grant_id);
CREATE INDEX IF NOT EXISTS effects_workspace_idx ON effects(workspace_id);
"""


def _id() -> str:
    return str(uuid.uuid4())


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fence_retry_delay(attempt: int) -> float:
    """Exponential delivery backoff with a fixed maximum retry interval."""
    exponent = max(0, min(20, attempt - 1))
    return min(FENCE_RETRY_BASE_SECONDS * (2 ** exponent), FENCE_RETRY_MAX_SECONDS)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _ensure_columns(db: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns.items():
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _event(tx: sqlite3.Connection, kind: str, subject_id: str, payload: dict[str, Any]) -> int:
    prior = tx.execute("SELECT event_hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    previous_hash = prior[0] if prior else "0" * 64
    event_id, created_at, payload_json = _id(), time.time(), _json(payload)
    encoded = _json({"seq": tx.execute("SELECT coalesce(max(seq),0)+1 FROM events").fetchone()[0],
                     "event_id": event_id, "kind": kind, "subject_id": subject_id,
                     "payload_json": payload_json, "created_at": created_at,
                     "previous_hash": previous_hash})
    event_hash = _digest(encoded)
    cursor = tx.execute(
        "INSERT INTO events(event_id,kind,subject_id,payload_json,created_at,previous_hash,event_hash) "
        "VALUES(?,?,?,?,?,?,?)",
        (event_id, kind, subject_id, payload_json, created_at, previous_hash, event_hash),
    )
    return int(cursor.lastrowid)


def _validate_schema(schema: dict[str, Any], value: Any) -> None:
    """Small bounded JSON-schema subset: object, required, properties, primitive types."""
    if not isinstance(value, dict) or schema.get("type") != "object":
        raise InvalidRequest("Arguments must be a JSON object.")
    required = schema.get("required", [])
    props = schema.get("properties", {})
    if any(key not in value for key in required):
        raise InvalidRequest("A required argument is missing.")
    if schema.get("additionalProperties") is False and set(value) - set(props):
        raise InvalidRequest("An unregistered argument was supplied.")
    for key, item in value.items():
        expected = props.get(key, {}).get("type")
        valid = {
            "string": lambda x: isinstance(x, str),
            "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
            "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
            "boolean": lambda x: isinstance(x, bool),
            "object": lambda x: isinstance(x, dict),
            "array": lambda x: isinstance(x, list),
        }.get(expected)
        if valid is None or not valid(item):
            raise InvalidRequest(f"Argument {key!r} has an invalid type.")


def _validate_mcp_arguments(schema: dict[str, Any], value: Any) -> None:
    if not isinstance(value, dict):
        raise InvalidRequest("Tool arguments must be a JSON object.")
    try:
        encoded = _json(value).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise InvalidRequest("Tool arguments are not bounded JSON data.") from exc
    if len(encoded) > MAX_ARGUMENT_BYTES:
        raise InvalidRequest("Tool arguments exceed the 64 KiB limit.")
    nodes = 0

    def bound(item: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if depth > MAX_ARGUMENT_DEPTH or nodes > MAX_ARGUMENT_NODES:
            raise InvalidRequest("Tool arguments exceed the nesting or value-count limit.")
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise InvalidRequest("Tool argument object keys must be strings.")
                bound(child, depth + 1)
        elif isinstance(item, list):
            for child in item:
                bound(child, depth + 1)
        elif isinstance(item, float) and not math.isfinite(item):
            raise InvalidRequest("Tool arguments contain a non-finite number.")
        elif not isinstance(item, (str, int, float, bool, type(None))):
            raise InvalidRequest("Tool arguments contain a non-JSON value.")

    bound(value, 0)
    try:
        from jsonschema import Draft202012Validator
        if not Draft202012Validator(schema).is_valid(value):
            raise InvalidRequest("Tool arguments do not match the approved route schema.")
    except ImportError as exc:  # pragma: no cover - MCP routes require the optional MCP extra
        raise InvalidRequest("MCP JSON schema validation requires the optional MCP extra.") from exc


class AuthorityStore:
    """One-process SQLite store. Every state-changing method uses `BEGIN IMMEDIATE`."""

    def __init__(self, path: str | Path, operator_token: str, *, timeout_seconds: float = 2.0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.timeout_seconds = timeout_seconds
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)
            event_columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
            for name in ("previous_hash", "event_hash"):
                if name not in event_columns:
                    db.execute(f"ALTER TABLE events ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            if db.execute("SELECT 1 FROM events WHERE event_hash='' LIMIT 1").fetchone():
                previous = "0" * 64
                rows = db.execute("SELECT * FROM events ORDER BY seq").fetchall()
                for row in rows:
                    encoded = _json({"seq": row["seq"], "event_id": row["event_id"],
                        "kind": row["kind"], "subject_id": row["subject_id"],
                        "payload_json": row["payload_json"], "created_at": row["created_at"],
                        "previous_hash": previous})
                    digest = _digest(encoded)
                    db.execute("UPDATE events SET previous_hash=?,event_hash=? WHERE seq=?",
                               (previous, digest, row["seq"]))
                    previous = digest
            # Backfill operator supplied labels from the immutable enrollment event history.
            # Names are display metadata only and never participate in authority decisions.
            for row in db.execute(
                "SELECT p.principal_id,e.payload_json FROM principals p "
                "JOIN events e ON e.subject_id=p.principal_id AND e.kind='PRINCIPAL_ENROLLED' "
                "WHERE p.kind='agent' AND NOT EXISTS "
                "(SELECT 1 FROM principal_profiles pp WHERE pp.principal_id=p.principal_id) "
                "ORDER BY e.seq DESC"
            ).fetchall():
                try:
                    payload = json.loads(row["payload_json"])
                    display_name = (payload.get("display_name", payload.get("label", ""))
                                    if isinstance(payload, dict) else "")
                    if not isinstance(display_name, str):
                        display_name = ""
                except json.JSONDecodeError:
                    display_name = ""
                db.execute("INSERT OR IGNORE INTO principal_profiles "
                           "(principal_id,display_name,description,updated_at) VALUES(?,?,?,?)",
                           (row["principal_id"], display_name[:100], "", time.time()))
            db.executescript("""
                CREATE TRIGGER IF NOT EXISTS events_no_update
                BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'event rows are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete
                BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'event rows are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS receipts_no_update
                BEFORE UPDATE ON receipts BEGIN SELECT RAISE(ABORT,'receipt revisions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS receipts_no_delete
                BEFORE DELETE ON receipts BEGIN SELECT RAISE(ABORT,'receipt revisions are immutable'); END;
            """)
            _ensure_columns(db, "tools", {
                "route_kind": "TEXT NOT NULL DEFAULT 'builtin'",
                "route_name": "TEXT NOT NULL DEFAULT ''",
                "upstream_id": "TEXT NOT NULL DEFAULT ''",
                "route_revision": "INTEGER NOT NULL DEFAULT 1",
                "descriptor_json": "TEXT NOT NULL DEFAULT '{}'",
                "descriptor_hash": "TEXT NOT NULL DEFAULT ''",
            })
            _ensure_columns(db, "remote_dispatches", {
                "arguments_json": "TEXT NOT NULL DEFAULT '{}'",
                "route_revision": "INTEGER NOT NULL DEFAULT 1",
                "descriptor_hash": "TEXT NOT NULL DEFAULT ''",
            })
            _ensure_columns(db, "queue_jobs", {
                "route_revision": "INTEGER NOT NULL DEFAULT 1",
                "descriptor_hash": "TEXT NOT NULL DEFAULT ''",
            })
            _ensure_columns(db, "fence_outbox", {
                "next_attempt_at": "REAL NOT NULL DEFAULT 0",
                "route_manifest_json": "TEXT NOT NULL DEFAULT '[]'",
                "route_manifest_digest": "TEXT NOT NULL DEFAULT ''",
            })
            for outbox in db.execute("SELECT outbox_id,grant_id,sink_id FROM fence_outbox "
                                     "WHERE route_manifest_digest='' ").fetchall():
                grant_scope = db.execute("SELECT scopes_json FROM grants WHERE grant_id=?",
                                         (outbox["grant_id"],)).fetchone()
                scoped_tools = json.loads(grant_scope["scopes_json"]) if grant_scope else []
                manifest = []
                if scoped_tools:
                    marks = ",".join("?" for _ in scoped_tools)
                    manifest = [dict(row) for row in db.execute(
                        f"SELECT r.tool_id,r.sink_id,r.route_revision,r.descriptor_hash "
                        f"FROM cooperative_routes r WHERE r.sink_id=? AND r.tool_id IN ({marks}) "
                        "ORDER BY r.tool_id", (outbox["sink_id"], *scoped_tools))]
                manifest_json = _json(manifest)
                manifest_digest = canonical_digest(manifest)
                db.execute("UPDATE fence_outbox SET route_manifest_json=?,route_manifest_digest=? "
                    "WHERE outbox_id=?", (manifest_json, manifest_digest, outbox["outbox_id"]))
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            db.execute(f"PRAGMA busy_timeout = {max(1, int(timeout_seconds * 1000))}")
            version_row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if version_row is not None and int(version_row["value"]) > SCHEMA_VERSION:
                raise sqlite3.DatabaseError("Database schema is newer than this GrantFence build.")
            existing = db.execute("SELECT value FROM meta WHERE key='operator_digest'").fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO meta(key,value) VALUES('operator_digest',?)", (_digest(operator_token),)
                )
            elif not hmac.compare_digest(existing[0], _digest(operator_token)):
                raise AuthenticationError("Operator token does not match this state directory.")
            broker_id_row = db.execute("SELECT value FROM meta WHERE key='broker_id'").fetchone()
            if broker_id_row is None:
                self.broker_id = _id()
                db.execute("INSERT INTO meta(key,value) VALUES('broker_id',?)", (self.broker_id,))
            else:
                self.broker_id = broker_id_row[0]
            db.execute("INSERT OR IGNORE INTO principals VALUES('operator','operator','ACTIVE')")
            db.execute("INSERT OR IGNORE INTO workspaces VALUES('local','single-user local boundary',1)")
            db.execute(
                "INSERT OR IGNORE INTO tools(tool_id,schema_json,schema_hash,effect_class,sink_kind) "
                "VALUES(?,?,?,?,?)",
                (TOOL_ID, _json(TOOL_SCHEMA), _digest(_json(TOOL_SCHEMA)), "write", "sqlite_transactional"),
            )
            db.execute(
                "INSERT OR IGNORE INTO tools(tool_id,schema_json,schema_hash,effect_class,sink_kind) "
                "VALUES(?,?,?,?,?)",
                (REMOTE_TOOL_ID, _json(REMOTE_SCHEMA), _digest(_json(REMOTE_SCHEMA)), "write", "mock_noncooperative"),
            )
            for grant_row in db.execute("SELECT grant_id,scopes_json FROM grants").fetchall():
                for tool_id in json.loads(grant_row["scopes_json"]):
                    tool_row = db.execute("SELECT route_revision,descriptor_hash FROM tools WHERE tool_id=?",
                                          (tool_id,)).fetchone()
                    if tool_row:
                        db.execute("INSERT OR IGNORE INTO grant_tool_versions VALUES(?,?,?,?)",
                                   (grant_row["grant_id"], tool_id, tool_row["route_revision"],
                                    tool_row["descriptor_hash"]))
            db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
                (str(SCHEMA_VERSION),),
            )
        self.remote_path = self.path.with_name(self.path.name + ".mock-remote")
        remote = self._connect_remote()
        remote.execute("""
            CREATE TABLE IF NOT EXISTS remote_effects (
                effect_id TEXT PRIMARY KEY,
                dispatch_id TEXT NOT NULL UNIQUE,
                document_id TEXT NOT NULL,
                content TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
        """)
        remote.close()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=self.timeout_seconds, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(f"PRAGMA busy_timeout = {max(1, int(self.timeout_seconds * 1000))}")
        db.execute("PRAGMA synchronous = FULL")
        return db

    def _connect_remote(self) -> sqlite3.Connection:
        remote = sqlite3.connect(self.remote_path, timeout=self.timeout_seconds, isolation_level=None)
        remote.row_factory = sqlite3.Row
        remote.execute(f"PRAGMA busy_timeout = {max(1, int(self.timeout_seconds * 1000))}")
        return remote

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        started_ns = start_timer()
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
            record_elapsed("sqlite_transaction", started_ns)

    def _operator(self, tx: sqlite3.Connection, presented: str) -> None:
        row = tx.execute("SELECT value FROM meta WHERE key='operator_digest'").fetchone()
        if row is None or not hmac.compare_digest(row[0], _digest(presented)):
            raise AuthenticationError("Operator authentication failed.")

    def enroll_agent(self, operator_token: str, label: str | None = None,
                     description: str = "") -> str:
        if label is None:
            label = ""
        if not isinstance(label, str) or len(label) > 100:
            raise InvalidRequest("Agent display name must contain at most 100 characters.")
        if not isinstance(description, str) or len(description) > 500:
            raise InvalidRequest("Agent description must contain at most 500 characters.")
        principal_id = _id()
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            tx.execute("INSERT INTO principals VALUES(?, 'agent', 'ACTIVE')", (principal_id,))
            tx.execute("INSERT INTO principal_profiles VALUES(?,?,?,?)",
                       (principal_id, label.strip(), description.strip(), time.time()))
            _event(tx, "PRINCIPAL_ENROLLED", principal_id,
                   {"display_name": label.strip(), "description": description.strip()})
        return principal_id

    def create_run(
        self, operator_token: str, subject_principal: str, scopes: list[str], expires_at: float
    ) -> dict[str, str]:
        self._check_scopes(scopes)
        if not isinstance(subject_principal, str):
            raise NotFound("Enrolled agent was not found.")
        now = time.time()
        if expires_at <= now or expires_at > now + 30 * 24 * 60 * 60:
            raise InvalidRequest("Grant expiry must be in the future and within 30 days.")
        run_id, grant_id, token = _id(), _id(), secrets.token_urlsafe(32)
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            registered = {
                row["tool_id"] for row in tx.execute("SELECT tool_id FROM tools").fetchall()
            }
            if not set(scopes).issubset(registered):
                raise ScopeDenied("Every grant scope must name a registered tool.")
            principal = tx.execute(
                "SELECT status,kind FROM principals WHERE principal_id=?", (subject_principal,)
            ).fetchone()
            if principal is None or principal["kind"] != "agent" or principal["status"] != "ACTIVE":
                raise NotFound("Enrolled agent was not found.")
            created = _event(tx, "RUN_CREATED", run_id, {"owner": subject_principal})
            tx.execute(
                "INSERT INTO runs VALUES(?, 'local', ?, 'ACTIVE', ?)",
                (run_id, subject_principal, created),
            )
            issued = _event(tx, "GRANT_ISSUED", grant_id, {"run_id": run_id, "scopes": sorted(scopes)})
            tx.execute(
                "INSERT INTO grants VALUES(?,?,?,?,NULL,?,1,NULL,?,'ACTIVE',?,NULL)",
                (grant_id, run_id, "local", subject_principal, _json(sorted(set(scopes))), expires_at, issued),
            )
            self._snapshot_tool_versions(tx, grant_id, sorted(set(scopes)))
            self._add_credential(tx, grant_id, subject_principal, 1, expires_at, token)
        return {"run_id": run_id, "grant_id": grant_id, "agent_token": token}

    def delegate(
        self,
        parent_token: str,
        subject_principal: str,
        scopes: list[str],
        expires_at: float,
    ) -> dict[str, str]:
        self._check_scopes(scopes)
        if not isinstance(subject_principal, str):
            raise NotFound("Enrolled agent was not found.")
        child_id, token = _id(), secrets.token_urlsafe(32)
        with self.transaction() as tx:
            parent = self._validate_authority(tx, parent_token, TOOL_ID, now=time.time(), allow_other_scope=True)
            subject = tx.execute(
                "SELECT status,kind FROM principals WHERE principal_id=?", (subject_principal,)
            ).fetchone()
            if subject is None or subject["kind"] != "agent" or subject["status"] != "ACTIVE":
                raise NotFound("Enrolled agent was not found.")
            parent_scopes = set(json.loads(parent["scopes_json"]))
            if not set(scopes).issubset(parent_scopes):
                raise ScopeDenied("Child scopes must be a subset of the parent grant.")
            if expires_at <= time.time() or expires_at > parent["expires_at"]:
                raise InvalidRequest("Child expiry must be in the future and no later than its parent.")
            depth = 1
            current = parent
            seen = {parent["grant_id"]}
            while current["parent_id"] is not None:
                if current["parent_id"] in seen or depth >= MAX_GRANT_DEPTH:
                    raise AuthorityDenied("Grant lineage is invalid or too deep.")
                seen.add(current["parent_id"])
                current = tx.execute(
                    "SELECT * FROM grants WHERE grant_id=?", (current["parent_id"],)
                ).fetchone()
                if current is None:
                    raise AuthorityDenied("Grant lineage is incomplete.")
                depth += 1
            issued = _event(tx, "GRANT_DELEGATED", child_id, {"parent_id": parent["grant_id"]})
            tx.execute(
                "INSERT INTO grants VALUES(?,?,?,?,?,?,?,?,?,'ACTIVE',?,NULL)",
                (
                    child_id, parent["run_id"], parent["workspace_id"], subject_principal,
                    parent["grant_id"], _json(sorted(set(scopes))), 1, parent["epoch"], expires_at, issued,
                ),
            )
            self._snapshot_tool_versions(tx, child_id, sorted(set(scopes)), parent_id=parent["grant_id"])
            self._add_credential(tx, child_id, subject_principal, 1, expires_at, token)
        return {"grant_id": child_id, "agent_token": token}

    @staticmethod
    def _snapshot_tool_versions(tx: sqlite3.Connection, grant_id: str, scopes: list[str],
                                *, parent_id: str | None = None) -> None:
        for tool_id in scopes:
            if parent_id:
                version = tx.execute(
                    "SELECT route_revision,descriptor_hash FROM grant_tool_versions "
                    "WHERE grant_id=? AND tool_id=?", (parent_id, tool_id)
                ).fetchone()
            else:
                version = tx.execute(
                    "SELECT route_revision,descriptor_hash FROM tools WHERE tool_id=?", (tool_id,)
                ).fetchone()
            if version is None:
                raise ScopeDenied("A grant scope is not registered at its approved route revision.")
            tx.execute("INSERT INTO grant_tool_versions VALUES(?,?,?,?)",
                       (grant_id, tool_id, version["route_revision"], version["descriptor_hash"]))

    def _add_credential(
        self, tx: sqlite3.Connection, grant_id: str, principal: str, epoch: int, expires: float, token: str
    ) -> None:
        grant = tx.execute("SELECT workspace_id FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        tx.execute(
            "INSERT INTO credentials VALUES(?,?,?,?,?,?,'ACTIVE')",
            (_digest(token), grant_id, principal, grant["workspace_id"], epoch, expires),
        )

    @staticmethod
    def _check_scopes(scopes: list[str]) -> None:
        if not scopes or len(scopes) > MAX_SCOPES:
            raise InvalidRequest("A grant must contain between 1 and 64 exact tool scopes.")
        if any(not isinstance(scope, str) or not scope or "*" in scope or len(scope) > 200 for scope in scopes):
            raise InvalidRequest("Scopes must be non-empty exact registered tool IDs.")

    def register_trusted_sink(self, operator_token: str, sink_id: str, endpoint: str,
                              key_file: str | Path, credential_id: str,
                              capability: str = "atomic_sqlite_v1") -> dict[str, Any]:
        """Register one operator-selected loopback sink; credential bytes never enter SQLite."""
        if (not isinstance(sink_id, str) or not sink_id or len(sink_id) > 120
                or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-" for c in sink_id)):
            raise InvalidRequest("Sink identity is invalid.")
        if not isinstance(endpoint, str):
            raise InvalidRequest("Sink endpoint must be a loopback origin.")
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment):
            raise InvalidRequest("Only an explicit local 127.0.0.1 HTTP origin is supported.")
        key_path = Path(key_file)
        if not key_path.is_absolute():
            raise InvalidRequest("Sink credential file path must be absolute.")
        try:
            load_key_file(key_path)
        except (OSError, ValueError) as exc:
            raise InvalidRequest("Sink credential file must be an owner-only 256-bit key file.") from exc
        if (not isinstance(credential_id, str) or not credential_id or len(credential_id) > 120
                or any(c in credential_id for c in "\r\n\x00")):
            raise InvalidRequest("Credential identifier is invalid.")
        if capability != "atomic_sqlite_v1":
            raise InvalidRequest("Unsupported cooperative sink capability.")
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            prior = tx.execute("SELECT * FROM trusted_sinks WHERE sink_id=?", (sink_id,)).fetchone()
            values = (endpoint.rstrip("/"), str(key_path), credential_id, self.broker_id, capability)
            if prior:
                current = tuple(prior[key] for key in
                                ("endpoint", "key_file_path", "credential_id", "broker_id", "capability"))
                if current != values:
                    raise IdempotencyConflict("Trusted sink identity is immutable once registered.")
                return {"sink_id": sink_id, "endpoint": prior["endpoint"],
                        "credential_id": prior["credential_id"], "capability": prior["capability"],
                        "duplicate": True}
            seq = _event(tx, "COOPERATIVE_SINK_REGISTERED", sink_id,
                         {"endpoint": values[0], "credential_id": credential_id,
                          "capability": capability, "broker_id": self.broker_id})
            tx.execute("INSERT INTO trusted_sinks VALUES(?,?,?,?,?,?,?)",
                       (sink_id, *values, seq))
            return {"sink_id": sink_id, "endpoint": values[0],
                    "credential_id": credential_id, "capability": capability,
                    "duplicate": False}

    def bind_cooperative_route(self, operator_token: str, tool_id: str,
                               sink_id: str) -> dict[str, Any]:
        """Explicitly bind a registered MCP route to an operator-trusted cooperative sink."""
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            tool = tx.execute("SELECT * FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
            sink = tx.execute("SELECT sink_id FROM trusted_sinks WHERE sink_id=?", (sink_id,)).fetchone()
            if tool is None or tool["route_kind"] != "mcp":
                raise NotFound("Only a registered MCP route can bind to a cooperative sink.")
            if sink is None:
                raise NotFound("Trusted sink is not registered.")
            active_work = tx.execute(
                "SELECT count(*) FROM cooperative_obligations WHERE tool_id=? "
                "AND state!='RESOLVED'", (tool_id,)
            ).fetchone()[0]
            if active_work:
                raise IdempotencyConflict("Route-to-sink binding cannot change while obligations are unresolved.")
            prior = tx.execute("SELECT * FROM cooperative_routes WHERE tool_id=?", (tool_id,)).fetchone()
            if prior:
                pending_fences = tx.execute(
                    "SELECT count(*) FROM fence_outbox WHERE sink_id=? AND state!='ACKNOWLEDGED'",
                    (prior["sink_id"],)).fetchone()[0]
                if pending_fences:
                    raise IdempotencyConflict("Route-to-sink binding cannot change while its fence outbox is unresolved.")
            if prior and prior["sink_id"] == sink_id and prior["route_revision"] == tool["route_revision"]:
                return {"tool_id": tool_id, "sink_id": sink_id,
                        "route_revision": tool["route_revision"], "duplicate": True}
            seq = _event(tx, "COOPERATIVE_ROUTE_BOUND", tool_id,
                         {"sink_id": sink_id, "route_revision": tool["route_revision"],
                          "descriptor_hash": tool["descriptor_hash"]})
            tx.execute("INSERT INTO cooperative_routes VALUES(?,?,?,?,?) ON CONFLICT(tool_id) DO UPDATE SET "
                       "sink_id=excluded.sink_id,route_revision=excluded.route_revision,"
                       "descriptor_hash=excluded.descriptor_hash,registered_seq=excluded.registered_seq",
                       (tool_id, sink_id, tool["route_revision"], tool["descriptor_hash"], seq))
            return {"tool_id": tool_id, "sink_id": sink_id,
                    "route_revision": tool["route_revision"], "duplicate": False}

    def trusted_sink_registry(self, operator_token: str) -> list[dict[str, Any]]:
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            return [{"sink_id": row["sink_id"], "endpoint": row["endpoint"],
                     "credential_id": row["credential_id"], "broker_id": row["broker_id"],
                     "capability": row["capability"], "registered_seq": row["registered_seq"]}
                    for row in tx.execute("SELECT * FROM trusted_sinks ORDER BY sink_id")]

    def register_mcp_tool(self, operator_token: str, tool_id: str, upstream_id: str,
                          effect_class: str, descriptor: dict[str, Any]) -> dict[str, Any]:
        """Explicitly approve/update one discovered MCP descriptor under operator authority."""
        if (not isinstance(tool_id, str) or not tool_id or len(tool_id) > 200 or "*" in tool_id or
                not isinstance(upstream_id, str) or not upstream_id or len(upstream_id) > 200 or
                effect_class not in {"read", "write"}):
            raise InvalidRequest("MCP route identity or effect class is invalid.")
        if not isinstance(descriptor, dict) or not isinstance(descriptor.get("name"), str):
            raise InvalidRequest("MCP tool descriptor is invalid.")
        schema = descriptor.get("inputSchema")
        try:
            validate_schema_profile(schema)
            descriptor_json = _json(descriptor)
            if len(descriptor_json.encode("utf-8")) > 64 * 1024:
                raise ValueError("descriptor too large")
        except (ValueError, TypeError, RecursionError) as exc:
            raise InvalidRequest("MCP tool descriptor or supported schema profile is invalid.") from exc
        schema_json = _json(schema)
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            existing = tx.execute("SELECT * FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
            if existing and existing["route_kind"] != "mcp":
                raise IdempotencyConflict("Built-in route IDs cannot be replaced by MCP registrations.")
            if existing:
                same = (existing["upstream_id"] == upstream_id and
                        existing["route_name"] == descriptor["name"] and
                        existing["schema_json"] == schema_json and
                        existing["descriptor_json"] == descriptor_json and
                        existing["effect_class"] == effect_class)
                if same:
                    return self._mcp_tool_row(existing)
                binding = tx.execute("SELECT sink_id FROM cooperative_routes WHERE tool_id=?",
                                     (tool_id,)).fetchone()
                if binding:
                    unresolved = tx.execute(
                        "SELECT count(*) FROM cooperative_obligations WHERE tool_id=? AND state!='RESOLVED'",
                        (tool_id,)).fetchone()[0]
                    pending_fences = tx.execute(
                        "SELECT count(*) FROM fence_outbox WHERE sink_id=? AND state!='ACKNOWLEDGED'",
                        (binding["sink_id"],)).fetchone()[0]
                    if unresolved or pending_fences:
                        raise IdempotencyConflict(
                            "MCP route cannot change while cooperative obligations or fences are unresolved.")
                revision = existing["route_revision"] + 1
                descriptor_hash = descriptor_fingerprint(tool_id, upstream_id, revision, descriptor)
                _event(tx, "MCP_ROUTE_REAPPROVED", tool_id,
                       {"upstream_id": upstream_id, "route_revision": revision,
                        "descriptor_hash": descriptor_hash})
                tx.execute("UPDATE tools SET schema_json=?,schema_hash=?,effect_class=?,sink_kind=?,"
                           "route_kind='mcp',route_name=?,upstream_id=?,route_revision=?,"
                           "descriptor_json=?,descriptor_hash=? WHERE tool_id=?",
                           (schema_json, _digest(schema_json), effect_class, "mcp_dispatch",
                            descriptor["name"], upstream_id, revision, descriptor_json,
                            descriptor_hash, tool_id))
            else:
                revision = 1
                descriptor_hash = descriptor_fingerprint(tool_id, upstream_id, revision, descriptor)
                _event(tx, "MCP_ROUTE_REGISTERED", tool_id,
                       {"upstream_id": upstream_id, "route_revision": revision,
                        "descriptor_hash": descriptor_hash})
                tx.execute("INSERT INTO tools(tool_id,schema_json,schema_hash,effect_class,sink_kind,"
                           "route_kind,route_name,upstream_id,route_revision,descriptor_json,descriptor_hash) "
                           "VALUES(?,?,?,?,?,'mcp',?,?,1,?,?)",
                           (tool_id, schema_json, _digest(schema_json), effect_class, "mcp_dispatch",
                            descriptor["name"], upstream_id, descriptor_json, descriptor_hash))
            row = tx.execute("SELECT * FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
            return self._mcp_tool_row(row)

    @staticmethod
    def _mcp_tool_row(row: sqlite3.Row) -> dict[str, Any]:
        return {"tool_id": row["tool_id"], "upstream_id": row["upstream_id"],
                "name": row["route_name"], "effect": row["effect_class"],
                "coverage": "dispatch_only",
                "route_revision": row["route_revision"], "descriptor_hash": row["descriptor_hash"],
                "descriptor": json.loads(row["descriptor_json"])}

    def mcp_tool_registry(self, operator_token: str) -> list[dict[str, Any]]:
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            rows = tx.execute("SELECT * FROM tools WHERE route_kind='mcp' ORDER BY tool_id").fetchall()
            return [self._mcp_tool_row(row) for row in rows]

    def agent_mcp_tools(self, agent_token: str) -> list[dict[str, Any]]:
        """Return only the current, revision-bound MCP routes in this grant's exact scopes."""
        with self.transaction() as tx:
            grant = self._validate_authority(tx, agent_token, TOOL_ID, now=time.time(),
                                             allow_other_scope=True)
            result: list[dict[str, Any]] = []
            for tool_id in json.loads(grant["scopes_json"]):
                row = tx.execute("SELECT * FROM tools WHERE tool_id=? AND route_kind='mcp'",
                                 (tool_id,)).fetchone()
                if row is None:
                    continue
                try:
                    self._validate_authority(tx, agent_token, tool_id, now=time.time())
                except ScopeDenied:
                    continue
                result.append(self._mcp_tool_row(row))
                binding = tx.execute("SELECT sink_id,route_revision,descriptor_hash FROM cooperative_routes "
                                     "WHERE tool_id=?", (tool_id,)).fetchone()
                if (binding is not None and binding["route_revision"] == row["route_revision"]
                        and binding["descriptor_hash"] == row["descriptor_hash"]):
                    result[-1]["cooperative_sink_id"] = binding["sink_id"]
            return result

    def agent_identity(self, agent_token: str) -> dict[str, Any]:
        """Return the active identity bound to an Agent capability, without returning the token."""
        with self.transaction() as tx:
            grant = self._validate_authority(tx, agent_token, TOOL_ID, now=time.time(),
                                             allow_other_scope=True)
            return {
                "grant_id": grant["grant_id"],
                "principal_id": grant["subject_principal"],
                "epoch": grant["epoch"],
                "expires_at": grant["expires_at"],
                "state": grant["state"],
            }

    def _validate_authority(
        self,
        tx: sqlite3.Connection,
        token: str,
        tool_id: str,
        *,
        now: float,
        allow_other_scope: bool = False,
    ) -> sqlite3.Row:
        if not isinstance(token, str) or len(token) > 200:
            raise AuthorityDenied("Agent capability is missing or malformed.")
        credential = tx.execute("SELECT * FROM credentials WHERE token_digest=?", (_digest(token),)).fetchone()
        if credential is None:
            raise AuthorityDenied("Agent capability is invalid or expired.")
        if credential["status"] != "ACTIVE":
            raise AuthorityRevoked("Agent capability has been revoked.")
        if credential["expires_at"] <= now:
            raise AuthorityDenied("Agent capability is invalid or expired.")
        grant = tx.execute("SELECT * FROM grants WHERE grant_id=?", (credential["grant_id"],)).fetchone()
        if grant is None:
            raise AuthorityDenied("Grant does not exist.")
        if grant["epoch"] != credential["grant_epoch"]:
            raise AuthorityRevoked("Credential epoch is stale.")
        if grant["state"] != "ACTIVE":
            raise AuthorityRevoked("Grant has been revoked.")
        if grant["expires_at"] <= now or credential["workspace_id"] != grant["workspace_id"]:
            raise AuthorityDenied("Grant is expired or workspace binding is invalid.")
        if credential["principal_id"] != grant["subject_principal"]:
            raise AuthorityDenied("Credential principal does not match grant subject.")
        run = tx.execute("SELECT * FROM runs WHERE run_id=?", (grant["run_id"],)).fetchone()
        if run is None or run["status"] != "ACTIVE" or run["workspace_id"] != grant["workspace_id"]:
            raise AuthorityRevoked("Run is no longer active.")
        principal = tx.execute(
            "SELECT status FROM principals WHERE principal_id=?", (grant["subject_principal"],)
        ).fetchone()
        if principal is None or principal["status"] != "ACTIVE":
            raise AuthorityDenied("Agent principal is not active.")
        tool = tx.execute("SELECT * FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
        if tool is None:
            raise ScopeDenied("Tool is not registered.")
        schema_valid = _digest(tool["schema_json"]) == tool["schema_hash"]
        if tool["route_kind"] == "builtin":
            expected_schema = TOOL_SCHEMA if tool_id == TOOL_ID else REMOTE_SCHEMA if tool_id == REMOTE_TOOL_ID else None
            schema_valid = (expected_schema is not None and tool["schema_hash"] == _digest(_json(expected_schema))
                            and schema_valid)
        elif tool["route_kind"] == "mcp":
            try:
                descriptor = json.loads(tool["descriptor_json"])
                schema_valid = (schema_valid and descriptor.get("inputSchema") == json.loads(tool["schema_json"])
                                and descriptor.get("name") == tool["route_name"]
                                and bool(tool["upstream_id"])
                                and hmac.compare_digest(
                                    descriptor_fingerprint(tool_id, tool["upstream_id"],
                                                           tool["route_revision"], descriptor),
                                    tool["descriptor_hash"]))
            except (TypeError, ValueError, json.JSONDecodeError):
                schema_valid = False
        else:
            schema_valid = False
        if not schema_valid:
            raise AuthorityDenied("Registered tool schema changed or is inconsistent.")
        if not allow_other_scope and tool_id not in json.loads(grant["scopes_json"]):
            raise ScopeDenied("Grant does not include this exact tool scope.")
        if tool_id in json.loads(grant["scopes_json"]):
            version = tx.execute(
                "SELECT route_revision,descriptor_hash FROM grant_tool_versions "
                "WHERE grant_id=? AND tool_id=?", (grant["grant_id"], tool_id)
            ).fetchone()
            if (version is None or version["route_revision"] != tool["route_revision"] or
                    version["descriptor_hash"] != tool["descriptor_hash"]):
                raise ScopeDenied("Grant is bound to a stale tool registration revision.")
        current = grant
        seen: set[str] = set()
        depth = 0
        while current["parent_id"] is not None:
            depth += 1
            if depth > MAX_GRANT_DEPTH or current["grant_id"] in seen:
                raise AuthorityDenied("Grant lineage contains a cycle or exceeds its depth limit.")
            seen.add(current["grant_id"])
            parent = tx.execute("SELECT * FROM grants WHERE grant_id=?", (current["parent_id"],)).fetchone()
            if parent is None or parent["state"] != "ACTIVE" or parent["expires_at"] <= now:
                raise AuthorityRevoked("An ancestor grant is no longer active.")
            if parent["epoch"] != current["parent_epoch_at_issue"]:
                raise AuthorityRevoked("An ancestor grant epoch changed.")
            if current["run_id"] != parent["run_id"] or current["workspace_id"] != parent["workspace_id"]:
                raise AuthorityDenied("Grant lineage crosses a run or workspace boundary.")
            if not set(json.loads(current["scopes_json"])).issubset(json.loads(parent["scopes_json"])):
                raise AuthorityDenied("Grant lineage widens scope.")
            if current["expires_at"] > parent["expires_at"]:
                raise AuthorityDenied("Grant lineage widens expiry.")
            current = parent
        root = current
        if root["parent_id"] is not None or root["run_id"] != grant["run_id"]:
            raise AuthorityDenied("Grant lineage has an invalid root.")
        return grant

    def perform(self, agent_token: str, tool_id: str, arguments: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 200:
            raise InvalidRequest("A bounded idempotency key is required.")
        if not isinstance(tool_id, str):
            raise InvalidRequest("tool_id must be a string.")
        if tool_id != TOOL_ID:
            raise ScopeDenied("Tool is not registered.")
        _validate_schema(TOOL_SCHEMA, arguments)
        document_id, content = arguments["document_id"], arguments["content"]
        if not document_id or len(document_id) > 200 or len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise InvalidRequest("Document ID or content exceeds its bound.")
        canonical = _json({"tool_id": tool_id, "arguments": arguments})
        request_digest = _digest(canonical)
        with self.transaction() as tx:
            grant = self._validate_authority(tx, agent_token, tool_id, now=time.time())
            prior = tx.execute(
                "SELECT * FROM operations WHERE grant_id=? AND tool_id=? AND idempotency_key=?",
                (grant["grant_id"], tool_id, idempotency_key),
            ).fetchone()
            if prior:
                if prior["request_digest"] != request_digest:
                    raise IdempotencyConflict("Idempotency key was reused with different arguments.")
                effect = tx.execute(
                    "SELECT * FROM effects WHERE operation_id=?", (prior["operation_id"],)
                ).fetchone()
                return {"operation_id": prior["operation_id"], "state": prior["state"], "effect": dict(effect)}
            admitted = _event(tx, "OPERATION_ADMITTED", grant["grant_id"], {"tool_id": tool_id})
            operation_id = _id()
            tx.execute(
                "INSERT INTO operations VALUES(?,?,?,?,?,?,?,'COMMITTED',?,NULL)",
                (
                    operation_id, grant["grant_id"], grant["epoch"], tool_id,
                    _digest(_json(TOOL_SCHEMA)), request_digest, idempotency_key, admitted,
                ),
            )
            # Shared transaction is the local sink's commit fence. Revocation cannot interleave.
            self._validate_authority(tx, agent_token, tool_id, now=time.time())
            effect_id = _id()
            committed = _event(tx, "EFFECT_COMMITTED", operation_id, {"grant_id": grant["grant_id"]})
            tx.execute(
                "INSERT INTO effects VALUES(?,?,?,?,?,?)",
                (effect_id, operation_id, grant["workspace_id"], document_id, content, committed),
            )
            tx.execute("UPDATE operations SET terminal_seq=? WHERE operation_id=?", (committed, operation_id))
            return {
                "operation_id": operation_id,
                "state": "COMMITTED",
                "effect": {
                    "effect_id": effect_id,
                    "operation_id": operation_id,
                    "workspace_id": grant["workspace_id"],
                    "document_id": document_id,
                    "content": content,
                    "committed_seq": committed,
                },
            }

    def revoke(self, operator_token: str, grant_id: str, reason: str = "operator_request",
               expected_snapshot_seq: int | None = None) -> dict[str, Any]:
        if not isinstance(reason, str) or not reason or len(reason) > 200:
            raise InvalidRequest("Revocation reason must contain 1 to 200 characters.")
        if not isinstance(grant_id, str):
            raise NotFound("Grant was not found.")
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            if expected_snapshot_seq is not None:
                if (isinstance(expected_snapshot_seq, bool) or not isinstance(expected_snapshot_seq, int)
                        or expected_snapshot_seq < 0):
                    raise InvalidRequest("Expected snapshot sequence must be a non-negative integer.")
                current_seq = tx.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
                if current_seq != expected_snapshot_seq:
                    raise StaleSnapshot("Broker state changed after the impact preview. Refresh and review it again.")
            prior = tx.execute("SELECT * FROM revocations WHERE grant_id=?", (grant_id,)).fetchone()
            if prior:
                return self._receipt_for(tx, prior["revocation_id"])
            grant = tx.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
            if grant is None:
                raise NotFound("Grant was not found.")
            # Epoch/state transition is authoritative and shares ordering with admission/commit.
            tx.execute("UPDATE grants SET state='REVOKED', epoch=epoch+1 WHERE grant_id=?", (grant_id,))
            seq = _event(tx, "GRANT_REVOKED", grant_id, {"reason": reason, "old_epoch": grant["epoch"]})
            tx.execute("UPDATE grants SET revoked_seq=? WHERE grant_id=?", (seq, grant_id))
            tx.execute(
                "UPDATE credentials SET status='REVOKED' WHERE grant_id=?", (grant_id,)
            )
            # The lineage is intentionally small and bounded in this local MVP; materializing
            # descendants makes the persisted state and closure accounting easy to inspect.
            descendants: list[str] = []
            frontier = [grant_id]
            while frontier:
                parent_id = frontier.pop()
                children = tx.execute(
                    "SELECT grant_id FROM grants WHERE parent_id=? AND state='ACTIVE'", (parent_id,)
                ).fetchall()
                for child in children:
                    descendants.append(child["grant_id"])
                    frontier.append(child["grant_id"])
            for child_id in descendants:
                tx.execute(
                    "UPDATE grants SET state='REVOKED',epoch=epoch+1,revoked_seq=? WHERE grant_id=?",
                    (seq, child_id),
                )
                tx.execute("UPDATE credentials SET status='REVOKED' WHERE grant_id=?", (child_id,))
            affected = [grant_id, *descendants]
            marks = ",".join("?" for _ in affected)
            tx.execute(
                f"UPDATE queue_jobs SET state='FENCED',lease_id=NULL,lease_until=NULL "
                f"WHERE grant_id IN ({marks}) AND state IN ('QUEUED','LEASED')", affected,
            )
            reserved = tx.execute(
                f"SELECT dispatch_id FROM queue_jobs WHERE grant_id IN ({marks}) "
                "AND state IN ('DISPATCH_RESERVED','IN_FLIGHT')", affected,
            ).fetchall()
            for row in reserved:
                tx.execute("UPDATE queue_jobs SET state='AMBIGUOUS' WHERE dispatch_id=?",
                           (row["dispatch_id"],))
                tx.execute("UPDATE remote_dispatches SET state='AMBIGUOUS' WHERE dispatch_id=? "
                           "AND state='DISPATCH_RESERVED'", (row["dispatch_id"],))
            tx.execute(
                "UPDATE runs SET status='REVOKED' WHERE run_id=? AND NOT EXISTS "
                "(SELECT 1 FROM grants g WHERE g.run_id=runs.run_id AND g.parent_id IS NULL "
                "AND g.grant_id<>? AND g.state='ACTIVE')",
                (grant["run_id"], grant_id),
            )
            revocation_id = _id()
            tx.execute(
                "INSERT INTO revocations VALUES(?,?,?,?,?,?)",
                (revocation_id, grant_id, grant["epoch"] + 1, seq, time.time(), reason),
            )
            _event(tx, "REVOCATION_RECORDED", revocation_id, {"cutoff_seq": seq})
            # Freeze Broker-authored cooperative obligations in the same transaction as the
            # authority cutoff. Each affected grant gets an independent sink fence epoch.
            for affected_id in affected:
                affected_grant = tx.execute("SELECT epoch,scopes_json FROM grants WHERE grant_id=?",
                                            (affected_id,)).fetchone()
                sink_ids: set[str] = set()
                for scoped_tool in json.loads(affected_grant["scopes_json"]):
                    binding = tx.execute("SELECT sink_id FROM cooperative_routes WHERE tool_id=?",
                                         (scoped_tool,)).fetchone()
                    if binding:
                        sink_ids.add(binding["sink_id"])
                sink_ids.update(row["sink_id"] for row in tx.execute(
                    "SELECT DISTINCT sink_id FROM cooperative_obligations WHERE grant_id=?", (affected_id,)))
                for sink_id in sorted(sink_ids):
                    route_manifest = []
                    for scoped_tool in json.loads(affected_grant["scopes_json"]):
                        route = tx.execute("SELECT sink_id,route_revision,descriptor_hash FROM "
                            "cooperative_routes WHERE tool_id=?", (scoped_tool,)).fetchone()
                        if route and route["sink_id"] == sink_id:
                            route_manifest.append({"tool_id": scoped_tool, "sink_id": sink_id,
                                "route_revision": route["route_revision"],
                                "descriptor_hash": route["descriptor_hash"]})
                    route_manifest.sort(key=lambda item: item["tool_id"])
                    route_manifest_json = _json(route_manifest)
                    route_manifest_digest = canonical_digest(route_manifest)
                    obligations = [{"operation_id": row["job_id"], "epoch": row["grant_epoch"],
                                    "payload_digest": row["payload_digest"]}
                                   for row in tx.execute(
                        "SELECT job_id,grant_epoch,payload_digest FROM cooperative_obligations "
                        "WHERE grant_id=? AND sink_id=? ORDER BY job_id", (affected_id, sink_id))]
                    obligations_json = _json(obligations)
                    obligation_digest = canonical_digest(obligations)
                    outbox_id = _id()
                    outbox_seq = _event(tx, "REMOTE_FENCE_QUEUED", outbox_id,
                        {"revocation_id": revocation_id, "grant_id": affected_id,
                         "sink_id": sink_id, "target_epoch": affected_grant["epoch"],
                         "obligation_digest": obligation_digest,
                         "route_manifest_digest": route_manifest_digest})
                    tx.execute("INSERT INTO fence_outbox(outbox_id,revocation_id,sink_id,grant_id,"
                        "target_epoch,cutoff_seq,obligations_json,obligation_digest,route_manifest_json,"
                        "route_manifest_digest,state,created_seq) VALUES(?,?,?,?,?,?,?,?,?,?,'PENDING',?)",
                        (outbox_id, revocation_id, sink_id, affected_id, affected_grant["epoch"],
                         seq, obligations_json, obligation_digest, route_manifest_json,
                         route_manifest_digest, outbox_seq))
                    tx.execute("UPDATE cooperative_obligations SET state='FENCE_PENDING' "
                               "WHERE grant_id=? AND sink_id=?", (affected_id, sink_id))
            return self._create_receipt(tx, revocation_id)

    def sync_cooperative_fences(self, operator_token: str, revocation_id: str | None = None,
                                limit: int = 32, *, force: bool = True) -> dict[str, Any]:
        """Lease and concurrently deliver durable fence requests, with a global four-worker cap."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise InvalidRequest("Fence delivery limit must be between 1 and 100.")
        if not isinstance(force, bool):
            raise InvalidRequest("force must be a boolean.")
        rows: list[dict[str, Any]] = []
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            now = time.time()
            tx.execute("DELETE FROM fence_delivery_slots WHERE lease_until<=?", (now,))
            occupied = {row[0] for row in tx.execute("SELECT slot_id FROM fence_delivery_slots")}
            free_slots = [slot for slot in range(FENCE_GLOBAL_CONCURRENCY) if slot not in occupied]
            claim_limit = min(limit, len(free_slots), FENCE_GLOBAL_CONCURRENCY)
            if claim_limit == 0:
                return {"delivered": 0, "unresolved": 0,
                        "remaining": self._pending_fence_count_tx(tx, revocation_id)}
            query = ("SELECT o.*,s.endpoint,s.key_file_path,s.credential_id,s.broker_id "
                     "FROM fence_outbox o JOIN trusted_sinks s USING(sink_id) "
                     "WHERE o.state='PENDING' AND NOT EXISTS "
                     "(SELECT 1 FROM fence_delivery_slots f WHERE f.outbox_id=o.outbox_id "
                     "OR f.sink_id=o.sink_id) AND o.outbox_id=(SELECT p.outbox_id "
                     "FROM fence_outbox p WHERE p.sink_id=o.sink_id AND p.state='PENDING'")
            params: tuple[Any, ...] = ()
            query += " ORDER BY p.next_attempt_at,p.created_seq LIMIT 1)"
            if revocation_id:
                query += " AND o.revocation_id=?"
                params = (revocation_id,)
            if not force:
                query += " AND o.next_attempt_at<=?"
                params = (*params, now)
            query += " ORDER BY o.next_attempt_at,o.created_seq LIMIT ?"
            candidates = [dict(row) for row in tx.execute(query, (*params, claim_limit))]
            for slot_id, row in zip(free_slots, candidates):
                lease_token = _id()
                tx.execute("INSERT INTO fence_delivery_slots(slot_id,outbox_id,sink_id,lease_token,lease_until) "
                           "VALUES(?,?,?,?,?)", (slot_id, row["outbox_id"], row["sink_id"], lease_token,
                                                   now + FENCE_DELIVERY_LEASE_SECONDS))
                row["slot_id"] = slot_id
                row["lease_token"] = lease_token
                rows.append(row)
        def deliver(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
            expected = json.loads(row["obligations_json"])
            try:
                if row["broker_id"] != self.broker_id:
                    raise ValueError("BROKER_ID_MISMATCH")
                key = load_key_file(Path(row["key_file_path"]))
                client = RemoteFenceClient(row["endpoint"], row["sink_id"], key,
                                           broker_id=self.broker_id,
                                           timeout=min(3.0, self.timeout_seconds))
                response = client.request("/v1/fences", {
                    "grant_id": row["grant_id"], "epoch": row["target_epoch"],
                    "revocation_id": row["revocation_id"],
                    "broker_cutoff_seq": row["cutoff_seq"], "obligations": expected,
                }, method="POST")
                ack = response.get("proof") if isinstance(response, dict) else None
                verified = verify_fence_ack(key=key, sink_id=row["sink_id"],
                    grant_id=row["grant_id"], epoch=row["target_epoch"],
                    revocation_id=row["revocation_id"], broker_cutoff_seq=row["cutoff_seq"],
                    obligation_ids=[item["operation_id"] for item in expected], ack=ack,
                    snapshot_complete=True, broker_id=self.broker_id,
                    expected_obligations=expected)
                if not verified["valid"]:
                    raise ValueError(str(verified.get("error", "INVALID_ACK")))
                return ack, None
            except Exception as exc:
                # Persist only a bounded symbolic error; never persist exception text or secrets.
                error_code = getattr(exc, "code", None) or str(exc)
                if not isinstance(error_code, str) or len(error_code) > 64 or any(
                        c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for c in error_code):
                    error_code = "DELIVERY_FAILED"
                return None, error_code

        # Independent network calls are concurrent but bounded; Broker state changes below remain
        # serialized in short SQLite transactions.
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(rows)))) as pool:
            results = list(pool.map(deliver, rows))
        delivered = 0
        unresolved = 0
        for row, (ack, error_code) in zip(rows, results):
            expected = json.loads(row["obligations_json"])
            if error_code is not None:
                with self.transaction() as tx:
                    self._operator(tx, operator_token)
                    lease = tx.execute("SELECT 1 FROM fence_delivery_slots WHERE outbox_id=? "
                                       "AND lease_token=?", (row["outbox_id"], row["lease_token"])).fetchone()
                    if lease:
                        new_attempts = min(row["attempts"] + 1, 5)
                        next_attempt = time.time() + _fence_retry_delay(new_attempts)
                        tx.execute("UPDATE fence_outbox SET attempts=?,next_attempt_at=?,last_error=? "
                                   "WHERE outbox_id=? AND state='PENDING'",
                                   (new_attempts, next_attempt, error_code, row["outbox_id"]))
                        tx.execute("DELETE FROM fence_delivery_slots WHERE outbox_id=? AND lease_token=?",
                                   (row["outbox_id"], row["lease_token"]))
                    else:
                        unresolved += 1
                        continue
                    if row["last_error"] != error_code or row["attempts"] < 5:
                        _event(tx, "REMOTE_FENCE_DELIVERY_FAILED", row["outbox_id"],
                               {"error_code": error_code})
                        self._create_receipt(tx, row["revocation_id"])
                unresolved += 1
                continue
            with self.transaction() as tx:
                self._operator(tx, operator_token)
                lease = tx.execute("SELECT 1 FROM fence_delivery_slots WHERE outbox_id=? "
                                   "AND lease_token=?", (row["outbox_id"], row["lease_token"])).fetchone()
                current = tx.execute("SELECT * FROM fence_outbox WHERE outbox_id=?",
                                     (row["outbox_id"],)).fetchone()
                if (lease is None or current is None or current["state"] != "PENDING"
                        or current["obligation_digest"] != row["obligation_digest"]
                        or _json(json.loads(current["obligations_json"])) != _json(expected)):
                    tx.execute("DELETE FROM fence_delivery_slots WHERE outbox_id=? AND lease_token=?",
                               (row["outbox_id"], row["lease_token"]))
                    unresolved += 1
                    continue
                tx.execute("UPDATE fence_outbox SET state='ACKNOWLEDGED',attempts=MIN(attempts+1,5),"
                           "next_attempt_at=0,ack_json=?,last_error=NULL WHERE outbox_id=?",
                           (_json(ack), row["outbox_id"]))
                tx.execute("DELETE FROM fence_delivery_slots WHERE outbox_id=? AND lease_token=?",
                           (row["outbox_id"], row["lease_token"]))
                proofs = {proof["operation_id"]: proof for proof in ack["operation_evidence"]}
                for obligation in expected:
                    proof = proofs.get(obligation["operation_id"])
                    if proof is None or proof["epoch"] != obligation["epoch"] or \
                            proof["payload_digest"] != obligation["payload_digest"]:
                        raise InvalidRequest("Verified fence proof no longer matches its frozen obligation.")
                    tx.execute("UPDATE cooperative_obligations SET state='RESOLVED',terminal_state=?,"
                               "terminal_json=? WHERE job_id=? AND grant_id=? AND sink_id=?",
                               (proof["state"], _json(proof), obligation["operation_id"],
                                row["grant_id"], row["sink_id"]))
                    tx.execute("UPDATE queue_jobs SET state='TERMINAL_CONFIRMED' WHERE job_id=? "
                               "AND state IN ('FENCED','AMBIGUOUS','IN_FLIGHT','DISPATCH_RESERVED')",
                               (obligation["operation_id"],))
                    obligation_row = tx.execute("SELECT dispatch_id FROM cooperative_obligations "
                                                 "WHERE job_id=?", (obligation["operation_id"],)).fetchone()
                    if proof["state"] == "COMMITTED" and obligation_row and obligation_row["dispatch_id"]:
                        dispatch = tx.execute("SELECT * FROM remote_dispatches WHERE dispatch_id=?",
                                              (obligation_row["dispatch_id"],)).fetchone()
                        if dispatch:
                            evidence_id = _id()
                            evidence_seq = _event(tx, "TRUSTED_COOPERATIVE_SINK_EVIDENCE",
                                dispatch["dispatch_id"], {"sink_id": row["sink_id"],
                                "operation_id": proof["operation_id"], "state": proof["state"]})
                            evidence_document = {"schema_version": 1, "issuer": row["sink_id"],
                                "dispatch_id": dispatch["dispatch_id"], "operation_id": proof["operation_id"],
                                "grant_id": row["grant_id"], "epoch": proof["epoch"],
                                "payload_digest": proof["payload_digest"], "kind": proof["state"],
                                "effect_id": proof["effect_id"], "auth": proof["auth"]}
                            tx.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,?,?)",
                                (evidence_id, dispatch["dispatch_id"], row["sink_id"], proof["state"],
                                 "verified_remote_fence_ack", evidence_seq, _json(evidence_document)))
                            tx.execute("UPDATE remote_dispatches SET state='EFFECT_COMMITTED',evidence_id=? "
                                       "WHERE dispatch_id=? AND state IN ('AMBIGUOUS','DISPATCH_RESERVED')",
                                       (evidence_id, dispatch["dispatch_id"]))
                _event(tx, "REMOTE_FENCE_CONFIRMED", row["outbox_id"],
                       {"sink_id": row["sink_id"], "grant_id": row["grant_id"],
                        "revocation_id": row["revocation_id"], "ack_digest": _digest(_json(ack))})
                self._create_receipt(tx, row["revocation_id"])
            delivered += 1
        return {"delivered": delivered, "unresolved": unresolved,
                "remaining": self.pending_fence_count(operator_token, revocation_id)}

    @staticmethod
    def _pending_fence_count_tx(tx: sqlite3.Connection, revocation_id: str | None = None) -> int:
        if revocation_id:
            return int(tx.execute("SELECT count(*) FROM fence_outbox WHERE state!='ACKNOWLEDGED' "
                                  "AND revocation_id=?", (revocation_id,)).fetchone()[0])
        return int(tx.execute("SELECT count(*) FROM fence_outbox WHERE state='PENDING'").fetchone()[0])

    def pending_fence_count(self, operator_token: str, revocation_id: str | None = None) -> int:
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            return self._pending_fence_count_tx(tx, revocation_id)

    def verify_current_cooperative_fences(self, operator_token: str,
                                          revocation_id: str | None = None) -> dict[str, Any]:
        """Challenge registered sinks and persist a bounded current-enforcement observation.

        This verifies the local cooperative reference contract at one point in time. It does not
        prove continuous enforcement or protect against a privileged simultaneous rollback.
        """
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            query = ("SELECT o.*,s.endpoint,s.key_file_path,s.broker_id,s.sink_id "
                     "FROM fence_outbox o JOIN trusted_sinks s USING(sink_id) "
                     "WHERE o.state='ACKNOWLEDGED'")
            params: tuple[Any, ...] = ()
            if revocation_id:
                query += " AND o.revocation_id=?"
                params = (revocation_id,)
            query += " ORDER BY o.sink_id,o.grant_id LIMIT 500"
            outboxes = [dict(row) for row in tx.execute(query, params)]
            current_routes = {}
            for row in outboxes:
                scope = tx.execute("SELECT scopes_json FROM grants WHERE grant_id=?",
                                   (row["grant_id"],)).fetchone()
                tools = json.loads(scope["scopes_json"]) if scope else []
                marks = ",".join("?" for _ in tools)
                routes = []
                if marks:
                    routes = [dict(route) for route in tx.execute(
                        f"SELECT tool_id,sink_id,route_revision,descriptor_hash FROM cooperative_routes "
                        f"WHERE sink_id=? AND tool_id IN ({marks}) ORDER BY tool_id",
                        (row["sink_id"], *tools))]
                manifest = [{"tool_id": route["tool_id"], "sink_id": route["sink_id"],
                    "route_revision": route["route_revision"],
                    "descriptor_hash": route["descriptor_hash"]} for route in routes]
                current_routes[row["outbox_id"]] = canonical_digest(manifest)

        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in outboxes:
            ack = json.loads(row["ack_json"] or "{}")
            row["ack"] = ack
            check = {"grant_id": row["grant_id"], "epoch": row["target_epoch"],
                "revocation_id": row["revocation_id"], "broker_cutoff_seq": row["cutoff_seq"],
                "fence_generation": ack.get("sink_seq"),
                "route_manifest_digest": row["route_manifest_digest"]}
            row["check"] = check
            grouped.setdefault(row["sink_id"], []).append(row)

        observations: list[dict[str, Any]] = []
        for sink_id, items in grouped.items():
            first = items[0]
            try:
                if first["broker_id"] != self.broker_id:
                    raise ValueError("BROKER_ID_MISMATCH")
                key = load_key_file(Path(first["key_file_path"]))
                client = RemoteFenceClient(first["endpoint"], sink_id, key,
                                           timeout=min(3.0, self.timeout_seconds),
                                           broker_id=self.broker_id)
                for offset in range(0, len(items), 100):
                    batch = items[offset:offset + 100]
                    challenge = secrets.token_urlsafe(32)
                    response = client.request("/v1/fences/current", {
                        "challenge": challenge, "broker_id": self.broker_id,
                        "checks": [item["check"] for item in batch]}, method="POST")
                    if not verify_evidence(key, response, sink_id):
                        state, detail = "QUARANTINED", "UNTRUSTED_CURRENT_STATUS"
                        indexed = {}
                    elif (response.get("kind") != "CURRENT_FENCE_STATUS"
                          or response.get("sink_id") != sink_id
                          or response.get("broker_id") != self.broker_id
                          or response.get("challenge") != challenge):
                        state, detail = "QUARANTINED", "IDENTITY_OR_CHALLENGE_MISMATCH"
                        indexed = {}
                    else:
                        state, detail = "VERIFIED", "CURRENT_FENCE_MATCH"
                        entries = response.get("grants")
                        indexed = {entry.get("grant_id"): entry for entry in entries
                                   if isinstance(entry, dict)} if isinstance(entries, list) else {}
                    for row in batch:
                        entry = indexed.get(row["grant_id"])
                        if state == "VERIFIED":
                            expected_route = row["route_manifest_digest"]
                            if current_routes[row["outbox_id"]] != expected_route:
                                item_state, item_detail = "MISMATCH", "ROUTE_MANIFEST_CHANGED"
                            elif entry is None or {key: entry.get(key) for key in row["check"]} != row["check"]:
                                item_state, item_detail = "MISMATCH", "CHECK_BINDING_MISMATCH"
                            else:
                                current = entry.get("current")
                                expected_ack_digest = canonical_digest(row["ack"])
                                if (not isinstance(current, dict) or not current.get("history_present")
                                        or current.get("grant_id") != row["grant_id"]
                                        or current.get("epoch") != row["target_epoch"]
                                        or current.get("revocation_id") != row["revocation_id"]
                                        or current.get("broker_cutoff_seq") != row["cutoff_seq"]
                                        or current.get("fence_generation") != row["check"]["fence_generation"]
                                        or current.get("ack_digest") != expected_ack_digest
                                        or current.get("history_ack_digest") != expected_ack_digest):
                                    item_state, item_detail = "MISMATCH", "CURRENT_FENCE_STATE_MISMATCH"
                                else:
                                    item_state, item_detail = "VERIFIED", "CURRENT_FENCE_MATCH"
                        else:
                            item_state, item_detail = state, detail
                        observations.append({"row": row, "state": item_state, "detail": item_detail,
                                             "evidence": response})
            except Exception as exc:
                code = getattr(exc, "code", None) or "SINK_UNREACHABLE"
                if not isinstance(code, str) or not code.isascii() or not code.replace("_", "").isalnum():
                    code = "SINK_UNREACHABLE"
                observations.extend({"row": row, "state": "UNKNOWN", "detail": code,
                                     "evidence": {}} for row in items)

        now = time.time()
        persisted = []
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            for observation in observations:
                row = observation["row"]
                state, detail = observation["state"], observation["detail"]
                current_outbox = tx.execute("SELECT state,ack_json FROM fence_outbox WHERE outbox_id=?",
                                            (row["outbox_id"],)).fetchone()
                if (current_outbox is None or current_outbox["state"] != "ACKNOWLEDGED"
                        or canonical_digest(json.loads(current_outbox["ack_json"]))
                        != canonical_digest(row["ack"])):
                    state, detail = "UNKNOWN", "BROKER_SNAPSHOT_CHANGED"
                prior = tx.execute("SELECT state,last_successful_at FROM current_fence_verifications "
                                   "WHERE sink_id=? AND grant_id=?",
                                   (row["sink_id"], row["grant_id"])).fetchone()
                last_success = now if state == "VERIFIED" else (prior["last_successful_at"] if prior else None)
                evidence = observation["evidence"]
                evidence_json = _json(evidence) if state in {"VERIFIED", "MISMATCH", "QUARANTINED"} else "{}"
                generation = row["check"]["fence_generation"] if state == "VERIFIED" else None
                tx.execute("INSERT INTO current_fence_verifications(sink_id,grant_id,revocation_id,state,"
                    "checked_at,last_successful_at,fence_generation,route_manifest_digest,evidence_json,detail_code) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(sink_id,grant_id) DO UPDATE SET "
                    "revocation_id=excluded.revocation_id,state=excluded.state,checked_at=excluded.checked_at,"
                    "last_successful_at=excluded.last_successful_at,fence_generation=excluded.fence_generation,"
                    "route_manifest_digest=excluded.route_manifest_digest,evidence_json=excluded.evidence_json,"
                    "detail_code=excluded.detail_code",
                    (row["sink_id"], row["grant_id"], row["revocation_id"], state, now,
                     last_success, generation, row["route_manifest_digest"], evidence_json, detail))
                if prior is None or prior["state"] != state:
                    _event(tx, "CURRENT_FENCE_VERIFICATION_CHANGED", row["grant_id"],
                        {"sink_id": row["sink_id"], "state": state, "detail_code": detail})
                persisted.append({"sink_id": row["sink_id"], "grant_id": row["grant_id"],
                    "revocation_id": row["revocation_id"], "state": state, "detail_code": detail,
                    "checked_at": now, "last_successful_at": last_success, "fence_generation": generation})
        return {"checked": len(persisted), "verified": sum(x["state"] == "VERIFIED" for x in persisted),
            "unknown": sum(x["state"] == "UNKNOWN" for x in persisted),
            "mismatch": sum(x["state"] in {"MISMATCH", "QUARANTINED"} for x in persisted),
            "verifications": persisted}

    def reconcile_cooperative_obligations(self, operator_token: str, limit: int = 16) -> dict[str, int]:
        """Read the same stable operation IDs after response loss; never resubmit an effect."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise InvalidRequest("Reconciliation limit must be between 1 and 100.")
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            rows = [dict(row) for row in tx.execute(
                "SELECT o.*,s.endpoint,s.key_file_path,s.broker_id FROM cooperative_obligations o "
                "JOIN trusted_sinks s USING(sink_id) WHERE o.state IN ('IN_FLIGHT','UNKNOWN') "
                "ORDER BY o.created_seq LIMIT ?", (limit,))]
        terminal_count = 0
        unknown_count = 0
        for row in rows:
            try:
                if row["broker_id"] != self.broker_id:
                    unknown_count += 1
                    continue
                key = load_key_file(Path(row["key_file_path"]))
                client = RemoteFenceClient(row["endpoint"], row["sink_id"], key,
                    broker_id=self.broker_id, timeout=min(3.0, self.timeout_seconds))
                observed = client.request(f"/v1/operations/{row['job_id']}")
                proof = observed.get("evidence")
                if (observed.get("state") not in {"COMMITTED", "DENIED_FENCED"}
                        or not isinstance(proof, dict)
                        or not verify_evidence(key, proof, row["sink_id"])
                        or proof.get("broker_id") != self.broker_id
                        or proof.get("operation_id") != row["job_id"]
                        or proof.get("grant_id") != row["grant_id"]
                        or proof.get("epoch") != row["grant_epoch"]
                        or proof.get("payload_digest") != row["payload_digest"]
                        or proof.get("state") != observed["state"]):
                    unknown_count += 1
                    continue
            except Exception:
                unknown_count += 1
                continue
            with self.transaction() as tx:
                self._operator(tx, operator_token)
                current = tx.execute("SELECT state,terminal_json,dispatch_id FROM cooperative_obligations "
                                     "WHERE job_id=?", (row["job_id"],)).fetchone()
                if current is None or current["state"] not in {"IN_FLIGHT", "UNKNOWN"}:
                    continue
                if current["terminal_json"] and json.loads(current["terminal_json"]) != proof:
                    _event(tx, "COOPERATIVE_EVIDENCE_CONFLICT", row["job_id"],
                           {"sink_id": row["sink_id"], "observed_digest": _digest(_json(proof))})
                    unknown_count += 1
                    continue
                tx.execute("UPDATE cooperative_obligations SET state='RESOLVED',terminal_state=?,"
                           "terminal_json=? WHERE job_id=? AND state IN ('IN_FLIGHT','UNKNOWN')",
                           (proof["state"], _json(proof), row["job_id"]))
                tx.execute("UPDATE queue_jobs SET state='TERMINAL_CONFIRMED' WHERE job_id=? "
                           "AND state='AMBIGUOUS'", (row["job_id"],))
                if proof["state"] == "COMMITTED" and current["dispatch_id"]:
                    dispatch = tx.execute("SELECT * FROM remote_dispatches WHERE dispatch_id=?",
                                          (current["dispatch_id"],)).fetchone()
                    if dispatch and not dispatch["evidence_id"]:
                        event_seq = _event(tx, "COOPERATIVE_OPERATION_RECONCILED", row["job_id"],
                            {"sink_id": row["sink_id"], "effect_id": proof["effect_id"]})
                        evidence_id = _id()
                        tx.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?,?)",
                            (evidence_id, dispatch["dispatch_id"], row["sink_id"], "COMMITTED",
                             "verified_reconciliation", event_seq, _json(proof)))
                        tx.execute("UPDATE remote_dispatches SET state='EFFECT_COMMITTED',evidence_id=? "
                                   "WHERE dispatch_id=?", (evidence_id, dispatch["dispatch_id"]))
                revocation = tx.execute("SELECT revocation_id FROM revocations WHERE grant_id=?",
                                        (row["grant_id"],)).fetchone()
                if revocation:
                    self._create_receipt(tx, revocation["revocation_id"])
            terminal_count += 1
        return {"terminal": terminal_count, "unknown": unknown_count,
                "checked": len(rows)}

    def _create_receipt(self, tx: sqlite3.Connection, revocation_id: str) -> dict[str, Any]:
        revocation = tx.execute("SELECT * FROM revocations WHERE revocation_id=?", (revocation_id,)).fetchone()
        if revocation is None:
            raise NotFound("Revocation was not found.")
        grant = tx.execute("SELECT * FROM grants WHERE grant_id=?", (revocation["grant_id"],)).fetchone()
        descendants: list[str] = []
        frontier = [grant["grant_id"]]
        while frontier:
            parent_id = frontier.pop()
            for row in tx.execute("SELECT grant_id FROM grants WHERE parent_id=?", (parent_id,)).fetchall():
                descendants.append(row["grant_id"])
                frontier.append(row["grant_id"])
        lineage = [grant["grant_id"], *descendants]
        placeholders = ",".join("?" for _ in lineage)
        scoped_tool_ids: set[str] = set()
        for grant_row in tx.execute(
                f"SELECT scopes_json FROM grants WHERE grant_id IN ({placeholders})", lineage):
            scoped_tool_ids.update(json.loads(grant_row["scopes_json"]))
        cooperative_routes_in_scope: list[str] = []
        uncovered_mcp_routes: list[str] = []
        for tool_id in sorted(scoped_tool_ids):
            route = tx.execute("SELECT route_kind FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
            if route and route["route_kind"] == "mcp":
                if tx.execute("SELECT 1 FROM cooperative_routes WHERE tool_id=?", (tool_id,)).fetchone():
                    cooperative_routes_in_scope.append(tool_id)
                else:
                    uncovered_mcp_routes.append(tool_id)
        active = tx.execute(
            f"SELECT count(*) FROM grants WHERE grant_id IN ({placeholders}) AND state='ACTIVE'", lineage
        ).fetchone()[0]
        pending = tx.execute(
            f"SELECT count(*) FROM operations WHERE grant_id IN ({placeholders}) "
            "AND state NOT IN ('FENCED','COMMITTED')",
            lineage,
        ).fetchone()[0]
        queue_states = {row["state"]: row["n"] for row in tx.execute(
            f"SELECT state,count(*) AS n FROM queue_jobs WHERE grant_id IN ({placeholders}) "
            "GROUP BY state", lineage,
        ).fetchall()}
        pending_jobs = sum(queue_states.get(state, 0) for state in
                           ("QUEUED", "LEASED", "DISPATCH_RESERVED", "IN_FLIGHT", "AMBIGUOUS"))
        remote_dispatches = [dict(row) for row in tx.execute(
            f"SELECT d.dispatch_id,d.grant_id,d.state,d.reserve_seq,d.evidence_id,e.payload_json AS evidence_json "
            f"FROM remote_dispatches d LEFT JOIN evidence e ON e.evidence_id=d.evidence_id "
            f"WHERE d.grant_id IN ({placeholders}) ORDER BY d.reserve_seq",
            lineage,
        ).fetchall()]
        evidence_conflicts = tx.execute(
            f"SELECT count(*) FROM evidence_conflicts WHERE dispatch_id IN "
            f"(SELECT dispatch_id FROM remote_dispatches WHERE grant_id IN ({placeholders}))", lineage
        ).fetchone()[0]
        observed_remote_effects = []
        for dispatch in remote_dispatches:
            if dispatch["evidence_json"]:
                observed_remote_effects.append({
                    "dispatch_id": dispatch["dispatch_id"],
                    "evidence_id": dispatch["evidence_id"],
                    **json.loads(dispatch["evidence_json"]),
                })
        cooperative = {row["dispatch_id"]: dict(row) for row in tx.execute(
            f"SELECT dispatch_id,state,terminal_state,sink_id,terminal_json FROM cooperative_obligations "
            f"WHERE grant_id IN ({placeholders}) AND dispatch_id IS NOT NULL", lineage)}
        unresolved_dispatches = [dispatch for dispatch in remote_dispatches
            if dispatch["dispatch_id"] not in cooperative
            or cooperative[dispatch["dispatch_id"]]["state"] != "RESOLVED"]
        outboxes = [dict(row) for row in tx.execute(
            f"SELECT sink_id,grant_id,target_epoch,state,attempts,last_error,ack_json,obligations_json "
            f"FROM fence_outbox WHERE revocation_id=? AND grant_id IN ({placeholders}) "
            "ORDER BY sink_id,grant_id", (revocation_id, *lineage))]
        remote_unknown = len(unresolved_dispatches)
        pending_fences = sum(row["state"] != "ACKNOWLEDGED" for row in outboxes)
        unresolved_obligations = tx.execute(
            f"SELECT count(*) FROM cooperative_obligations WHERE grant_id IN ({placeholders}) "
            "AND state!='RESOLVED'", lineage).fetchone()[0]
        outcome = "CLOSED" if (active == 0 and pending == 0 and pending_jobs == 0
            and remote_unknown == 0 and pending_fences == 0 and unresolved_obligations == 0
            and not uncovered_mcp_routes) else "UNKNOWN"
        effects = [dict(row) for row in tx.execute(
            f"SELECT effect_id,operation_id,document_id,committed_seq FROM effects "
            f"WHERE operation_id IN (SELECT operation_id FROM operations WHERE grant_id IN ({placeholders})) "
            "ORDER BY committed_seq",
            lineage,
        ).fetchall()]
        post_cutoff_local = sum(effect["committed_seq"] > revocation["cutoff_seq"] for effect in effects)
        if post_cutoff_local:
            outcome = "UNKNOWN"
        historical_effect_counts = {
            "before": sum(effect["committed_seq"] < revocation["cutoff_seq"] for effect in effects),
            "after": post_cutoff_local,
            "unordered_remote_observed": len(observed_remote_effects),
        }
        reason_codes: list[str] = []
        if active:
            reason_codes.append("DESCENDANT_INVALIDATED")
        if pending:
            reason_codes.append("PENDING_OPERATION")
        if queue_states.get("AMBIGUOUS", 0) or queue_states.get("DISPATCH_RESERVED", 0):
            reason_codes.append("DISPATCH_AMBIGUOUS")
        elif queue_states.get("QUEUED", 0) or queue_states.get("LEASED", 0):
            reason_codes.append("PENDING_OPERATION")
        if remote_unknown or pending_fences or unresolved_obligations:
            reason_codes.append("DEFERRED_EFFECT_UNVERIFIED" if observed_remote_effects
                                else "EVIDENCE_MISSING")
        if uncovered_mcp_routes:
            reason_codes.append("UNFENCED_MCP_ROUTE_IN_SCOPE")
        if evidence_conflicts:
            reason_codes.append("EVIDENCE_CONFLICT")
        if post_cutoff_local:
            reason_codes.append("POST_CUTOFF_EFFECT_OBSERVED")
        receipt_id = _id()
        revision = int(tx.execute(
            "SELECT count(*)+1 FROM receipts WHERE revocation_id=?", (revocation_id,)
        ).fetchone()[0])
        body = {
            "schema_version": 1,
            "receipt_id": receipt_id,
            "revocation_id": revocation_id,
            "revision": revision,
            "scope": {"grant_id": grant["grant_id"], "descendants": descendants},
            "route_coverage": {"cooperative": cooperative_routes_in_scope,
                               "unfenced_mcp": uncovered_mcp_routes},
            "cutoff_seq": revocation["cutoff_seq"],
            "outcome": outcome,
            "new_dispatch_closed": active == 0,
            "future_authority_closed": active == 0,
            "no_post_cutoff_effects_observed": (
                None if remote_dispatches else post_cutoff_local == 0
            ),
            "external_closure": "SCOPED_VERIFIED" if outcome == "CLOSED" and outboxes
                else ("UNKNOWN" if outboxes or remote_dispatches or uncovered_mcp_routes
                      else "NOT_APPLICABLE"),
            "cooperative_fences": [{"sink_id": row["sink_id"], "grant_id": row["grant_id"],
                "target_epoch": row["target_epoch"], "state": row["state"],
                "attempts": row["attempts"], "last_error": row["last_error"],
                "ack_digest": _digest(row["ack_json"]) if row["ack_json"] else None,
                "obligations": json.loads(row["obligations_json"]),
                "ack": json.loads(row["ack_json"]) if row["ack_json"] else None}
                for row in outboxes],
            "historical_effect_counts": historical_effect_counts,
            "reason_codes": sorted(set(reason_codes)),
            "dimensions": {
                "observed": "verified",
                "intercepted": "verified",
                "broker_enforced": "verified",
                "commit_fenced": "unknown" if remote_unknown else "verified",
                "closure_evidence": "verified" if outcome == "CLOSED" else "unknown",
                "isolation_verified": "unknown",
            },
            "obligations": {
                "lineage_invalid": active == 0,
                "no_unknown_inflight": pending == 0,
                "queue_jobs": queue_states,
                "no_pending_queue_jobs": pending_jobs == 0,
                "remote_dispatches_fenced": remote_unknown == 0 and pending_fences == 0,
                "cooperative_obligations_resolved": unresolved_obligations == 0,
                "sink": (
                    "verified_cooperative_reference_sink" if outboxes and outcome == "CLOSED"
                    else ("local_transactional_demo_and_unknown_remote" if remote_unknown
                          else "same_database_transactional_demo_sink")
                ),
                "unresolved_cooperative_obligations": unresolved_obligations,
                "pending_fence_count": pending_fences,
                "results": [
                    {"kind": "lineage_revoked", "status": "verified" if active == 0 else "unknown"},
                    {"kind": "queue_fenced", "status": "verified" if pending_jobs == 0 else "pending"},
                    {"kind": "external_effect_resolution",
                     "status": "verified_scoped" if outboxes and outcome == "CLOSED"
                         else ("unknown" if remote_unknown or pending_fences or unresolved_obligations
                               else "not_required")},
                ],
            },
            "historical_effects": effects,
            "remote_dispatches": remote_dispatches,
            "observed_remote_effects": observed_remote_effects,
            "evidence_conflict_count": evidence_conflicts,
            "limitations": [
                "CLOSED is scoped to this SQLite sink and recorded grant lineage.",
                "Previously committed effects are reported and are not undone.",
                "Generic remote dispatch remains UNKNOWN without an independently enforced sink fence.",
                "Cooperative closure applies only to registered loopback sinks and Broker-authored obligations.",
                "Same-UID code and all paths outside this broker are not isolated or covered.",
            ],
        }
        # Bind the issued receipt content into the event chain. The final integrity
        # block includes the resulting event-chain head, so this digest intentionally
        # covers the receipt body before that self-referential metadata is attached.
        receipt_content_digest = _digest(_json(body))
        created_seq = _event(tx, "CLOSURE_RECEIPT_CREATED", receipt_id,
                             {"outcome": outcome,
                              "receipt_content_digest": receipt_content_digest})
        chain_head = tx.execute(
            "SELECT seq,event_hash FROM events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        body["integrity"] = {
            "event_chain_id": "local-aegis-events-v1",
            "event_chain_seq": chain_head["seq"],
            "event_chain_head": chain_head["event_hash"],
            "receipt_content_digest": receipt_content_digest,
            "previous_receipt_digest": (
                tx.execute("SELECT json_extract(body_json,'$.integrity.receipt_digest') "
                           "FROM receipts WHERE revocation_id=? ORDER BY revision DESC LIMIT 1",
                           (revocation_id,)).fetchone() or [None]
            )[0],
        }
        body["integrity"]["receipt_digest"] = _digest(_json(body))
        tx.execute(
            "INSERT INTO receipts VALUES(?,?,?,?,?,?)",
            (receipt_id, revocation_id, revision, outcome, _json(body), created_seq),
        )
        return body

    def reserve_remote(
        self, agent_token: str, arguments: dict[str, Any], idempotency_key: str,
        *, tool_id: str = REMOTE_TOOL_ID, descriptor_hash: str | None = None,
    ) -> dict[str, Any]:
        """Durably enqueue a remote operation; it does not reserve or send a dispatch."""
        if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 200:
            raise InvalidRequest("A bounded idempotency key is required.")
        if not isinstance(tool_id, str) or not tool_id:
            raise InvalidRequest("An exact registered tool ID is required.")
        with self.transaction() as tx:
            grant = self._validate_authority(tx, agent_token, tool_id, now=time.time())
            tool = tx.execute("SELECT * FROM tools WHERE tool_id=?", (tool_id,)).fetchone()
            if tool["route_kind"] == "mcp":
                route_binding = tx.execute("SELECT sink_id FROM cooperative_routes WHERE tool_id=?",
                                           (tool_id,)).fetchone()
                if route_binding:
                    verification = tx.execute("SELECT state FROM current_fence_verifications "
                        "WHERE sink_id=? AND grant_id=?", (route_binding["sink_id"],
                                                           grant["grant_id"])).fetchone()
                    if verification and verification["state"] in {"MISMATCH", "QUARANTINED"}:
                        raise AuthorityRevoked("Cooperative route is quarantined by current fence verification.")
                if (not isinstance(descriptor_hash, str) or
                        not hmac.compare_digest(descriptor_hash, tool["descriptor_hash"])):
                    raise ScopeDenied("Tool schema fingerprint is not the approved current revision.")
                _validate_mcp_arguments(json.loads(tool["schema_json"]), arguments)
                revision = tool["route_revision"]
                request_digest = _digest(_json({"tool_id": tool_id, "arguments": arguments,
                                                "descriptor_hash": descriptor_hash}))
            else:
                if tool_id != REMOTE_TOOL_ID:
                    raise ScopeDenied("This route is not an external MCP route.")
                _validate_schema(REMOTE_SCHEMA, arguments)
                document_id, content = arguments["document_id"], arguments["content"]
                if (not document_id or len(document_id) > 200 or
                        len(content.encode("utf-8")) > MAX_CONTENT_BYTES):
                    raise InvalidRequest("Document ID or content exceeds its bound.")
                descriptor_hash = ""
                revision = 1
                request_digest = _digest(_json({"tool_id": tool_id, "arguments": arguments}))
            prior = tx.execute(
                "SELECT * FROM queue_jobs WHERE grant_id=? AND tool_id=? AND idempotency_key=?",
                (grant["grant_id"], tool_id, idempotency_key),
            ).fetchone()
            if prior:
                if prior["request_digest"] != request_digest:
                    raise IdempotencyConflict("Idempotency key was reused with different arguments.")
                replay = {"job_id": prior["job_id"], "state": prior["state"],
                          "dispatch_id": prior["dispatch_id"]}
                obligation = tx.execute("SELECT state,terminal_state,terminal_json FROM "
                    "cooperative_obligations WHERE job_id=?", (prior["job_id"],)).fetchone()
                if obligation and obligation["state"] == "RESOLVED":
                    terminal = json.loads(obligation["terminal_json"])
                    replay["cooperative_terminal"] = terminal["state"]
                    replay["effect_id"] = terminal.get("effect_id")
                return replay
            active_total = tx.execute("SELECT count(*) FROM queue_jobs WHERE state IN "
                                      "('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','AMBIGUOUS')").fetchone()[0]
            active_grant = tx.execute("SELECT count(*) FROM queue_jobs WHERE grant_id=? AND state IN "
                                      "('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','AMBIGUOUS')",
                                      (grant["grant_id"],)).fetchone()[0]
            if active_total >= MAX_QUEUE_DEPTH or active_grant >= MAX_QUEUE_PER_GRANT:
                raise ResourceLimit("Durable queue capacity is exhausted; operation was not enqueued.")
            job_id = _id()
            seq = _event(tx, "REMOTE_OPERATION_QUEUED", job_id,
                         {"grant_id": grant["grant_id"], "tool_id": tool_id,
                          "route_revision": revision, "descriptor_hash": descriptor_hash})
            tx.execute(
                "INSERT INTO queue_jobs "
                "(job_id,grant_id,grant_epoch,tool_id,request_digest,arguments_json,idempotency_key,state,"
                "route_revision,descriptor_hash) VALUES(?,?,?,?,?,?,?,'QUEUED',?,?)",
                (job_id, grant["grant_id"], grant["epoch"], tool_id,
                 request_digest, _json(arguments), idempotency_key, revision, descriptor_hash),
            )
            binding = tx.execute("SELECT * FROM cooperative_routes WHERE tool_id=?", (tool_id,)).fetchone()
            if (binding is not None and binding["route_revision"] == revision
                    and binding["descriptor_hash"] == descriptor_hash):
                payload = {"tool_id": tool_id, "route_revision": revision,
                           "descriptor_hash": descriptor_hash, "arguments": arguments}
                obligation_digest = canonical_digest(payload)
                tx.execute("INSERT INTO cooperative_obligations "
                           "(job_id,grant_id,sink_id,tool_id,grant_epoch,route_revision,payload_digest,state,created_seq) "
                           "VALUES(?,?,?,?,?,?,?,'ADMITTED',?)",
                           (job_id, grant["grant_id"], binding["sink_id"], tool_id, grant["epoch"],
                            revision, obligation_digest, seq))
            return {
                "job_id": job_id,
                "grant_id": grant["grant_id"],
                "state": "QUEUED",
                "queued_seq": seq,
                "dispatch_semantics": "durable queue only; no dispatch is reserved or sent",
            }

    def claim_remote_job(self, agent_token: str, job_id: str, *, lease_seconds: float = 5.0
                         ) -> dict[str, Any]:
        if not isinstance(lease_seconds, (int, float)) or not 0.05 <= lease_seconds <= 60:
            raise InvalidRequest("Lease duration must be between 0.05 and 60 seconds.")
        now = time.time()
        with self.transaction() as tx:
            job = tx.execute("SELECT * FROM queue_jobs WHERE job_id=?", (job_id,)).fetchone()
            if job is None:
                raise NotFound("Queue job was not found.")
            authenticated_grant = self._validate_authority(tx, agent_token, job["tool_id"], now=now)
            if authenticated_grant["grant_id"] != job["grant_id"]:
                raise AuthorityDenied("Queue job belongs to a different grant.")
            if job["state"] == "LEASED" and job["lease_until"] > now:
                raise AuthorityDenied("Queue job already has a live lease.")
            if job["state"] not in {"QUEUED", "LEASED"}:
                raise AuthorityDenied("Queue job is not eligible for a lease.")
            lease_id = _id()
            generation = job["lease_generation"] + 1
            lease_until = now + lease_seconds
            tx.execute("UPDATE queue_jobs SET state='LEASED',attempt=attempt+1,lease_id=?,"
                       "lease_generation=?,lease_until=? WHERE job_id=?",
                       (lease_id, generation, lease_until, job_id))
            _event(tx, "QUEUE_JOB_LEASED", job_id,
                   {"lease_generation": generation, "lease_until": lease_until})
            return {"job_id": job_id, "state": "LEASED", "lease_id": lease_id,
                    "lease_generation": generation, "lease_until": lease_until}

    def reserve_remote_dispatch(self, agent_token: str, job_id: str, lease_id: str,
                                lease_generation: int) -> dict[str, Any]:
        """Fence a worker and persist dispatch intent before any effect can be delivered."""
        now = time.time()
        with self.transaction() as tx:
            job = tx.execute("SELECT * FROM queue_jobs WHERE job_id=?", (job_id,)).fetchone()
            if job is None:
                raise NotFound("Queue job was not found.")
            authenticated_grant = self._validate_authority(tx, agent_token, job["tool_id"], now=now)
            if authenticated_grant["grant_id"] != job["grant_id"]:
                raise AuthorityDenied("Queue job belongs to a different grant.")
            if (job["state"] != "LEASED" or job["lease_id"] != lease_id or
                    job["lease_generation"] != lease_generation or job["lease_until"] <= now):
                raise AuthorityDenied("Queue lease is stale or expired.")
            route = tx.execute("SELECT route_revision,descriptor_hash FROM tools WHERE tool_id=?",
                               (job["tool_id"],)).fetchone()
            if (route is None or route["route_revision"] != job["route_revision"] or
                    route["descriptor_hash"] != job["descriptor_hash"]):
                raise ScopeDenied("Queued work is bound to a stale tool registration revision.")
            grant = tx.execute("SELECT * FROM grants WHERE grant_id=?", (job["grant_id"],)).fetchone()
            dispatch_id = _id()
            seq = _event(tx, "REMOTE_DISPATCH_RESERVED", dispatch_id,
                         {"grant_id": grant["grant_id"], "tool_id": job["tool_id"],
                          "job_id": job_id, "lease_generation": lease_generation})
            tx.execute(
                "INSERT INTO remote_dispatches "
                "(dispatch_id,grant_id,grant_epoch,tool_id,request_digest,arguments_json,"
                "idempotency_key,state,reserve_seq,evidence_id,route_revision,descriptor_hash) "
                "VALUES(?,?,?,?,?,?,?,'DISPATCH_RESERVED',?,NULL,?,?)",
                (dispatch_id, grant["grant_id"], grant["epoch"], job["tool_id"],
                 job["request_digest"], job["arguments_json"], job["idempotency_key"], seq,
                 job["route_revision"], job["descriptor_hash"]),
            )
            tx.execute("UPDATE queue_jobs SET dispatch_id=?,state='DISPATCH_RESERVED',lease_until=NULL "
                       "WHERE job_id=?", (dispatch_id, job_id))
            tx.execute("UPDATE cooperative_obligations SET dispatch_id=?,state='DISPATCH_RESERVED' "
                       "WHERE job_id=? AND state='ADMITTED'", (dispatch_id, job_id))
            return {"job_id": job_id, "dispatch_id": dispatch_id, "state": "DISPATCH_RESERVED",
                    "reserve_seq": seq,
                    "dispatch_semantics": "durable intent; physical delivery is not established"}

    def mark_remote_dispatch_inflight(self, agent_token: str, job_id: str,
                                      dispatch_id: str) -> dict[str, Any]:
        """Revalidate current authority immediately before an adapter sends upstream."""
        with self.transaction() as tx:
            job = tx.execute("SELECT * FROM queue_jobs WHERE job_id=?", (job_id,)).fetchone()
            if job is None or job["dispatch_id"] != dispatch_id:
                raise NotFound("Reserved dispatch was not found for this queue job.")
            grant = self._validate_authority(tx, agent_token, job["tool_id"], now=time.time())
            if grant["grant_id"] != job["grant_id"]:
                raise AuthorityDenied("Dispatch belongs to a different grant.")
            if job["state"] != "DISPATCH_RESERVED":
                raise AuthorityDenied("Dispatch is no longer reserved for delivery.")
            route = tx.execute("SELECT route_revision,descriptor_hash FROM tools WHERE tool_id=?",
                               (job["tool_id"],)).fetchone()
            if (route is None or route["route_revision"] != job["route_revision"] or
                    route["descriptor_hash"] != job["descriptor_hash"]):
                raise ScopeDenied("Reserved work is bound to a stale tool registration revision.")
            cursor = tx.execute("UPDATE queue_jobs SET state='IN_FLIGHT' WHERE job_id=? "
                                "AND dispatch_id=? AND state='DISPATCH_RESERVED'",
                                (job_id, dispatch_id))
            if cursor.rowcount != 1:
                raise AuthorityDenied("Dispatch state changed before delivery.")
            seq = _event(tx, "REMOTE_DISPATCH_IN_FLIGHT", dispatch_id,
                         {"job_id": job_id, "grant_id": grant["grant_id"],
                          "grant_epoch": grant["epoch"]})
            tx.execute("UPDATE cooperative_obligations SET state='IN_FLIGHT' "
                       "WHERE job_id=? AND dispatch_id=? AND state='DISPATCH_RESERVED'",
                       (job_id, dispatch_id))
            return {"job_id": job_id, "dispatch_id": dispatch_id,
                    "state": "IN_FLIGHT", "inflight_seq": seq}

    def execute_cooperative_remote(self, agent_token: str, job_id: str,
                                   dispatch_id: str) -> dict[str, Any]:
        """Commit one explicitly registered sink operation under its stable Broker job identity."""
        with self.transaction() as tx:
            job = tx.execute("SELECT * FROM queue_jobs WHERE job_id=? AND dispatch_id=?",
                             (job_id, dispatch_id)).fetchone()
            if job is None:
                raise NotFound("Cooperative queue dispatch was not found.")
            grant = self._validate_authority(tx, agent_token, job["tool_id"], now=time.time())
            if grant["grant_id"] != job["grant_id"] or job["state"] != "IN_FLIGHT":
                raise AuthorityDenied("Cooperative dispatch is not currently authorized in flight.")
            obligation = tx.execute("SELECT * FROM cooperative_obligations WHERE job_id=?",
                                    (job_id,)).fetchone()
            if (obligation is None or obligation["state"] != "IN_FLIGHT"
                    or obligation["dispatch_id"] != dispatch_id):
                raise ScopeDenied("No current trusted cooperative route is bound to this operation.")
            route = tx.execute("SELECT route_revision,descriptor_hash FROM tools WHERE tool_id=?",
                                (job["tool_id"],)).fetchone()
            binding = tx.execute("SELECT * FROM cooperative_routes WHERE tool_id=?",
                                 (job["tool_id"],)).fetchone()
            if (route is None or binding is None or binding["sink_id"] != obligation["sink_id"]
                    or route["route_revision"] != obligation["route_revision"]
                    or route["descriptor_hash"] != binding["descriptor_hash"]):
                raise ScopeDenied("Cooperative route changed after operation admission.")
            sink = tx.execute("SELECT * FROM trusted_sinks WHERE sink_id=?",
                              (obligation["sink_id"],)).fetchone()
            if sink is None or sink["broker_id"] != self.broker_id:
                raise ScopeDenied("Trusted cooperative sink registration is missing or mismatched.")
            payload = {"tool_id": job["tool_id"], "route_revision": job["route_revision"],
                       "descriptor_hash": job["descriptor_hash"],
                       "arguments": json.loads(job["arguments_json"])}
            expected_digest = obligation["payload_digest"]
            if canonical_digest(payload) != expected_digest:
                raise ScopeDenied("Cooperative operation payload no longer matches its obligation.")
            sink_data = {"endpoint": sink["endpoint"], "sink_id": sink["sink_id"],
                         "key_file_path": sink["key_file_path"], "credential_id": sink["credential_id"]}
            expected_epoch = obligation["grant_epoch"]
        key = load_key_file(Path(sink_data["key_file_path"]))
        client = RemoteFenceClient(sink_data["endpoint"], sink_data["sink_id"], key,
                                   broker_id=self.broker_id,
                                   timeout=min(3.0, self.timeout_seconds))
        reservation = client.request("/v1/operations/reserve", {
            "operation_id": job_id, "grant_id": grant["grant_id"],
            "epoch": expected_epoch, "payload": payload,
        }, method="POST")
        state = reservation.get("state")
        result = reservation
        if state == "RESERVED":
            result = client.request(f"/v1/operations/{job_id}/commit", {}, method="POST")
        proof = result.get("evidence")
        if (not isinstance(proof, dict) or not verify_evidence(key, proof, sink_data["sink_id"])
                or proof.get("broker_id") != self.broker_id
                or proof.get("operation_id") != job_id
                or proof.get("grant_id") != grant["grant_id"]
                or proof.get("epoch") != expected_epoch
                or proof.get("payload_digest") != expected_digest
                or proof.get("state") not in {"COMMITTED", "DENIED_FENCED"}):
            raise ScopeDenied("Sink response did not include matching authenticated terminal evidence.")
        with self.transaction() as tx:
            current = tx.execute("SELECT state,terminal_json FROM cooperative_obligations WHERE job_id=?",
                                 (job_id,)).fetchone()
            if current is None:
                raise NotFound("Cooperative obligation disappeared.")
            if current["state"] == "RESOLVED":
                existing = json.loads(current["terminal_json"])
                if existing != proof:
                    raise IdempotencyConflict("Sink terminal evidence conflicts with Broker history.")
                return {"job_id": job_id, "state": existing["state"], "evidence": existing,
                        "effect_id": existing.get("effect_id"), "duplicate": True}
            if current["state"] != "IN_FLIGHT":
                # A concurrent revocation owns the state transition; do not overwrite its receipt.
                raise AuthorityRevoked("Revocation raced with the cooperative sink response.")
            terminal = "COMMITTED" if proof["state"] == "COMMITTED" else "DENIED_FENCED"
            tx.execute("UPDATE cooperative_obligations SET state='RESOLVED',terminal_state=?,terminal_json=? "
                       "WHERE job_id=? AND state='IN_FLIGHT'", (terminal, _json(proof), job_id))
            tx.execute("UPDATE queue_jobs SET state='TERMINAL_CONFIRMED' WHERE job_id=?", (job_id,))
            seq = _event(tx, "COOPERATIVE_OPERATION_TERMINAL", job_id,
                         {"sink_id": sink_data["sink_id"], "state": terminal,
                          "effect_id": proof.get("effect_id")})
            if proof["state"] == "COMMITTED":
                evidence_id = _id()
                document = {"issuer": sink_data["sink_id"], "operation_id": job_id,
                            "grant_id": grant["grant_id"], "epoch": expected_epoch,
                            "payload_digest": expected_digest, "effect_id": proof["effect_id"],
                            "relative_to_broker_cutoff": "UNORDERED", "auth": proof["auth"]}
                tx.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,?,?)",
                    (evidence_id, dispatch_id, sink_data["sink_id"], terminal,
                     "verified_remote_sink", seq, _json(document)))
                tx.execute("UPDATE remote_dispatches SET state='EFFECT_COMMITTED',evidence_id=? "
                           "WHERE dispatch_id=?", (evidence_id, dispatch_id))
            return {"job_id": job_id, "state": terminal, "evidence": proof,
                    "effect_id": proof.get("effect_id"), "duplicate": False}

    def mark_remote_dispatch_ambiguous(self, agent_token: str, job_id: str,
                                       dispatch_id: str, reason: str) -> dict[str, Any]:
        """Record uncertainty for the authenticated job owner; never claims the effect stopped."""
        if reason not in {"timeout", "cancelled", "transport_failure"}:
            raise InvalidRequest("Unsupported ambiguity reason.")
        with self.transaction() as tx:
            credential = tx.execute("SELECT grant_id FROM credentials WHERE token_digest=?",
                                    (_digest(agent_token),)).fetchone()
            job = tx.execute("SELECT * FROM queue_jobs WHERE job_id=? AND dispatch_id=?",
                             (job_id, dispatch_id)).fetchone()
            if credential is None or job is None or credential["grant_id"] != job["grant_id"]:
                raise AuthorityDenied("Dispatch does not belong to this agent capability.")
            if job["state"] not in {"IN_FLIGHT", "AMBIGUOUS"}:
                raise AuthorityDenied("Only a dispatched operation can become ambiguous.")
            tx.execute("UPDATE queue_jobs SET state='AMBIGUOUS',last_error=? WHERE job_id=?",
                       (reason, job_id))
            tx.execute("UPDATE remote_dispatches SET state='AMBIGUOUS' WHERE dispatch_id=? "
                       "AND state='DISPATCH_RESERVED'", (dispatch_id,))
            _event(tx, "REMOTE_DISPATCH_OUTCOME_UNKNOWN", dispatch_id,
                   {"reason": reason, "effect_stopped": False})
            return {"job_id": job_id, "dispatch_id": dispatch_id, "state": "AMBIGUOUS",
                    "effect_stopped": False, "automatic_retry": False}

    def recover_queue_after_restart(self) -> dict[str, int]:
        """Recover only known-undispatched leases; reserved external work becomes ambiguous."""
        counts = {"requeued": 0, "fenced": 0, "ambiguous": 0}
        with self.transaction() as tx:
            rows = tx.execute("SELECT * FROM queue_jobs WHERE state IN "
                              "('LEASED','DISPATCH_RESERVED','IN_FLIGHT') ORDER BY job_id").fetchall()
            now = time.time()
            for job in rows:
                if job["state"] == "LEASED":
                    try:
                        self._validate_stored_grant(tx, job["grant_id"], job["grant_epoch"],
                                                    job["tool_id"], now)
                    except AuthorityDenied:
                        tx.execute("UPDATE queue_jobs SET state='FENCED',lease_id=NULL,lease_until=NULL "
                                   "WHERE job_id=?", (job["job_id"],))
                        counts["fenced"] += 1
                    else:
                        tx.execute("UPDATE queue_jobs SET state='QUEUED',lease_id=NULL,lease_until=NULL "
                                   "WHERE job_id=?", (job["job_id"],))
                        counts["requeued"] += 1
                else:
                    tx.execute("UPDATE queue_jobs SET state='AMBIGUOUS' WHERE job_id=?",
                               (job["job_id"],))
                    tx.execute("UPDATE remote_dispatches SET state='AMBIGUOUS' WHERE dispatch_id=? "
                               "AND state='DISPATCH_RESERVED'", (job["dispatch_id"],))
                    tx.execute("UPDATE cooperative_obligations SET state='UNKNOWN' "
                               "WHERE job_id=? AND state IN ('DISPATCH_RESERVED','IN_FLIGHT')",
                               (job["job_id"],))
                    counts["ambiguous"] += 1
                recovered_state = ("FENCED" if job["state"] == "LEASED" and
                                   tx.execute("SELECT state FROM queue_jobs WHERE job_id=?",
                                              (job["job_id"],)).fetchone()[0] == "FENCED" else
                                   "QUEUED" if job["state"] == "LEASED" else "AMBIGUOUS")
                _event(tx, "QUEUE_RECOVERED", job["job_id"], {"state": recovered_state})
        return counts

    def _validate_stored_grant(self, tx: sqlite3.Connection, grant_id: str, epoch: int,
                               tool_id: str, now: float) -> None:
        grant = tx.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        if grant is None or grant["epoch"] != epoch or grant["state"] != "ACTIVE" or grant["expires_at"] <= now:
            raise AuthorityRevoked("Queued grant is no longer valid.")
        run = tx.execute("SELECT status,workspace_id FROM runs WHERE run_id=?",
                         (grant["run_id"],)).fetchone()
        principal = tx.execute("SELECT status FROM principals WHERE principal_id=?",
                               (grant["subject_principal"],)).fetchone()
        if (run is None or run["status"] != "ACTIVE" or run["workspace_id"] != grant["workspace_id"] or
                principal is None or principal["status"] != "ACTIVE"):
            raise AuthorityRevoked("Queued run or principal is no longer valid.")
        self._validate_authority_for_grant(tx, grant, tool_id, now)

    def _validate_authority_for_grant(self, tx: sqlite3.Connection, grant: sqlite3.Row,
                                      tool_id: str, now: float) -> None:
        if tool_id not in json.loads(grant["scopes_json"]):
            raise ScopeDenied("Queued grant no longer includes this tool.")
        tool = tx.execute("SELECT route_revision,descriptor_hash FROM tools WHERE tool_id=?",
                          (tool_id,)).fetchone()
        approved = tx.execute("SELECT route_revision,descriptor_hash FROM grant_tool_versions "
                              "WHERE grant_id=? AND tool_id=?", (grant["grant_id"], tool_id)).fetchone()
        if (tool is None or approved is None or tool["route_revision"] != approved["route_revision"] or
                tool["descriptor_hash"] != approved["descriptor_hash"]):
            raise ScopeDenied("Queued grant is bound to a stale route revision.")
        current = grant
        depth = 0
        while current["parent_id"] is not None:
            depth += 1
            if depth > MAX_GRANT_DEPTH:
                raise AuthorityDenied("Grant lineage exceeds its depth limit.")
            parent = tx.execute("SELECT * FROM grants WHERE grant_id=?", (current["parent_id"],)).fetchone()
            if (parent is None or parent["state"] != "ACTIVE" or parent["expires_at"] <= now or
                    parent["epoch"] != current["parent_epoch_at_issue"]):
                raise AuthorityRevoked("Queued grant ancestor is no longer valid.")
            if (parent["run_id"] != current["run_id"] or
                    parent["workspace_id"] != current["workspace_id"] or
                    not set(json.loads(current["scopes_json"])).issubset(
                        json.loads(parent["scopes_json"])) or
                    current["expires_at"] > parent["expires_at"]):
                raise AuthorityDenied("Queued grant lineage violates parent constraints.")
            current = parent

    def deliver_mock_remote(self, dispatch_id: str) -> dict[str, Any]:
        """Commit a harmless effect to an independent mock sink, even after broker revocation."""
        db = self._connect()
        try:
            dispatch = db.execute(
                "SELECT dispatch_id FROM remote_dispatches WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
            if dispatch is None:
                raise NotFound("Remote dispatch was not found.")
            # The registered mock models a non-cooperative sink: an old reservation can arrive late.
            operation = db.execute(
                "SELECT arguments_json FROM remote_dispatches WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
            arguments = json.loads(operation["arguments_json"])
            db.close()
        except Exception:
            db.close()
            raise
        remote = self._connect_remote()
        try:
            remote.execute("BEGIN IMMEDIATE")
            prior = remote.execute(
                "SELECT * FROM remote_effects WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
            if prior:
                remote.commit()
                return dict(prior)
            effect_id = _id()
            remote.execute(
                "INSERT INTO remote_effects VALUES(?,?,?,?,?)",
                (effect_id, dispatch_id, arguments["document_id"], arguments["content"], time.time()),
            )
            remote.commit()
            return dict(remote.execute(
                "SELECT * FROM remote_effects WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone())
        except Exception:
            remote.rollback()
            raise
        finally:
            remote.close()

    def simulate_mock_timeout_after_effect(self, dispatch_id: str) -> dict[str, Any]:
        """Test-only fault hook: the independent sink commits but the caller observes timeout."""
        self.deliver_mock_remote(dispatch_id)
        with self.transaction() as tx:
            dispatch = tx.execute("SELECT * FROM remote_dispatches WHERE dispatch_id=?",
                                  (dispatch_id,)).fetchone()
            if dispatch is None:
                raise NotFound("Remote dispatch was not found.")
            tx.execute("UPDATE remote_dispatches SET state='AMBIGUOUS' WHERE dispatch_id=? "
                       "AND evidence_id IS NULL", (dispatch_id,))
            tx.execute("UPDATE queue_jobs SET state='AMBIGUOUS' WHERE dispatch_id=? "
                       "AND state<>'TERMINAL_CONFIRMED'", (dispatch_id,))
            _event(tx, "REMOTE_TIMEOUT_AFTER_EFFECT", dispatch_id,
                   {"transport_result": "TIMEOUT", "effect_claimed_by_caller": False})
        return {"dispatch_id": dispatch_id, "transport_result": "TIMEOUT",
                "effect_status": "UNKNOWN", "automatic_retry": False}

    def simulate_mock_response_before_deferred_effect(self, dispatch_id: str) -> dict[str, Any]:
        """Test-only upstream that acknowledges now but commits its actual effect later."""
        with self.transaction() as tx:
            dispatch = tx.execute("SELECT * FROM remote_dispatches WHERE dispatch_id=?",
                                  (dispatch_id,)).fetchone()
            if dispatch is None:
                raise NotFound("Remote dispatch was not found.")
            tx.execute("UPDATE queue_jobs SET state='IN_FLIGHT' WHERE dispatch_id=? "
                       "AND state='DISPATCH_RESERVED'", (dispatch_id,))
            _event(tx, "REMOTE_ACK_BEFORE_DEFERRED_EFFECT", dispatch_id,
                   {"response": "SUCCESS", "effect_committed": False})
        return {"dispatch_id": dispatch_id, "response": "SUCCESS",
                "effect_observed": False, "closure_established": False}

    def request_mock_cancel(self, operator_token: str, dispatch_id: str) -> dict[str, Any]:
        """Test-only cooperative cancel request; never means the sink stopped."""
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            dispatch = tx.execute("SELECT * FROM remote_dispatches WHERE dispatch_id=?",
                                  (dispatch_id,)).fetchone()
            if dispatch is None:
                raise NotFound("Remote dispatch was not found.")
            tx.execute("UPDATE remote_dispatches SET state='AMBIGUOUS' WHERE dispatch_id=? "
                       "AND evidence_id IS NULL", (dispatch_id,))
            tx.execute("UPDATE queue_jobs SET state='AMBIGUOUS',last_error='cancel_requested' "
                       "WHERE dispatch_id=? AND state<>'TERMINAL_CONFIRMED'", (dispatch_id,))
            _event(tx, "REMOTE_CANCEL_REQUESTED", dispatch_id,
                   {"request_accepted": True, "effect_stopped": False})
        return {"dispatch_id": dispatch_id, "cancel_state": "REQUESTED",
                "effect_state": "UNKNOWN", "proof_of_stop": False}

    def record_mock_remote_evidence(self, operator_token: str, dispatch_id: str) -> dict[str, Any]:
        """Import only independently observed mock-sink evidence; agent evidence is not accepted."""
        auth_db = self._connect()
        try:
            self._operator(auth_db, operator_token)
        finally:
            auth_db.close()
        remote = self._connect_remote()
        try:
            effect = remote.execute(
                "SELECT * FROM remote_effects WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
            if effect is None:
                raise InvalidRequest("Mock sink has no matching effect to attest.")
            observed = dict(effect)
        finally:
            remote.close()
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            dispatch = tx.execute(
                "SELECT * FROM remote_dispatches WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
            if dispatch is None:
                raise NotFound("Remote dispatch was not found.")
            if dispatch["evidence_id"]:
                existing = tx.execute("SELECT payload_json FROM evidence WHERE evidence_id=?",
                                      (dispatch["evidence_id"],)).fetchone()
                observed_payload = {"effect_id": observed["effect_id"],
                    "content_digest": _digest(observed["content"]),
                    "effect_committed_at": observed["committed_at"],
                    "relative_to_broker_cutoff": "UNORDERED"}
                if existing and json.loads(existing["payload_json"]) == observed_payload:
                    return {"evidence_id": dispatch["evidence_id"], "state": dispatch["state"],
                            "receipt": self._latest_receipt_for_grant(tx, dispatch["grant_id"]),
                            "duplicate": True}
                observed_json = _json(observed_payload)
                conflict_digest = _digest(observed_json)
                prior_conflict = tx.execute(
                    "SELECT conflict_id FROM evidence_conflicts WHERE dispatch_id=? AND observed_digest=?",
                    (dispatch_id, conflict_digest),
                ).fetchone()
                if prior_conflict:
                    return {"evidence_id": dispatch["evidence_id"], "state": "CONFLICT",
                            "receipt": self._latest_receipt_for_grant(tx, dispatch["grant_id"]),
                            "duplicate": True}
                conflict_id = _id()
                _event(tx, "TRUSTED_EVIDENCE_CONFLICT", dispatch_id,
                       {"previous_evidence_id": dispatch["evidence_id"],
                        "observed_digest": conflict_digest})
                tx.execute("INSERT INTO evidence_conflicts VALUES(?,?,?,?,?,?,?)",
                           (conflict_id, dispatch_id, dispatch["evidence_id"], conflict_digest,
                            "independent_mock_sink_oracle", time.time(), observed_json))
                revocation = tx.execute("SELECT revocation_id FROM revocations WHERE grant_id=?",
                                        (dispatch["grant_id"],)).fetchone()
                receipt = self._create_receipt(tx, revocation["revocation_id"]) if revocation else None
                return {"evidence_id": dispatch["evidence_id"], "state": "CONFLICT",
                        "conflict_id": conflict_id, "receipt": receipt}
            evidence_id = _id()
            seq = _event(tx, "TRUSTED_MOCK_SINK_EVIDENCE", dispatch_id,
                         {"effect_id": observed["effect_id"], "outcome": "EFFECT_COMMITTED"})
            tx.execute(
                "INSERT INTO evidence VALUES(?,?,'aegis_mock_sink_observer','EFFECT_COMMITTED',?,?,?)",
                (evidence_id, dispatch_id, "independent_mock_sink_oracle", seq,
                 _json({"effect_id": observed["effect_id"],
                        "content_digest": _digest(observed["content"]),
                        "effect_committed_at": observed["committed_at"],
                        "relative_to_broker_cutoff": "UNORDERED"})),
            )
            tx.execute(
                "UPDATE remote_dispatches SET state='EFFECT_COMMITTED',evidence_id=? WHERE dispatch_id=?",
                (evidence_id, dispatch_id),
            )
            tx.execute("UPDATE queue_jobs SET state='TERMINAL_CONFIRMED',lease_id=NULL,lease_until=NULL "
                       "WHERE dispatch_id=?", (dispatch_id,))
            revocation = tx.execute(
                "SELECT revocation_id FROM revocations WHERE grant_id=?", (dispatch["grant_id"],)
            ).fetchone()
            if revocation is None:
                return {"evidence_id": evidence_id, "state": "EFFECT_COMMITTED", "receipt": None}
            receipt = self._create_receipt(tx, revocation["revocation_id"])
            return {"evidence_id": evidence_id, "state": "EFFECT_COMMITTED", "receipt": receipt}

    def _latest_receipt_for_grant(self, tx: sqlite3.Connection, grant_id: str) -> dict[str, Any]:
        revocation = tx.execute("SELECT revocation_id FROM revocations WHERE grant_id=?", (grant_id,)).fetchone()
        return self._receipt_for(tx, revocation["revocation_id"]) if revocation else {}

    def mock_remote_effects(self) -> list[dict[str, Any]]:
        remote = self._connect_remote()
        try:
            return [dict(row) for row in remote.execute(
                "SELECT * FROM remote_effects ORDER BY committed_at,effect_id"
            ).fetchall()]
        finally:
            remote.close()

    def _receipt_for(self, tx: sqlite3.Connection, revocation_id: str) -> dict[str, Any]:
        if tx.execute(
            "SELECT 1 FROM revocations WHERE revocation_id=?", (revocation_id,)
        ).fetchone() is None:
            raise NotFound("Revocation was not found.")
        row = tx.execute(
            "SELECT body_json FROM receipts WHERE revocation_id=? ORDER BY revision DESC LIMIT 1",
            (revocation_id,),
        ).fetchone()
        if row:
            return json.loads(row["body_json"])
        return self._create_receipt(tx, revocation_id)

    def receipt(self, operator_token: str, revocation_id: str) -> dict[str, Any]:
        with self.transaction() as tx:
            self._operator(tx, operator_token)
            return self._receipt_for(tx, revocation_id)

    def status(self, operator_token: str) -> dict[str, Any]:
        tx = self._connect()
        try:
            tx.execute("BEGIN")
            self._operator(tx, operator_token)
            return {
                "schema_version": 1,
                "broker_id": self.broker_id,
                "principals": tx.execute("SELECT count(*) FROM principals WHERE kind='agent'").fetchone()[0],
                "runs": tx.execute("SELECT count(*) FROM runs").fetchone()[0],
                "active_grants": tx.execute("SELECT count(*) FROM grants WHERE state='ACTIVE'").fetchone()[0],
                "revocations": tx.execute("SELECT count(*) FROM revocations").fetchone()[0],
                "effects": tx.execute("SELECT count(*) FROM effects").fetchone()[0],
                "sqlite_journal_mode": tx.execute("PRAGMA journal_mode").fetchone()[0],
            }
        finally:
            tx.close()

    def console_snapshot(self, operator_token: str) -> dict[str, Any]:
        """Return a bounded, payload-free operator view for the local read-only console."""
        tx = self._connect()
        try:
            tx.execute("BEGIN")
            self._operator(tx, operator_token)
            now = time.time()
            snapshot_seq = tx.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
            totals = {
                "grants": tx.execute("SELECT count(*) FROM grants").fetchone()[0],
                "operations": tx.execute("SELECT count(*) FROM operations").fetchone()[0],
                "dispatches": tx.execute("SELECT count(*) FROM remote_dispatches").fetchone()[0],
                "events": tx.execute("SELECT count(*) FROM events").fetchone()[0],
                "agents": tx.execute("SELECT count(*) FROM principals WHERE kind='agent'").fetchone()[0],
                "revocations": tx.execute("SELECT count(*) FROM revocations").fetchone()[0],
                "receipts": tx.execute("SELECT count(*) FROM receipts").fetchone()[0],
                "queue_jobs": tx.execute("SELECT count(*) FROM queue_jobs WHERE state IN "
                    "('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','AMBIGUOUS')").fetchone()[0],
            }
            grants = tx.execute(
                "SELECT g.grant_id,g.run_id,g.subject_principal,g.parent_id,g.scopes_json,g.epoch,"
                "g.expires_at,g.state,g.issued_seq,g.revoked_seq,p.status AS principal_status "
                "FROM grants g JOIN principals p ON p.principal_id=g.subject_principal "
                "ORDER BY g.issued_seq DESC LIMIT 500"
            ).fetchall()
            operations = tx.execute(
                "SELECT operation_id,grant_id,tool_id,state,admitted_seq,terminal_seq "
                "FROM operations ORDER BY admitted_seq DESC LIMIT 100"
            ).fetchall()
            dispatches = tx.execute(
                "SELECT dispatch_id,grant_id,tool_id,state,reserve_seq,evidence_id "
                "FROM remote_dispatches ORDER BY reserve_seq DESC LIMIT 100"
            ).fetchall()
            events = tx.execute(
                "SELECT seq,kind,subject_id,created_at FROM events ORDER BY seq DESC LIMIT 100"
            ).fetchall()
            tools = tx.execute(
                "SELECT tool_id,effect_class,route_kind,route_revision,schema_hash "
                "FROM tools ORDER BY tool_id LIMIT 500"
            ).fetchall()
            principals = tx.execute(
                "SELECT p.principal_id,p.status,COALESCE(pp.display_name,'') AS display_name,"
                "COALESCE(pp.description,'') AS description,COUNT(g.grant_id) AS grant_count "
                "FROM principals p LEFT JOIN grants g ON g.subject_principal=p.principal_id "
                "LEFT JOIN principal_profiles pp ON pp.principal_id=p.principal_id "
                "WHERE p.kind='agent' GROUP BY p.principal_id,p.status "
                "ORDER BY p.principal_id LIMIT 500"
            ).fetchall()
            revocations = tx.execute(
                "SELECT r.revocation_id,r.grant_id,r.target_epoch,r.cutoff_seq,r.requested_at,"
                "g.subject_principal,g.parent_id FROM revocations r JOIN grants g USING(grant_id) "
                "ORDER BY r.cutoff_seq DESC LIMIT 100"
            ).fetchall()
            receipts = tx.execute(
                "SELECT r.receipt_id,r.revocation_id,r.revision,r.outcome,r.created_seq,r.body_json "
                "FROM receipts r ORDER BY r.created_seq DESC LIMIT 300"
            ).fetchall()
            queued = tx.execute(
                "SELECT state,COUNT(*) count FROM queue_jobs WHERE state IN "
                "('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','AMBIGUOUS') "
                "GROUP BY state ORDER BY state"
            ).fetchall()
            queue_jobs = tx.execute(
                "SELECT job_id,grant_id,tool_id,state,attempt,dispatch_id,lease_generation,lease_until "
                "FROM queue_jobs WHERE state IN ('QUEUED','LEASED','DISPATCH_RESERVED','IN_FLIGHT','AMBIGUOUS') "
                "ORDER BY rowid LIMIT 500"
            ).fetchall()
            cooperative_routes = tx.execute(
                "SELECT r.tool_id,r.sink_id,r.route_revision,r.descriptor_hash,s.capability "
                "FROM cooperative_routes r JOIN trusted_sinks s USING(sink_id) "
                "ORDER BY r.tool_id LIMIT 200"
            ).fetchall()
            cooperative_status = {row["state"]: row["n"] for row in tx.execute(
                "SELECT state,count(*) n FROM cooperative_obligations GROUP BY state")}
            fence_status = {row["state"]: row["n"] for row in tx.execute(
                "SELECT state,count(*) n FROM fence_outbox GROUP BY state")}
            current_verifications = []
            for row in tx.execute("SELECT sink_id,grant_id,revocation_id,state,checked_at,"
                "last_successful_at,fence_generation,route_manifest_digest,detail_code "
                "FROM current_fence_verifications ORDER BY checked_at DESC LIMIT 500"):
                item = dict(row)
                if (item["state"] == "VERIFIED" and
                        now - (item["last_successful_at"] or 0) > CURRENT_FENCE_MAX_AGE_SECONDS):
                    item["state"] = "UNKNOWN"
                    item["detail_code"] = "VERIFICATION_STALE"
                current_verifications.append(item)
            receipt_views = []
            for row in receipts:
                body = json.loads(row["body_json"])
                receipt_views.append({
                    "receipt_id": row["receipt_id"], "revocation_id": row["revocation_id"],
                    "revision": row["revision"], "outcome": row["outcome"],
                    "created_seq": row["created_seq"], "cutoff_seq": body.get("cutoff_seq"),
                    "scope": body.get("scope"), "reason_codes": body.get("reason_codes", []),
                    "route_coverage": body.get("route_coverage", {"cooperative": [], "unfenced_mcp": []}),
                    "obligations": body.get("obligations", {}), "dimensions": body.get("dimensions", {}),
                    "historical_effect_counts": body.get("historical_effect_counts", {}),
                    "external_closure": body.get("external_closure", "UNKNOWN"),
                    "cooperative_fences": [{key: fence.get(key) for key in (
                        "sink_id", "grant_id", "target_epoch", "state", "attempts",
                        "last_error", "ack_digest")}
                        for fence in body.get("cooperative_fences", [])],
                    "observed_remote_effects": [
                        {key: effect.get(key) for key in (
                            "dispatch_id", "evidence_id", "effect_id", "effect_committed_at",
                            "relative_to_broker_cutoff") if key in effect}
                        for effect in body.get("observed_remote_effects", [])
                    ],
                })
            return {
                "schema_version": 1,
                "source": "authenticated broker snapshot; payloads and credentials omitted",
                "observed_at": now,
                "snapshot_seq": snapshot_seq,
                "bounds": {name: {"total": total, "included": min(total, cap), "complete": total <= cap}
                           for name, total, cap in (
                               ("grants", totals["grants"], 500),
                               ("operations", totals["operations"], 100),
                               ("dispatches", totals["dispatches"], 100),
                               ("events", totals["events"], 100),
                               ("agents", totals["agents"], 500),
                               ("revocations", totals["revocations"], 100),
                               ("receipts", totals["receipts"], 300),
                               ("queue_jobs", totals["queue_jobs"], 500),
                           )},
                "runtime": {
                    "grantfence_version": __version__,
                    "database_schema_version": int(tx.execute(
                        "SELECT value FROM meta WHERE key='schema_version'"
                    ).fetchone()[0]),
                    "database_journal_mode": tx.execute("PRAGMA journal_mode").fetchone()[0],
                    "transport": "loopback HTTP broker",
                },
                "status": {
                    "agents": tx.execute("SELECT count(*) FROM principals WHERE kind='agent'").fetchone()[0],
                    "active_grants": tx.execute("SELECT count(*) FROM grants WHERE state='ACTIVE' AND expires_at>?", (now,)).fetchone()[0],
                    "revoked_grants": tx.execute("SELECT count(*) FROM grants WHERE state='REVOKED'").fetchone()[0],
                    "expired_grants": tx.execute("SELECT count(*) FROM grants WHERE state='ACTIVE' AND expires_at<=?", (now,)).fetchone()[0],
                    "operations_total": tx.execute("SELECT count(*) FROM operations").fetchone()[0],
                    "effects_total": tx.execute("SELECT count(*) FROM effects").fetchone()[0],
                    "remote_reservations_total": tx.execute("SELECT count(*) FROM remote_dispatches").fetchone()[0],
                    "ambiguous_remote_dispatches": tx.execute(
                        "SELECT count(*) FROM remote_dispatches WHERE state IN ('DISPATCH_RESERVED','AMBIGUOUS')"
                    ).fetchone()[0],
                },
                "grants": [{**dict(row), "scopes": json.loads(row["scopes_json"]),
                            "display_state": ("REVOKED" if row["state"] == "REVOKED" else
                                "EXPIRED" if row["expires_at"] <= now else "ACTIVE")}
                           for row in grants],
                "agents": [dict(row) for row in principals],
                "revocations": [dict(row) for row in revocations],
                "tools": [dict(row) for row in tools],
                "operations": [dict(row) for row in operations],
                "dispatches": [dict(row) for row in dispatches],
                "receipts": receipt_views,
                "queue_obligations": [dict(row) for row in queued],
                "queue_jobs": [dict(row) for row in queue_jobs],
                "cooperative_closure": {
                    "routes": [dict(row) for row in cooperative_routes],
                    "obligations_by_state": cooperative_status,
                    "fences_by_state": fence_status,
                    "current_enforcement": current_verifications,
                    "current_verification_max_age_seconds": CURRENT_FENCE_MAX_AGE_SECONDS,
                    "trusted_sinks": tx.execute("SELECT count(*) FROM trusted_sinks").fetchone()[0],
                    "scope": "registered local reference sinks only",
                },
                "events": [dict(row) for row in reversed(events)],
            }
        finally:
            tx.close()

    def ready(self) -> dict[str, Any]:
        db = self._connect()
        try:
            version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if version is None or int(version["value"]) != SCHEMA_VERSION:
                raise sqlite3.DatabaseError("GrantFence schema is not ready.")
            return {
                "schema_version": 1,
                "ready": True,
                "database_schema_version": SCHEMA_VERSION,
                "broker_id": self.broker_id,
                "sqlite_journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
            }
        finally:
            db.close()

    def effects(self, operator_token: str) -> list[dict[str, Any]]:
        tx = self._connect()
        try:
            self._operator(tx, operator_token)
            return [dict(row) for row in tx.execute(
                "SELECT effect_id,operation_id,workspace_id,document_id,content,committed_seq "
                "FROM effects ORDER BY committed_seq"
            ).fetchall()]
        finally:
            tx.close()

    def export_receipt(self, operator_token: str, revocation_id: str,
                       revision: int | None = None) -> dict[str, Any]:
        tx = self._connect()
        try:
            self._operator(tx, operator_token)
            query = "SELECT body_json FROM receipts WHERE revocation_id=?"
            params: tuple[Any, ...] = (revocation_id,)
            if revision is not None:
                query += " AND revision=?"
                params = (revocation_id, revision)
            else:
                query += " ORDER BY revision DESC LIMIT 1"
            row = tx.execute(query, params).fetchone()
            if row is None:
                raise NotFound("Receipt revision was not found.")
            return json.loads(row["body_json"])
        finally:
            tx.close()

    def export_anchor(self, operator_token: str, sequence: int | None = None) -> dict[str, Any]:
        tx = self._connect()
        try:
            self._operator(tx, operator_token)
            if sequence is None:
                head = tx.execute("SELECT seq,event_hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            else:
                head = tx.execute("SELECT seq,event_hash FROM events WHERE seq=?", (sequence,)).fetchone()
                if head is None:
                    raise NotFound("Event sequence was not found.")
            return {"schema_version": 1, "chain_id": "local-aegis-events-v1",
                    "sequence": head["seq"] if head else 0,
                    "head_hash": head["event_hash"] if head else "0" * 64}
        finally:
            tx.close()

    def verify_event_chain(self, operator_token: str, anchor: dict[str, Any] | None = None) -> dict[str, Any]:
        tx = self._connect()
        try:
            self._operator(tx, operator_token)
            previous = "0" * 64
            checked = 0
            anchor_match: bool | None = None
            for row in tx.execute("SELECT * FROM events ORDER BY seq"):
                encoded = _json({"seq": row["seq"], "event_id": row["event_id"],
                    "kind": row["kind"], "subject_id": row["subject_id"],
                    "payload_json": row["payload_json"], "created_at": row["created_at"],
                    "previous_hash": previous})
                digest = _digest(encoded)
                if row["previous_hash"] != previous or row["event_hash"] != digest:
                    return {"valid": False, "error": "EVENT_CHAIN_MISMATCH", "sequence": row["seq"]}
                previous, checked = digest, row["seq"]
                if anchor and checked == anchor.get("sequence"):
                    anchor_match = (anchor.get("chain_id") == "local-aegis-events-v1" and
                                    hmac.compare_digest(anchor.get("head_hash", ""), digest))
                    if not anchor_match:
                        return {"valid": False, "error": "ANCHOR_MISMATCH", "sequence": checked}
            if anchor and anchor_match is None:
                return {"valid": False, "error": "ANCHOR_SEQUENCE_MISSING", "sequence": checked}
            return {"valid": True, "events_checked": checked, "anchor_match": anchor_match,
                    "limitations": ["A chain without an independently retained anchor can be rewritten."]}
        finally:
            tx.close()


def verify_receipt_file(receipt: dict[str, Any], anchor: dict[str, Any] | None = None) -> dict[str, Any]:
    """Offline integrity check; does not establish live closure or source authenticity."""
    if not isinstance(receipt, dict) or (anchor is not None and not isinstance(anchor, dict)):
        return {"valid": False, "error": "INVALID_DOCUMENT"}
    integrity = receipt.get("integrity")
    if receipt.get("schema_version") != 1 or not isinstance(integrity, dict):
        return {"valid": False, "error": "UNSUPPORTED_SCHEMA"}
    supplied = integrity.get("receipt_digest")
    unsigned = json.loads(_json(receipt))
    unsigned["integrity"].pop("receipt_digest", None)
    if not isinstance(supplied, str) or not hmac.compare_digest(supplied, _digest(_json(unsigned))):
        return {"valid": False, "error": "RECEIPT_DIGEST_MISMATCH"}
    anchor_match: bool | None = None
    if anchor is not None:
        anchor_match = (anchor.get("chain_id") == integrity.get("event_chain_id") and
                        anchor.get("sequence") == integrity.get("event_chain_seq") and
                        hmac.compare_digest(anchor.get("head_hash", ""),
                                            integrity.get("event_chain_head", "")))
        if not anchor_match:
            return {"valid": False, "error": "ANCHOR_MISMATCH", "anchor_match": False}
    return {"valid": True, "schema_valid": True, "receipt_digest_valid": True,
            "anchor_match": anchor_match,
            "live_closure_verified": False,
            "limitations": ["Offline integrity does not verify live closure or evidence source authenticity.",
                            "A locally stored hash chain requires an independently retained anchor."]}


def new_operator_token() -> str:
    """Generate an independent 256-bit operator capability for local state initialization."""
    return secrets.token_urlsafe(32)

