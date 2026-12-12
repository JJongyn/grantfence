# Development status

Updated: 2026-12-12 KST. This is a local readiness report, not a release notice or independent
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
- **M6 local readiness: PARTIAL; `ALPHA_CANDIDATE_READY = NO`.** The renamed wheel installs and runs
  in eight isolated profiles. The owner selected MIT and a project license file is included. Owner
  provenance attestation, hosted CI, independent security review and publication review remain open.

## Reproduced results

- Environment: macOS 14.6 arm64, Apple M3 / 8 GB; uv 0.12.14; uv-managed CPython 3.12.14.
- Full regression after the identity migration and pytest security update: **72 passed** in 32.49 s
  on pytest 9.0.3. Ruff passed. The independent audit used the isolated final pytest basetemp and
  found **0 false CLOSED / 25 CLOSED receipts** across 54 preserved test
  databases. The audit only evaluates local rows and fixture sinks.
- Adapter conformance: **45 PASS, 0 FAIL, 2 NOT_RUN**. AC07 (distinct logical steps reusing a model
  call ID) and AC11 (restart independently through each local framework) have explicit reasons in
  `conformance-final.json`.
- Clean wheel matrix: **8/8 PASS** (Core, MCP, LangChain, LangChain+MCP, LangGraph, OpenAI Agents,
  Connect+MCP, all supported extras), each in an isolated uv-managed Python 3.12.14 environment
  outside the checkout. Installed module paths were asserted to be in each venv; each profile used
  pytest 9.0.3 where applicable.
- Final wheel/sdist hashes, secret-pattern scan, source allowlist and source hashes were recorded
  in the local release-preparation archive. The targeted scan found no matches; this is not a
  secret-detection certification. The standalone installed-wheel Demo and Doctor ran outside the
  checkout.
- Dependency metadata inventory records 70 lock entries (GrantFence plus 69 third-party packages).
  `pip-audit 2.9.0` found no known vulnerabilities among 65 macOS-applicable distributions after
  pytest was upgraded to 9.0.3 for CVE-2025-71176; the three platform-only packages were separately
  queried via OSV and had no known findings. Legal review remains outstanding; Apache-2.0 is still
  proposed in metadata, not approved.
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
- No real user MCP settings, external MCP/model service, model API, GPU, Docker or Dashboard were
  used. Codex CLI fixture registration passed, but actual Codex MCP Tool Call remains NOT_RUN.

## Reproduction and next steps

See the README and linked compatibility, security, and ControlBench documents for the published
scope summary. Raw commands, hashes and local fixture evidence are retained by the maintainer for
review. Do not claim full M4/M5/M6 PASS until outstanding matrices and independent review have
evidence.
