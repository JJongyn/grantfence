# Architecture overview

![GrantFence local architecture and explicitly scoped external boundaries](assets/architecture.svg)

This diagram shows the local architecture. The agent and configured upstream are not trusted to
make authorization decisions. The Broker is the authority point for explicitly registered tool
calls. Dashed paths are optional, scoped, or not qualified for general use.

## Request path

1. An Agent sends a protected tool call through a selected MCP stdio Proxy or framework adapter.
2. The adapter authenticates to the separate local Broker API. Agent input cannot choose its own
   identity, route registration, upstream command, or operator authority.
3. The Broker checks the registered tool scope, grant lineage, expiry and epoch, then records a
   durable reservation and revalidates authority at dispatch.
4. The MCP Proxy calls the configured upstream only after the Broker's dispatch decision. A generic
   upstream may still complete a previously dispatched operation after revocation.
5. The Broker records observations and receipt revisions. A registered cooperative sink can supply
   terminal evidence only under its explicit contract; an ordinary MCP result is not such evidence.

The Broker serializes local authority changes and supported transactional effects using SQLite
transactions. It does not hold a database transaction over network I/O. Production scheduling
remains FIFO; verification-aware scheduling was a NO-GO research result.

## Components and trust

- **Agent/framework runtime:** untrusted caller. It may choose whether and when to request a tool,
  but it does not decide whether the Broker authorizes that request.
- **MCP Proxy and framework adapters:** translation and routing. They carry the authenticated
  principal to the Broker; they are not an alternate authority store.
- **Broker and Security Kernel:** checks capability digests, exact scopes, lineage, expiry/epoch,
  queue state, revocation and dispatch. Operator operations use a separate authenticated API.
- **SQLite Authority Store:** durable grants, revocations, reservations, operations, receipts and
  event evidence. Local receipts provide integrity checks, not protection against a same-UID actor
  rewriting the complete local database and event chain.
- **Configured upstream:** external to the Broker transaction. A timeout, cancellation request,
  response, or process exit does not establish that a dispatched effect terminated.
- **Cooperative reference sink:** can verify a cutoff only when it owns the effect and atomically
  enforces the documented fence contract. It cannot retroactively fence arbitrary upstream tools.
- **Control Center:** reads a bounded Broker snapshot. Its preview can become stale; the Broker
  rechecks current sequence before the explicitly enabled local fixture mutation.
- **Runtime wrapper and Model Gateway:** optional experimental profile. Prior Debian testing was
  scoped to its recorded environment; exact a2 Debian qualification is `NOT_RUN`. Actual isolated
  LLM validation is `BLOCKED`.

## Evidence boundaries

Grant revocation and effect closure are separate outcomes. Revocation blocks new protected
reservations for the revoked lineage in the tested profile. Historical receipt validity answers
whether the recorded evidence supports that receipt revision. Current enforcement is a fresh,
time-bounded observation. Neither proves universal external cancellation or reverses a committed
effect.

Generic MCP closure remains `UNKNOWN` when the upstream has no trusted terminal-fencing contract.
The event hash chain has no independent remote anchor and does not protect against full same-UID
rewrites. Direct shell/Python/network calls, hosted tools, arbitrary framework paths, kernel or VM
escape, and resource-exhaustion protection are outside the established scope.

See the [threat model](threat-model.md), [security guarantees](security-guarantees.md),
[compatibility matrix](compatibility.md), and [operation recovery model](operation-recovery.md).
