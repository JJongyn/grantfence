# Durable mock queue and recovery (alpha)

The local mock-remote reference path uses `queue_jobs` in the authority SQLite database. Enqueue, lease acquisition, dispatch reservation, and state changes each commit through `BEGIN IMMEDIATE` and append a hash-linked event. The request is validated and authorized on enqueue, checked again on lease acquisition, and checked again in the same transaction that reserves dispatch. Worker identity comes from a bearer capability; a job can only be claimed or dispatched by the grant that owns it.

## States

```text
QUEUED -> LEASED -> DISPATCH_RESERVED -> IN_FLIGHT -> TERMINAL_CONFIRMED
   |          |                 |                                  \
   +-> FENCED +-> FENCED        +-> AMBIGUOUS                       +-> AMBIGUOUS
```

A lease has a random ID, monotonically increasing generation, bounded expiry and attempt count. A timed-out unreserved lease may be reclaimed; the generation changes and stale workers cannot reserve dispatch. Revocation fences `QUEUED` and `LEASED` jobs under the revoked lineage. It converts persisted dispatch reservations and in-flight work into `AMBIGUOUS`; it does not claim a physical send was stopped. The MCP proxy performs a distinct authority revalidation transition to `IN_FLIGHT` immediately before invoking the upstream SDK.

At broker startup, a `LEASED` job has no persisted dispatch reservation by construction, so recovery revalidates the stored grant and either returns it to `QUEUED` or marks it `FENCED`. A `DISPATCH_RESERVED`/`IN_FLIGHT` job becomes `AMBIGUOUS`, with no blind resend. A trusted mock sink observation can mark the job `TERMINAL_CONFIRMED`, but does not prove a remote service has no deferred work; the receipt stays `UNKNOWN` for that dispatch.

## Evidence semantics

The registered test observer accepts only evidence correlated to a known dispatch and reads it from the separate mock sink database; agent credentials cannot submit evidence. Identical repeat observations are idempotent. A conflicting observation is retained in `evidence_conflicts`, adds `EVIDENCE_CONFLICT`, and creates a conservative immutable receipt revision. The evidence kind `EFFECT_COMMITTED` is an irreversible historical fact in this mock, so age alone does not erase that fact. It is not a fresh `NO_FUTURE_EFFECTS` status and never establishes a remote fence; old observations therefore leave closure `UNKNOWN`. No remote status-poll evidence is accepted. Cryptographic authentication of a real remote issuer and a source watermark are not implemented; the local observer/database are inside this test's trusted boundary.

## Implementation boundary

The queue reservation and in-flight transitions are exposed to the authenticated owning agent through bounded loopback broker routes. There is no autonomous generic worker or operator CLI queue manager. The MCP proxy is optional and only supports one registered name/schema. The M2 remote effect sink is a separate local SQLite file; the M3 protocol test uses a separate local SDK server and fsynced JSONL effect sink. Broker crash/restart, transport timeout-after-effect, ignored cancellation, and delayed effects are exercised with deterministic local fault fixtures. These tests do not show that a real remote sink stops on cancellation, timeout or process exit.

Reproduce the current code paths from a checkout with `uv run --locked pytest -q tests/test_queue.py tests/test_mcp_races.py tests/test_mcp_stdio.py`. The tests use local fixtures and do not establish terminal behavior for arbitrary remote sinks. See the [MCP guide](mcp-stdio.md).
