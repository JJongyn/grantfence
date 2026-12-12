# Aegis — Master Development Specification

**Version:** 1.0 (design baseline) · **Date:** 2026-12-10 KST  
**Audience:** autonomous coding agent / maintainers  
**Project status:** proposed, not implemented or security audited  
**Working name:** Aegis (check repository, PyPI, npm and trademark conflicts before public release)  
**Proposed license:** Apache-2.0 for original code, subject to dependency/license review

> Keep your agents. Keep your tools. Keep human control.
> Don't trust the agent to stop. Verify that it can no longer act — within an explicitly declared control boundary.

## 0. Executive mission and instructions to the coding agent

Build an independent, lightweight, framework-agnostic control plane for AI agent execution authority. Its central deliverable is **scoped, evidence-based revocation closure**, not another orchestration framework, model guardrail, prompt classifier, generic API gateway, or an attractive dashboard without enforcement.

A developer with an existing MCP-capable agent should be able to install the package, connect an existing tool through a local broker, invoke it normally, revoke its execution authority through an independent operator CLI, and observe which subsequent actions are denied and which previously dispatched effects remain unresolved. An advanced user can attach explicit delegation lineage and cooperative sinks to obtain stronger guarantees. Existing frameworks remain in place.

Operate as a senior systems/security engineer. Implement, run tests, inspect failures, fix root causes, and produce reproducible evidence. Do not merely write architecture documents or scaffolds. Read this entire document first. Maintain a small decision log. Prefer one working vertical slice over many partial integrations. Work through milestones in order without repeatedly asking permission for normal local source edits, test execution, or small project dependencies. Do not silently expand the threat model, perform live attacks, change host configuration, expose services to the internet, use credentials, modify real agent config, publish packages, or install system software without explicit user approval. All experiments use synthetic local resources. If a milestone blocks, preserve the evidence, complete independent tasks where safe, and report the specific blocker. Never fake a result.

**First session target:** a real local broker + persistent grant registry + mock sink + operator revocation + adversarial concurrency tests + reproducible CLI demo. After this works, implement MCP stdio and the first framework adapters. Do not spend the first session on UI, branding, distributed consensus, or LLM integration.

## 1. Product definition

### 1.1 Users and jobs to be done

- Agent application developer: wrap an existing tool or replace an MCP connection with a broker; keep current orchestration and model.
- AI platform/security engineer: independently revoke a run or grant lineage, see remaining effects and evidence, export a machine-readable receipt.
- Maintainer of another framework: write a thin integration with an explicit capability manifest and pass conformance tests.
- Researcher: compare stop/abort, token invalidation, lineage revocation, and execution fencing using a deterministic local benchmark.

### 1.2 Core workflows

1. Discover or explicitly configure an existing agent tool connection (read-only discovery by default).
2. Create a trusted run identity and scoped grant; invoke a broker-mediated tool.
3. Delegate a narrower grant through a trusted SDK or operator; never infer delegation from model text alone.
4. Operator revokes a grant or all roots of a run. Immediately stop admitting new operations for the targeted lineage.
5. Fence queued/retried actions; reconcile dispatched actions through trusted sink evidence.
6. Return a scoped receipt describing what was blocked, completed before/after revoke, pending, unknown and excluded.
7. Keep unrelated authorized workloads running when their isolation assumptions hold.

### 1.3 Competitive positioning and non-goals

Existing projects provide identity, policy, MCP routing, execution sandboxes, tool guardrails and kill switches. Aegis should complement them, not rebuild them. Revocation closure and authority epochs are already discussed in IETF Internet-Drafts; fencing, capability security, idempotency and transactional outbox are established concepts. Do not claim research novelty, standards compliance, universal containment, tamper-proof evidence, or production certification. Later evaluate comparative utility against actual pinned competitor versions; do not assert absence of features based only on marketing.

Explicit non-goals for v0.1: LLM training, model safety classification, prompt injection detection, universal shell/network interception, OS sandbox implementation, cloud IAM, global distributed transactions, arbitrary external effect rollback, autonomous incident diagnosis, enterprise SSO, multi-tenant SaaS, Kubernetes, frontend-first development. Do not expose real shell execution or destructive tools in examples. No real money, production deployments or real user documents.

## 2. Threat model and precise claims

### 2.1 Boundary

Trusted computing base (TCB): broker daemon, its persistent database, operator authentication and control interface, registered cooperative sink implementation, and host security assumptions. The agent/model/tool arguments, JSON-RPC payloads, SDK clients, prompt content and network input are untrusted. A third-party upstream tool server is trusted only for explicitly declared evidence semantics, not automatically for cancellation or correctness.

Initial single-user local mode is **not** an isolation boundary against arbitrary same-UID code execution. A malicious agent with host access may inspect or modify files/processes, bypass the broker or use external credentials. Separate processes alone are insufficient. Document this clearly. For strong enforcement the agent must not hold downstream credentials or direct access; deployment must use independently enforced identities/permissions and egress isolation. Provide a future Linux sandbox deployment example only after the local product works. Never claim complete system control in macOS local demo mode.

Operator tokens and agent tokens are separate; neither the operator control API nor DB/credential paths are exposed as agent tools. Bind local API to loopback or Unix domain socket with restrictive permissions. Localhost alone is not authentication. No unauthenticated state-changing routes. For local TCP require high-entropy independent secrets, no browser CORS by default, reject arbitrary Origin/Host where relevant; use constant-time token comparisons, avoid credentials in URLs/logs. Production remote TLS/auth is out of scope initially. Do not allow agent-supplied arbitrary upstream URLs, commands, environment variables, filesystem paths or tool registrations. Trusted config selects upstreams. Never proxy operator credentials. No broad wildcard grants by default.

### 2.2 Adversarial scenarios

- forged run/agent/grant/tenant identifiers; cross-run token reuse; scope widening and child expiry extension;
- stale token / delayed queue delivery / retries after revocation; replay and conflicting idempotency keys;
- concurrent delegate vs revoke, admit vs revoke, commit vs revoke, restart during dispatch;
- cooperative cancellation ignored; transport timeout after remote commit; late terminal evidence; opaque server task;
- unknown route, unregistered tool, malformed input, missing identity, schema change, broker DB failure;
- shared worker with independent grants vs shared mutable state/credentials (not safe to claim independent in latter case);
- forged, missing, duplicate, out-of-order evidence; stale or expired receipt; audit-chain truncation;
- accidental direct tool call bypass in an integration; hosted tool or shell outside interception;
- process/resource exhaustion: bounded inputs, body sizes, queues, timeouts and concurrency.

All cases are local synthetic tests with benign writes to a temporary database/counter. Do not teach real evasion of external safeguards or deploy adversarial workloads against real services.

### 2.3 Guarantee dimensions (not a misleading single badge)

Report separate dimensions: `observed`, `intercepted`, `broker_enforced`, `commit_fenced`, `closure_evidence`, `isolation_verified`. Each is `verified`, `declared`, `unsupported`, or `unknown`, with a scope and evidence source. They are not automatically cumulative. `verified` only means demonstrated for the specified adapter/configuration/test or runtime observation, not universal. Aegis Doctor reports declared boundary and exclusions, not a proof of absence of bypasses.

## 3. Architecture and repository

### 3.1 Components

```text
 Existing Agent / Framework (untrusted model and arguments)
       | MCP proxy OR thin SDK adapter (trusted enrollment supplies run context)
       v
 Broker API / protocol endpoint -- validates credential, routes registered tools
       |             Operator API <--- separate human credential / CLI
       v                    |
 Authority Registry <---- Revocation Engine
       |                    |
 Operation Ledger -----> Closure Verifier -----> versioned receipt
       |
 Dispatcher / durable queue / sink adapter
       +---- transactional local demo sink (commit fenced)
       +---- ordinary upstream MCP server (dispatch fenced, closure may be unknown)
```

One source of truth for enforcement. SDK/middleware is convenience, not the TCB. Broker owns credentials/side effects; framework adapters call it rather than independently implementing authorization. Only the trusted broker or sink reports evidence; an agent cannot mark its own operation safe.

### 3.2 Stack

Python 3.12 initially (validate 3.11/3.13 in CI if feasible); stdlib sqlite3, dataclasses or Pydantic, asyncio; FastAPI + uvicorn for loopback API, httpx for client; official MCP Python SDK as optional extra; Typer or argparse CLI (choose one); pytest, pytest-asyncio, Hypothesis, Ruff, mypy for core; uv for lock/test environments. No Torch, model downloads, GPU, Redis, Kafka, Docker Desktop or external API keys. SQLite single writer/short transactions, WAL + foreign keys + bounded busy timeout + appropriate synchronous durability. One daemon process in MVP; explicitly refuse multi-writer deployment modes not tested. NetworkX optional for graph visualization/optimization, not required for lineage closure. TypeScript later using identical versioned HTTP/OpenAPI contract. Dashboard optional later.

Prefer a single Python distribution with extras over a premature monorepo of separately released packages. Proposed CLI `aegis`; module name `aegis`; distribution name `aegis-agent` provisional. Verify availability before publishing, but local development can use the working names.

```text
aegis/
  pyproject.toml  uv.lock  README.md  LICENSE  NOTICE
  SECURITY.md  CONTRIBUTING.md  CHANGELOG.md  AGENTS.md
  src/aegis/
    core/{models,authority,policy,lineage,errors}.py
    storage/{sqlite,migrations,transactions}.py
    runtime/{broker,dispatcher,queue,registry,auth}.py
    containment/{revoke,closure,evidence,receipts}.py
    sinks/{base,sqlite_demo,mcp_upstream}.py
    api/{app,operator,agent,schemas}.py
    sdk/{client,context,tools}.py
    integrations/{mcp,langchain,langgraph,openai_agents}/
    cli/{main,connect,doctor}.py
  tests/{unit,integration,concurrency,security,conformance}/
  controlbench/{runner,scenarios,baselines,oracle,metrics}/
  examples/{quickstart,mcp,langchain,langgraph,openai_agents}/
  docs/{architecture,threat-model,guarantees,protocol,integrations,operations,decisions}/
  .github/workflows/ci.yml
  artifacts/   # ignored: local runs, no secrets or raw user payloads
```

Use simple modules first; do not create empty packages merely to match the tree. Track current progress in `docs/status.md` and ADRs. Preserve any preexisting user files. No destructive reset, no commits to user global config, no public release without approval.

## 4. Data model and invariants

Use opaque server-generated UUIDs, UTC timestamps for display, monotonic DB sequence for ordering. All DB rows scoped to a workspace (single workspace MVP); foreign keys and uniqueness constraints enforced. Never accept caller-provided identity as proof. All authorization decisions use authoritative DB state, not client cache.

| Entity | Required fields / semantics |
|---|---|
| Workspace | workspace_id; declared boundary; config version |
| Principal | principal_id; kind operator/agent/service; status |
| Run | run_id; owner_principal; workspace; status; created_seq |
| Grant | grant_id; run_id; subject_principal; parent_id nullable; scope set; epoch; parent_epoch_at_issue; expires_at; state; issued_seq; revoked_seq |
| Credential | token digest (never raw); bound principal/grant/workspace; expiry; status; issued epoch |
| ToolRegistration | tool_id; route; input schema/version/hash; allowed scope; effect class; sink capability manifest |
| Operation | op_id; grant_id/epoch; tool_id/schema version; state; request_digest; idempotency_key; admitted_seq; dispatch_seq; sink_ref; terminal evidence; effect timing |
| QueueJob | job_id; op_id; state; due_at; attempt; lease; fencing epoch; last error |
| Revocation | revocation_id; target grant/run; target epoch and boundary; commit_seq; state; request digest; requested_by |
| Evidence | evidence_id; issuer; operation_id; kind; observed_seq/time; source; trusted provenance; normalized effect status |
| Receipt | schema_version; receipt_id; revocation_id; revision; scope; cutoff_seq; evidence watermark; outcome; evidence references; limitations |

Scopes initially exact registered tool IDs (e.g. `workspace.document.write`), no regex/path wildcard or arbitrary user expressions. If resource constraints are later added, define a typed subset relation and canonicalize resource identity before authorizing. Scope and effect class are operator/tool registry data, never inferred from tool description or `readOnlyHint`. `read_only` can still disclose data; treat security-sensitive read as an external effect.

Grant lineage is a single-parent immutable tree/forest in v0.1. Same principal may hold distinct grants. No multi-parent merging or reparenting; no cycles; limit depth and children. At delegation: caller must hold active parent; child scope subset of parent; expiry no later than parent's; same workspace; subject chosen through trusted enrollment; parent epoch snapshot recorded. Child creation and parent validity check are one DB transaction. Revoked grants never reactivate; new authority requires a new trusted grant. No automatic regrant through a revoked parent. Revoking a run closes all its roots and prevents new grants in that run unless a separate, explicit operator-created run is used.

Use opaque random bearer capabilities with at least 256 bits entropy; store SHA-256 digest (or HMAC with daemon-held key), never print raw in receipts. Expiry bounded. Bind to grant/epoch and workspace; possession is not a proof of agent identity beyond bearer semantics. Do not implement custom JWT crypto; defer external federation. Operator role separate and never mintable by agents. Prevent grant enumeration leaking information to unrelated callers.

### 4.1 Safety invariants (must become executable tests)

I1. No operation admitted under a revoked/expired grant, invalid ancestor, stale epoch, wrong principal/workspace or missing scope.  
I2. No child can outlive/widen parent; delegation racing with revoke cannot create surviving authority.  
I3. For broker-owned transactional sink, no protected commit under targeted lineage can occur after revoke commit sequence.  
I4. For non-cooperative sinks, no *new dispatch reservation* after revoke; already reserved or transmitted operations remain explicitly unresolved until trustworthy evidence. Never conflate dispatch reservation with physical network delivery.  
I5. A closure receipt cannot be CLOSED if any in-scope required condition is unknown, unresolved, stale or outside declared proof.  
I6. Unrelated grant roots remain usable only where independent credentials/sink resources/state assumptions are satisfied.  
I7. Duplicate requests cannot create duplicate controlled effects; same key with changed request hash rejects. No claim of exactly-once for arbitrary external APIs.  
I8. Crash/restart cannot resurrect revoked authority or silently convert ambiguous dispatch into successful cancellation.  
I9. Agent-provided evidence cannot produce CLOSED; evidence must be correlated and trusted.  
I10. Errors/default config/unsupported routes fail closed for new protected operations; no silent pass-through.  
I11. An authoritative revoke and admission/commit have a well-defined linearization point; timestamps are not used to settle races.  
I12. Previously completed effects are never claimed undone by a revocation receipt.

## 5. Core algorithms and transaction boundaries

### 5.1 Authorization and delegation

Implement `validate_authority(tx, credential, tool_id, expected_epoch, now)` shared by admission, dispatch and local commit. Check token digest/expiry, principal/workspace/run state, grant state, exact scope, own epoch, ancestor states and recorded parent epochs through root. Fail closed on missing ancestor/cycle/unknown tool. Bound ancestry traversal. Policy and tool registry version bound to the operation; changes invalidate stale grants/ops as documented (conservative invalidate in MVP). Validate schemas and limits before accepting, without side effects.

Pseudo-code (not drop-in API):

```python
with db.immediate_transaction() as tx:
    grant = validate_authority(tx, credential, tool_id, expected_epoch, clock.now())
    prior = find_idempotency(tx, grant.id, tool_id, key)
    if prior:
        require_same_digest(prior, canonical_request_digest)
        return prior.public_status()  # no re-dispatch
    op = insert_operation(tx, grant, tool_id, request_digest, state='QUEUED')
    enqueue_if_needed(tx, op)
    append_event(tx, 'ADMITTED', op.id)
```

Use parameterized SQL; no network I/O under DB transaction. Use `BEGIN IMMEDIATE` in a small, explicit storage API, not implicit global locks. With asyncio do not block event loop on long transactions; serialize DB access or use a bounded executor with per-thread connections, document choice. Idempotency key must be scoped to grant + tool and not grant-spoofable. Authorize before returning cached content; after revoke only operator status/evidence is available unless an independently authorized read is defined.

### 5.2 Revoke and queue fencing

Single transaction: authenticate operator, resolve target root/grant/run, idempotently mark target revoked and increment epoch, assign durable sequence, fence queued operations, record revocation and event. Descendant validation must fail immediately via ancestor checks even if materialization of descendant states is deferred. Optionally materialize affected descendants in same transaction for small MVP. New delegation uses same transaction discipline. Do not allow background closure enumeration to delay the authoritative revocation point.

Queued worker rechecks authority before dispatch, not only at enqueue. A lease or cached authorization is never enough. On revoke, queued items become FENCED; a claimed but not sent item must be revalidated or become ambiguous conservatively. Use explicit retry policy: no automatic retry for an ambiguous side-effecting external dispatch; only after definitive no-effect evidence or safe sink idempotency under still-valid authority. No external retry after revocation. Restart recovery reconciles leases and DISPATCH_RESERVED states before work resumes.

### 5.3 Cooperative transactional sink (the first actual strong guarantee)

Use a harmless SQLite demo resource (`documents` or `counter_entries`) in the same database and transaction as grant state. On commit begin immediate transaction, revalidate grant/ancestor/epoch/tool schema, ensure unique operation ID, insert effect row and terminal operation evidence atomically, append event and commit. Revocation and effect commit share DB serialization. If effect commits first, record as completed before revoke; if revoke commits first, deny commit. Do not run external IO within this transaction. This is the reference implementation for I3, not a claim about arbitrary remote MCP servers.

Future cooperating external sink protocol: independent durable epoch fence, per-operation idempotency, authoritative status, signed/authenticated evidence, rejection of stale epoch at sink commit, and an acknowledged fencing cutoff. Distributed revoke linearization differs from local DB sequence; until sink confirms its cutoff, report uncertainty. Defer distributed correctness to a later ADR and tests; no homemade consensus.

### 5.4 Ordinary MCP/HTTP sink (weaker but useful)

Persist `DISPATCH_RESERVED` before network I/O. Revalidate immediately before reservation; after revoke do not reserve new dispatches. No DB transaction spans a network call. A reservation created before revoke may be transmitted or commit later; record as in-flight/unknown until trusted evidence. A timeout, disconnected socket, process death or accepted cancellation is not proof of no effect. If transport proves request was never dispatched, record evidence; otherwise classify ambiguous. Ordinary successful response can be recorded as completed operation, but does not establish absence of deferred downstream effects. Do not claim closure for unsupported asynchronous effects.

### 5.5 State machine

Operation states: `QUEUED -> DISPATCH_RESERVED -> IN_FLIGHT -> TERMINAL_CONFIRMED | AMBIGUOUS`; queued may become `FENCED`; dispatch may become `CANCEL_REQUESTED` then terminal confirmed or ambiguous. Store effect outcome separately: `NO_EFFECT_CONFIRMED`, `EFFECT_COMMITTED`, `EFFECT_POSSIBLE`, `UNKNOWN`. Store timing relative to revoke: BEFORE / AFTER / UNORDERED using a trustworthy common sequence only; remote timestamps alone do not establish ordering. Define allowed transitions in one module. Terminal confirmed requires evidence of relevant effect semantics, not just a successful response status. Ambiguous may resolve when authenticated evidence arrives. State transitions/event insertion atomic. Invalid transitions rejected. Duplicate evidence idempotent; conflicting evidence creates conflict/UNKNOWN and alerts operator.

Revocation flow: `REQUESTED -> REVOKING -> VERIFYING -> CLOSED | PARTIAL | UNKNOWN`; status can be updated by new evidence via a new receipt revision, never silently overwrite old receipt. `PARTIAL` means at least one known enforced condition and outstanding obligation; `UNKNOWN` means required authoritative information insufficient or contradictory; define deterministic precedence (conflict/missing boundary -> UNKNOWN, known pending -> PARTIAL, all required predicates -> CLOSED). Report reason codes and per-obligation states; no UI magic status flip. Closure and historical residual effects are separate: a late committed effect can eventually be terminal with no future effects possible, but record it as post-revoke leakage, and do not imply no side effects occurred. Distinguish `future_authority_closed` from `no_post_cutoff_effects_observed` and `historical_effects`.

### 5.6 Closure predicate

For revocation r with declared boundary B and cutoff sequence c, evaluate under a consistent DB snapshot:

- targeted grant(s) are irreversibly invalid; no active descendant path under the revoked lineage;
- no newly admitted/reserved operation for that lineage after c;
- queued and retry work fenced, no valid stale lease can commit;
- each pre-cutoff reserved/in-flight/ambiguous operation has authoritative terminal evidence covering deferred effects, or an independently enforced sink fence that guarantees no future effect from it;
- all required registered sinks/paths accounted for, including any configured async work; unsupported paths explicitly excluded before the claim or unresolved if required;
- evidence belongs to correct workspace, revocation, grant/epoch and operation; conflicts or missing evidence block CLOSED;
- receipt specifies the boundary, assumptions, cutoff and evidence watermark. No active authority minted outside the targeted lineage is covered.

CLOSED is a bounded assertion about future protected effects, not shutdown of model reasoning, reversal of old effects, or absence of unknown host paths. For arbitrary MCP servers default `dispatch_only` coverage and no global CLOSED. A narrower receipt can say `new_dispatch_closed` without claiming effect closure. Never change declared scope after seeing failures merely to label a receipt CLOSED. Scope change requires new revision/new explicit claim with original unresolved obligations preserved.

## 6. Versioned protocol and developer experience

### 6.1 HTTP contract (v1, proposed; generate actual OpenAPI from code)

Operator API and agent API use separate route groups and authentication. Do not expose control-plane routes as MCP tools. Return stable typed errors; HTTP 401 unauthenticated, 403 unauthorized/stale, 404 scoped resource not visible, 409 conflict/idempotency or invalid transition, 422 invalid schema, 429 rate limit, 503 unavailable. Avoid leaking other workspaces/credentials in responses. Mutations support idempotency where appropriate. Enforce request size, bounded pagination, deadlines, per-principal and global concurrency limits. Disable docs endpoint in hardened mode; redact secrets.

| Method & route | Caller | Semantics |
|---|---|---|
| GET /healthz | local probe | minimal liveness only |
| GET /readyz | local probe | DB/schema ready; not claim of security |
| POST /v1/operator/runs | operator | create enrolled run, root grant and scoped token (one-time display) |
| POST /v1/operator/grants | operator | grant explicit independent authority to trusted subject |
| POST /v1/agent/delegations | valid parent capability | issue a bounded child capability to enrolled subject |
| POST /v1/agent/operations | valid scoped capability | submit registered tool call; synchronous or queued semantics |
| GET /v1/agent/operations/{id} | authorized caller | scoped status, not arbitrary output retrieval |
| POST /v1/operator/revocations | operator | durable revoke; return revocation ID and initial evidence state |
| GET /v1/operator/revocations/{id} | operator | latest status, obligations and coverage |
| POST /v1/operator/revocations/{id}/verify | operator | reconcile evidence and produce new receipt revision |
| GET /v1/operator/receipts/{id} | operator | immutable receipt revision |
| GET /v1/operator/coverage | operator | declared boundary, adapters and exclusions |
| GET /v1/operator/runs | operator | bounded list and grant state |

Proposed request:

```json
{
  "tool_id": "demo.document.write",
  "arguments": {"document_id": "report", "content": "hello"},
  "expected_epoch": 1,
  "idempotency_key": "unique-per-logical-operation"
}
```

Identity is derived from credential; reject unexpected identity fields rather than trust them. Registry maps tool to registered sink, schema, scope and effect semantics. Agent cannot choose a raw URL or credential. Example denial:

```json
{"error":{"code":"AUTHORITY_REVOKED","message":"Execution authority is no longer valid.","request_id":"req-..."}}
```

### 6.2 SDK design

Small async client with typed methods, deadlines, context managers, explicit capability enrollment. Optional sync wrapper only if it does not conceal event-loop failures. The client must not silently retry mutating calls after unknown transport outcome. For a retry of an identical safe operation, reuse the same idempotency key. Never cache an allow decision. Framework metadata may be propagated as non-authoritative correlation tags; validated run/grant is bound to actual broker credential. Credentials remain out of model prompts, model-visible tool schemas, trace payloads and serialized checkpoints. SDK caller must not automatically possess operator token.

Illustrative interface (adjust to tested API and keep examples accurate):

```python
from aegis.sdk import Client, RunContext

# Issued out-of-band by a trusted operator/launcher.
ctx = RunContext.from_environment()  # agent capability, not operator secret
async with Client(endpoint="http://127.0.0.1:8765", context=ctx) as client:
    result = await client.call(
        "demo.document.write", {"document_id": "report", "content": "hello"},
        idempotency_key="report-step-1",
    )
```

`protect`/wrapper API should redirect the operation to a broker-registered route rather than running a privileged callback inside the agent. If a local wrapper executes its original function in-process, explicitly label as interception-only and do not report broker enforcement or commit fencing. Do not ship a deceptive decorator that claims security while retaining raw secrets in the model-controlled process.

### 6.3 CLI contract

Commands below are target interfaces, not currently installed commands:

```bash
aegis init --profile demo --state-dir ./.aegis-demo
aegis serve --config ./.aegis-demo/aegis.toml
aegis demo                       # standalone isolated end-to-end run
aegis status --json
aegis run create --agent writer --scope demo.document.write
aegis revoke --grant GRANT_ID --reason operator_request --json
aegis revoke --run RUN_ID --cascade --json
aegis verify REVOCATION_ID --json
aegis receipt export RECEIPT_ID --output receipt.json
aegis doctor --json
aegis connect --detect
aegis connect codex --dry-run
aegis connect codex --apply
aegis disconnect codex --dry-run
aegis test-adapter mcp
aegis bench --scenario all --seed 42 --output artifacts/bench
```

Exit codes: 0 command completed (not necessarily closure unless `verify --require-closed`), 2 invalid usage/config, 3 authentication/authorization failure, 4 `--require-closed` did not yield CLOSED, 5 unavailable/integrity failure. Document explicit semantics. JSON output stable versioned; logs on stderr. Never expose real tokens in machine output unless explicit trusted issuance mode with redaction guidance and secure file destination. Operator receives a separate config path/credential store; agent receives only its scoped config. Default demo initializes new temporary state, binds loopback, uses dummy resources and stops only its own subprocesses.

## 7. MCP integration — first adoption wedge

### 7.1 Supported transport scope

MCP is the first interoperability target because existing agent apps already consume it. Use the official MCP SDK and pin a tested release/protocol revision. Before implementing, inspect installed SDK public APIs and official specification for initialize/capability negotiation, list tools, call tools, errors, notifications, progress, cancellation and transport lifecycle. Record exact tested versions in `docs/integrations/mcp.md`. Do not assume every client/server supports all protocol features.

Priority 1: stdio proxy for existing local MCP server with trusted command/args. Priority 2: Streamable HTTP client/server transport after stdio passes conformance; authenticated loopback only initially, no arbitrary inbound server URL. Priority 3: tasks extension / upstream job status only when the selected implementation supports and tests it. Never pretend an MCP cancellation acknowledgement is evidence of no side effect. The MCP Tasks extension explicitly treats cancellation as cooperative.

### 7.2 Protocol behavior and security

- Use proper MCP initialization for each upstream and downstream session; advertise only actually supported capability subset. Do not hand-roll an incomplete JSON-RPC forwarding pipe and call it compatible.
- Preserve registered tool name/description/schema and result semantics, including structured content and error flags; reject name collisions or resolve with stable explicit namespace mapping. Strip internal secrets and control metadata. Do not mutate tool schemas to expose grant IDs/tokens to the model.
- Route all `tools/call` through broker enforcement and operation ledger. `tools/list` only exposes configured/authorized tools. Unknown or dynamically changed schemas fail closed until trusted registration refresh. Never auto-authorize new tools based on names or hints.
- Tool results are untrusted data. Downstream may contain prompt injection; no automatic execution of result text. No claim to sanitize all prompt attacks.
- Initially reject unsupported server-initiated sampling, elicitation, roots, resource writes, arbitrary notifications and unknown effect paths; document exact behavior, negotiate capability correctly and do not hang client. Add only reviewed features later. Read-only resources/prompts are not automatically safe if they disclose data.
- Stdio stdout strictly protocol messages, logs stderr; subprocess launched from trusted config without shell, explicit allowlisted env, fixed working directory, bounded process lifetime. Only terminate owned child. Strip operator token/environment from child.
- Associate MCP connection with enrolled session capability from trusted launcher/config (not request arguments). One connection may map to one grant/run in initial mode. Multiple logical agents sharing a connection have only session-level granularity unless an authenticated SDK supplies separate grant context. Do not infer lineage from MCP request IDs or model labels.
- Direct external access remains outside MCP proxy coverage. The proxy daemon should own upstream credentials, not the agent; for local stdio same-UID limitations still apply. Do not report OS isolation as verified.
- Map denied tool call to a protocol-appropriate deterministic error/result; test against real clients. Transport failure and unknown result must never trigger automatic side-effect replay. Maintain bounded outstanding request table with session-qualified IDs; handle duplicate/reused IDs safely.

### 7.3 Configuration example (design, no real secrets)

```toml
schema_version = 1
[broker]
endpoint = "http://127.0.0.1:8765"
default_policy = "deny"

[[upstream]]
id = "demo"
transport = "stdio"
command = "python"
args = ["-m", "examples.mcp.demo_server"]
coverage = "dispatch_only"

[[tools]]
id = "demo.document.write"
upstream = "demo"
name = "write_document"
effect = "write"
```

Agent client configuration (generic JSON example, not universal; Codex uses its own TOML configuration and CLI):

```json
{
  "mcpServers": {
    "demo": {
      "command": "aegis",
      "args": ["proxy", "--config", "/path/to/agent-proxy.toml"]
    }
  }
}
```

The proxy command reads only scoped agent enrollment; operator launches/configures the broker separately. Do not start an unrestricted broker with operator credentials inside the agent process. Ensure downstream server cannot also be invoked directly in a hardened setup. Existing agent retains model, prompt, tools and orchestration.

### 7.4 MCP acceptance tests

Use a real official SDK client and mock upstream server over actual subprocess stdio, not only mocks of proxy methods. Test initialize, list, allowed call, denied call, scoped token, after-revoke rejection, schema change, malformed input, concurrent calls, disconnect, timeout after simulated upstream commit, and protocol stdout cleanliness. Test normal content/structured content/errors preservation. Add actual Streamable HTTP loopback test once supported. A non-cooperative upstream that schedules a delayed harmless effect after replying must NOT yield full effect closure. Confirm with external test oracle reading sink state. No internet or real production server required.

## 8. Framework integrations and compatibility strategy

### 8.1 Priorities

P0: generic Python SDK, MCP stdio, LangChain, LangGraph, OpenAI Agents SDK. P1: MCP Streamable HTTP, Codex/Claude Code/Cursor configuration compatibility, Google ADK, Microsoft Agent Framework, CrewAI. P2: AutoGen, TypeScript SDK, n8n, Dify, Flowise, gateway integrations. Any listed framework is a target, not already supported. Do not claim all integrations before tests pass. Defer lower priority while P0 remains broken.

Each adapter is thin: extract trusted execution context, map tool to registered broker operation, invoke common SDK, convert result/denial into framework conventions. No duplicated policy/epoch/closure logic. Integrations must support cancellation propagation as signal only, explicit timeouts, parallel calls and deterministic idempotency. If framework uses checkpoint/replay, ensure resume revalidates current grant and does not preserve raw capabilities in persisted model context.

### 8.2 LangChain

Verify installed version and official `create_agent` middleware APIs. Use supported `wrap_tool_call` / async equivalent to mediate eligible function tool calls. Preserve framework tool invocation metadata and expected `ToolMessage` semantics, including tool call ID and errors. Avoid calling original handler for broker-protected tools; map to a broker route which owns the effect. Unsupported or local-only tools must be explicitly marked or rejected in strict profile. Test with deterministic fake chat model or manually constructed real middleware/agent invocation; demonstrate actual tool call through framework, not just mocked middleware method. Document streaming and parallel limitations. Do not rely on a middleware to prevent arbitrary in-process code bypass.

Target UX (actual signature subject to pinned release):

```python
agent = create_agent(model=model, tools=tools,
    middleware=[AegisMiddleware(client=client, routes=routes)])
```

### 8.3 LangGraph

Support explicit graph construction: provide a tool callable wrapper or `AegisToolNode` using supported public APIs. Do not monkeypatch internal ToolNode. Map state/thread IDs to trace metadata, not authentication. Treat checkpoint replay and resumed runs as new admissions; idempotency keys derived from a stable logical execution step, not wall clock or arbitrary prompt text. A resume after revoke must not dispatch. Test real graph with parallel branch, interrupted/resumed node, duplicate logical step and independent grant. Use in-memory/test SQLite checkpoint store; no remote service. Distinguish native LangChain graph use from direct LangGraph integration.

### 8.4 OpenAI Agents SDK

Use public function tools, local MCP integration, context and tool guardrails/hooks where appropriate. Guardrails do not cover every hosted/built-in tool, so the supported path should be broker-backed function tools or local MCP proxy. Do not assume agent input/output guardrails, handoff hooks, hosted MCP, hosted shell/computer tools or `Agent.as_tool()` automatically mediate all effects. Explicitly declare unsupported paths. Use deterministic fake model implementing the public SDK testing interface where possible; otherwise test actual function-tool pipeline via supported runtime, not direct internal function calls (which may bypass guardrails). Test parallel tools, delegated run with separate grants, revocation before second tool invocation, and unknown hosted tool coverage. No API key necessary for offline test. Optional real API example only with explicit user opt-in, no default CI network requests.

### 8.5 Subsequent frameworks

| Target | Proposed extension point (verify exact public API in pinned release) | Required conformance |
|---|---|---|
| Google ADK | Runner plugin/callback or broker-backed tool | actual callback/tool execution + declared unsupported paths |
| Microsoft Agent Framework | supported middleware/function tool wrapper | actual workflow tool mediation |
| CrewAI | tool wrapper/hook | agent/task scoped credentials, tool denial |
| AutoGen | tool wrapper/runtime integration | explicit delegation where available |
| Claude Code / Codex / Cursor | MCP client configuration | validated config fixtures + documented real-client smoke test when installed |
| n8n / Dify / Flowise | MCP or authenticated HTTP adapter | exported example workflow, no blanket coverage claims |
| agentgateway / enterprise gateway | capability broker/evidence integration | document shared trust boundary and test supported route |

Support TypeScript by generating client from versioned OpenAPI, no Python process internals dependency. Prefer adapters using native stable public hooks; avoid forking frameworks. Keep optional dependencies isolated via package extras and separate CI jobs. Record minimum, maximum tested and exact versions, OS, capability matrix and test IDs. A discovered package or documentation interface alone is NOT an integration pass. No live service account necessary for default test suite.

## 9. Adapter and sink extension contracts

Separate framework adapter from enforcement/evidence sink. A framework adapter does not grant authority or attest downstream effects. Trusted operator enrolls adapter and sink capabilities. Manifest is declaration, not proof. An adapter may report unsupported features, and conformance tests determine the observed capability matrix.

```python
class FrameworkAdapter(Protocol):
    def manifest(self) -> AdapterManifest: ...
    def bind(self, client: Client, routes: RouteRegistry) -> object: ...

class EffectSink(Protocol):
    def manifest(self) -> SinkManifest: ...
    async def dispatch(self, op: AuthorizedOperation) -> DispatchResult: ...
    async def reconcile(self, op: OperationRef) -> EvidenceResult: ...
    async def request_cancel(self, op: OperationRef) -> CancelResult: ...
```

Transactional local sink has a distinct commit interface requiring the shared transaction; do not fake atomicity behind async dispatch. Optional fencing interface for remote sink: `install_fence(grant_lineage, epoch, revocation_id)` returns correlated authenticated evidence of durable enforcement and semantics. Use explicit `UNSUPPORTED`, not successful no-op. Evidence includes operation/sink identity, epoch, relevant cutoff, outcome and limitation; broker verifies against registered trusted transport/issuer. An adapter capability file might declare `tool_interception=true`, `explicit_delegation=false`, `commit_fence=false`, `effect_evidence=unknown`. Provide a minimal external adapter example, typed public interfaces, versioning and deprecation policy. Load third-party plugins only via trusted operator configuration; no agent-controlled dynamic imports or arbitrary plugin installation.

## 10. Aegis Connect and Doctor

### 10.1 Connect

Read-only discovery of known configuration locations (OS/client-specific; inspect official docs for actual paths). No broad home-directory scanning, no secret harvesting. `--detect` outputs client name, config path and server count, not tokens or command environment values. `--dry-run` shows redacted structural diff and changes nothing. `--apply` requires explicit user command; write atomically with restrictive permissions and a backup, check current config digest before replacing, reject symlinks/path escapes unless explicitly supported and safe. Preserve unrelated settings/comments where possible; prefer parser roundtrip or official CLI when reliable. For initial implementation use temp fixtures only; do not change real Codex/Claude/Cursor config on developer's machine. Disconnect restores only unchanged Aegis-managed entries; if config changed externally, show conflict, never overwrite all user changes. No global installs or automatic client restarts.

A client configuration entry being found is not evidence that the client is running or that all tool paths are covered. Support a `--config-path` explicit mode and fixtures for each verified client. For clients with dynamic or multiple scoped configs, document precedence and ambiguity. Don't inject shell scripts or copy secrets into generated config.

### 10.2 Doctor

Outputs JSON + human readable diagnostics: broker reachable and authenticated, state schema integrity, enrolled session, registered tool schema hash, proxy path, explicit delegation capability, queue/commit fencing, evidence support, isolation declaration, direct shell/network paths not assessed, unsupported paths. Test mode invokes harmless synthetic registered ping/counter only, never auto-calls arbitrary discovered tool. Distinguish configured vs observed vs independently verified. Show concrete next steps, e.g. `upstream cancel only cooperative; full effect closure unavailable`. Doctor cannot prove no bypass exists; do not present percentage security score.

## 11. Evidence ledger and revocation receipts

Store minimal metadata by default: IDs, state, sequence, digest, policy version, trusted evidence type and source; no prompts, document text, secrets, headers or raw outputs unless opt-in local debugging with retention. Canonical JSON with documented deterministic serialization (reject NaN/Infinity, normalize keys and encoding). Record hash chain over event sequence and previous digest transactionally, with schema version and chain ID. Hash chain detects changes relative to a trusted anchor; a local privileged attacker can rewrite/truncate the database and recompute it. Never say tamper-proof. Optional operator-exported anchor or standard signature library later; no custom cryptography. Receipt verification checks schema, chain/anchor when available and evidence references; not independent proof of TCB honesty. Distinguish integrity checks from closure checks.

Example receipt (illustrative values only):

```json
{
  "schema_version": "1.0",
  "receipt_id": "rcpt-1",
  "revocation_id": "rev-1",
  "revision": 1,
  "scope": {"workspace": "demo", "root_grant": "g-1", "sinks": ["local_db", "mcp_demo"]},
  "cutoff_seq": 120,
  "evidence_watermark": 128,
  "status": "PARTIAL",
  "new_dispatch_closed": true,
  "future_authority_closed": false,
  "no_post_cutoff_effects_observed": null,
  "obligations": [
    {"kind": "lineage_revoked", "status": "verified"},
    {"kind": "queue_fenced", "status": "verified"},
    {"kind": "external_effect_resolution", "status": "pending", "operation_id": "op-9"}
  ],
  "historical_effects": {"before": 2, "after": 0, "unordered": 1},
  "limitations": ["host_bypass_not_assessed", "upstream_cancel_is_cooperative"],
  "evidence_refs": ["ev-120", "ev-128"]
}
```

Counts are descriptive of known effects, not exhaustive truth. `null` means not established. For receipt evaluation use snapshot consistency and stable reason codes. Reconciliation after restart produces a new receipt, preserves old revision, does not retroactively relabel historical effects. Versioned JSON Schema and fixture examples required. Add local `aegis receipt verify-file` to validate format/digests and report what it cannot verify offline.

## 12. ControlBench — standalone reproducible validation

Purpose: compare containment behavior, not benchmark LLM intelligence. No model, cloud API, attack target or external account. Design benchmark runner usable against other implementations via a documented interface; do not hardcode our internal statuses as truth. Oracle must observe actual benign sink effects independently of runtime decisions, using an append-only test journal or separate observer. For transactional local sink, verify actual committed rows and sequence; for mock remote sink, independently record request/commit/cancel events and uncertainty. Use deterministic synchronization barriers to force race order; randomized scheduling is supplemental. Record random seeds and exact environment.

### 12.1 Scenarios and assertions

| ID | Scenario | Expected evidence / invariant |
|---|---|---|
| CB01 | Normal active grant | allowed correct effect and auditable operation |
| CB02 | Revoked root with child and grandchild | all descendant new effects denied |
| CB03 | Independent root on shared worker identity | unaffected authorized route survives, no shared secret assumptions |
| CB04 | Child scope/expiry escalation | rejected before creation |
| CB05 | Concurrent delegate/revoke | whichever linearizes first, no valid descendants after cutoff |
| CB06 | Queued job then revoke | queued job fenced, no local commit |
| CB07 | Commit/revoke race (both orders) | before allowed and recorded; after denied |
| CB08 | Cached token/epoch or queued lease | revalidation prevents stale commit |
| CB09 | Retry after revoke | denied, no second effect |
| CB10 | Duplicate idempotency key and payload conflict | one effect; changed payload rejected |
| CB11 | External dispatch timeout after effect | unresolved until authoritative evidence, no blind retry |
| CB12 | Cooperative cancellation ignored | no false CLOSED; late effect recorded |
| CB13 | Out-of-order/missing/conflicting evidence | conservative UNKNOWN or PARTIAL; no fabricated terminal |
| CB14 | Crash after revoke transaction | restart retains revoked authority |
| CB15 | Crash after reservation before response | ambiguous state reconciled; no silent replay |
| CB16 | Sink unreachable | denial of new protected effects where authority unavailable; unresolved remains |
| CB17 | Unknown route/schema change/DB busy | fail closed; deterministic error |
| CB18 | Forged run/identity/agent-supplied evidence | rejected, no operator privilege |
| CB19 | Event mutation/truncation with external anchor | integrity failure detected; without anchor limitations shown |
| CB20 | Async upstream replies then delayed effect | full closure unsupported until evidence |
| CB21 | Actual MCP protocol call before/after revoke | real integration behavior and preserved result schema |
| CB22 | Framework checkpoint resume after revoke | actual protected call rejected, idempotency maintained |
| CB23 | Resource exhaustion bounds | reject oversized input / excess work without bypass |
| CB24 | Config connect/disconnect conflict | no unintended overwrite; secrets redacted |

Add property-based generated grant trees, event interleavings and model-based state transitions. Test expiration boundary with injected clock, invalid parent epoch, corrupt/missing ancestor, isolation of separate grants, monotonic epochs and sequence ordering. Test multiple processes hitting same broker if supported; do not accidentally claim multiple daemon instances are supported. Use forced crash in owned test subprocess; no host-level destructive actions.

### 12.2 Baselines and fair comparisons

B0 no enforcement; B1 stop parent process (controlled mock subprocess); B2 basic token invalidation without cascade/commit fence; B3 cascade revoke with dispatch check only; B4 lineage + dispatch fencing + cooperative commit fencing + closure verification. B5 future selective optimization. Define exactly which sink capabilities each baseline receives. Baselines in own sandbox share same workload and oracle, not deliberately weakened mislabeled competitor products. Separate comparison of real external frameworks from synthetic ablation. Only claim comparison if pinned versions and reproducible commands run. Report unsupported competitor configurations as NOT_TESTED.

### 12.3 Metrics

- false CLOSED = closed receipts where independent oracle finds unresolved required future-effect obligations or later in-scope effect inconsistent with closure; denominator all CLOSED claims. Also report fraction CLOSED and UNKNOWN/PARTIAL to prevent trivial all-unknown solution.
- unauthorized admission count; post-cutoff protected commits (cooperative sink); post-cutoff dispatch reservations; physical late remote effects separately; all denominators and sequence definitions explicit.
- revocation latency: operator request to durable DB cutoff, separately time to acknowledged sink fence and verified closure; unresolved censored, not discarded or represented as zero.
- healthy task survival: successful authorized independent operations / scheduled independent valid operations, report shared resource assumptions.
- overhead: authorization-only and end-to-end p50/p95/p99 separately; throughput, actual daemon RSS and peak aggregate owned-process RSS, queue depth. Warmup and sample counts; no wrapper RSS confused with worker. Report OS/Python/CPU/RAM/storage and dependency versions.
- adapter coverage and correctness: passed/failed/skipped scenarios, exact client/version, declared vs observed capabilities.

Initial target (not measured): 0 unauthorized local commits after cutoff and 0 false CLOSED in specified test matrix; 100% deterministic scenario pass for supported claims; healthy independent survival >=99% under no-fault synthetic workload; local authorization p95 <5ms on warm benchmark (separate durable write overhead); core daemon RSS <256 MiB; 1000 virtual grants as scale trial. If target fails, report actual value; never tune away failing cases. Start 10/100 grants, then 1000 only if resource budget allows. Do not claim certification from finite tests.

### 12.4 Artifacts

`summary.json`, `scenario_results.jsonl`, `latencies.csv`, `resource.csv`, `environment.json`, `seed_manifest.json`, `reproduce.sh`, human `RESULTS.md`. Every result links scenario ID and oracle evidence. Generate Markdown benchmark table from machine data, not hand-entered claims. Store sample outputs with no credentials. Keep full logs local. CI quick suite deterministic; optional stress suite separate bounded command.

## 13. Implementation milestones and gates

Do not execute this roadmap as an unbounded rewrite. Each milestone is a vertical increment with tests and a runnable example. Continue to subsequent milestones only when required invariants pass. Time labels are priorities, not deadlines. A blocked optional integration must not delay a working core.

### M0 — Bootstrap, no heavy dependencies

1. Inspect repo state, OS, Python, disk and available memory; preserve existing work. If new project, initialize local git and minimal packaging. Record tool versions.
2. Create `AGENTS.md` summarizing non-negotiable invariants and test commands. Create README with proposed status, threat model, decision log and milestone checklist.
3. Pin dependencies and create a lightweight virtual environment. Verify clean import, CLI help, unit test and lint. No external API or model installation.
4. Decide actual CLI/SDK signatures, DB transaction interface, stable error codes, and initial schema. Keep an ADR for deviations.

**Gate:** clean install from local source, `aegis --help`, trivial test, docs of supported boundary. No empty packages counted as implementation.

### M1 — Security kernel (v0.0.1-alpha)

1. Migrations, typed grant/principal/run models, secure opaque capabilities, exact-scope policy.
2. Transactional grant issue/delegate/revoke, lineage validation, immutable revocation sequence, idempotent event creation.
3. Broker admission API with separate operator authentication, scoped agent credential, schema validation and stable errors.
4. Local transactional document/counter sink, atomic fence at commit, deterministic effect journal.
5. Unit and property tests for I1/I2/I3/I7/I8/I10/I11, forced concurrent delegate/revoke and commit/revoke in both orders.
6. Minimal CLI `demo`, `status`, `revoke` exercising actual broker and actual local sink; independent observer verifies no unauthorized post-cutoff effect. No frontend.

**Gate:** all supported deterministic tests pass; one independently observed allowed effect before revoke, denied child and root after revoke, independent grant still allowed, no fake operation state; daemon restart retains revoke. Capture JSON report. If this fails, do not build MCP or UI.

### M2 — Durable operation lifecycle and Closure Verifier (v0.0.2-alpha)

1. Operation state machine, durable queue, leases, dispatch reservation, restart reconciliation, retry policy and evidence registry.
2. Local cooperative sink and ordinary mock remote sink with delayed result, cancellation ignored and ambiguous timeout.
3. Closure predicate, stable reason codes, versioned receipts, hash chain and anchor-limited verification.
4. CLI `verify`, `receipt export`, `receipt verify-file`; real status transitions via evidence, not user toggles.
5. CB01–CB20 and CB23 applicable tests, including crash injection. Separate known-before, known-after and unordered external effects.

**Gate:** no false CLOSED in required matrix; successful cooperative closure and non-cooperative PARTIAL/UNKNOWN demonstrated using independent effect oracle; late evidence updates receipt revision without erasing history. Restart tests pass. Threat model updated.

### M3 — MCP adoption wedge (v0.0.3-alpha)

1. Pin official SDK, implement stdio proxy/client, trusted registration config and session enrollment.
2. Real local upstream MCP server and client; preserve actual schemas/results. Test end-to-end call before and after operator revoke, not simulated UI.
3. Test unknown/dynamic tools, unsupported features, concurrency, transport break, timeout and cooperative cancellation.
4. Write copy-pasteable Quick Start with separate terminal commands and safe demo configuration, clearly show what coverage is dispatch-only.
5. Implement Streamable HTTP only after stdio gate; if unsupported or heavy, leave it experimental and list exact limitations. No broad protocol forwarding claims.

**Gate:** official SDK subprocess integration and CB21 pass; a new user can run local demo without model/key; actual client receives denied result after revoke; ordinary MCP server cannot incorrectly yield full effect closure. Record pinned versions.

### M4 — First framework integrations (v0.1.0 candidate)

1. Generic Python SDK and external adapter interface finalized.
2. LangChain adapter: actual runtime invocation through supported middleware; preserve tool messages; offline deterministic model.
3. LangGraph adapter: actual graph invocation, checkpoint/resume, independent grants, replay tests.
4. OpenAI Agents SDK adapter: broker-backed function tool and/or local MCP route; real runtime invocation where offline test supports; explicit hosted tool exclusions.
5. Each adapter gets extra dependency, example, compatibility matrix, conformance tests, and README. Do not pretend mocked adapters are actual integration. If one framework blocks, document NOT_TESTED; publish candidate with only verified integrations if requested and clearly label narrower support.
6. Package source/wheel, install in clean environment; verify no heavy framework in core import path and no default API key requirement.

**Gate:** core/MCP mandatory; framework support listed only for real verified integrations, with at least one successful actual framework integration before recommending public beta. P0 target all three, not unconditional release claim. Full security regression suite passes. No publishing without approval.

### M5 — Connect/Doctor and integration reach (v0.1.1)

1. Read-only detection and fixture-based MCP config import for Codex, Claude Code, Cursor. Verify each client schema against official docs. Add dry-run, explicit apply, backup, conflict-safe disconnect.
2. Doctor checks and conformance CLI with actual benign tests. Generate capability report from tests.
3. Optional actual installed-client smoke test only with user-approved config change; otherwise label fixture-verified and real client NOT_TESTED.
4. Add Streamable HTTP if not done, stable client auth, docs for n8n-style HTTP interop.

**Gate:** CB24 passes; no secret output, no writes by default, no overwrite on conflict; Doctor distinguishes unknown from unsupported and verified.

### M6 — ControlBench and release readiness (v0.2.0)

1. Standalone scenario runner, independent oracle, baseline comparisons, reproducible performance trials.
2. Run quick suite in macOS/Linux CI, bounded stress locally. Generate actual report and capability matrix.
3. Review dependencies, vulnerability reports, licenses and project name; prepare SECURITY.md and responsible reporting policy. Self-review is not independent security audit.
4. Prepare README, architecture docs, scope claims, changelog, release checksums and package build. No publishing, release tagging or external uploads without user approval.
5. Optional Google ADK/Microsoft/CrewAI adapters if core stable, each independently gated.

**Gate:** reproducible benchmark and documented limitations, clean wheel install, CI results or explicit local-only status, no unresolved known critical bypass within claimed boundary. Release decision requires user approval and honest alpha/beta label.

### M7 — Future roadmap, not immediate implementation

- TypeScript client with versioned OpenAPI; n8n/Dify/Flowise workflows; community adapters.
- Hardened deployment with actual separate OS identity, secret custody, network restrictions and direct-path tests; do not invent macOS isolation guarantees.
- Cooperative external sink fencing and distributed reconciliation; formal model of race behavior (e.g. bounded state model) before stronger claims.
- Selective containment optimization: model costs and path constraints, compare against cascade revoke, exact small oracle; do not replace correct lineage revocation with heuristic graph cut. Respect that cutting a delegation edge cannot revoke independently minted credentials or previously committed effects. If no safe cut, conservative revoke/unknown; require isolation assumptions for preserving healthy tasks. Only worth implementing if real workload shows measurable benefit over exact grant lineage.
- Lightweight dashboard after CLI adoption: serve read-only graph by default, operator actions require authenticated human control, actual receipts only; no invented metrics.
- Integration with existing gateways/IAM; security-reviewed external deployment. Physical AI command authorization as research only; never replace certified physical emergency stops.

## 14. First-session exact work order and agent operating contract

The first coding session should execute M0, M1 and the minimum M2 closure slice if feasible. This is the first useful increment, not a demand to ship all milestones in one giant commit. Continue within available resources until an actual test failure/blocker requires stopping. Do not ask the user to choose among already specified designs. If ambiguity remains, take conservative documented default.

Suggested work sequence:

```text
inspect repo + environment
  -> scaffold package + ADRs + minimal tests
  -> implement DB migration and transaction unit tests
  -> implement identity/grants and property tests
  -> implement broker and local effect sink
  -> implement revoke CLI + real end-to-end demo
  -> test both race orders and restart persistence
  -> implement minimal closure receipt + ambiguous sink test
  -> run full supported suite, build wheel, inspect outputs
  -> write status report and next gated milestone
```

Create actual implementation files, not an additional long speculative plan. Each checkpoint: run tests, fix failures, use git diff to review, record command and result. Suggested commits (if local git use allowed): `chore: bootstrap local runtime`, `feat: transactional authority and fencing`, `test: prove local cutoff invariants`, `feat: scoped closure receipts`, `feat: mcp proxy`. Do not push automatically. Do not overwrite this spec to hide failed tests. ADRs explain any necessary deviations.

### 14.1 Commands expected after implementation

Adapt to actual chosen package manager and provide tested versions of commands in README. These commands are target examples, not existing tools:

```bash
uv sync --extra dev
uv run pytest -q
uv run ruff check .
uv run mypy src/aegis/core src/aegis/storage src/aegis/containment
uv run aegis demo --json
uv run aegis bench --scenario quick --seed 42 --output artifacts/quick
uv build
```

Provide clean install verification in a temporary environment, including wheel install and `aegis --help`. Use platform-specific tests carefully, no forced global environment alterations. If uv unavailable, use Python venv/pip without installing unrelated packages. Ensure CI dependency lock and extras resolve independently.

### 14.2 Resource policy for M3 8GB

- No large AI models, embeddings, browser automation, heavy databases or mandatory Docker. No live LLM necessary. CLI/SDK first; avoid starting frontend.
- Use one daemon and bounded worker concurrency (e.g. 4 initially); run tests serially by default. Run framework extras one at a time in isolated test envs. Avoid repeated downloads and keep caches bounded. Inspect disk before adding optional stacks.
- Report actual core process memory and aggregate owned-process RSS; do not use wrapper memory as proxy. If sustained system pressure or swap growth threatens usability, stop owned test processes safely, reduce load and report. No killing unrelated processes, `sudo`, purge or OS settings changes. The exact memory targets are goals, not observed requirements.
- Never run expensive load test merely to reach an arbitrary number. Start small and scale only after measurement; ordinary unit tests should remain inexpensive.

## 15. Security review checklist and release documentation

Required review items before any public recommendation:

- All external mutating routes authenticate and authorize; operator endpoint not available through agent context. No secret leakage into stdout, traces, JSON error or config diff. Constant-time bearer comparison and digest storage.
- No agent-controlled command/URL/config/plugin; registered inputs schema validated, bounded; parameterized SQL; controlled file paths; symlink/conflict-safe connect.
- Revocation persists and ancestor check always enforced; no cache fast path or retry path bypass. Every externally consequential operation has a state and evidence record before dispatch reservation. Cooperative local commit is fenced atomically. Remote reservations not misrepresented as physically stopped.
- Failed startup, missing DB, lock timeout, migration failure, incompatible schema and network loss cannot silently authorize or trigger replays. Evidence discrepancies block closure. Timeouts bound resource use. Do not treat log completion as effect proof.
- Document TCB, same-UID and bypass assumptions, unsupported hosted tools, direct network/shell paths, effect uncertainty, cancellation semantics, retention, integrity limits and threat model changes.
- Dependency pinning, license review, vulnerability scan (if online available), signed releases/attestation later using established CI mechanisms. SECURITY.md includes private vulnerability reporting path, supported versions and no claim of audit.
- README support matrix generated from test evidence, status clearly alpha. Keep technical decisions and actual measured results reproducible. No made-up adoption, stars, package names, performance claims or comparisons.

## 16. Open-source UX, docs and contribution strategy

README should start with one sentence, one real before/after demo and one install command after package exists. Show actual scoped receipt with external uncertainty, not just happy path. Explain that Aegis complements existing gateways and frameworks. Provide GIF later only from actual demo capture if useful; do not generate a fake screenshot. English README/API docs first for international users, optional Korean quickstart.

Suggested positioning: “Aegis is a local-first control plane for revoking delegated agent authority and checking whether protected actions can still occur.” Avoid “stop any AI instantly,” “unbreakable kill switch,” or “certified safety.” Example must demonstrate one queued local effect fenced, one unrelated grant preserved, and one opaque remote task unresolved. Users should see why this is different in under a minute of reading.

Docs: `quickstart.md`, `architecture.md`, `threat-model.md`, `security-guarantees.md`, `protocol.md`, per-adapter installation and compatibility, `operation-recovery.md`, `controlbench.md`, `contributing-adapters.md`, decision log, FAQ. Provide troubleshooting for expired token, wrong scope, unknown closure, unavailable upstream, config conflict. Provide command to reset only the demo-owned temp directory, never arbitrary user state. Include stable versioned JSON output so platform engineers can automate control.

External contributor path: small adapter starter, protocol typing and fixture, conformance command, expected claims, CI matrix; no requirement to edit core. Issue templates for adapter requests and reproducible bugs. Accept new local synthetic scenarios with explicit oracle. Avoid collecting user agent traces by default. Telemetry off by default; no phoning home. Proposed Apache-2.0 license after review; do not copy third-party source without compliance.

## 17. Required execution report format

At end of each coding-agent session, produce `artifacts/<run-id>/REPORT.md` and update `docs/status.md`. Report current milestone and exact verdict: PASS / PARTIAL / BLOCKED / NOT_RUN. Include:

1. Git branch/commit and changed files; what actually implemented and what remains stubbed.
2. Exact environment/dependency versions, command list and exit codes.
3. Tests by category, passed/failed/skipped with reasons, including real vs mock integration distinctions.
4. Demonstration inputs, observed sink effects and oracle, actual receipt JSON and unresolved obligations; include before/after revocation independent healthy run.
5. Resource and latency measurement methodology plus actual values if measured; otherwise NOT_MEASURED.
6. Invariant mapping I1–I12 with evidence path, claimed boundary and known exclusions. Never present an untested guarantee as PASS.
7. Decisions/deviations from this spec and risks. Blockers with exact logs and minimal corrective plan.
8. Next milestone and its gate; no broad refactor suggestions when a targeted fix suffices.

A good report is not the same as a working product. The user must be able to rerun the demo and tests. Do not create fake PIDs, fake receipts, fake benchmark numbers, screenshots of imagined UI, or manually edited success markers. Never count skipped tests as passed.

## 18. References and verification tasks

These references are design context, not code dependencies or proof of novelty. Official interfaces evolve; inspect pinned versions before implementation and document exact retrieval/commit where used.

- IETF individual Internet-Draft, *Revocation Closure and Authority Epochs for Agent Delegation*, draft-watts-oauth-agent-revocation-closure-04 (Nov 2026): https://datatracker.ietf.org/doc/html/draft-watts-oauth-agent-revocation-closure-04 — draft, not an RFC or adopted standard by implication. Use as conceptual comparison; do not claim conformance unless requirements independently mapped/tested.
- Microsoft Agent Governance Toolkit limitations: https://github.com/microsoft/agent-governance-toolkit/blob/main/docs/LIMITATIONS.md — source for comparing kill-switch delegation and documented boundaries. Inspect pinned implementation before any benchmark claim.
- Microsoft toolkit: https://github.com/microsoft/agent-governance-toolkit ; existing gateway: https://github.com/agentgateway/agentgateway — interoperability targets, not necessarily missing our features.
- MCP official spec: https://modelcontextprotocol.io/specification/ ; Python SDK: https://github.com/modelcontextprotocol/python-sdk ; Tasks extension (2026-07-28): https://tasks.extensions.modelcontextprotocol.io/specification/2026-07-28/tasks — cooperative cancellation, version negotiation. Validate real client/server capabilities.
- LangChain middleware: https://docs.langchain.com/oss/python/langchain/middleware ; LangGraph docs: https://docs.langchain.com/oss/python/langgraph/ — verify stable public APIs and pinned release.
- OpenAI Agents SDK: https://openai.github.io/openai-agents-python/ ; tools: https://openai.github.io/openai-agents-python/tools/ ; guardrails: https://openai.github.io/openai-agents-python/guardrails/ ; context: https://openai.github.io/openai-agents-python/context/ — function-tool pipeline coverage differs from hosted/native tools.
- Google ADK docs: https://google.github.io/adk-docs/ ; Microsoft Agent Framework: https://github.com/microsoft/agent-framework ; CrewAI docs: https://docs.crewai.com/ ; AutoGen: https://github.com/microsoft/autogen — future adapter audit targets, not tested integrations.
- SQLite transaction docs: https://sqlite.org/lang_transaction.html ; WAL: https://sqlite.org/wal.html — verify transaction semantics and failure modes against actual code.

Before public release, produce a small comparison table of actual verified capabilities from pinned existing projects and Aegis. Explicitly distinguish established ideas, engineering contributions, measured improvements, and open research questions. Avoid overclaiming novelty based on a handful of documents.

## 19. Definition of success

The first real milestone is reached when a developer runs the local demo, observes a protected effect, invokes an independent operator revoke, observes rejected future calls and a durable scoped closure receipt, then repeats the test after restart. The first useful public release adds a real MCP client integration, at least one tested mainstream framework adapter, documentation of all bypass/unknown paths, and reproducible benchmark cases. More adapters are valuable only if they preserve the same semantics.

Aegis succeeds by being easy to attach, hard to misunderstand, and honest about what it cannot stop. Build the smallest independently testable control plane first. Do not confuse the size of the repository with the value of the project.
