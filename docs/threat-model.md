# Threat model (current alpha)

## Claimed boundary

The current reference path consists of the separate Python loopback broker process, its SQLite database, operator credential, and registered sinks. Agent input and agent bearer tokens are untrusted. Identity is taken from the token digest lookup, not request arguments. Authorization reads current database state for every protected operation and again before local effect insertion. The stdlib HTTP service binds only to `127.0.0.1`, requires separate operator or agent bearer tokens, rejects browser Origin and unexpected Host headers, bounds body size, worker concurrency and socket time, and takes a per-state-directory OS file lock. Request/access logs are suppressed.

SQLite `BEGIN IMMEDIATE` is the linearization mechanism for grant delegation, revocation, admission, and the local effect. The sink effect, terminal operation state, and event are committed together. No external I/O is performed inside that transaction.

## Explicit exclusions

The local same-user demo is not an OS security boundary. Arbitrary same-UID code can modify files, inspect process memory, access direct tool paths, or use downstream credentials already available to it. A narrowly scoped optional MCP stdio proxy is tested against local SDK processes. The separate cooperative reference sink can attest only effects it owns; arbitrary upstream MCP handlers remain outside that fencing contract. Neither path is network interception, an OS sandbox, a distributed transaction, or a rollback mechanism. Events use a canonical SHA-256 hash chain and exportable checkpoint. It detects changes only relative to an independently retained checkpoint; a database-only chain can be rewritten and recomputed. The loopback API itself is not an isolation boundary against same-UID code, which can read its token and database. A row in this database cannot prove that no unregistered host path exists.

`CLOSED` is scoped to the listed grant lineage and same-database demo sink. It means the local cooperative sink has no pending effect obligation under that scope at the receipt cutoff. It never says prior effects were undone, model execution stopped, or all system actions are impossible. It is not applicable to ordinary MCP/HTTP tools, where a pre-revoke dispatch may commit later.

## Controls present and tests

- Separate operator and agent bearer capabilities; generated with 256 bits of entropy; database stores only SHA-256 digests.
- State-changing operator routes are not exposed to agent credentials; no credentials are accepted in URLs; loopback only, no browser CORS, bounded body and worker count.
- Exact registered scope; no wildcard; bounded tool arguments and delegation depth; fail-closed unknown tool behavior.
- Grant epoch and ancestor checks; child scope and expiry are constrained by the parent.
- Immediate SQLite transactions serialize delegate/revoke and commit/revoke; foreign keys and unique idempotency/effect keys are enabled.
- Revocation persists, descendants are invalidated in the same transaction, and replay after restart is denied.
- The durable queue uses expiring leases; an expired worker may still have a network request in flight, but its stale response is fenced from mutating newer Broker state. Lease counts are not a strict physical network concurrency limit.
- Current enforcement verification is challenge-bound and time-bounded (60 seconds). It is a point-in-time observation, not continuous proof.
- See the [public qualification summary](qualification.md) for reported results and the limits of their scope. Raw local evidence remains in the ignored `artifacts/` directory and is not linked as if it were part of the public source tree. Untested behavior is not a guarantee.

## Experimental macOS Runtime Isolation prototype

`grantfence runtime run` adds an opt-in, disposable process profile for macOS 14.6 arm64 using
`/usr/bin/sandbox-exec`. This host marks that utility deprecated. The command checks that the
selected Grant is active and belongs to the selected Agent before launch. That identity and Grant
association are host-side metadata; the child receives neither identity fields nor an Agent or
operator token. The SQLite database and `operator.token` directory are outside the child’s readable
paths. The Broker remains outside the sandbox.

The current profile grants read/write only to a newly created owner-only workspace, read access to
the small system executable/library paths required by the tested shell utilities, and no network
egress by default. When a loopback Broker endpoint is configured, it allows one local TCP port.
The tested Broker binds only `127.0.0.1`; unauthenticated Operator and Agent endpoints returned 401
from inside the profile. This port permission is not a credential and does not itself mediate a
protected Tool call. The current prototype deliberately does **not** start the MCP Proxy inside the
Agent boundary or make an Agent credential available there; framework mediation from this runtime
is therefore not implemented.

On this host, tests confirmed workspace write, denial of a configured synthetic protected path,
denial through a symlink and hard-link attempt, denial of the repository and a second runtime’s
workspace, no inheritance of a synthetic host environment secret, and network access limited to
the configured Broker port. Tests also confirmed the operator token file is unreadable and
unauthenticated Broker endpoints are rejected. These results are local to this host, the current
profile, the listed protected paths, and the tested utilities.

The profile is not a VM or a supported security product. `process*` permits child creation; normal
process-group cleanup was implemented, but a hostile child that deliberately daemonizes or escapes
the process group can outlive the foreground wrapper. We have not tested Seatbelt escape resistance,
TCC/keychain behavior, concurrent host-administrator action, macOS versions other than 14.6, or any
Linux backend. It does not protect files placed in the explicit system read allowlist. It does not
prove external effects ended. No actual Codex, LangChain, LangGraph, or OpenAI Agents SDK runtime was
launched under this profile.

### Runtime-bound MCP relay update

The opt-in `--agent-token-file` path starts a host-side relay outside the Seatbelt child. It binds a
random loopback port, accepts a 256-bit random relay capability from that child, and exposes only
the Broker-listed cooperative routes for the exact Agent token whose Grant and principal were
checked at launch. The privileged Broker Agent token is held by the host relay, not passed to the
child. Each MCP call enters the existing Broker dispatch queue/reserve/inflight/commit path, where
the Broker rechecks the current authority. No operator route, arbitrary forwarding, filesystem
operation, shell operation, or sink credential is exposed through the relay. The child can use its
relay capability as an untrusted, Grant-scoped capability and can invoke any route permitted by
that Grant while it remains active.

The integrated regression used two separate Seatbelt clients/Grants, actual MCP Streamable HTTP,
the existing Broker, and a separately inspected reference-sink database. It observed committed
effects before revocation, `AUTHORITY_REVOKED` and no queue growth for A afterward, and a committed
post-revocation effect for independent Grant B. A cooperative fence acknowledgement was verified
against the independent sink, yielding a scope-limited `CLOSED` receipt. It does not establish a
general-purpose framework runtime, Codex invocation, Linux isolation, all hostile child lifecycle
controls, or universal remote closure. See the dated runtime-mediation evidence and report.

## Risks still open

Operator token storage and database permissions protect against other ordinary local accounts only insofar as the host filesystem permissions do; same-UID code can read them. The durable queue, lease fencing, and cooperative multi-sink evidence protocol are local reference mechanisms. They are tested only for registered loopback sinks and do not provide an OS or distributed-system boundary. A trusted sink must enforce the shared transactional effect boundary and preserve its state. Independently retained checkpoints are required for event-ledger tamper evidence. The operator API shares the local file trust boundary and is not intended for untrusted local users.

