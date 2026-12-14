<div align="center">

![GrantFence wordmark](docs/assets/grantfence-hero.png)

# GrantFence

**Revoke authority. Contain effects. Verify what happened.**

### Runtime Authority Control & Verified Effect Containment for AI Agents

[English](README.md) · [한국어](README.ko.md) · [Documentation](docs/index.md) · [Security](SECURITY.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Status: experimental alpha](https://img.shields.io/badge/status-experimental%20alpha-orange)

</div>

> **Experimental local alpha. Not production-certified or independently security audited.** The
> evidence below covers named local fixture paths. GrantFence is not a general-purpose sandbox and
> cannot prove that arbitrary external work has stopped.

AI agents can delegate permissions, call tools, and start external work. Stopping an agent process
may leave delegated authority valid, and does not tell you whether work already sent elsewhere can
still take effect. GrantFence puts an operator-controlled Broker in selected tool paths. It checks
scoped authority, admits or rejects protected work, and records evidence about observed effects. It
complements agent frameworks and does not depend on an LLM provider.

**A revocation blocks new protected reservations in the revoked grant's lineage.** It does not undo
committed effects or automatically stop work already dispatched to an upstream system. Historical
receipt validity and current enforcement are separate observations. Without trusted terminal
evidence, an external outcome remains `UNKNOWN`.

## Before / after

This comparison is about a selected tool path that either bypasses or uses GrantFence; it is not a
claim that every agent setup behaves the same way.

| Without GrantFence on the selected path | With GrantFence on the selected path |
|---|---|
| No GrantFence Broker checks that operation's registered grant and scope. | The Broker checks registered authority before admitting protected work. |
| Stopping an agent process alone does not establish that delegated authority was revoked. | An operator can revoke a grant lineage; later reservations for that lineage are denied in the tested profile. |
| Work already sent to an external tool may still complete, with no GrantFence evidence about its outcome. | Supported evidence is recorded separately. A cooperative sink can prove closure only within its explicit contract; otherwise the external outcome stays `UNKNOWN`. |
| An unrelated agent's behavior depends on its own execution path and permissions. | An independently granted fixture agent continued to run after Agent A was revoked. |

The last result is from deterministic fixture clients, not live LLM agents. See the [qualification
record](docs/qualification.md) for exact scope and evidence.

## 90-second fixture walkthrough

[Open the 90-second screenshot walkthrough](docs/demo.md). It follows two independent fixture
agents through authorized calls, A's revocation and denial, B's continued operation, the effect
observations, and the receipt states. **This is a screenshot-based walkthrough, not a recorded GIF
or video.** Agent A and Agent B are deterministic fixture clients, not LLM sessions.

| Authority lineage | Read-only blast-radius preview |
|---|---|
| ![Two independent root grants and one delegated descendant in the Authority Explorer](docs/assets/alpha-demo-authority.png) | ![Revocation preview showing affected descendants, independent grants, and uncertain work](docs/assets/alpha-demo-blast-radius.png) |

| Historical receipt and current enforcement | Scoped cooperative closure |
|---|---|
| ![Historical receipt remains visible alongside a later current sink mismatch](docs/assets/alpha-demo-history-current.png) | ![Scoped cooperative receipt marked CLOSED](docs/assets/alpha-demo-closed.png) |

The recorded browser run observed A's authorized calls before revocation, a later
`403 / AUTHORITY_REVOKED` denial, no increase in A's reservation count (`2 → 2`), and a successful
protected effect under B's independent grant. Two cooperative sinks supplied evidence for their
registered fixture contracts. A separate generic MCP outcome remained `UNKNOWN`. The screenshots
are actual Control Center captures from the installed 0.0.1a2 candidate, not synthetic UI mockups.

## Architecture

```mermaid
flowchart LR
    Agent[Agent or framework] --> Adapter[MCP proxy or framework adapter]
    Adapter --> Broker[Local Broker and Security Kernel]
    Operator[Operator] --> Broker
    Broker <--> Store[(SQLite authority and operation state)]
    Broker --> Tool[Registered protected tool]
    Tool --> Sink[Upstream or effect sink]
    Sink -. trusted terminal evidence only under a supported contract .-> Broker
```

The Broker owns authorization and revocation. Adapters route requests; they do not grant authority.
The database is not held open over external network I/O. A generic upstream may finish work that
was already dispatched before revocation. See the [detailed architecture](docs/architecture.md) and
[architecture diagram](docs/assets/architecture.svg).

## Quickstart

The reference demo needs Python 3.12 and [`uv`](https://docs.astral.sh/uv/). It needs no API key,
model download, Docker, or external service. GrantFence is not published to PyPI. From a source
checkout:

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked grantfence demo --json
```

The demo creates temporary local state, shows root and delegated-grant revocation, confirms an
independent grant still works, and checks persisted state after Broker restart. Its delayed mock
remote effect remains `UNKNOWN`; no actual LLM or production tool is called. `CLOSED` for the
synchronous SQLite sink applies only to that local transaction.

### Optional MCP fixture

To run an official MCP SDK Client through the stdio Proxy and Broker to a local upstream fixture and
independent JSONL sink:

```bash
DEMO_OUT="/tmp/grantfence-mcp-demo-$(date +%Y%m%d-%H%M%S)"
examples/installed-mcp-demo.sh "$DEMO_OUT"
# Inspect the transcript and independent sink observations before cleanup.
rm -rf "$DEMO_OUT"
```

This installs the MCP extra and builds a temporary Wheel from the checkout; it needs package-index
access. It does not use an API key, model API, external MCP service, or user MCP configuration. The
script records the pre-revocation success, post-revocation denial, reservation count,
independent-grant result, and sink observations. Generic upstream closure remains `UNKNOWN` without
a trusted terminal-fencing contract. The temporary Broker state and tokens are removed; the evidence
directory remains until the final cleanup command.

## Design decisions and limits

- **Authority comes from the Broker.** The agent cannot supply its own identity, registration, tool
  route, or operator authority. Protected routes use exact registered tool IDs.
- **Revocation is selective.** Grant lineage determines which later reservations are denied; an
  independent grant is not revoked just because another grant was revoked.
- **No presumed external cancellation.** Timeout, cancellation acknowledgement, process exit,
  ordinary MCP responses, or a finite period with no observed effect do not prove an external task
  stopped. `UNKNOWN` is retained when evidence is insufficient.
- **Closure has a boundary.** `CLOSED` is supported only for the named cooperative sink contracts
  that control the effect and enforce the documented fence. It does not mean arbitrary remote work
  was cancelled or a past effect was undone.
- **Local alpha, not a universal sandbox.** Direct shell/Python/network calls, hosted tools,
  unregistered routes, arbitrary framework paths, same-UID malicious code, and resource-exhaustion
  defenses are outside the established boundary.
- **Production scheduling stays FIFO.** The verification-aware scheduling study was a synthetic,
  uncalibrated NO-GO result; no novel optimization algorithm or performance advantage is claimed.

Review the [threat model](docs/threat-model.md), [security guarantees](docs/security-guarantees.md),
and [cooperative closure contract](docs/contracts/remote-closure-v1.md) before evaluating a use case.

## Technology and what I built

**Technology:** Python 3.12+, standard-library SQLite, official MCP Python SDK 2.2.0 for the tested
MCP profile, and a React/TypeScript Control Center. Framework packages are optional extras; offline
scripted-model checks are not live LLM validation. Exact pins are in [`pyproject.toml`](pyproject.toml)
and [`frontend/package.json`](frontend/package.json).

**Project implementation:** I built the authority kernel and Broker-backed grant lifecycle, durable
SQLite state and receipt path, generic MCP stdio proxy, framework adapters, local reference sinks,
Control Center, and deterministic regression / ControlBench fixtures. This describes the repository's
implementation scope, not an independent security audit or certification.

## Verification status

The preserved 0.0.1a2 candidate qualification recorded **158 Python tests passed, 8 skipped**, **8/8
clean Wheel profiles**, and an independent closure audit with **0 detected false `CLOSED` claims in
308 receipt claims**. These are scoped local results, not third-party certification; the
[qualification record](docs/qualification.md) describes them in detail. The source/docs commits on
GitHub are a separate revision from the frozen Wheel and sdist.

| Area | Status |
|---|---|
| MCP stdio fixture | Verified with official SDK 2.2.0; generic in-flight effects may remain `UNKNOWN` |
| LangChain / LangGraph / OpenAI Agents SDK | Selected offline runtime paths verified; hosted and untested paths excluded |
| Codex / Claude Code / Cursor | Fixture configuration planning only; real client calls `NOT_RUN` for a2 |
| Exact a2 Debian qualification | `NOT_RUN` |
| Actual isolated LLM validation | `BLOCKED` |
| Hosted GitHub Actions | Cancelled and **not passing**: frontend passed, Ubuntu tests failed, configured macOS runner unsupported |
| External security review | `NOT_RUN` |
| Repository availability | GitHub repository remains private; this source upload is not publicly accessible |

The owner attested source/IP rights for the reviewed publication candidate. This is not an independent
legal opinion. Publication readiness remains `PARTIAL`; the project has not been published to PyPI.
See the [compatibility matrix](docs/compatibility.md) for framework scope and versions.

## Documentation

- [Installation and MCP quickstart](docs/install-quickstart.md) · [Demo walkthrough](docs/demo.md)
- [Architecture](docs/architecture.md) · [Compatibility](docs/compatibility.md)
- [Qualification details](docs/qualification.md) · [ControlBench](docs/controlbench.md)
- [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [MIT license](LICENSE)

[한국어 README](README.ko.md) · [Full documentation index](docs/index.md) · [Third-party notices](THIRD-PARTY-NOTICES.md)
