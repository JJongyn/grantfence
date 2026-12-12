# Aegis — M2 Closure Verification and Gated M3 Handoff

**Execution supplement to `AEGIS-MASTER-DEVELOPMENT-SPEC.md`**  
**Starting point:** 2026-12-10 M0/M1 implementation report  
**Target:** complete M2 and, only after its mandatory gate passes, start the actual local MCP stdio integration (M3).  
**Working name:** Aegis; no public release or package-name claim is authorized.

## 0. Instructions to the coding agent

Read the master specification, repository `AGENTS.md`, README, `docs/status.md`, current implementation, tests and `artifacts/2026-12-10-m0-m1/REPORT.md` before editing. Treat this supplement as a concrete execution order, not a replacement for the master specification. Preserve its invariants, threat model, existing API semantics and milestone gates. Inspect actual files and use their existing names rather than creating parallel implementations. The previous report is evidence of reported results, not a substitute for reproducing them.

Implement real code, tests and evidence. Do not merely create a plan or report. Fix discovered regressions. Work through the mandatory M2 tasks within the current session; proceed to bounded M3 work only when all M2 mandatory checks pass. Record blocked and unexecuted cases honestly. Do not ask for repeated approval of ordinary repository-local changes, isolated lightweight dependencies or local tests. Do not modify live user Agent/MCP configuration, use actual credentials or external systems, publish packages, push repositories, or make system-wide changes without approval.

The reported environment is MacBook Air M3 8GB. Reuse uv-managed CPython 3.12.14 if available; avoid the previously observed Anaconda/readline crash. No model, LLM API, GPU, Docker Desktop, Redis, frontend, or distributed deployment is required. Use bounded local subprocesses and serial test execution by default. Keep startup, queues, retries, timeouts and test duration bounded. Stop only test-owned processes when required. No sudo, no global config edits, no purging memory.

## 1. Preserve and reproduce the current baseline

The reported baseline is M0 PASS, M1 PASS only for the local reference sink, M2 PARTIAL, MCP NOT_RUN. Reported: 15 tests passing, Ruff passing, wheel install/demo success, local CLOSED and mock-remote UNKNOWN, aggregate process-tree RSS 75.11 MiB for one demo. Do not treat the single run as a benchmark.

- Record Git status, HEAD (if present), tracked/untracked changes and dependency versions; preserve user changes. No destructive reset, no unnecessary package restructuring.
- Read `src/aegis/store.py`, `src/aegis/runtime.py`, CLI, existing schema/migrations, receipts and tests. Map each M2 requirement to existing functionality or a missing implementation. Prefer incremental changes.
- Re-run existing tests, lint, demo, and inspect actual sink effects using a separate observer. Record commands, exit codes and test collection. Establish regression baseline before adding features. Existing test counts are historical, not an acceptance target.
- Audit broker auth separation, grant tree/ancestor checks, expiry, idempotency, operator-only revoke, loopback bind, state directory protection, bounded requests and single-daemon lock. Record any serious invariant violation and fix before extending M2. Never log raw tokens or secret-bearing arguments.
- Confirm existing local reference transaction serializes authority revocation and effect insertion using the same durable DB. If not, fix it before proceeding.

## 2. M2 architecture and non-negotiable semantics

Preserve the existing broker and SQLite store as the single authoritative kernel. Extend existing modules; illustrative separation is store/queue, operation state machine, evidence registry, closure evaluator, receipt serialization/verification and test-only sinks. Do not rewrite the whole project.

Model three independent questions: (1) can new authority or dispatch still be admitted? (2) can previously authorized work still cause protected effects? (3) what historical effects occurred? A successful revoke only establishes the first in the declared boundary; it does not answer the others by itself.

Use the existing schema and master spec, with additive, transactional migrations. Required durable information: operation ID, grant/epoch and ancestor identity, tool/registry version, canonical request digest, idempotency key, state, reservation/commit sequence, sink reference; queue job ID, due time, lease ID/generation, attempt, expiry, state; evidence issuer, correlation, outcome, scope, source/version/watermark; revocation target, cutoff and declared boundary; receipt ID/revision and linked evidence. Use foreign keys, unique constraints and checked transitions. Never use wall timestamps alone to decide local ordering or external commit ordering. Document schema migration and restart behavior. Missing/corrupt state must fail closed, not trigger silent reinitialization of an existing state store.

Operation lifecycle (use exact equivalent existing states if already implemented): QUEUED -> DISPATCH_RESERVED -> IN_FLIGHT -> TERMINAL_CONFIRMED or AMBIGUOUS. QUEUED can become FENCED; dispatched work may enter CANCEL_REQUESTED. Track effect outcome and timing independently. Terminal confirmation needs authoritative evidence for the relevant effect contract. A successful response, timeout, cancel acknowledgement, worker exit, or lease expiry alone does not establish absence of external effect.

## 3. Durable queue and leases

Implement durable enqueue and due-time selection for the registered harmless reference tools. Job creation and operation admission must be atomic; never acknowledge a queued operation that does not exist durably. A duplicate request under still-valid authority returns the same operation identity and cannot create a second job/effect. A conflicting request digest with the same idempotency key rejects. Check authority before returning cached results.

Claim work atomically using bounded lease duration and a fresh lease generation (or equivalent monotonic fencing value). A stale worker must not mutate job state or commit a local protected effect after a replacement lease is issued. Use an injected clock for deterministic lease-expiry tests, not arbitrary sleeps. A lease is not authority. Revalidate grant/ancestors/epoch/expiry/tool version at dispatch and at cooperative commit. Ensure the queue worker never trusts an allow decision cached at enqueue time. Bound retries and worker count.

When an operator revokes, atomically establish the cutoff, invalidate the target authority, and fence eligible queued work. No descendant can be admitted even if materialization is deferred. Claimed but provably undispatched jobs can be fenced; jobs with a durable dispatch reservation and insufficient evidence must remain unresolved conservatively. Do not relabel an ambiguous external operation as fenced/no effect merely because a lease expired. Revoked grants do not reactivate. Verify no retry after revoke.

For local effects, validate current lease and authority and commit the effect, terminal evidence, job status and event in the same serialized transaction. No network I/O in that transaction. For ordinary remote effects, persist a dispatch reservation before I/O, release transaction, then perform only the registered operation. Reservation is not proof of transmission. An old reservation may still cause effects after the revoke cutoff; do not assert physical delivery stopped. Document any narrower guarantee.

### Recovery matrix

| Durable state at process death | Required behavior after restart |
|---|---|
| QUEUED, no dispatch reservation | Revalidate authority; safe to reschedule only if valid |
| Claimed, no reservation, lease expired | Invalidate old lease, revalidate, reclaim only if definitively undispatched |
| DISPATCH_RESERVED / IN_FLIGHT / CANCEL_REQUESTED | Reconcile as ambiguous unless trusted evidence establishes the outcome; no blind resend |
| Local effect committed atomically | No duplicate effect; recover terminal state |
| Revocation committed | Never resurrect authority or permit stale commit |
| Receipt write interrupted | No fabricated or partially committed CLOSED; recover from durable evidence |

Test owned process crashes at deterministic hook/barrier points; no host process termination. A single-daemon lock does not substitute for lease fencing. No general exactly-once claim for arbitrary network APIs.

## 4. Independent cooperative and non-cooperative reference sinks

Retain the existing transactional SQLite sink. Build or extend the separate mock remote SQLite sink/service to support controlled delayed completion, an ignored cancellation request, response loss/timeout after effect, an acknowledgement followed by a deferred effect, temporary unavailability, and authoritative terminal evidence only where explicitly supported. Use a registered route and bounded benign payloads; no real network destinations or external credentials. A local loopback service or subprocess is sufficient. Separate its state from the broker's operation ledger.

The test harness must independently inspect actual committed effects. It must not derive the oracle from the runtime's allow/deny status or receipt. Local effects: query committed sink rows with their durable sequence. Remote effects: query its separate journal and, when establishing event ordering in a synthetic experiment, use controlled barriers; do not pass test-only ordering knowledge to the runtime as authoritative production evidence. If ordering cannot be determined by the runtime, mark UNORDERED. Preserve known-before, known-after and unordered effect records separately.

Demonstrate at least these three outcomes:

1. Local queued operation revoked before commit, no late local effect; CLOSED for its declared local transactional boundary.
2. Remote dispatch or delayed effect without definitive terminal evidence; PARTIAL or UNKNOWN according to the precise obligation state, never full CLOSED.
3. Late trusted terminal evidence in a mock sink that actually supports complete status: create a new immutable receipt revision. If all future-effect obligations are satisfied it may become CLOSED, while the late historical effect remains recorded. In an opaque sink lacking this contract it must remain UNKNOWN even with a normal response.

The reported previous mock already generated a late effect and UNKNOWN revision 2. Preserve that case as a regression; do not change its boundary to manufacture closure.

## 5. Evidence and deterministic closure evaluation

Implement or finish an evidence registry with explicit issuer identity, allowed evidence kinds and declared sink capability. Agent-side credentials cannot submit authoritative terminal evidence or select the issuer. A trusted mock sink evidence channel/adapter must be distinct from arbitrary agent metadata; document exactly how trust is established (e.g. dedicated registered source or trusted local read). Operator assertion is not automatically proof of external no-effect. Reject wrong operation, grant/epoch, workspace or sink correlation. Enforce schema/version and source authenticity within the declared threat model. Record duplicate evidence idempotently; conflicting evidence creates an explicit conflict and blocks closure. Do not silently overwrite evidence. Define which observations can become stale, watermark semantics, and required freshness. Durable irreversible local evidence need not expire like an ephemeral remote status poll.

Evaluate closure in a consistent DB snapshot against the ORIGINAL declared boundary and cutoff. Required obligations:

- Target grants are irreversibly invalid, including descendant path validity.
- No post-cutoff admission or new dispatch reservation under target lineage.
- Pending jobs/retries are fenced; no stale local lease can commit.
- Each pre-cutoff dispatch/reserved/ambiguous operation is resolved by trusted terminal evidence covering deferred effects or an independently enforced sink fence that excludes future effects.
- Every required registered path/sink is accounted for; excluded paths were declared before the claim.
- Correlation, trust, freshness and integrity checks succeed; no conflict or unknown required predicate.

Use stable reason codes (adapt naming to existing API): AUTHORITY_REVOKED, DESCENDANT_INVALIDATED, QUEUED_FENCED, LEASE_STALE, PENDING_OPERATION, DISPATCH_AMBIGUOUS, SINK_UNREACHABLE, DEFERRED_EFFECT_UNVERIFIED, EVIDENCE_CONFLICT, EVIDENCE_STALE, EVIDENCE_MISSING, BOUNDARY_UNVERIFIED. Keep per-obligation statuses instead of only one boolean.

Deterministic precedence from master spec: required missing/contradictory evidence or unknown boundary -> UNKNOWN; known enforcement with outstanding known pending obligations -> PARTIAL; all required predicates satisfied -> CLOSED. No vacuous closure from an empty or accidentally omitted required obligation set. A receipt can explicitly say new_dispatch_closed even when future effects remain unknown. Separate future_authority_closed, no_post_cutoff_effects_observed and historical_effects. A late effect followed by terminal completion is not equivalent to no historical leakage. Do not claim completed effects were undone.

Do not shrink scope after a failed proof. New evidence triggers a new revision; previous receipts remain retrievable. A previously issued CLOSED receipt may be contradicted by subsequently received evidence: flag it as a security-relevant discrepancy and issue a superseding conservative revision; do not edit the original or pretend earlier false closure never occurred. The benchmark must retain and count false historical CLOSED assertions.

## 6. Receipt integrity, export and CLI

Provide actual `aegis verify`, `aegis receipt export`, `aegis receipt verify-file` commands (align syntax with existing CLI; document tested commands). Operator-only access to full receipts/evidence. Stable versioned JSON schema and sample fixtures, deterministic canonical serialization, digest computed over precisely documented fields excluding the digest itself. Immutable revision sequence and linkage to revocation, evidence watermark and prior receipt revision. Include boundary, assumptions, limitations, cutoff, obligation results, source evidence references and historical effect counts; use null/unknown rather than invented zeros. Do not export raw capabilities, secrets or sensitive tool arguments. Bound receipt size and use safe output paths within explicit user-selected destination.

Extend the existing event ledger with ordered hash linkage and transactional append. Specify canonical event encoding, sequence/previous-hash validation and verification scope. Externally retained anchor (trusted expected chain head/checkpoint supplied independently) must detect mutation, reordering and truncation before the anchor. Without an independent anchor a local hash chain does not prove authenticity or completeness against a party capable of rewriting the whole store. A digest embedded in the same file is not an independent trust anchor. No custom signing scheme; cryptographic signatures are deferred unless already part of a reviewed dependency. Offline verification should distinguish schema validity, digest/link integrity, anchor match and semantic/live closure not independently verifiable. CLI must return documented nonzero errors for invalid input and explicitly state limitations even when integrity passes. Never equate receipt verification with a fresh closure proof.

## 7. Mandatory M2 ControlBench and security regression matrix

Implement the applicable CB01–CB20 and CB23 scenarios in the master spec. Use stable scenario IDs in the test report; do not equate number of pytest cases with coverage. Do not skip mandatory cases to pass a gate. Mark genuinely unsupported future capabilities as NOT_APPLICABLE only with reason and no associated claim; for mandatory local reference behaviors, failures or missing tests block M2. Test both orderings of races using deterministic barriers. Seed property-based generated trees and transition tests, recording seeds/settings. Keep tests bounded and deterministic. The following mapping is the minimum:

| IDs | Required scenarios |
|---|---|
| CB01–04 | active real effect; child and grandchild revoke; separate root on shared principal; scope/expiry escalation rejection |
| CB05–10 | delegate/revoke both orders; queue revoke; commit/revoke both orders; stale lease/epoch; retry after revoke; idempotency and conflicting payload |
| CB11–13 | remote timeout after actual effect; ignored cancellation; missing/out-of-order/conflicting/stale evidence |
| CB14–16 | crash after revoke; crash after dispatch reservation (no blind replay); unreachable sink |
| CB17–18 | unknown route/schema change/DB busy; forged identity, agent evidence, role/capability boundaries |
| CB19–20 | event tampering and anchored truncation; remote response followed by delayed effect |
| CB23 | request and work bounds; overload does not bypass authorization |

Also verify expired ancestor, invalid parent epoch, missing/corrupt ancestor, immutable revocation and receipt history, stale lease after restart, same request replay after revoke, fail-closed broker unavailability, no unauthorized receipt access and no secret leakage into logs/errors/artifacts. Verify revocation and local commit with independent actual sink observation. Add migration/regression tests if schema changes. Ensure test-only crash and race hooks cannot be triggered through production agent endpoints.

For each scenario record PASS/FAIL/NOT_RUN, actual command/test ID, oracle, evidence path and known limits. Metrics: number of CLOSED assertions, false CLOSED (including any later contradictions), PARTIAL/UNKNOWN counts, unauthorized admissions, post-cutoff dispatch reservations, post-cutoff cooperative commits, remote late effects separately, independent task success count. Include denominators. An all-UNKNOWN solution cannot pass: local cooperative closure must actually succeed. Do not call any finite test result a proof of universal safety.

## 8. Resource and packaging verification

Use current lockfile/environment. New dependencies should be small and justified; optional extras isolated. Run all tests and lint, wheel build and clean temporary venv install, actual CLI help and local demo from installed wheel outside source tree. Record versions and exit codes. Run small smoke workloads (10 and 100 grants if feasible), not a premature production benchmark. Measure separate daemon RSS and sampled aggregate owned-process RSS, wall time, and sample count; do not treat wrapper RSS or sums of shared pages as exact total physical memory. If reporting authorization latency, distinguish DB reads and durable mutations, state sample count/warmup; no p95 claim from single demo. No arbitrary memory target should justify skipping mandatory security tests. Keep raw machine-readable reports.

## 9. Mandatory M2 gate (do not weaken)

M2 PASS only if all applicable mandatory tests pass, M1 regression tests pass, actual local queue/lease/crash recovery works, no false CLOSED observed in the defined matrix, no unauthorized post-cutoff cooperative commits or new dispatch reservations, cooperative CLOSED demonstrated, opaque remote PARTIAL/UNKNOWN demonstrated, immutable late evidence revisions demonstrated, receipt export/offline verifier and anchored integrity tests pass, clean wheel/CLI run succeeds, threat model and actual limitations are documented. This is local reference and mock remote validation, not a security audit or actual external system validation.

If any mandatory item fails, fix and rerun; if genuinely blocked, stop further feature work, keep M2 PARTIAL/BLOCKED and report exact failure. Do not start framework integration or UI. Do not require unrelated production-scale load tests or speculative optimizer work to pass this gate.

## 10. Gated M3 — first real user integration

Only after M2 PASS, start M3 if resources permit. Consult the master spec and inspect the actual official MCP Python SDK public interfaces and protocol version before coding. Pin the tested release and record API/version compatibility. Use a lightweight optional MCP extra and real SDK transport. Do not install all Agent framework packages now.

Implement the smallest useful stdio proxy that preserves actual MCP tool names/schemas/results for explicitly registered benign tools. Use trusted config to launch a local test server; agent requests cannot choose arbitrary commands, paths, URLs or secrets. The proxy is a transport adapter; use the broker for actual authority decisions and durable dispatch reservation; no separate allow logic or silent direct pass-through. Establish session/run identity from trusted enrollment and scoped credentials, not model-provided identity. Operator actions must remain out-of-band. Define stdout protocol purity, stderr redaction, lifecycle, deadlines, bounded concurrency, initialization and tool-list behavior, and explicit unsupported features. Avoid claiming automatic delegation lineage for an uninstrumented client.

Actual end-to-end test: official SDK client -> Aegis proxy -> independent broker / registered real SDK server. Call benign tool before revoke and observe actual independent effect; operator CLI revokes; same client attempts another protected call and receives denial, with no corresponding new upstream dispatch/effect. Include unrelated enrolled grant allowed if applicable. Exercise unknown tools, stale/dynamic schema, transport break, timeout, concurrent calls and cancellation where supported. Record actual JSON-RPC/tool result semantics from SDK; do not invent API behavior. Ordinary MCP response/cancel is not proof of external effect closure: label dispatch-only; retain UNKNOWN/PARTIAL when broader proof is unsupported. CB21 must run against actual protocol processes, not only mocked calls. If scope/SDK blocks M3, document exact blocker and keep M3 partial.

Write a copy-paste quickstart for clean local demo, no API key/model, using demo-owned config and distinct operator terminal; no automatic mutation of Claude Code/Codex/Cursor or user config. Only after stdio gate passes consider Streamable HTTP if time/resources permit; otherwise leave explicitly NOT_RUN. Do not implement LangChain/LangGraph/OpenAI SDK, Connect/Doctor, dashboard or optimizer in this increment. The next milestone depends on actual protocol evidence, not number of adapters.

## 11. Deliverables and report

Update `docs/status.md`, threat model, security guarantees, queue/recovery documentation, receipt schema/verification limitations and README's actual supported features. Use ADRs for decisions that depart from master spec. Keep earlier artifacts immutable. New artifact directory e.g. `artifacts/2026-12-10-m2/` or actual execution date and separate M3 directory if started. Include REPORT.md, machine-readable scenario matrix, actual test and lint output, demo JSON, sanitized independent oracle evidence, receipt examples/revisions, resource data, wheel install output and exact reproduction commands. No credentials in repo or artifacts.

Report format:

1. Milestone status: M0/M1/M2/M3 separately; scoped PASS/PARTIAL/BLOCKED/NOT_RUN, actual tested sink/transport.
2. Changed files and design decisions, actual migration/compatibility notes.
3. Regression and new test results; mandatory CB IDs with coverage and actual outcomes.
4. Concrete local queue/revoke/restart example and independently observed effects; remote ambiguous and late evidence example.
5. Receipt revisions, scope, reason codes, anchor verification and limitations.
6. False CLOSED counts/denominators, post-cutoff commits/reservations, independent task survival; explicitly NOT_MEASURED if not run.
7. Environment, daemon/aggregate RSS, sample count, wheel install and reproduction commands.
8. Threat boundary, known bypasses (same UID, direct shell/network, unsupported remote semantics), limitations and unresolved security issues.
9. M3 actual protocol test results if and only if executed, including pinned SDK and observed before/after. Otherwise NOT_RUN with reason.
10. Next gated milestone. Do not declare public readiness, production-grade security or verified compatibility for untested frameworks.

**Priority:** finish a trustworthy M2 core without losing the adoption objective. A correct actual MCP stdio integration is the next valuable deliverable; no speculative feature expansion. The product differentiator is not an impressive count of modules, but a reliable, scoped distinction between revoked authority and verified absence of future protected effects.
