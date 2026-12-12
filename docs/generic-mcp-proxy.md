# Generic MCP stdio proxy (M3)

The proxy connects an MCP stdio client to one explicitly configured stdio upstream. It uses the
official MCP Python SDK pinned to 2.2.0. Every configured tool ID is an exact grant scope. Tool
discovery and registration are operator actions; agent sessions cannot modify the registry.

## Setup and route approval

Install the optional integration and initialize a private state directory:

```sh
uv sync --locked --python 3.12.14 --managed-python --extra dev --extra mcp
grantfence init --state-dir .grantfence
grantfence serve --state-dir .grantfence --port 8765
```

Copy [proxy.toml](../examples/mcp-stdio/proxy.toml) to an operator-owned file with mode `0600`.
Set absolute executable and working-directory paths, allowed environment values, broker endpoint,
and exact route IDs, upstream tool names, `read`/`write` effect classes, and the required
`coverage = "dispatch_only"`. No config can claim that an external effect is terminally fenced.
Do not place credentials in
`upstream.env`; secret-like variable names are rejected. The process inherits only a small set of
system path/temp variables, plus the explicit non-secret environment map.

For each route, an operator invokes:

```sh
grantfence mcp approve --state-dir .grantfence --config ./proxy.toml --route local.files.read
```

This starts the configured upstream using the official SDK, fetches its tool descriptor, validates
the bounded supported JSON Schema profile, and stores a fingerprinted route revision. Repeating
approval with a changed descriptor increments the revision; grants pinned to the previous revision
are denied. Inspect approvals with `grantfence mcp registry --state-dir .grantfence`. Create grants only for
the exact registered IDs, then start the proxy with the resulting owner-only agent token file:

```sh
grantfence mcp-proxy --config ./proxy.toml --agent-token-file ./agent.token
```

Configure an MCP client to launch that command over stdio. Keep separate agent grants and proxy
processes for independent sessions. A grant revocation blocks new queue reservations even when the
upstream is still alive. Work already reserved or in flight can remain uncertain; its ordinary MCP
response, timeout, cancellation, or process exit is not proof that an external effect was stopped.

## Behavior and limits

The proxy forwards only registered tools whose live upstream descriptor matches the approved
fingerprint. The Broker validates authority, route revision, arguments, idempotency, queue lease,
and dispatch state. Concurrency is bounded to four calls in each proxy process; the Broker also
limits workers. Broker/admission errors are MCP tool errors. A post-dispatch transport failure is
returned as `UPSTREAM_OUTCOME_UNKNOWN`, stored as ambiguous when possible, and never automatically
retried. Upstream `CallToolResult` content, structured content, and error flag are forwarded.

The stdio transport and tools are the only supported capabilities. Resources, prompts, roots,
sampling, elicitation, notifications, arbitrary transport types, external reference resolution,
`$ref`, regex-pattern and format schema keywords, shared implicit sessions, and automatic retry are
not supported. A process is one credential/session boundary; there is no ambient token forwarding
to upstream. Event and broker logs do not record tool arguments or credentials.

No generic MCP server is assumed to support GrantFence terminal fencing. See
[terminal evidence contract](contracts/terminal-evidence.md). Without a sink-specific tested fence
and independently authenticated terminal evidence, GrantFence must retain `UNKNOWN` rather than claim
external closure.
