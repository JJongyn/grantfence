<div align="center">

![GrantFence wordmark](docs/assets/grantfence-hero.png)

# GrantFence

**Revoke authority. Contain effects. Verify what happened.**

### Runtime Authority Control & Verified Effect Containment for AI Agents

[English](README.md) · [한국어](README.ko.md) · [Documentation](docs/index.md) · [Security](SECURITY.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Status: experimental alpha](https://img.shields.io/badge/status-experimental%20alpha-orange)

</div>

> **Experimental local alpha. Not production-certified or independently security audited.**
> These results cover named local fixture paths only. GrantFence is not a general-purpose sandbox
> and cannot prove that arbitrary external work has stopped.

AI agents can delegate permissions, call tools, and start external work. Stopping an agent process
does not necessarily revoke delegated authority or tell you whether work already sent elsewhere can
still take effect. GrantFence adds an operator-controlled authority boundary around selected tool
calls: a separate Broker checks scoped grants, admits or rejects work, and records evidence about
effects. It complements agent frameworks and does not depend on an LLM provider.

**Revoking a grant blocks new protected reservations in its lineage.** It does not undo committed
effects or automatically stop a request already dispatched to an upstream system. Historical
closure and current enforcement are separate observations. If trusted terminal evidence is missing,
the external outcome remains `UNKNOWN`.

## See the fixture demonstration

These are real Control Center screenshots from the installed 0.0.1a2 candidate connected to the
local Broker and cooperative sink fixtures. Agent A and Agent B are deterministic fixture clients,
not LLM agents. The run showed A's protected call denied after revocation, B's independent grant
continuing, and historical receipt data kept separate from a later current-state mismatch.

| Authority lineage | Read-only blast-radius preview |
|---|---|
| ![Two independent root grants and one delegated descendant in the Authority Explorer](docs/assets/alpha-demo-authority.png) | ![Revocation preview showing affected descendants, independent grants, and uncertain work](docs/assets/alpha-demo-blast-radius.png) |

| Historical receipt and current enforcement | Scoped cooperative closure |
|---|---|
| ![Historical receipt remains visible alongside a later current sink mismatch](docs/assets/alpha-demo-history-current.png) | ![Scoped cooperative receipt marked CLOSED](docs/assets/alpha-demo-closed.png) |

The recorded browser run observed two authorized calls from A before revocation, a `403 / AUTHORITY_REVOKED` denial afterward, no increase in A's remote reservation count (`2 → 2`), and a successful protected effect under B's independent grant. Two cooperative sinks provided evidence for the registered fixture contract. A separate generic MCP outcome remained `UNKNOWN`. Details and exact scope: [Qualification record](docs/qualification.md).

See the [90-second screenshot walkthrough](docs/demo.md) for a narrated sequence and reproduction steps.

## Quickstart

The reference demo needs Python 3.12, `uv`, and no API key, model download, Docker, or external
service. GrantFence is not published to PyPI. From a source checkout:

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked grantfence demo --json
```

The fixture demo creates temporary state, demonstrates root and delegated-grant revocation, confirms
an independent grant still works, and checks persisted state after Broker restart. The synchronous
SQLite sink's `CLOSED` result is limited to that local transaction. A delayed mock remote effect is
kept `UNKNOWN`; the demo does not call an actual LLM or production tool.

### Run the installed MCP fixture

The following script builds and installs a fresh Wheel from the source tree, then connects an
official MCP Python SDK Client to GrantFence's stdio Proxy, Broker, local upstream fixture, and an
independent JSONL sink:

```bash
DEMO_OUT="/tmp/grantfence-mcp-demo-$(date +%Y%m%d-%H%M%S)"
examples/installed-mcp-demo.sh "$DEMO_OUT"
# Inspect $DEMO_OUT/transcript.json and $DEMO_OUT/independent-effect-sink.jsonl first.
rm -rf "$DEMO_OUT"
```

It needs `uv` and package-index access to install the optional MCP dependencies. It does not use an
API key, model/provider API, external MCP service, or user MCP configuration. It records the
pre-revocation success, post-revocation denial, reservation count, independent-grant survival, and
sink observations in a new evidence directory. Generic upstream closure remains `UNKNOWN` without
a trusted terminal-fencing contract. The script removes its temporary Broker state and tokens;
the evidence directory is left for inspection and is removed by the final command above.

## What GrantFence provides

- **Scoped delegated authority.** An operator grants exact registered tool scopes. Delegation keeps
  an immutable single-parent lineage and cannot widen its parent's scope or expiry.
- **Runtime revocation.** Revoking a grant invalidates its descendants and blocks new Broker
  reservations for that lineage. Unrelated grants remain independent in the tested profiles.
- **MCP mediation.** The tested local profile uses the official MCP Python SDK 2.2.0 over stdio.
  Protected calls pass through the Broker and SQLite-backed reservation/revalidation path.
- **Experimental runtime profiles.** Linux Bubblewrap and macOS Seatbelt wrappers are opt-in and
  separately scoped. See their exact platform qualification and unsupported paths before use.
- **Cooperative effect fencing.** A registered fixture sink can provide terminal evidence only
  when that sink controls the effect and atomically enforces the documented fence contract. This
  does not make an arbitrary upstream MCP server fenceable.
- **Receipts and current-state checks.** Immutable receipt history describes a recorded revision;
  a fresh sink challenge reports current enforcement separately. Neither substitutes for the
  other.
- **Operator visibility.** The local Control Center shows grant lineage, operations, receipts,
  uncertain obligations, and a read-only blast-radius preview. Optional fixture mutation controls
  are not a remote administration service.

## Architecture

The diagram reflects the implemented local profile. Solid paths are exercised by named local
fixtures; dashed paths are scoped or unverified. Agent and configured upstream processes are not
trusted to make authorization decisions.

![GrantFence architecture: agent and MCP proxy route selected calls through the Broker, security kernel, and SQLite; cooperative sinks return evidence; optional isolation and model-provider paths are marked scoped or unverified](docs/assets/architecture.svg)

The Broker owns authorization, reservation, revocation, and the supported local transactional
commit. The MCP Proxy and framework adapters route requests; they do not grant authority. An
optional Model Gateway exists for a bounded runtime profile, but actual isolated LLM execution is
**BLOCKED**. See [Architecture](docs/architecture.md) for trust boundaries and [Runtime
Isolation](docs/runtime-isolation.md) for tested profiles.

## Integration status

| Path | Evidence | Boundary |
|---|---|---|
| Core SDK / local Broker | Source regression and installed-Wheel smoke | Local Broker and explicitly mediated operations only |
| MCP | Official SDK 2.2.0 Client, stdio Proxy, Broker, local fixture upstream and independent sink | Generic already-dispatched effects may finish; closure can remain `UNKNOWN` |
| LangChain | Offline `create_agent` and selected middleware/tool paths; optional install profile | Not every tool, hosted execution, direct shell or direct network path |
| LangGraph | Offline `StateGraph`/`ToolNode` selected checkpoint, resume and replay paths | Arbitrary checkpoint backends and remote execution not qualified |
| OpenAI Agents SDK | Offline `Runner`, `FunctionTool`, and scripted model paths | Hosted tools and untested handoff paths excluded; actual isolated LLM validation `BLOCKED` |
| Codex / Claude Code / Cursor | Fixture configuration planning only | Real client Tool Calls `NOT_RUN` for this a2 candidate |
| Linux runtime | Prior scoped Debian 13.8 ARM64 qualification | Exact 0.0.1a2 Debian qualification `NOT_RUN`; do not transfer earlier artifact results |

These are distinct evidence levels: a clean dependency install is not an end-to-end framework
qualification, and an offline scripted model is not a live LLM run. Full details and exact versions
are in the [compatibility matrix](docs/compatibility.md).

## Security boundary

| Question | What the tested profile establishes | What it does not establish |
|---|---|---|
| **Authority state** | Broker checks registered scope and lineage when protected work is admitted; revocation blocks later reservations in that lineage | Control of unregistered tools or calls that bypass the Broker |
| **Runtime isolation** | Only the named experimental platform profiles and tested restrictions | A general OS sandbox, VM escape resistance, resource-exhaustion limits, or protection from arbitrary same-UID code |
| **Historical closure** | Evidence for a specific receipt revision and registered sink contract | Undoing prior effects or proving arbitrary remote work stopped |
| **Current enforcement** | A bounded, time-stamped observation from a registered cooperative sink | Continuous monitoring or proof about unrelated systems |

Timeout, cancellation requests, ordinary MCP responses, process exit, absence of a finite-test
observation, and a valid local receipt hash are not terminal-effect evidence. Direct shell/Python,
network paths, hosted tools, compromised upstreams, and arbitrary framework paths are outside the
enforcement boundary. Review the [threat model](docs/threat-model.md) and [security
guarantees](docs/security-guarantees.md) before evaluating the project.

## Recorded evaluation

The following results are preserved from the final local candidate qualification. They are not
third-party certification:

- **Python regression:** 158 passed, 8 skipped, 0 failed on the recorded macOS profile. The eight
  skipped cases include platform-only and optional integration cases. The qualification document
  identifies the preserved raw log and exact scope.
- **Clean installs:** 8/8 Wheel profiles passed outside the checkout: core, MCP, LangChain,
  LangChain+MCP, LangGraph, Agents SDK, Connect+MCP, and all supported extras.
- **Independent closure audit:** 110 local test databases and 308 receipts; 304 historical claims
  `PROVEN`, 4 `UNKNOWN`, and 0 detected false `CLOSED` within that corpus. Current checks found 9
  later mismatches and 1 unverified observation. `UNKNOWN` is not counted as success.
- **Installed product exercise:** real local Broker, Control Center, fixture clients and independent
  cooperative sinks; two sinks verified at recovery. A deliberate later sink rollback changed the
  current observation to `MISMATCH` without rewriting historical receipt revisions.
- **Release identity:** Wheel and sdist hashes are listed in the [qualification record](docs/qualification.md).

The exact 0.0.1a2 Debian run, actual isolated LLM run, actual Codex Tool Call, and external security
review remain **NOT_RUN**, **BLOCKED**, **NOT_RUN**, and **NOT_RUN**. The publication-triggered hosted
Actions run was **CANCELLED**: the frontend job passed, Ubuntu test jobs failed, and the configured
macOS runner was unsupported. Hosted CI is not passing. Owner source/IP attestation applies to the
reviewed publication candidate; no independent legal review is represented. The GitHub repository
currently remains private, so this upload is not publicly accessible. Publication readiness remains
**PARTIAL**.

## Research and scheduler decision

The authority-revocation analysis found that direct subtree revocation already minimizes the
monotone impacted-set cost under the current single-parent cascading model. A separate scheduling
study ran 1,512 policy executions over 216 seeded scenario instances. Verification-aware scheduling
did not show an advantage over the stronger classical baseline. The decision was **NO-GO** for a new
scheduler; production FIFO remains unchanged. The simulation is synthetic and uncalibrated, not a
competitive benchmark or claim of algorithmic novelty. See [methodology and raw-result
description](docs/research/verified-containment-scheduling.md) and [ControlBench](docs/controlbench.md).

## Documentation

- [Documentation index](docs/index.md) · [Installation and MCP quickstart](docs/install-quickstart.md)
- [Architecture](docs/architecture.md) · [Authority and protocol](docs/protocol.md)
- [Compatibility](docs/compatibility.md) · [Threat model](docs/threat-model.md)
- [Cooperative sink contract](docs/contracts/remote-closure-v1.md) · [Recovery model](docs/operation-recovery.md)
- [Research and ControlBench](docs/research/verified-containment-scheduling.md) · [Qualification details](docs/qualification.md)
- [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [MIT license](LICENSE)

## Roadmap

The internal feature phase is frozen. Next steps are independent developer reproduction, concrete
integration feedback, external security review, and exact a2 Linux qualification if that platform is
required. Future code changes should answer a reproducible user problem.

## License and provenance

The repository contains an MIT license and dependency notices. The owner selected MIT and attested
source/IP rights for this reviewed publication candidate. This is not an independent legal opinion.
No PyPI package has been published. See [third-party notices](THIRD-PARTY-NOTICES.md).
