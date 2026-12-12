# Threat model (current alpha)

## Claimed boundary

The current reference path consists of the separate Python loopback broker process, its SQLite database, operator credential, and registered sinks. Agent input and agent bearer tokens are untrusted. Identity is taken from the token digest lookup, not request arguments. Authorization reads current database state for every protected operation and again before local effect insertion. The stdlib HTTP service binds only to `127.0.0.1`, requires separate operator or agent bearer tokens, rejects browser Origin and unexpected Host headers, bounds body size, worker concurrency and socket time, and takes a per-state-directory OS file lock. Request/access logs are suppressed.

SQLite `BEGIN IMMEDIATE` is the linearization mechanism for grant delegation, revocation, admission, and the local effect. The sink effect, terminal operation state, and event are committed together. No external I/O is performed inside that transaction.

## Explicit exclusions

The local same-user demo is not an OS security boundary. Arbitrary same-UID code can modify files, inspect process memory, access direct tool paths, or use downstream credentials already available to it. A narrowly scoped optional MCP stdio proxy is tested against local SDK processes; it is not network interception, an OS sandbox, a real external sink, distributed transaction, or rollback. Events use a canonical SHA-256 hash chain and exportable checkpoint. It detects changes only relative to an independently retained checkpoint; a database-only chain can be rewritten and recomputed. The loopback API itself is not an isolation boundary against same-UID code, which can read its token and database. A row in this database cannot prove that no unregistered host path exists.

`CLOSED` is scoped to the listed grant lineage and same-database demo sink. It means the local cooperative sink has no pending effect obligation under that scope at the receipt cutoff. It never says prior effects were undone, model execution stopped, or all system actions are impossible. It is not applicable to ordinary MCP/HTTP tools, where a pre-revoke dispatch may commit later.

## Controls present and tests

- Separate operator and agent bearer capabilities; generated with 256 bits of entropy; database stores only SHA-256 digests.
- State-changing operator routes are not exposed to agent credentials; no credentials are accepted in URLs; loopback only, no browser CORS, bounded body and worker count.
- Exact registered scope; no wildcard; bounded tool arguments and delegation depth; fail-closed unknown tool behavior.
- Grant epoch and ancestor checks; child scope and expiry are constrained by the parent.
- Immediate SQLite transactions serialize delegate/revoke and commit/revoke; foreign keys and unique idempotency/effect keys are enabled.
- Revocation persists, descendants are invalidated in the same transaction, and replay after restart is denied.
- See test files and the session report for exact executed results. Untested behavior is not a guarantee.

## Risks still open

Operator token storage and database permissions protect against other ordinary local accounts only insofar as the host filesystem permissions do; same-UID code can read them. There is no TLS/remote API, durable queue lease/reconciliation state machine, or real external evidence issuer. Independently retained checkpoints are required for tamper evidence. The operator API shares the local file trust boundary and is not intended for untrusted local users.

