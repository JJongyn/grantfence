# GrantFence Cooperative Remote Closure Protocol v1

This is the normative local reference profile for a cooperative effect sink. It does not apply to
arbitrary MCP servers, hosted APIs, shell commands, or services that do not implement the atomic
sink contract.

## Identities and records

- **Broker identity** is created once in the Broker database and survives restart.
- **Sink identity** is operator registered and persisted by the sink. The endpoint is explicitly
  configured and restricted to `http://127.0.0.1:<port>` in this profile.
- **Grant lineage** is the Broker grant and its descendants. Each grant has a monotonically
  increasing authority epoch.
- **Operation identity** is the durable Broker queue job ID. Its obligation binds the grant,
  epoch, sink, tool, route revision, descriptor fingerprint, and canonical payload digest.
- **Revocation identity and cutoff** are created in the Broker transaction. The cutoff is an
  event sequence in the Broker ledger; it is not comparable to the sink sequence.
- **Sink fence version** is the target grant epoch persisted by the sink. A fence can only advance.
- **Evidence revision** is an immutable Broker receipt revision. It records sink proofs and keeps
  earlier unknown or historical-effect observations intact.

## State transitions

1. The Broker checks authority and atomically persists a cooperative obligation with the queued
   operation before any dispatch is possible.
2. Revocation invalidates the grant lineage and freezes each affected `(grant, sink)` obligation
   set while committing the authority cutoff. It writes a durable fence outbox record in the same
   transaction.
3. Fence delivery is authenticated and idempotent. The Broker may deliver to up to four
   independently registered sinks concurrently. It verifies each response independently and
   persists each acknowledgement in a separate short transaction. One sink failure does not roll
   back the authority cutoff or discard another sink's valid acknowledgement. The sink installs the new epoch and resolves
   old reservations in the same transaction used by effect commits.
4. The Broker verifies the signed acknowledgement against its own complete outbox snapshot and
   trusted sink identity, then appends an immutable receipt revision.
5. Scoped external closure is supported only when every expected operation has a matching terminal
   proof and every required sink fence acknowledgement is valid. A grant lineage that also includes
   an unfenced generic MCP route remains `UNKNOWN`, even without a recorded generic dispatch. The
   receipt identifies cooperative and unfenced route IDs separately. Earlier committed effects remain historical;
   Broker and sink sequence numbers do not establish cross-system wall-clock ordering.

Broker authority cutoff, remote fence installation, terminal resolution of previous operations,
and scoped closure verification are distinct facts. The first fact alone never implies the last.

## Current enforcement challenge

The Broker can issue an authenticated `POST /v1/fences/current` request containing a fresh random
challenge and a bounded list of expected `(grant, epoch, revocation, cutoff, fence generation,
route manifest digest)` tuples. The reference sink returns an HMAC-authenticated status document
bound to that challenge and the configured Broker/sink identities. The Broker checks the current
fence row, the matching durable fence-history record, acknowledgement digest, generation, and the
Broker-frozen route manifest before persisting one of `VERIFIED`, `UNKNOWN`, `MISMATCH`, or
`QUARANTINED`. Challenge reuse is rejected as an untrusted current response. Unreachable sinks are
`UNKNOWN`; observable state differences do not update or rewrite historical receipts.

The latest current-state result is persisted separately from immutable receipt revisions. A
`VERIFIED` observation is treated as fresh for 60 seconds; an older observation is exposed as
`UNKNOWN` until challenged again. This is point-in-time evidence only. It is not continuous proof
that the sink stays online or retains the same state after the response. The profile cannot detect
privileged simultaneous rollback of Broker and sink databases, a dishonest sink with the shared
key, or execution that bypasses the Broker and registered sink contract. Generic MCP routes remain
outside this current cooperative verification scope.

## Authentication and retry

Requests and evidence use purpose-separated HMAC-SHA256 subkeys derived from the configured
256-bit shared key. The request MAC binds protocol version, Broker and sink IDs, HTTP method and
path, purpose, request ID, and canonical body digest. Evidence MACs bind the canonical evidence
document, including protocol version, issuer, Broker ID, grant, epoch, operation, payload digest,
and terminal state. This shared-secret profile authenticates between key holders; it is not
non-repudiation and does not protect against a compromised Broker or sink.

Fence outbox delivery is bounded and idempotent. Repeating a fence request with the same identity
and content returns the durable acknowledgement. A conflicting replay is rejected. The protocol
does not retry a new effect operation after an ambiguous result; reconciliation uses the stable
operation ID and durable sink state.

## Completeness and boundary

The expected obligation set comes only from the Broker database, never a dashboard snapshot or a
caller-supplied test fixture. Truncation, missing rows, stale route binding, invalid authentication,
conflicting evidence, unreachable sink, or unresolved terminal outcomes leave external closure
`UNKNOWN`. Generic MCP remains dispatch-only and `UNKNOWN` for external closure.

The reference sink must faithfully enforce the fence and effect commit inside one durable
transaction. Its SQLite database is separate from the Broker database and is inspected read-only
for independent test observation. The profile is local-only, single-host, and does not claim
coverage of effects outside the registered cooperating sink. Multi-sink closure is still a
single-host local reference profile, not an internet-facing distributed control plane.
