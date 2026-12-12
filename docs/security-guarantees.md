# Security guarantees and current evidence

This page describes only behavior implemented and tested in the current alpha. `verified` means demonstrated for the named local path and tests; it does not generalize to another sink or prove absence of bypasses.

| Dimension | Current local SQLite sink | Separate mock remote sink |
|---|---|---|
| `observed` | `verified` in the CLI demo by querying the effects table | `verified` only by the local mock sink oracle |
| `intercepted` | `verified` for calls made through the broker's registered operation route | `verified` for calls made through the remote reservation route |
| `broker_enforced` | `verified` for tested exact scopes, expiry, lineage and revoke checks | `verified` for admission and reservation checks |
| `commit_fenced` | `verified` for tested commits sharing the authority database transaction | `unknown`; an existing reservation can still produce a mock effect |
| `closure_evidence` | `verified` only for a synchronous, same-database sink and recorded lineage | `unknown`; a response or observed effect does not prove a remote fence |
| `isolation_verified` | `unknown` | `unknown` |

The optional MCP adapter has a third, narrower evidence path: one official SDK v2.2.0 stdio client reached one explicitly registered GrantFence proxy and a separate official SDK test server. A before-revoke call produced one fsynced row in an independent JSONL sink; after revoke, the same client received `AUTHORITY_REVOKED` and the row count did not increase. A tool schema changed after discovery was rejected before it entered the broker queue. This verifies the tested local dispatch path only; an `IN_FLIGHT` marker cannot prove the upstream server stopped or cannot later produce an effect.

The local closure test covers a commit before revoke and denial after revoke, plus a concurrent race whose legal outcomes are either a pre-cutoff commit or denial. The receipt records prior effects; it does not reverse them. The separate mock demonstrates a durable dispatch reservation, denial of new reservations after revoke, a delayed mock effect, and evidence recorded in a later receipt revision. Broker sequence and mock sink time have no shared ordering source, so the relative effect timing is `UNORDERED` and the result remains `UNKNOWN`.

The M2 mock remote is a local SQLite fixture; the MCP SDK server and independent JSONL sink are also local test processes, not an actual external service. Cancellation requests and timeout are explicitly tested as non-proof of stopping the effect, but MCP cancellation and general network failure behavior have not been fully validated. Arbitrary remote work, same-user host isolation, and production suitability are not verified. Receipt digests and optional event checkpoints are integrity checks only; they do not validate current closure or evidence-source authenticity. See the [threat model](threat-model.md) and [compatibility matrix](compatibility.md).

