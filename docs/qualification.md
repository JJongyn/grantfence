# GrantFence 0.0.1a2 local qualification

This page summarizes preserved test evidence for the local alpha candidate. It is not an
independent security audit. See the [threat model](threat-model.md) and
[compatibility matrix](compatibility.md) for scope boundaries.

## Candidate identity

| Artifact | SHA-256 | Publication |
|---|---|---|
| `grantfence-0.0.1a2-py3-none-any.whl` | `ef8cc4f01435530bc732b5605270b41a6ba24a3cd7acab63ed9d543ecfa5bffd` | Local candidate; not uploaded to PyPI |
| `grantfence-0.0.1a2.tar.gz` | `0becb17b609a4142a6b680a6e42c826ee4ad5c083da449c0ead2dbeaeb962e49` | Local candidate; not uploaded to PyPI |

The archived packages are the frozen a2 artifacts. A source/documentation commit is a separate
identity and does not qualify a rebuilt package under these hashes.

## Test and package evidence

| Check | Result | Scope |
|---|---|---|
| Full macOS Python regression | **158 passed, 8 skipped, 0 failed** | Preserved final-source run on uv-managed CPython 3.12.14. Skip reasons include seven Debian/Bubblewrap-only cases and one optional filesystem-MCP case. Reproduce with `uv run --locked pytest -q`; the original raw log is retained locally and is not included in the public source tree. |
| Clean Wheel installation | **8/8 profiles** | Core, MCP, LangChain, LangChain+MCP, LangGraph, Agents SDK, Connect+MCP, and all supported extras. Environments were outside the checkout and imported from installed `site-packages`. |
| Installed sdist | **PASS (scoped)** | Exact sdist installed outside the checkout; CLI, static assets and API-key-free demo were exercised. |
| Installed MCP fixture | **PASS (scoped)** | Official MCP SDK 2.2.0 Client → stdio Proxy → Broker → local upstream fixture → independent JSONL sink. A was allowed before revoke, denied after revoke with unchanged reservation count, and an independent grant remained usable. |
| Installed browser exercise | **PASS (fixture scope)** | Local Broker/Control Center, two deterministic fixture agents, operator revoke, denied follow-up, independent grant continuation, two cooperative sinks, receipts, and deliberate later current-state mismatch. |

The MCP integration's remote closure remained `UNKNOWN` where no registered terminal-fencing
contract proved completion. Cooperative `CLOSED` is limited to the registered sink contract. The
browser run is not a real LLM or Codex session.

## Independent closure audit

The preserved local audit examined **110 test databases and 308 receipt claims**:

- 304 historical receipt claims were `PROVEN` within the local evidence model.
- 4 claims remained `UNKNOWN` because issuance-time evidence was insufficient.
- 0 false `CLOSED` claims were detected in this corpus.
- Current enforcement observations included 9 later mismatches and 1 unverified observation.

This is a local automated audit of synthetic/fixture databases, not an external audit. “No later
mismatch observed” is a bounded observation, not continuous proof. Historical validity and current
enforcement are separate dimensions.

## Platform and integration status

| Gate | Status | Notes |
|---|---|---|
| Exact a2 Debian 13 ARM64/Bubblewrap qualification | **NOT_RUN** | A previous scoped Debian result exists for an earlier artifact/profile; it is not transferred to this Wheel. |
| Actual isolated LLM validation | **BLOCKED** | No external LLM call or credential was used. |
| Actual Codex validation for a2 | **NOT_RUN** | Fixture configuration smoke is not a Codex Tool Call. |
| Hosted GitHub Actions | **CANCELLED; not passing** | Publication run #4: frontend passed; both Ubuntu test jobs failed; both configured macOS jobs reported an unsupported runner configuration. |
| External security review | **NOT_RUN** | Local maintainer review is not third-party review. |
| Source/IP ownership | **OWNER ATTESTED FOR REVIEWED CANDIDATE** | Attestation was received in the publication authorization. No independent legal opinion is claimed. |
| Private vulnerability reporting | **NOT_ENABLED** | The repository remains private; GitHub documents this reporting feature for public repositories. The `SECURITY.md` policy file is present. |
| Publication readiness | **PARTIAL** | Reviewed source was pushed to the existing private repository; visibility remains private. Hosted CI is not passing; no package was published. |

## Research decision

The preserved scheduling study comprises 216 seeded scenario instances over 72 workload cells and
seven policies, for 1,512 policy runs. Verification-aware scheduling did not show an advantage over
the stronger classical baseline. The decision was **NO-GO** for a new scheduling algorithm; the
production scheduler remains FIFO. The model is synthetic and uncalibrated, so this result is not a
production performance claim. See the [full study](research/verified-containment-scheduling.md).

## Reproduction and raw records

The README's source Quick Start was reproduced from a temporary source copy with CPython 3.12.14.
The installed exact-Wheel and MCP fixture checks were also run outside the source checkout during
the release handoff. Commands and raw outputs are retained locally under
`artifacts/2026-12-14-release-handoff/`; generated raw logs, databases and transcripts are excluded
from public source history. Public reproduction commands are in
[install-quickstart.md](install-quickstart.md) and `examples/installed-mcp-demo.sh`.

## Limitations

GrantFence does not guarantee cancellation of arbitrary external work, exactly-once remote effects,
rollback, an unbreakable OS sandbox, full control of shell/direct-network/hosted tools, or protection
against all code running as the same user. The local event chain has no independent external anchor.
Timeout, cancellation acknowledgement, ordinary MCP result, process exit, and no observed effect in
a finite test are not terminal-effect evidence. Unknown external outcomes stay `UNKNOWN`.
