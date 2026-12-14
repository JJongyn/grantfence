> This file is a dated implementation history. Paths under `artifacts/` refer to local ignored
> evidence and are not part of the public Git tree. For the current candidate summary, see
> [qualification.md](qualification.md). Raw result files must be obtained from the maintainer if
> they are needed for an independent review.

# Product sprint follow-up — 2026-12-13

This section records newly reproduced evidence. It does not rewrite milestone results above.

## Current sprint status

- `PRODUCT_REGRESSION`: **PASS — 81 tests** on uv-managed CPython 3.12.14; includes the opt-in
  official filesystem MCP test using a temporary directory. Ruff passed. A first run exposed a stale
  Doctor schema expectation and a test evidence-directory setup error; both were fixed before the
  final 81-pass run. A targeted follow-up covering Doctor and remote fencing passed 9 tests.
- `UI_STABILITY`: **PASS — scoped source browser test**. Screenshot capture traversed Overview,
  Agents, Authority Explorer, Operations, Revocations, Receipts, Incident Replay, Integrations and
  Settings at desktop, tablet and mobile sizes. The grant-state view renders all three categories and
  preserves zeros; it is a snapshot distribution, not a trend. Mobile keeps the control/read-only
  status visible. This is fixture-backed browser evidence, not usability research.
- `REAL_MCP_SERVER_INTEGRATION`: **PASS — scoped local stdio**. Official `mcp` Python SDK Client
  2.2.0 → GrantFence stdio Proxy → Broker → separate official
  `@modelcontextprotocol/server-filesystem@2026.1.14` process. The independent filesystem oracle
  found a successful pre-revoke write, no post-revoke write, and a successful independent-grant
  write. The MCP receipt remained `UNKNOWN`, correctly, because this server has no trusted terminal
  fencing contract. Two moderate npm findings in the temporary upstream test package's `glob` and
  `minimatch` dependencies are documented; neither is a GrantFence runtime dependency.
- `CODEX_ACTUAL_TOOL_CALL`: **NOT_RUN**. No authenticated Codex model/tool call was approved or made.
  No real user configuration or credential was read or changed.
- `REMOTE_FENCING_REFERENCE`: **PASS — experimental local reference tests**. Four tests exercised
  two-process/SQLite behavior: both commit/fence lock orders, historical effect preservation, late
  denial, replay/conflict behavior, stale fence rejection, evidence tampering, lost-ack retry,
  process restart and an independent grant. This validates only the local reference protocol.
- `REMOTE_CLOSURE_VERIFICATION`: **PARTIAL / NOT INTEGRATED**. Broker does not deliver an
  authenticated complete grant/cutoff/obligation snapshot to the reference sink, nor verify its proof
  to revise a receipt. Generic MCP remote receipts remain `UNKNOWN`. No Control Center remote-fence
  state is inferred from this prototype.
- `INSTALLED_PACKAGE_VERIFICATION`: **PASS — wheel-scoped**. New wheel and sdist built. A fresh
  Python 3.12.14 venv imported GrantFence from `site-packages`; Node was not needed by the installed
  UI server. Playwright exercised the installed Control Center, Broker-backed preview/revoke,
  revoked-child denial, independent-grant survival and the actual local effect store. The test
  observed an `UNKNOWN` external receipt. Hosted CI was not run.
- `SECURITY_REVIEW_STATUS`: **Maintainer review only; external independent review NOT_RUN**. Fixed
  Doctor's hard-coded schema version (6 vs actual 7). Read-only defaults and opt-in mutation session
  controls were exercised in tests. Same-UID host processes, direct shell/network paths, upstream
  TOCTOU, and production remote evidence trust remain outside the verified boundary.
- `RELEASE_READINESS`: **LOCAL PRODUCT VERIFICATION READY (scoped), PUBLIC RELEASE NOT ASSERTED**.
  Existing source tree remains dirty and uncommitted. No commit, push, tag, package publication, user
  settings or credentials were used. The separate package has unresolved moderate dependency audit
  findings; no forced override was attempted.

## New artifacts and measurements

The reproducible run is in `artifacts/2026-12-13-realworld-remote-fencing/`:

- `logs/full-pytest-final.log`: full 81-test result; `logs/frontend.log`: lint, production build and
  source browser run. `evidence/closure-audit.json`: 0 false CLOSED among 26 audited claims across 57
  preserved test databases.
- `evidence/real-mcp/official-filesystem-mcp.json` and `upstream-workspace/`: independent local file
  effect oracle and hashes; no tool effect after revocation.
- `source-browser/screenshots/`: live fixture-backed Control Center views. The Playwright test covers
  1440×900 desktop, 1024×768 tablet and 390×844 mobile. `overview-1440x900.png` and
  `overview-mobile.png` are examples.
- `installed-wheel/`: clean-wheel installation, installed module path, Playwright result, independent
  local effect oracle, startup/RSS/heap/bundle measurements.
- `evidence/filesystem-mcp-npm-audit.json`: dependency audit for the separately used upstream MCP test
  server; `evidence/frontend-npm-audit.json`: zero findings for frontend dependencies.

Observed installed run: Final clean-wheel run: Broker startup 0.137 s; Broker+console startup 0.214 s; Broker RSS 22,096 KiB;
console RSS 28,896 KiB; Browser heap 10.0 MB used / 18.2 MB total; installed JS/CSS bytes 760,186.
These are single-run local samples, not a performance guarantee. The final wheel SHA-256 is
`40d78a6c0d14e7b6246e6a284e5b4511226bf271d6e268debaed9aee91b85ca0`; final sdist SHA-256 is
`3f14d77fff8c959f0c6305b90873097e3c1055bae79e68d00ad4e6b120ee25df`.

# Development status

Historical baseline: 2026-12-12 KST. This is a local readiness report, not a release notice or independent
security audit. Raw test databases and machine transcripts are retained in the maintainer's local
review archive and are excluded from the source-only repository snapshot.

## Milestones

- **M0/M1: scoped PASS**, local security kernel and reference path.
- **M2: scoped PASS**, defined local/mock ControlBench profile. Does not imply external terminal
  fencing.
- **M3: tested stdio scope PASS**, official MCP Python SDK 2.2.0 Client, GrantFence proxy and Broker,
  trusted local upstream, and independent fixture sink. M3-01–18 remain the prior recorded scope.
  Real Codex, Claude Code and Cursor programs were not tested.
- **M4 full: PARTIAL.** Actual selected paths were run for framework-neutral SDK, LangChain 1.6.0,
  direct LangGraph 1.3.2 StateGraph/ToolNode and OpenAI Agents SDK 0.27.0 Runner/FunctionTool. Local
  timeout and cancellation-after-commit tests retain `UNKNOWN` caller/remote state and exercise
  same-operation reconciliation without a second effect. Clean-wheel profiles passed for all
  advertised local subsets. AC07 and AC11 remain NOT_RUN in the shared matrix; persisted checkpoint
  across Broker restart and full LG/OA scenario matrices are not established.
- **M4 alpha profile: scoped PASS** for the exact local runtime paths listed above, based on actual
  framework calls and clean wheel execution. This is not universal framework mediation.
- **M5 full: PARTIAL. M5 fixture alpha profile: PASS, scoped.** Connect fixture scenarios C01–C12,
  generated-config official MCP SDK path, Doctor read-only output and explicit benign fixture test
  passed. Actual Agent client launches are NOT_TESTED. A concurrent non-cooperating config writer
  race remains a limitation. Fixture configuration is not proof of Codex/Claude/Cursor compatibility.
- **M6 local readiness: PARTIAL; `ALPHA_CANDIDATE_READY = NO`.** The owner selected MIT for the local
  source, and the source distribution now includes the license file. Owner provenance attestation,
  hosted CI, independent security review and publication review remain open.

## Reproduced results

- Environment: macOS 14.6 arm64, Apple M3 / 8 GB; uv 0.12.14; uv-managed CPython 3.12.14.
- Full regression after the identity migration and pytest security update: **72 passed** in 32.49 s
  on pytest 9.0.3. Ruff passed. The independent audit used the isolated final pytest basetemp and
  found **0 false CLOSED / 25 CLOSED receipts** across 54 preserved test
  databases. The audit only evaluates local rows and fixture sinks.
- Product sprint, after adding the read-only Control Center and demo cleanup: **75 passed**; Ruff
  passed. Fresh Independent Closure Audit: **0 false CLOSED / 26 audited claims / 55 fixture DBs**.
  Installed MCP SDK demo observed two successful calls before revoke, `AUTHORITY_REVOKED` after
  revoke, unchanged remote reservation count (2 before / 2 after), a surviving independent grant,
  and three independent sink effects with no forbidden effect. Its receipt stayed `UNKNOWN`.
- Adapter conformance: **45 PASS, 0 FAIL, 2 NOT_RUN**. AC07 (distinct logical steps reusing a model
  call ID) and AC11 (restart independently through each local framework) have explicit reasons in
  `conformance-final.json`.
- Clean wheel matrix: **8/8 PASS** (Core, MCP, LangChain, LangChain+MCP, LangGraph, OpenAI Agents,
  Connect+MCP, all supported extras), each in an isolated uv-managed Python 3.12.14 environment
  outside the checkout. Installed module paths were asserted to be in each venv; each profile used
  pytest 9.0.3 where applicable.
- Historical eight-profile wheel, secret-pattern and package results are retained in the prior
  release-preparation archive; they are not a claim about this sprint's modified tree. This sprint
  built a new wheel and sdist, verified the LICENSE member, installed the wheel in a fresh external
  venv, and exercised the official MCP SDK Client, Proxy, Broker and independent JSONL effect sink.
- Dependency metadata inventory records 70 lock entries (GrantFence plus 69 third-party packages).
  `pip-audit 2.9.0` found no known vulnerabilities among 65 macOS-applicable distributions after
  pytest was upgraded to 9.0.3 for CVE-2025-71176; the three platform-only packages were separately
  queried via OSV and had no known findings. The owner selected MIT locally; contributor provenance
  and release/legal review remain outstanding, so this is not a publication authorization.
- Three paired local MCP trials used 10 warmups and 100 sequential successful calls per path, plus
  concurrency batches of 1/4/8. Results and per-stage timing samples are in `performance-run-*.json`
  and `performance-summary.json`. Summed process-tree RSS is a sample-based upper observation and
  can double-count shared pages. The exact trial statistics, errors, effect counts and limitations
  are in those files; no SLA or cross-project comparison is claimed. No optimization was retained.
- `.github/workflows/ci.yml` is prepared but hosted CI is **NOT_RUN**. GrantFence identity was
  owner-approved and applied; name checks remain preliminary, with no registration/reservation or
  trademark clearance. The source checkout is not committed or published unless a separate GitHub
  upload is explicitly performed.

## Security boundary and remaining limits

- A committed revocation cutoff prevents new Broker reservations for the revoked grant lineage.
  Work reserved before the cutoff may still reach an upstream later. Timeout, cancellation,
  process exit, ordinary MCP responses and lack of an observed effect are not terminal evidence.
  Unresolved remote work stays UNKNOWN.
- CLOSED is limited to a precisely scoped synchronous local transactional sink and its known
  lineage. Receipt integrity/anchor verification does not prove live external closure.
- Adapters mediate only explicitly wrapped and tested tool paths. Direct shell, Python, network,
  hosted tools, unregistered routes, same-UID bypass and compromised upstreams are outside scope.
- The generic MCP profile is stdio only. Schema/route validation happens per call; refresh-to-invoke
  has a residual upstream race. External terminal evidence requires a cooperating sink with a
  documented fencing contract.
- The local Control Center reads an operator-authenticated, bounded Broker snapshot and omits credentials and operation payloads. The default view is read-only. An explicitly enabled local control mode uses a separate short-lived session, CSRF/Origin/Host checks, preview sequence validation, and the existing Broker revocation API. Its trust boundary is the same local same-UID process/filesystem boundary as the Broker.
- No real user MCP settings, external MCP/model service, model API, GPU, Docker or hosted CI were
  used. Codex CLI 0.175.0 fixture registration/listing passed in an isolated HOME/CODEX_HOME; an
  actual Codex MCP Tool Call remains NOT_RUN pending a user-authorized authentication/model route.

## Reproduction and next steps

See the README and linked compatibility, security, and ControlBench documents for the published
scope summary. Raw commands, hashes and local fixture evidence are retained by the maintainer for
review. Do not claim full M4/M5/M6 PASS until outstanding matrices and independent review have
evidence.

---

# Verified remote closure sprint — 2026-12-13

This section contains new evidence generated after the previous product sprint. It does not
relabel generic MCP, arbitrary remote APIs, or untested multi-sink behavior as closed.

## Results

- `BASELINE_REGRESSION`: **PASS — 88 tests** on uv CPython 3.12.14. The raw output is
  `artifacts/2026-12-13-verified-remote-closure/final-pytest-final-v5.log`. The original 81-test
  baseline was also preserved as `logs-baseline-pytest.log`.
- `TRUSTED_SINK_REGISTRY`: **PASS — scoped local profile**. Operator-only sink registration and
  route binding, strict loopback endpoint checks, 0600 owner-owned key validation, immutable trust
  identity, and secret-free diagnostics are implemented. Agent-token registration/binding tests
  reject. CLI commands are `grantfence sink register|bind|list|sync`.
- `AUTHORITATIVE_OBLIGATION_TRACKING`: **PASS — tested cooperative route profile**. The Broker
  writes the operation obligation with the durable queue job, freezes expected sink/lineage work in
  the revocation transaction, rejects unresolved route drift, and records fence delivery in a
  durable outbox. Queue job IDs are stable operation identities. A dedicated cooperative
  concurrent reservation/cutoff stress matrix is not yet complete.
- `AUTHENTICATED_FENCE_DELIVERY`: **PASS — single local sink**. Request/evidence HMAC subkeys are
  context separated and bind Broker ID, sink ID, request purpose/body digest, and evidence claims.
  Retries are bounded and idempotent. Lost-operation acknowledgement reconciliation queries the
  original operation ID; it does not resubmit an effect. This shared-secret profile is not
  non-repudiation.
- `SINGLE_SINK_VERIFIED_CLOSURE`: **PASS — scoped reference profile**. Official MCP SDK Client →
  stdio Proxy → actual Broker process → independent sink process and SQLite database passed before
  revoke, after revoke, and with an independent Grant. A pre-fence committed effect remains
  historical and unordered. A fence-first old-epoch operation is denied with an independent
  read-only sink observation. Unreachable and tampered acknowledgements remain `UNKNOWN`.
- `MULTI_SINK_VERIFIED_CLOSURE`: **PARTIAL / NOT_RUN**. Schema and outbox are sink-keyed, but no
  bounded two-sink test matrix was run; no multi-sink closure claim is made.
- `GENERIC_MCP_REGRESSION`: **PASS — 88-test suite**. Ordinary MCP routes retain dispatch-only
  behavior and no generic external closure is inferred.
- `RECEIPT_INTEGRITY`: **PASS — scoped**. Fence evidence produces a new immutable receipt revision;
  the prior UNKNOWN revision remains in history. The independent read-only audit verified
  authenticated sink evidence, Broker obligation coverage, and actual sink rows: **0 false CLOSED /
  30 claims / 64 Broker databases**.
- `CONTROL_CENTER_INTEGRATION`: **PARTIAL**. Authenticated Broker snapshot and the existing
  overview/receipt views now expose cooperative route, pending/confirmed fence, and scoped closure
  metadata. Frontend lint/build and one browser E2E pass; the cooperative state itself was not
  exercised in a browser session.
- `INSTALLED_PACKAGE_VERIFICATION`: **PARTIAL**. Final wheel and sdist build. A clean core wheel
  install imported from `site-packages`, launched both CLIs, and ran the existing revoke demo
  (`CLOSED`, root denied, independent Grant survived). A separate clean MCP-extra wheel environment
  installed `mcp==2.2.0` and launched proxy help. The cooperative end-to-end MCP scenario was run
  from the source checkout, not from the installed wheel.
- `SECURITY_REVIEW`: **Maintainer review only**. No independent external security audit. The sink
  must faithfully enforce the shared transactional boundary. Same-UID access, key compromise,
  bypass paths, arbitrary upstream MCP behavior, and effects outside the bound sink are not covered.
- `PUBLIC_RELEASE_READINESS`: **NOT_ASSERTED**. No commit, push, tag, publication, real Codex call,
  user settings change, or real external credential/service use occurred.

## Measured local observations

One official MCP process-path sample (not a benchmark distribution): MCP proxy-to-Broker-to-sink
call **78.81 ms**; revoke plus fence delivery **19.35 ms**; Broker process RSS **35,440 KiB**;
sink process RSS **19,296 KiB**. The observation is in the v5 pytest evidence directory under
`test_official_mcp_client_uses_0/remote-fence-profile.json`. It is not comparable to historical
MCP proxy p50/p95 measurements. No p50/p95, concurrent batch, or direct-path overhead conclusion
was derived from one sample.

## Reproduction

```sh
GRANTFENCE_FILESYSTEM_MCP_ENTRY=/path/to/server-filesystem/dist/index.js \
GRANTFENCE_REAL_MCP_EVIDENCE_DIR=artifacts/official-mcp \
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked python controlbench/audit_closed_receipts.py \
  artifacts/2026-12-13-verified-remote-closure/final-pytest-tmp-v5
cd frontend && npm run lint && npm run build && npm run test:e2e -- --reporter=line
uv build --out-dir artifacts/2026-12-13-verified-remote-closure/dist-final-v5
uv run --locked pytest -q tests/test_verified_remote_closure.py
```

The normative protocol and operator path are documented in
`docs/contracts/remote-closure-v1.md` and `docs/cooperative-sink-quickstart.md`. The quick start
explicitly states that the local reference sink owns the effect and does not make an arbitrary
upstream MCP handler fenceable. The full report and package SHA-256 values are in the sprint
artifact directory. Final v5 wheel/sdist hashes are in `REPORT.md` and
`source-checksums.sha256`.

---

# Multi-sink closure reliability sprint — 2026-12-13

Fresh evidence is recorded in `artifacts/2026-12-13-multisink/REPORT.md`. Baseline reproduction
was 88/88 tests; after the bounded multi-sink, retry, mixed-route, and concurrency changes the full
suite passed **94 tests**. The final raw log is `artifacts/2026-12-13-multisink/final-pytest-v2.log`. The independent audit found **0 false CLOSED / 34 receipt claims / 70
Broker test databases** after fixing its fixture sink selection to match a sink ACK to the exact
persisted fence history row (sink IDs can legitimately repeat across isolated Broker fixtures).

The local reference tests use two separately running sink processes, SQLite databases, identities,
and keys. They establish partial-failure preservation, restart recovery at the same registered
endpoint, monotonic receipt history from UNKNOWN to scoped CLOSED, old-epoch denial, historical
effect retention, same-sink independent-grant survival, mixed generic MCP route UNKNOWN, and
barrier-confirmed concurrent fence I/O. A repeated endpoint failure also remains retryable after
the diagnostic attempt counter saturates.

The final source Control Center browser regression passed (1 test). The clean installed wheel MCP
extra ran the official MCP Client → Proxy → Broker → independent sink process test (1 passed), and
the installed Control Center browser test passed (1 test). Neither browser run exercised a real
two-sink recovery transition. The full 16-case MS matrix, Broker restart between partial ACK and
delivery, invalid/incomplete/conflicting multi-sink evidence combinations, and repeated fixed-seed
stress trials remain NOT_RUN. These results therefore establish a tested local profile, not full
multi-sink release readiness or distributed control.

---

# Final Security Gate & Local Alpha Qualification — 2026-12-13

Current evidence is kept separately in `artifacts/2026-12-14-final-gate/REPORT.md`; older
multi-sink `NOT_RUN` statements above describe their dated runs and are superseded only for the
scenarios explicitly re-executed here.

- Final Python regression: **117 passed, 1 skipped**. The skip is the optional official Filesystem
  MCP package, which was not configured. Ruff, frontend lint/typecheck/build, source Browser E2E,
  source two-sink E2E, installed-wheel Control Center E2E, and installed-wheel two-sink E2E passed.
- The same final wheel hash was used by all eight clean optional-extra profiles and both installed
  browser scenarios. Two-sink recovery observed UNKNOWN while one sink was unavailable, recovered
  a scoped CLOSED revision after reconciliation, retained the historical UNKNOWN revision, and
  independently detected a sink database rollback as current MISMATCH. The mismatch is not erased
  by the historical receipt.
- The independent read-only audit over the pre-rollback browser snapshot found **0 false CLOSED / 1
  receipt**. The audit over the post-rollback current sink found **1 flagged CLOSED claim / 1** and
  returned non-zero, demonstrating rollback detection. The full regression fixture audit covers 92
  Broker databases and 298 CLOSED claims; its 4 findings are deliberately adversarial rollback or
  contradictory-evidence fixtures and must not be interpreted as ordinary successful claims.
- A further 145 barrier-synchronized race iterations passed across seven scenario classes. The
  preserved prior race raw JSON was not edited; an automated summary corrected its actual totals
  to **53 accepted / 47 denied**. A fixed seed does not guarantee thread scheduling.
- Current cooperative verification is point-in-time and becomes UNKNOWN after 60 seconds. A lease
  fences stale Broker writes but cannot prove an expired worker's network request stopped. The four
  delivery slots are not a strict physical network concurrency cap.
- Actual Codex model-generated Tool Calls remain NOT_RUN pending explicit owner authorization.
  External security review and public release are NOT_RUN.

See the dated qualification report for exact raw output paths, scenario denominators, measured
latencies, package hashes, and all gate statuses.

---

# Runtime Isolation & Enforced Execution Boundary — 2026-12-14

A new experimental, per-process macOS Seatbelt runtime prototype was implemented and verified on
macOS 14.6 / Apple M3 / 8 GiB using uv-managed CPython 3.12.14. Full regression: **126 passed, 1
skipped** (optional filesystem MCP package not configured). Runtime isolation tests: **9 passed**;
Ruff passed. Raw logs, measurements, starting source manifest, status matrix, and limitations are in
`artifacts/2026-12-14-final-gate/runtime-isolation/REPORT.md` and adjacent evidence files.

The tests establish scoped fixture filesystem/network/environment isolation, separate workspaces,
pre-launch active Grant validation, and ordinary exit/SIGTERM cleanup. This prototype does not
mediate protected Tool calls, revalidate authority per operation, or prove external effect closure.
Its only host backend is Apple's deprecated `sandbox-exec`; SIGKILL/host crash and detached-session
resistance are NOT_RUN. Therefore runtime isolation remains **PARTIAL / EXPERIMENTAL**, protected
Agent execution is **NOT_RUN**, and no production sandbox or general enforcement claim is made. The
previous qualified wheel remains preserved and no commit/publication/user configuration change was
made.

## Runtime mediation follow-up — 2026-12-13

The earlier status above is preserved as a dated baseline. This follow-up adds a narrow, tested
runtime-bound MCP relay, not a general Agent runner: official MCP Python SDK 2.2.0 clients inside
two macOS Seatbelt workspaces communicate only with their host relays; a third operation exercises
the public `runtime run --agent-token-file` launcher path. Each relay is bound to one Agent token,
principal, and Grant; the existing Broker performs each reservation/dispatch authority check; and
an independent cooperative sink records actual effects. Regression now reports
**127 passed, 1 skipped**. The targeted mediation test passed in both the repository environment
and from a clean external wheel environment. Ruff and `git diff --check` passed. Details and raw
outputs are under `artifacts/2026-12-13-runtime-mediation/`.

The integrated scenario observed an authorized pre-revocation effect for both Grants, a replay
without a second effect, changed-payload idempotency conflict, rejection of an Agent-supplied other
Grant field, direct protected-file denial, rejection of sibling relay and Broker admin access,
`AUTHORITY_REVOKED` for Grant A after revoke with queue job count unchanged at **1 → 1**, and a
post-revocation committed effect for independent Grant B while both original runtimes remained
alive. The independent SQLite sink oracle observed **1** effect for A, **2** for B, and **1** for
the CLI-launched test Grant. Invalid relay capability, malformed MCP body, and oversized body were
rejected with HTTP **401, 400, and 413**, respectively. A cooperative
fence acknowledgement was checked against the separate sink and produced a scope-limited `CLOSED`
receipt; this does not close arbitrary external work.

Current follow-up classifications:

- `RUNTIME_BOUND_MEDIATION`: **PASS, scoped** for two official MCP SDK clients, relay, Broker,
  Seatbelt profile, and the reference cooperative sink.
- `EVERY_CALL_AUTHORIZATION`, `RUNTIME_IDENTITY_BINDING`, and `CROSS_RUNTIME_CREDENTIAL_ISOLATION`:
  **PASS, scoped** for the tested route; the Broker Agent token remains in host relay memory, while
  the child can access its own random relay capability.
- `BROKER_ADMIN_BOUNDARY`, `DIRECT_FILESYSTEM_ACCESS_DENIAL`, and `DIRECT_NETWORK_ACCESS_DENIAL`:
  **PASS, scoped** for tested synthetic paths/ports; no assertion is made about same-UID host
  attacks outside Seatbelt.
- `MEDIATED_AUTHORIZED_EFFECT`, `MEDIATED_POST_REVOKE_DENIAL`, and `SELECTIVE_RUNTIME_REVOCATION`:
  **PASS, scoped**; A's later request created no new queue job and B remained usable.
- `COOPERATIVE_VERIFIED_CLOSURE`: **PASS, scoped** to the registered independent local fixture sink
  and verified fence protocol. Other upstream effects remain `UNKNOWN`.
- `SEATBELT_INTEGRATED_PROFILE`: **PASS, experimental only** on macOS 14.6 arm64; `sandbox-exec` is
  deprecated and this is not a production isolation qualification.
- `LIMA_PROVISIONING`: **PASS, scoped**. Lima 2.3.1 VZ created a disposable Ubuntu 24.04.5 ARM64
  guest with 2 vCPU, 2 GiB RAM, no host mounts, no configured port forwards, proxy propagation
  disabled, and host-loopback access disabled. Raw configuration and guest inspection are in
  `artifacts/2026-12-14-linux-runtime/`.
- `LINUX_ISOLATION_PREFLIGHT` / `LINUX_REFERENCE_PROFILE`: **BLOCKED / NOT_IMPLEMENTED**.
  Bubblewrap 0.9.0-1ubuntu0.3 is non-setuid, but as the guest operator `unshare -Ur true` fails
  with `Operation not permitted` and Bubblewrap fails its network namespace setup. cgroup v2 is
  present without delegation to the user. Root-only preflight was diagnostic and no root-launched
  runtime scenario was used as evidence. No Linux isolation or mediation claim is made.
- `RUNTIME_BOUND_IPC`: **PASS, macOS fixture scope** for the new private UDS relay test using the
  official MCP SDK client, existing Broker, and independent effect sink. This does not establish
  Linux namespace or filesystem/network boundaries.
- `PROCESS_LIFECYCLE_ENFORCEMENT`: **PARTIAL**. Normal exit and signal cleanup are covered by
  existing tests; detached-session escape, SIGKILL/host-crash recovery, relay-crash recovery, and
  unresolved external work on runtime shutdown are not established.
- `MODEL_CONNECTIVITY_DESIGN`: **PARTIAL**. Runtime network allows only the relay port; no provider
  access is configured or tested. No model API was called.
- `ACTUAL_ISOLATED_CODEX` / `CONTROL_CENTER_INTEGRATION`: **NOT_RUN**. No real Agent/Codex process or
  runtime-specific Control Center state was exercised.
- `PERFORMANCE_PROFILE`: **PASS, scoped fixture profile** for three clean-wheel integrated samples;
  total test-run wall time was 4.3737–4.4294 s (median 4.3775 s); sampled peak sum of descendant
  RSS was 236,128–244,160 KiB (median 234.25 MiB; shared pages may be counted more than once).
  These numbers include test harness, Broker, sink, and fixture setup, not isolated per-call latency
  or full model/Agent usage.
- `INSTALLED_PACKAGE_VERIFICATION`: **PASS, scoped** for the final built Wheel, external Python
  3.12.14 environment, MCP optional extra, and the integrated mediation scenario. The sdist built
  successfully; clean sdist installation was not performed.

The full independent audit over all preserved pytest databases reported **301 CLOSED claims and 4
false-closed detections**. Inspection ties these detections to intentionally corrupted/tampered
fixture copies used by adversarial audit tests; the full-tree command therefore exits 1 as designed.
The isolated new mediation fixture audit separately reported **1 claim, 0 false CLOSED**. This
distinction is preserved in the JSON and logs rather than collapsing the full-tree result into a
pass claim. The full audit cannot prove absence of same-UID database rewriting or host bypasses.

## Isolated Agent Integration and Research Transition — 2026-12-13

This section records the current sprint separately from earlier qualification snapshots.

- `LINUX_BASELINE_PRESERVED`: **PASS, scoped**. Reinstalled and exercised the preserved qualified
  Wheel `acd2176…b7c7c` in the disposable Debian 13 ARM64 VM. The minimum focused suite passed
  7 tests after correcting the post-revocation replay expectation. Existing prior package artifacts
  were not overwritten.
- `LINUX_INDEPENDENT_CLOSURE_AUDIT`: **PASS, fresh fixture**. New Wheel and scenario audit is
  recorded at `artifacts/2026-12-13-real-agent-transition/linux-fresh-evidence/`; 1 historical
  CLOSED receipt audited, 0 false CLOSED. The independently observed sink databases and audit JSON
  are preserved. The HMAC key used for the audit stayed inside the disposable VM and is not in the
  repository evidence bundle.
- `CURRENT_ENFORCEMENT_VERIFICATION`: **PASS, point-in-time scoped**. A fresh challenge to the
  registered sink returned 1 verified, 0 unknown, 0 mismatch. This is separate from the historical
  receipt validity and does not prove continuous enforcement or defeat a privileged rollback.
- `MODEL_GATEWAY_DESIGN`: **PARTIAL**. Implemented and tested only a deterministic offline UDS
  fixture with fixed model identity, per-runtime capability, request/response limits, timeout and a
  bounded call budget. No provider transport or provider endpoint is implemented.
- `OFFLINE_MODEL_CONNECTIVITY`: **PASS, fixture scope**. In the installed new Wheel's Debian Linux
  run, two independent isolated runtimes each made two bounded fixture calls; Agent A's fixture
  remained available after its protected execution Grant was revoked. Requests carried synthetic
  prompts only. This validates IPC transport and policy; it is not model inference.
- `PROVIDER_CREDENTIAL_BOUNDARY`: **PASS, absent-provider scope**. No provider credentials were
  supplied or inherited and the fixture has no provider URL or API-key interface. A future provider
  credential boundary is unimplemented and untested.
- `MODEL_REQUEST_BUDGET`: **PASS, fixture scope**. Four calls maximum per fixture session, tested
  exhaustion at a smaller one-call budget, request and response size bounds, timeout, unavailable
  gateway, invalid capability, fixed-model rejection, and cross-runtime capability rejection.
- `EXTERNAL_MODEL_AUTHORIZATION`: **BLOCKED**. No provider/model or billing authorization was
  given, consistent with the handoff's explicit restriction. No external call was made.
- `ACTUAL_ISOLATED_AGENT`: **BLOCKED**. The Linux runtime executed the existing official MCP Client
  flow alongside offline inference; no LLM-driven Agent loop was run. The separately installed
  OpenAI Agents SDK was not exercised through Runner inside this runtime.
- `MODEL_GENERATED_AUTHORIZED_TOOL_CALL` / `MODEL_GENERATED_POST_REVOKE_DENIAL`: **NOT_RUN**. The
  deterministic fixture is not an LLM and its response was not treated as a model-generated action.
- `SELECTIVE_AGENT_REVOCATION`: **PASS, MCP fixture scope**. Agent A's post-revoke MCP call returned
  `AUTHORITY_REVOKED`; reservation delta was zero; the exact attempted logical ID and idempotency
  key are in the scenario record. Independent sink effects remained A=1 and B=2; the separate CLI
  fixture added one effect. An independent grant continued working.
- `HISTORICAL_REPLAY_AFTER_REVOCATION`: **PASS, denial behavior**. The existing completed replay
  worked before revocation and across active runtime restart; after revocation the same prior
  operation request was denied and added no new effect. Replay after revocation is not claimed to
  return the historical result.
- `INDEPENDENT_EFFECT_VERIFICATION`: **PASS, fixture scope**. Separate read-only sink database
  observations show one committed effect for Agent A and two for Agent B; the denied invocation
  introduced no reservation or sink effect.
- `COOPERATIVE_VERIFIED_CLOSURE`: **PASS, scoped contract**. The historical receipt is CLOSED under
  the registered cooperative sink contract, and the independent auditor found no false CLOSED
  claim. Late effects outside that contract and malicious same-UID database rewriting remain
  outside the proof.
- `RESOURCE_LIMITATIONS`: **PARTIAL**. No cgroup v2 delegation; aggregate CPU, memory, and process
  limits are not enforced. No exhaustion-resistance claim is made.
- `CONTROL_CENTER_INTEGRATION`: **NOT_RUN**. No runtime-specific Model Gateway panel was added or
  verified in the Control Center.
- `PACKAGE_QUALIFICATION`: **PARTIAL**. New Wheel and sdist built; clean Debian installation of the
  exact new Wheel passed the focused Linux/MCP/model-fixture set. Full regression passed on the
  source tree; clean installation of the sdist and all other platform profiles is not established.
- `CONTAINMENT_RESEARCH_DESIGN`: **PASS, design only**. Added `docs/design/verification-aware-minimum-cost-containment.md`.
  No optimizer, algorithm, or prior-art claim was added.
- `CLEANUP_VERIFICATION`: **PASS**. The disposable Lima VM, dedicated Lima state/home, downloaded
  Lima binary, and task-specific download cache were removed after the final audit and installed-
  Wheel checks. The repository evidence directory contains no sink key or live credential file.

The exact raw scenario, Broker DB, independent sink DB, sink observation summary, and independent
audit JSON are in `artifacts/2026-12-13-real-agent-transition/linux-fresh-evidence/`. They contain
synthetic fixture data. This sprint did not use Codex, an external LLM API, or production credentials.

## Debian Linux Runtime Qualification — 2026-12-13

This qualification adds a fail-closed Linux Bubblewrap backend and a platform selector without
replacing the existing Security Kernel, Broker, SQLite store, or MCP relay. The new profile was
verified as a non-root user in a disposable Debian 13.8 ARM64 Lima VZ guest using Bubblewrap 0.12.0
mode 0755 (not setuid). The guest had 2 vCPU, 2 GiB RAM, and 12 GiB disk. No host security setting,
user Agent configuration, credential, model API, Docker, or privileged runtime workload was used.

Current Linux qualification classifications:

- `DEBIAN13_BUBBLEWRAP_PREFLIGHT`: **PASS, scoped**. Required user, mount, PID, network, IPC, and
  UTS namespaces passed as UID 1000; the workload had PID 2, zero effective capabilities, and no
  network routes.
- `LINUX_FILESYSTEM_AND_ENV_BOUNDARY`: **PASS, scoped**. Dedicated tests observed only the private
  workspace and read-only runtime roots, denied a synthetic protected file, and verified host
  environment scrubbing.
- `LINUX_NETWORK_BOUNDARY`: **PASS, scoped**. A workload in the isolated network namespace could
  not reach a host loopback listener; the actual MCP channel was the separately bound UDS relay.
- `LINUX_PROCESS_LIFECYCLE`: **PASS, scoped** for normal PID namespace leader exit and child cleanup.
  SIGKILL/host crash, malicious kernel escape, and resource exhaustion are **NOT_TESTED**.
- `LINUX_MCP_BROKER_MEDIATION`: **PASS, scoped** from the installed Wheel and official MCP SDK
  2.2.0 through two isolated runtimes, separate UDS relays, the Broker, and an independent SQLite
  Effect Sink. New reservation after revocation was denied; an independent Grant still committed.
- `CGROUP_RESOURCE_LIMITS`: **UNSUPPORTED in this guest**. cgroup v2 is present but not delegated;
  the backend reports no CPU, memory, or process ceiling.
- `UBUNTU_LINUX_PROFILE`: **BLOCKED**, preserved from the earlier Ubuntu 24.04 ARM64 guest. This
  result is not overwritten by the Debian qualification.
- `CODEX_OR_FRAMEWORK_RUNTIME`: **NOT_RUN**. No real Codex or framework Agent was started inside
  Bubblewrap.

The final captured Linux focused suite reported **7 passed**. The initial host full regression run
reported **127 passed, 6 skipped, 1 failed** because the test helper did not convert Seatbelt's
expected path denial into a safe inaccessible result. The helper was corrected; the final host
full regression result is retained in
`artifacts/2026-12-13-debian-runtime-qualification/host-full-regression-final.log`. One timed
installed-Wheel MCP integration sample took **4.02 s** wall time and reported **98,280 KiB** maximum
RSS for the pytest process (not the aggregate VM/process-tree RSS); the public runtime CLI reported
**0.526 s** for its single fixture invocation. These are single fixture samples, not general
latency benchmarks. Detailed preflight, package location, wheel hash, independent sink, and exact
guest outputs are in that artifact directory. No commit, push, tag, publication, or user
configuration change was made.
# Release handoff & external evaluation — 2026-12-14

The preserved `0.0.1a2` Wheel and sdist SHA-256 values were rechecked and match the frozen final alpha candidate. A fresh uv-managed Python 3.12.14 environment outside the checkout installed the exact Wheel, loaded `grantfence` from `site-packages`, and successfully ran CLI help and the API-key-free demo. A second clean environment installed the same Wheel with the MCP extra and ran the official MCP Python SDK 2.2.0 fixture Client → Proxy → Broker → independent JSONL sink flow. A's post-revocation call was denied without a new reservation; the independent grant continued. Generic remote closure remained `UNKNOWN` due ambiguous dispatches and missing terminal fencing evidence.

These are new scoped installation and fixture results, not an actual LLM/Codex run. The README Install→Demo commands also passed from a temporary copy of the source tree. The 158-pass regression and eight-profile Wheel matrix are preserved historical candidate evidence and were not rerun in this handoff. Exact a2 Debian qualification, hosted CI, independent security review and publication remain `NOT_RUN`/`PARTIAL`; no Linux guest was available and none was provisioned. Raw commands, package inventories, transcripts, sink evidence, and hashes remain in the ignored local release evidence archive. See the [public qualification summary](qualification.md). The frozen package artifacts were not changed.


## GitHub publication — 2026-12-14

The owner approved the reviewed 162-file source-only candidate and attested publication rights. All 162
manifest SHA-256 values matched before publication. Of those, 105 files were new or changed relative to
the prior `main`; the other 57 were already identical there. Only the reviewed candidate paths were
staged. The first publication commit is `36eab0c92df64ef23349815675d07653004458df`
(`Prepare GrantFence public alpha candidate`) on `main`. The repository remains **private**; no visibility
change, tag, package publication, or release upload occurred.

The frozen `0.0.1a2` Wheel (`ef8cc4f01435530bc732b5605270b41a6ba24a3cd7acab63ed9d543ecfa5bffd`) and
sdist (`0becb17b609a4142a6b680a6e42c826ee4ad5c083da449c0ead2dbeaeb962e49`) were rehashed and preserved.
A clean shallow clone of the pushed commit installed with uv-managed Python 3.12.14; CLI help and the
API-key-free demo exited successfully, with imports from the cloned source tree.

GitHub Actions run [#4](https://github.com/JJongyn/grantfence/actions/runs/49275727450) was **CANCELLED,
not passing**: frontend passed; Ubuntu test jobs failed; the configured macOS runner was unsupported.
The repository security policy file is enabled. Private vulnerability reporting was not enabled;
GitHub's documented availability is for public repositories. Do not infer that the repository is public
from the source push.

The publication run supersedes earlier local statements that publication was not run, ownership
attestation was pending, or hosted CI was `NOT_RUN`. Exact a2 Debian qualification remains `NOT_RUN`;
actual isolated LLM validation remains `BLOCKED`; actual Codex validation remains `NOT_RUN`; external
security review remains `NOT_RUN`; publication readiness remains `PARTIAL`.
