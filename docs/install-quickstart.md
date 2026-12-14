# Install, demo, connect, diagnose, revoke, verify

## Install from a source checkout

There is no published GrantFence package yet. The owner selected MIT for the local source, but
contributor provenance and release approval remain separate checks. From a checkout with `uv`
installed:

```sh
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
```

For the official MCP stdio profile and fixture Connect commands, install the optional integrations:

```sh
uv sync --locked --python 3.12.14 --managed-python --extra dev --extra mcp --extra connect
```

## Demo (no API key or model)

```sh
uv run --locked grantfence demo --json
```

The command creates temporary local state, runs the Broker-backed local demo, revokes a grant,
and checks a synchronous local sink plus a delayed mock remote effect. Expected summary includes
`root_denied_after_revoke: true`, `independent_grant_allowed_after_revoke: true`, local receipt
`CLOSED` within the demo sink's scope, and remote receipt `UNKNOWN`. No external tool is called.

To run the separate official MCP SDK Client + installed-wheel demo with an independent effect sink:

```sh
examples/installed-mcp-demo.sh
```

This builds and installs a wheel outside the checkout, uses two harmless stdio tools, confirms
pre-revoke success, post-revoke denial, and independent-grant survival, and stores the JSON
transcript plus the sink's JSONL rows in a new evidence directory. It deletes temporary Broker
state and generated token files. The MCP fixture receipt is `UNKNOWN` where upstream closure is not
independently proven. The command refuses to overwrite an existing evidence directory.

For readable diagnostics and an explicit isolated fixture run:

```sh
uv run --locked grantfence doctor
uv run --locked grantfence doctor --test
```

The first command is read-only. `--test` runs the built-in synthetic demo in temporary state and
does not use a supplied Broker or invoke user tools.

## Read-only local console

Start the Console while the separately launched Broker is available:

```sh
uv run --locked grantfence console --state-dir ./.grantfence --endpoint http://127.0.0.1:8765
```

Open the printed URL and enter the one-time code from that terminal. The page shows live Broker
health by successful refresh, grant lineage, registered routes/revisions, recent operation and
event metadata, receipts, and unresolved queue obligations. It omits credentials and operation
payloads. The console is read-only; use the authenticated CLI to revoke. Sessions expire after five
minutes. Loopback and same-origin checks reduce browser exposure but do not isolate against hostile
code running as the same user.

## Connect a trusted MCP stdio server

This profile requires a local MCP server you already trust. Copy
[`examples/mcp-stdio/proxy.toml`](../examples/mcp-stdio/proxy.toml) to a private operator-owned
file, replace its placeholder executable, working directory and exact tool IDs/names, and retain
`coverage = "dispatch_only"`. Do not put credentials in the upstream environment map.

```sh
uv run --locked grantfence init --state-dir ./.grantfence
uv run --locked grantfence serve --state-dir ./.grantfence --port 8765
```

In another terminal, first discover descriptors. This launches the configured server, so only use
a trusted command:

```sh
uv run --locked grantfence mcp inspect --config ./proxy.toml
uv run --locked grantfence mcp approve --state-dir ./.grantfence --config ./proxy.toml --route local.files.write
uv run --locked grantfence mcp registry --state-dir ./.grantfence
```

Create an exact-scope grant and keep its one-time bearer token out of prompts, traces, checkpoints,
logs and source control:

```sh
umask 077
uv run --locked grantfence run create --state-dir ./.grantfence --agent local-client \
  --scope local.files.write --json > ./.grantfence/grant-once.json
python -c 'import json; from pathlib import Path; p=Path("./.grantfence/agent.token"); p.write_text(json.load(open("./.grantfence/grant-once.json"))["agent_token"] + "\n"); p.chmod(0o600)'
rm ./.grantfence/grant-once.json
```

The one-time JSON file is created with owner-only permissions and removed after extracting the
token. The token file remains private. Configure a local test client to launch the proxy (the
actual client configuration remains an explicit operator action):

```sh
uv run --locked grantfence mcp-proxy --config ./proxy.toml --agent-token-file ./agent.token
```

After a permitted call, revoke the returned grant ID from the operator terminal, then confirm the
next call is denied and inspect Broker state:

```sh
uv run --locked grantfence revoke --state-dir ./.grantfence --grant GRANT_ID --json
uv run --locked grantfence status --state-dir ./.grantfence --json
uv run --locked grantfence verify --state-dir ./.grantfence
uv run --locked grantfence sink verify --state-dir ./.grantfence --revocation REVOCATION_ID
```

`grantfence sink verify` performs a fresh challenge against the registered cooperative reference
sinks and stores current enforcement status separately from receipt history. `VERIFIED` expires
after 60 seconds; unreachable sinks are `UNKNOWN`, and observable mismatches are retained as
`MISMATCH` or `QUARANTINED`. This check is point-in-time evidence, not continuous monitoring.

Revocation blocks new reservations. A dispatch already accepted upstream can still create a late
effect; ordinary MCP results, cancellation, timeout, process exit, or an observed effect do not
prove terminal closure. Such a receipt remains `UNKNOWN` absent a sink-specific trusted fencing
contract. For Codex/Claude/Cursor fixture configuration, see [Connect and Doctor](connect-doctor.md).
Real user client programs and settings are not verified by fixture tests.

## Framework adapters

Framework packages are optional. Install the needed extra in a checkout (`--extra langchain`,
`--extra langgraph`, or `--extra agents`) and follow [Framework Quick Starts](framework-quickstarts.md).
Each adapter expects an already enrolled token and explicit route descriptors. Use the framework's
trusted host context for stable logical operation IDs. These adapters do not wrap arbitrary shell,
Python, hosted-tool, or direct-network operations.

## Common errors

| Symptom | What to check |
|---|---|
| `GrantFence state is not initialized` | Run `grantfence init --state-dir PATH`, then use that same state directory for `serve` and operator commands. |
| MCP command reports missing SDK | Install the `mcp` extra in the same environment used to launch `grantfence`. |
| `AUTHORITY_REVOKED` | Expected for a new request under a revoked grant; create a new least-privilege grant only through the operator path if work should resume. |
| `TOOL_NOT_REGISTERED` or schema revision denial | Inspect and explicitly approve the exact current route/schema; grants pinned to an older revision remain denied. |
| `UPSTREAM_OUTCOME_UNKNOWN` | The upstream may have received the operation. Do not retry with a new operation identity until you reconcile its effect. |
| Connect rejects a path or transport | Current Connect supports explicit fixture-root stdio entries only. Remote transports, secret env keys, symlinks and paths outside the fixture root are rejected. |

## Scope

The supported evidence is local and fixture-scoped. GrantFence is not an OS sandbox, same-user isolation
boundary, universal framework interceptor, distributed fence, or proof that an arbitrary external
effect has stopped. See [Threat Model](threat-model.md), [Compatibility](compatibility.md), and
[Security Guarantees](security-guarantees.md).
