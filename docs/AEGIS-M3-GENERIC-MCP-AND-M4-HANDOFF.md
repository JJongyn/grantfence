# Aegis — Generic MCP Proxy, Interoperability Gate and First Framework Adapter

Date: 2026-12-11 KST | Increment: M3 completion, conditional M4 start
Status entering this increment: M0 PASS; M1 PASS (local reference); M2 PASS (defined local/mock gate); M3 PARTIAL (one-tool stdio CB21); M4–M7 NOT_RUN.

## 0. Mission and execution policy

Read `AEGIS-MASTER-DEVELOPMENT-SPEC.md`, `AEGIS-M2-CLOSURE-AND-M3-HANDOFF.md`, repository `AGENTS.md`, status, threat model, current source and the latest report. This document narrows the next increment, not a mandate to rewrite the engine. Work on the existing repository. Inspect git status and preserve user modifications and prior evidence. Use a new run directory for all observations. Do not claim that the pasted report is an independent security audit. Reconcile the reported tests with the actual checkout, reproduce them, and report discrepancies.

Goal: a developer with an existing benign MCP server can put Aegis in front of it via trusted configuration, select multiple tools, use a real client, and revoke execution authority without editing the upstream server source. No special hard-coded `write_document` implementation in the production proxy. Preserve the existing one-tool test server as a regression fixture. Add a small framework-neutral client SDK and, only after M3 gate, prove one real framework integration. Do not turn Aegis into a new agent framework.

Use the current uv-managed CPython 3.12 and tested `mcp==2.2.0` initially. Inspect the installed SDK, versioned docs and negotiated protocol rather than assuming main-branch APIs match. No model/GPU, external LLM keys, Docker, dashboard, graph optimizer, new database, public deployment or actual user configuration writes. Install only one optional dependency set at a time; do not globally alter Python, Xcode or OS settings. No actual external service calls. Local loopback only, owned processes only, benign test data only. Keep core package light. No repeated broad rewrites; if a gate cannot be satisfied, record the specific failing test, impact and stop that track. Complete independent documentation and tests where possible. Ordinary external `UNKNOWN` is an expected success of conservative verification, not a blocker to MCP dispatch integration.

## 1. Baseline freeze and review

Reproduce the previous full suite (reported 40 PASS), Ruff, wheel/core clean installation, CB21 and the independent closure oracle. Preserve old test reports and their exact denominators (0 false CLOSED / 20 CLOSED assertions across 40 DBs). Record current commit, dirty files, interpreter, OS, mcp version and lockfile. Read runtime.py/store.py/mcp_proxy.py and inspect actual API contracts. Map existing dispatch reservation, lease/epoch, terminal evidence, receipt and restart semantics to a brief ADR; reuse existing transaction methods rather than creating an alternative authority implementation.

Critical baseline review: confirm that authorization and dispatch reservation share a durable transaction with the revocation order; what counts as cutoff; how a process crash between reservation and wire send is represented; whether duplicate operations can trigger a second upstream call; whether agent-supplied evidence can affect closure; whether a receipt scope can be misread as all-system closure. Fix reproducible regressions first. Do not invent a claim of zero post-revocation network sends: once a reservation wins the race, its request can still be sent or execute after revoke. The guarantee is no new authorized reservation after the relevant committed cutoff. For the local same-DB sink, stronger no post-cutoff protected commit remains a separate guarantee.

## 2. Product contract: generic, allowlisted, dispatch-only MCP tools

### 2.1 Trusted operator registration

Introduce a versioned, strict config (TOML preferred to match master spec, or extend the existing format with migration notes). Provide a demo config, schema or validation documentation, and read-only inspection. Example only; adapt names to existing CLI:

```toml
schema_version = 1
[broker]
endpoint = "http://127.0.0.1:8765"

[[upstream]]
id = "workspace"
transport = "stdio"
command = "/absolute/path/to/trusted/python"
args = ["-m", "aegis.mcp_test_server"]
coverage = "dispatch_only"

[[tools]]
id = "workspace.write"
upstream = "workspace"
name = "write_document"
effect = "write"
schema_digest = "<operator-approved digest>"
```

Add two or more benign tools and a second fixture upstream in a separate test profile; one upstream per proxy process is acceptable if documented and multiple profiles can be independently launched. Multi-upstream multiplexing is optional, not a condition for stdio PASS; if implemented, explicit aliases and collision detection are mandatory. Default deny; no wildcard auto-approval, no model-supplied tool routing, URL, command, environment, credential, run, grant or scope. Reject duplicate route IDs, ambiguous names and invalid references. Broker holds authoritative route ID/scope binding and trusted route revision; a proxy may not invent a route or upgrade its coverage via arguments. Config and enrollment must be from a trusted operator. Local same-UID access remains outside strong isolation.

Provide operator-only discovery/registration preview (e.g. `aegis mcp inspect --config ...` or existing CLI equivalent) that enumerates SDK tools and computes fingerprints without granting authority. It may launch a configured trusted subprocess, so document that launch is execution; do not launch during a mere syntax/dry-run check. Never auto-execute discovered tools. Approval must be explicit; refresh after drift is a deliberate operator action, with old sessions unable to use newly approved semantics without revalidation. Preserve stable tool names unless a configured alias is necessary. Use a canonical, versioned digest of the entire execution-relevant descriptor (input/output schemas and route revision; include descriptions/annotations/metadata conservatively or explicitly document exclusions). Do not normalize away meaningful changes; do not trust annotations such as readOnlyHint as proof of safety. Document which schema features/limits are supported. Reject unresolved external refs and unsupported executable/transport annotations in the initial profile; never fetch external schema refs. Bound JSON size, depth, validation work and list pagination/cursor loops.

### 2.2 MCP data plane

Use the actual pinned SDK's public interfaces, not an ad hoc JSON-RPC bridge or monkeypatch. Ensure upstream and downstream initialize/discover appropriately for their negotiated revisions. Report exact versions and compatibility mode on both sides. SDK v2 and MCP 2026-07-28 introduce changes in discovery, subscriptions, HTTP and cancellation; do not mix legacy and modern APIs or advertise support for untested versions. Keep the existing known-working stdio profile. Preserve the actual tool descriptors, argument/result wire semantics, structuredContent, content blocks, isError and supported output schema. Test nested objects/arrays, optional fields, non-ASCII, text and structured results; unsupported types must return an explicit, documented error rather than silently dropping data. Never log full tool args/results by default; never expose credentials/receipt internals as model-visible tool inputs. Validate args against the approved schema, with strict route-specific bounds. Do not rely only on upstream validation.

`tools/list` exposes only approved routes available to the enrolled grant (a stale cached listing is not authority). `tools/call` independently enforces authorization every time. At startup and reconnect verify descriptors against the approved snapshot. For initial strict profile, re-list/revalidate before each dispatch (or implement a proven equivalent invalidation strategy with a precisely documented cache policy). Handle supported list changes by marking affected routes unavailable; do not advertise subscriptions/capabilities that are not implemented. Test drift while connected and after reconnect. Re-list immediately before reservation does NOT make a mutable upstream atomic with invocation: disclose that arbitrary upstream changes after check cannot be prevented by ordinary MCP. Aegis assumes trusted upstream for descriptor consistency; a broker-controlled immutable/fenced server contract is needed for stronger guarantees. Unknown tool, changed schema, unresolved list, unsupported capability or mismatched registration fails closed; no direct fallback.

Order (adapt to current methods): parse request -> authenticate enrolled context -> resolve approved route -> validate args and schema -> bounded concurrency admission -> durable broker authorize/reserve under current authority -> invoke exactly that approved upstream tool once -> record result or ambiguity. A revoke winning before reservation blocks invocation. After reservation, all paths (transport failure, response loss, timeout, cancel, shutdown, crash) preserve ambiguity unless a trusted terminal contract establishes otherwise. Cancellation can be propagated using the SDK but is not effect cancellation proof. No automatic replay of side-effectful tool calls; inspect SDK defaults for auto retry or schema retry and disable them or conservatively refuse unsupported behavior. Stable operation ID generated by trusted client/broker, session-qualified request mapping, payload-bound idempotency; same key with different route/payload rejects, in-progress/ambiguous operation returns state not redispatch. Reused JSON-RPC request IDs across sessions are not idempotency or authority. Do not use tool call text as credential or trust request-provided IDs.

### 2.3 Session, lifecycle, error and data hygiene

One stdio connection = one enrolled run/grant in initial mode. Operator/admin authentication separated from scoped agent credential. Multiple logical agents sharing a connection have only session-level granularity unless a trusted SDK binds per-run identities. Protect tokens in files/permissions or existing secure enrollment path; do not put bearer tokens on command line, in LLM arguments, stdout, fixture artifacts or full process environment of upstream. Upstream child env is explicit allowlist; no ambient operator secrets; no shell expansion; use trusted executable and working directory. Stdio stdout is protocol only; redacted logs go stderr. Validate message length, outstanding calls, queue length, timeout, child count and shutdown; release slots on every exit including cancellation. Terminate only owned children and use bounded cleanup. Broker unavailable -> deny new dispatch. Restart never resurrects revoked grant or blindly redispatches ambiguous work. Use actual SDK errors; stable application denial code (e.g. AUTHORITY_REVOKED) and correct protocol error vs tool isError distinction. Reject unsupported resources/prompts/sampling/elicitation/roots/tasks and server-initiated paths with explicit SDK-compatible behavior; negotiate only supported features, do not hang. No broad transparent proxy claims.

## 3. Closure contract: do not confuse stopping new calls with stopping effects

Keep existing receipt schema compatible, or version explicitly with migration tests. For ordinary MCP route, dispatch-only means Aegis can show that new reservations under revoked grants are denied, while previously reserved work may still generate effects. Ordinary success, cancellation ack, timeout, transport loss, process exit, absence of a new row during finite observation and hash validity are NOT terminal external-fence evidence. Use existing field names where possible; if adding a scoped dispatch status, do not label it full effect CLOSED. Preserve historical effects and cutoff ordering. `UNKNOWN` with reason is acceptable and expected for ambiguous MCP work. Do not arbitrarily force every ordinary call to be UNKNOWN if the existing predicate correctly proves no relevant operations ever dispatched; preserve scope and test that distinction. A local transactional sink may still be CLOSED within its own declared scope.

Write `docs/contracts/terminal-evidence.md`: future cooperative connector contract, separate from framework adapter. Specify authenticated issuer/identity, sink/route/operation/epoch and revocation cutoff binding, durable terminal state, monotone fencing across restart and queue/retry paths, scope of prevented effects, sequence/version/nonce freshness, replay/conflict/stale handling, reconciliation endpoint, trust assumptions and fail-closed behavior. A signed statement alone cannot guarantee the sink implemented fencing; integration and independent effect oracle are required. Describe required atomic effect-time check at the sink, not merely preflight at the proxy. No agent-submitted closure proof accepted. Preserve an independent anchor outside the primary DB with honest same-UID limitations; offline digest/anchor integrity remains distinct from live closure. Implement contract types/fixtures only if useful without destabilizing M2. A real remote CLOSED claim is NOT required for M3/M4. No real external service, crypto PKI rollout or distributed consensus in this increment.

## 4. Required M3 conformance and negative tests

Use official SDK real subprocess client/proxy/upstream plus independent broker; independent append-only sink or separate DB is the oracle, not proxy logs. Use barriers/events for ordering rather than sleeps wherever possible, with bounded timeouts and cleanup. Keep existing CB IDs stable; add subcases M3-01 onward. Tests are local and benign. Record actual wire outcome, grant/route/operation ID, reservation sequence, revocation cutoff, effect IDs, receipt revision, expected and observed state, exact test identifier. No secrets in evidence.

| ID | Scenario | Required observation |
|---|---|---|
| M3-01 | Existing CB21 | before one effect; after revoke error and no new reservation/effect for attempted call |
| M3-02 | Generic multi-tool config | at least two differently shaped approved tools through same real SDK proxy; no production special-case tool name; unknown tool denied |
| M3-03 | Scope separation | two enrolled sessions, distinct grants, revoke one; other continues; unauthorized known route denied |
| M3-04 | Descriptor/result fidelity | approved descriptor and nested args, structured/text and isError preserved; unsupported types explicit |
| M3-05 | Schema drift | changed descriptor discovered before dispatch denied; old cached name cannot grant access; reconnect and explicit operator refresh tested |
| M3-06 | Malformed calls/config | invalid schema, oversized args, duplicate route, unsupported route/transport; no upstream effect |
| M3-07 | Concurrent revoke wins | barrier before reservation, revoke commits, release barrier, no reservation and no effect |
| M3-08 | Reservation wins | barrier after reservation and before actual send; revoke commits; delayed effect may occur; cannot assert full CLOSED; no new reservations |
| M3-09 | Parallel requests | bounded real concurrency, per-request results no cross-talk; correct independent scopes and cutoff order |
| M3-10 | Duplicate/retry | replay of stable logical op does not resend; payload mismatch denied; transport/SDK retry never silently duplicates |
| M3-11 | Upstream transport loss | break before and after possible effect; ambiguous work recorded; next call denied or revalidated after approved reconnect |
| M3-12 | Timeout after effect | sink effect independently observed, no replay, no false CLOSED |
| M3-13 | Cooperative cancellation | actual pinned SDK cancel/timeout observed; cancellation ignored or delayed effect possible; no false CLOSED; cleanup bounded |
| M3-14 | Broker crash/unavailable | deny new reservations; restart preserves revoke, pending ambiguity; no auto replay |
| M3-15 | Unadvertised features | unsupported operations explicit, no hang, no unexpected upstream effect |
| M3-16 | Stdout and credentials | protocol-only stdout, stderr redacted, child env has no operator or scoped credential; independent test inspects fixture env safely |
| M3-17 | Resource limits | bounded requests/child processes, all slots released, no unrelated processes terminated |
| M3-18 | Clean package demo | installed wheel with only MCP extra; new local config, actual two tools, operator revoke, independent client unaffected; no key/model |

If a specific feature is unsupported by pinned SDK, test the denial/unsupported path and document exact API limitation; do not mark a feature test PASS without exercising it. In particular, cancellation tests must distinguish observed protocol signal from client-local task timeout and effect termination. If required actual cancellation cannot be exercised, retain M3 PARTIAL and describe exact blocker or request explicit gate revision; no silent weakening. Use same-DB local and ordinary remote negative oracles separately. Extend prior independent CLOSED audit to new preserved DBs, report new denominator and any contradictory later revisions, not cumulative duplicated counts. For unsupported untrusted routes, fail closed without claiming the ability to prevent host-level bypass.

## 5. M3 adoption deliverable and gate

Add runnable quickstart in README and `docs/mcp-stdio.md` or existing docs. Use a demo-owned temp state dir, trusted local config and operator vs client commands. Include how to list/approve, enroll, connect, inspect status, revoke and verify. Actual commands must work from a clean wheel install outside checkout. If the agent/client needs credential enrollment, provide a safe local workflow with no secret echo. Include configuration example templates for existing clients, not claims of actual client integration. Do not edit Codex/Claude Code/Cursor settings or start user-configured commands. Give `--dry-run` or read-only preview instructions where supported. Keep one repeatable command/script that produces actual before/after result plus independent sink count. Ensure no bundled artifact DB, tokens, private logs in packages. Provide clear uninstall/cleanup for owned demo data only. Record quickstart elapsed and exact prerequisites; target under five minutes excluding dependency download, not guaranteed.

M3 stdio gate: existing M0–M2 regressions and CB21 pass; all mandatory M3 cases have actual evidence; generic allowlisted routes and session isolation verified; independent effects and ambiguity recorded; no false CLOSED in scoped test matrix; real SDK transport and clean installed demo work; exact versions and limitations documented. If required case fails, M3 PARTIAL, fix and retest; no M4 before gate. Optional multiple upstreams in one proxy, resources/prompts, tasks, general HTTP upstreams, OS isolation and full remote closure are not required. Follow master: after stdio gate consider authenticated loopback Streamable HTTP only if inexpensive and tested end-to-end, including auth/session binding, correct version-specific HTTP behavior, Origin/host validation and rejection, no public bind, no arbitrary URL, no unauthenticated requests. Otherwise mark NOT_RUN with reason and retain stdio scoped PASS (HTTP explicitly experimental/unsupported). Do not make HTTP a reason to postpone the first useful stdio release. If HTTP started and failed, preserve logs and label it separately, not PASS. No legacy SSE implementation unless explicitly planned later.

## 6. Conditional M4 start: framework-neutral SDK + first real LangChain integration

Only after M3 stdio gate passes. Do not build all frameworks in one increment. Priority: shared Python SDK, actual LangChain integration first, then direct LangGraph and OpenAI Agents SDK as separately gated follow-ups. These are master-spec targets, not automatic support claims. M4 can remain PARTIAL even after LangChain passes. If a dependency is blocked, report it without silently substituting mocked runtime. Reuse current core HTTP/API rather than duplicate authorization; if existing API lacks a necessary route, make a small versioned addition with tests. No policy logic in adapters. Keep optional extras isolated from core and MCP; lock exact tested versions. Inspect installed public API, official release docs; no fork or monkeypatch.

### 6.1 SDK contract

Provide small sync/async or async-first client as appropriate to real runtime, with typed outcomes, bounded timeouts and clear denial/ambiguous status. Methods for trusted enrollment context (separate operator path), call registered route, delegate only if parent permits, status/receipt read as permitted. Agent cannot create arbitrary root grants or choose its own identity. Separate operator functions/client from agent context, no operator token in adapter. A route maps to broker-owned effect or trusted proxy; adapter must not call original effect function locally after a broker pre-check. Use trusted run context, stable logical operation IDs where supported, no raw secrets in checkpoint, prompt, trace, tool schema or model message. Unknown result does not auto retry. Deny/transport failure mapping must preserve distinction and never silently fall back. Write contract tests independent of framework. Adapter capability manifest should be declared vs tested, not a self-attested security guarantee.

### 6.2 First actual framework: LangChain

Use pinned supported `create_agent` middleware / tool wrapper extension point (confirm signature in installed version). Implement `AegisMiddleware` or broker-backed tool factory with documented integration surface. Map existing tool descriptors to registered routes. For protected tools never invoke original local handler; use a sentinel fixture handler that would fail if reached, to prove mediation. Preserve tool call ID, tool name, ToolMessage and error/result semantics; explicitly handle async/parallel behavior as supported. Reject or clearly mark unregistered local/hosted tools in strict profile; no claims over direct Python/shell/HTTP paths. Deterministic fake chat model emits tool calls through actual framework runtime, no API key. Use real broker and independent sink. Example may use existing local sink for stronger scoped closure or real MCP route for dispatch-only; report which. Test (a) existing agent workflow unchanged except adapter wiring, (b) permitted tool effect before revoke, (c) same framework tool denied after operator revoke, (d) independent run still succeeds, (e) missing/forged context and unknown route fail closed, (f) parallel/duplicate logical steps no unintended redispatch, (g) timeout/ambiguous result no fallback, (h) tool messages preserve correct IDs and error form. Run with actual create_agent/agent invocation, not just direct adapter unit method. Clean install optional extra, execute example outside checkout. Measure simple overhead separately from model and transport; no fake model inference benchmark claims.

M4 follow-up only after this verified integration: direct LangGraph public node wrapper (checkpoint/resume/revoke/replay, independent grants) and OpenAI Agents SDK broker-backed tool actual runtime with deterministic offline model and explicit hosted tool exclusions. Do not count LangChain's internal LangGraph dependency as direct LangGraph integration. Do not implement Connect/Doctor, dashboard or distributed optimizer before the relevant milestones. If resources permit a subsequent adapter, use its own gate and report actual version, but do not compromise first adapter tests. No publication without approval.

## 7. Resource and performance checks

Keep current lightweight code and SQLite. Record idle broker RSS, full concurrent process tree RSS with sampled PIDs, sampling method/interval, shared RSS caveat, wall duration, OS and interpreter. Do not conflate idle with peak. Run bounded 1/4/8 concurrent benign MCP requests and at least 100 sequential successful calls after warmup if environment permits; compare direct SDK upstream vs Aegis proxy under the same fixture workload, payload, process reuse and conditions. Report median/p95, samples, failures, overhead, concurrency, measurement exclusions. Existing p95 2.471ms is local transactional path, not an MCP SLA. Record revoke latency from operator command and commit to denial separately where observable; no absolute performance/security guarantee. Preserve prior M3 8GB safety policy; stop owned workload on resource guard and document NOT_MEASURED instead of retrying endlessly. Avoid GUI/browser during benchmarks. No large packages unless required for one verified adapter.

## 8. Documentation, evidence, handoff

Update README actual support matrix (tool names not hard-coded; transport versions; dispatch vs effect scope), threat model, security guarantees, ADR, docs/status.md, SDK/adapter quickstart. Make a compatibility matrix with exact SDK/framework versions, actual tested clients and transport, feature subset, tests and NOT_TESTED states. A fixture config is not Claude Code/Codex/Cursor real client validation. Distinguish operator trust, same-UID limitation, direct network/shell bypass, shared session granularity, non-atomic schema refresh, post-reservation ambiguity, no external terminal proof. Do not claim production-ready, certified, universal control or tamper-proof receipts. Aegis name/package availability still unverified; no publishing. No actual client config changes. Keep README examples truthful and executable; avoid fake stats.

New run folder `artifacts/<date>-m3-generic/` (and separate conditional M4 folder). Include REPORT.md, RESULTS.json, scenario matrix, test/lint output, actual transcript, tool registration fingerprints (sanitized), effect oracle output, reservation/cutoff order trace, receipt revisions, independent audit, resource metrics, build/clean install commands, reproducible script. Preserve prior evidence. Source diffs/commit and dependency versions should be recorded. No secrets or real user documents. Keep fixtures out of published package unless required for explicit demo and safe by design.

Final report:
1. M0/M1/M2 scoped regression, M3 stdio/HTTP separately, M4 SDK/LangChain/LangGraph/OpenAI separately; actual PASS/PARTIAL/BLOCKED/NOT_RUN.
2. Changed files/ADRs; any schema migration and rollback/backup policy; report assumptions and skipped work.
3. M3 test matrix and actual evidence; independent effect count per key case, cutoff order, no new post-cutoff reservations, ambiguous pre-cutoff work and receipt status.
4. Closure audit: denominator, false CLOSED, limits; no claims of universal proof. Remote effect terminal contract implemented vs design-only.
5. Clean wheel install and exact user quickstart commands; actual framework execution if run, not a mocked callback.
6. Resource/perf measurements and failures; direct-vs-proxy comparison; sample count and scope.
7. Known unsupported features and trust boundaries, direct bypass and credential isolation caveats.
8. Next smallest milestone; no feature creep. If M3 passes and M4 starts, record M4 PARTIAL unless its own master gate is satisfied; do not release or mutate user settings.

**Definition of success for this increment:** a clean-install user can protect a configurable benign MCP server with more than one tool, revoke one enrolled session through the real operator API, and see subsequent requests denied while an independent session still works. All supported failure paths are tested, ambiguous earlier remote work stays honestly unresolved, and documentation shows exactly what is and is not controlled. Then one real offline framework integration is the next adoption proof. The product is an independent authority and evidence layer, not an all-powerful stop button.

## 9. Reference documentation (verify installed version, not unpinned main)

- Official MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk
- MCP Python SDK cancellation: https://py.sdk.modelcontextprotocol.io/v2/handlers/cancellation/
- MCP 2026-07-28 protocol changes: https://blog.modelcontextprotocol.io/posts/2026-07-28/
- LangChain docs: https://docs.langchain.com/oss/python/langchain/middleware/overview
- Existing master spec and M2 handoff remain authoritative for invariant/CB definitions. Record exact versioned SDK references consulted by the coding agent; links here are starting points, not a compatibility test.
