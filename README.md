<div align="center">

![GrantFence — enforce authority at the action boundary](docs/assets/grantfence-hero.png)

# GrantFence

### Revoke delegated agent authority. Know what stopped—and what is still unknown.

**A local control plane for existing AI agents.** GrantFence routes explicitly protected tool calls
through an independent Broker, checks authority when work is admitted, and keeps uncertain external
effects marked `UNKNOWN`.

[Quick Start](#quick-start) · [Connect an MCP server](#protect-an-existing-mcp-server) ·
[Security boundary](#what-grantfence-does-and-does-not-control) ·
[Compatibility](docs/compatibility.md) · [Security policy](SECURITY.md)

</div>

> **Alpha candidate. Not independently security audited.** Local and fixture results demonstrate
> only the tested paths below. Do not rely on GrantFence as an OS sandbox or as proof that an
> arbitrary external operation has stopped.

## Why GrantFence

Agent frameworks decide what to call. GrantFence gives a trusted operator a separate place to issue
scoped authority, enforce it at the Broker, and revoke future work without trusting an agent's own
decision. It complements existing agents and does not depend on a particular model or provider.

The critical distinction is between **blocking new work** and **proving old work can no longer
produce an effect**. Revocation blocks new reservations for a revoked grant lineage. A request that
was already dispatched can still finish outside the Broker. GrantFence reports that outcome as
`UNKNOWN` unless the sink provides independently trusted terminal-fencing evidence.

## Quick Start

The first demo runs locally, requires no API key, model download, Docker, or external service, and
uses temporary state. It is currently available from a source checkout; GrantFence has not been
published to PyPI.

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked grantfence demo --json
```

The demo exercises a protected local effect, revokes the grant, confirms that the root and child
are denied while an independent grant survives, then restarts the Broker and checks the persisted
revocation. A separate delayed mock remote effect is observed after revoke; its receipt remains
`UNKNOWN`. The local `CLOSED` receipt is scoped to the synchronous SQLite sink and recorded grant
lineage. The demo does not call a real tool or LLM.

For a read-only diagnostic and a harmless built-in fixture run:

```bash
uv run --locked grantfence doctor --json
uv run --locked grantfence doctor --test --json
```

`doctor` reports absent inputs as `UNKNOWN` or `NOT_TESTED`; `--test` uses a temporary local fixture
and does not launch a configured upstream or use a user Agent.

## Protect an existing MCP server

GrantFence's supported integration is a local MCP **stdio** proxy using the official MCP Python SDK
2.2.0. Keep your existing upstream server and point your MCP client at the GrantFence proxy. First
install the optional dependencies and create a private state directory:

```bash
uv sync --locked --python 3.12.14 --managed-python --extra dev --extra mcp --extra connect
uv run --locked grantfence init --state-dir ./.grantfence
uv run --locked grantfence serve --state-dir ./.grantfence --port 8765
```

In another terminal, copy [`examples/mcp-stdio/proxy.toml`](examples/mcp-stdio/proxy.toml) to an
operator-owned file. Replace the example executable, working directory, route IDs and upstream
tool names with values for an MCP server you trust. Keep the profile private and do not place
credentials in its upstream environment map. Discovery launches the configured server, so use only
a trusted command.

```bash
cp examples/mcp-stdio/proxy.toml ./proxy.toml
uv run --locked grantfence mcp inspect --config ./proxy.toml
uv run --locked grantfence mcp approve --state-dir ./.grantfence \
  --config ./proxy.toml --route local.files.write
uv run --locked grantfence mcp registry --state-dir ./.grantfence
```

Grant only the exact approved route. Save the one-time token without printing it to the terminal or
putting it in a prompt, model context, trace, checkpoint, or source file:

```bash
umask 077
uv run --locked grantfence run create --state-dir ./.grantfence \
  --agent local-client --scope local.files.write --json > ./.grantfence/grant-once.json
python -c 'import json; from pathlib import Path; p=Path("./.grantfence/agent.token"); p.write_text(json.load(open("./.grantfence/grant-once.json"))["agent_token"] + "\n"); p.chmod(0o600)'
rm ./.grantfence/grant-once.json
```

Configure your **test or operator-controlled MCP client** to launch this stdio command:

```bash
uv run --locked grantfence mcp-proxy --config ./proxy.toml \
  --agent-token-file ./.grantfence/agent.token
```

After confirming the allowed call works, revoke its returned grant ID from the operator terminal.
The next request for that grant should be denied before a new queue reservation; an unrelated
grant should remain usable.

```bash
uv run --locked grantfence revoke --state-dir ./.grantfence --grant GRANT_ID --json
uv run --locked grantfence status --state-dir ./.grantfence --json
uv run --locked grantfence verify --state-dir ./.grantfence
```

For immutable evidence export and offline integrity checking, use
`uv run --locked grantfence receipt --help` and `uv run --locked grantfence receipt verify-file --help`.
The [Connect and Doctor guide](docs/connect-doctor.md) documents fixture-only Codex, Claude Code,
and Cursor configuration planning. **Real user client settings are not read or changed by these
examples**, and actual Codex/Claude Code/Cursor Tool Calls remain unverified.

## Framework adapters

Optional adapters connect the framework-neutral `grantfence` Python SDK to actual framework tool
execution paths. The deterministic integration tests use local fake/scripted models; they need no
external model API key.

| Integration | Tested runtime scope | Current boundary |
|---|---|---|
| MCP | Official SDK 2.2.0 Client, stdio proxy, Broker, local upstream and independent fixture sink | Dispatch-time enforcement; a prior dispatch can still produce a late effect |
| LangChain | 1.6.0 `create_agent` and middleware; selected MCP bridge path | Selected tool paths only; not every tool, hosted execution or direct code/network access |
| LangGraph | 1.3.2 `StateGraph`, `ToolNode`, selected checkpoint/resume and replay paths | Local profile only; arbitrary checkpoint backends are not certified |
| OpenAI Agents SDK | 0.27.0 `Runner`, `FunctionTool`, offline `ScriptedModel` | Selected local function tools; hosted tools and native handoffs excluded |

See [Framework Quick Starts](docs/framework-quickstarts.md) for wiring and exact test commands, and
[Compatibility](docs/compatibility.md) for tested versions and NOT_TESTED states.

## How the control path works

```mermaid
flowchart LR
    O[Operator] -->|scoped grant / revoke| B[Broker + Security Kernel]
    A[Existing Agent] -->|registered tool request| P[MCP Proxy or Framework Adapter]
    P -->|authenticated request| B
    B -->|SQLite authority + reservation| DB[(SQLite)]
    B -->|dispatch after revalidation| U[Trusted MCP Upstream]
    U --> S[External Effect Sink]
    S -. independent terminal evidence .-> C[Closure Verifier]
    C -->|insufficient proof| Q[UNKNOWN]
```

The adapter does not grant authority. The Broker revalidates it. SQLite serializes local grant state,
admission, revocation, and the supported local transactional effect. An external sink is outside that
transaction unless it implements a separately tested fencing/evidence contract.

## What GrantFence does and does not control

**Verified in the named local profiles:** least-privilege grants and delegation, descendant
revocation, denial of new reservations after cutoff, selected framework/MCP call paths, local
transactional commit ordering, immutable receipt integrity checks, and independent Grant survival.

**Not established:** arbitrary same-user process isolation, shell/Python/direct network paths,
unregistered or hosted tools, all possible framework middleware paths, remote distributed fencing,
rollback, or universal/exactly-once external effects. Timeout, cancellation acknowledgment, an
ordinary MCP result, process exit, no observed effect in a finite test, and a valid receipt hash do
not prove remote work stopped. See the [Threat Model](docs/threat-model.md),
[Security Guarantees](docs/security-guarantees.md), and [Recovery model](docs/operation-recovery.md).

`CLOSED` applies only to the listed grant lineage and synchronous same-database sink. For generic
MCP dispatches with unresolved external work, keep the closure result `UNKNOWN`.

The GrantFence rename changes the package/import/CLI identity but does not migrate a pre-existing
`.aegis` development database into `.grantfence`. No released upgrade path exists yet; preserve old
state and make a separate backup before pointing a process at any existing database.

## Evidence and project status

The current local status is **M0/M1/M2 scoped PASS, M3 tested stdio scope PASS, M4/M5/M6 PARTIAL**.
The renamed source passed 72 tests, an independent closure audit, and an 8-profile clean wheel
matrix. The supported-scope summary is in [Compatibility](docs/compatibility.md); detailed
ControlBench observations and limitations are in [ControlBench](docs/controlbench.md). The local
maintainer review archive retains raw test databases, transcripts, and per-trial evidence outside
the source-only repository snapshot.
Do not combine measurements from different effect sinks or execution boundaries. B0–B3 are explicit
minimal reference implementations, not competitor products. Read [ControlBench scope and results](docs/controlbench.md).

## Install, contribute, security

- [Install, Demo, Connect, Doctor, Revoke, Verify](docs/install-quickstart.md)
- [Architecture](docs/architecture.md) · [Compatibility](docs/compatibility.md) · [Threat Model](docs/threat-model.md)
- [Security policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
- [Third-party dependency and license notices](docs/third-party-notices.md)

The Apache-2.0 license remains proposed pending owner/legal review. The package is not published,
and GrantFence has not received an independent security audit. No public deployment or release is
implied by this README.
