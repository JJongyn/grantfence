# External terminal evidence and fencing contract

This document defines the contract an external system would need to satisfy before GrantFence may
report that a previously admitted operation is closed. It is a design requirement, not an
implemented connector or a claim about any current MCP server.

## Required properties

An integration must provide a durable operation identity assigned before dispatch and enforce it
at the effect boundary. A revocation fence must be monotonic and scoped to the exact GrantFence grant,
route revision, and operation epoch. The sink must reject any operation whose fence is older than
the latest accepted fence, including work already queued in a transport, retry worker, or server
process.

The sink must expose authenticated, independently queryable terminal evidence. Evidence must bind
the operation ID, idempotency key, route revision, fence epoch, terminal outcome, and a monotonic
sink sequence. The query must establish that no delayed, retried, or already-running operation can
still produce an effect after the reported terminal state. A successful response, process exit,
timeout, cancellation request, or absence of an observed effect does not establish this property.

Evidence must be immutable or verifiably versioned, issued by the sink or a separately trusted
observer, and protected against replay, omission, and contradictory later observations. If the
system cannot provide these properties, GrantFence records `UNKNOWN` and denies new protected work for
that operation boundary until an operator resolves it with trustworthy evidence.

## Adapter obligations

An adapter must not retry after an ambiguous transport outcome unless the sink guarantees
idempotency for the same durable operation ID. It must preserve the operation ID across retries,
record transport failures as unknown, and import terminal evidence through an authenticated
operator or trusted evidence channel. Conflicting evidence must remain visible and prevent a
`CLOSED` result.

No existing MCP capability automatically satisfies this contract. Per-tool behavior must be
reviewed and tested before claiming external closure.
