# Cooperative Effect Fencing — Local Reference Profile

Status: experimental local integration. The Broker now supports an opt-in cooperative sink
registry, Broker-authored operation obligations, a durable fence outbox, purpose-separated HMAC
messages, and immutable receipt revisions for the local reference sink. The profile is loopback
only and is not production-ready. Arbitrary MCP servers remain dispatch-only and external closure
remains `UNKNOWN`.

The normative protocol is [Remote Closure Protocol v1](../contracts/remote-closure-v1.md).

## Trust boundary

The sink owns the final serialization point for protected effects and fence updates. GrantFence
revocation invalidates authority for future admission at the Broker; it does not retroactively stop
a request that already crossed the network. A receipt can record scoped external closure only after
the sink durably installs the matching fence and provides authenticated terminal evidence for the
complete Broker obligation set.

The sink process, its durable database, key custody, and atomic transaction path are trusted. HMAC
authenticates messages among holders of the shared secret; it is not non-repudiation and does not
protect against a compromised Broker or sink. Effects through unregistered paths are outside this
profile.

## Broker integration

Operators register a stable sink ID, an explicit `127.0.0.1` endpoint, a 0600 owner-owned key file,
a credential ID, and the `atomic_sqlite_v1` capability. The credential bytes are not stored in the
Broker database or exposed through diagnostics. Operators bind an approved MCP route to the sink.
Agent admission durably creates an obligation before dispatch with the queue job ID, grant, epoch,
route revision, descriptor fingerprint, sink, and canonical payload digest.

Revocation and fence outbox creation share one Broker SQLite transaction. Delivery happens outside
that transaction. The sink commit and fence update share one sink SQLite `BEGIN IMMEDIATE` lock.
Bounded retries repeat only idempotent fence requests. The Broker reconciler queries a stable
operation ID after response loss and never resubmits an ambiguous effect. Fence acknowledgements
are checked against the Broker-frozen obligation set before a new immutable receipt revision is
created.

## Evidence and closure

These remain four separate facts:

1. Broker authority cutoff.
2. Sink fence installation.
3. Terminal resolution of previously dispatched operations.
4. Scoped external closure verification.

Only step 4 can set `external_closure=SCOPED_VERIFIED`; ordinary MCP results, timeout, cancellation,
process exit, and absent observations do not establish it. Historical committed effects remain
recorded and cross-system ordering is `UNORDERED`. A missing, stale, conflicting, incomplete, or
unreachable sink proof leaves the receipt `UNKNOWN`.

The verified profile is local, single-host, and depends on the sink faithfully enforcing the
transaction contract. Multi-sink behavior has not been verified. This profile does not promise
global exactly-once behavior, synchronized clocks, rollback, universal external API control, or
retroactive cancellation.
