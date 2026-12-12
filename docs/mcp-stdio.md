# Official MCP Python SDK stdio proxy

The current adapter is a deliberately narrow, local reference integration tested with the official
`mcp==2.2.0` Python SDK. It forwards exactly one fixed tool (`write_document`) only when the
upstream tool name and JSON input schema match GrantFence's registered schema. It does not perform
automatic grant delegation or infer identities from model-supplied fields.

Install the optional extra in an isolated environment:

```sh
uv sync --locked --python 3.12.14 --managed-python --extra dev --extra mcp
```

Start the local broker in one terminal after initializing local state:

```sh
grantfence init --state-dir ~/.local/state/grantfence
grantfence serve --state-dir ~/.local/state/grantfence
```

Provision a run through the operator CLI and place its one-time agent token in an owner-only file
(mode `0600`). Keep that file outside model-readable prompts and repositories. The proxy accepts an
operator-authored JSON config with exactly these fields:

```json
{
  "endpoint": "http://127.0.0.1:8765",
  "upstream_command": ["/absolute/path/to/python", "-m", "your_trusted_mcp_server"],
  "upstream_env": {"PATH": "/usr/bin:/bin"},
  "tool_name": "write_document"
}
```

Run the proxy using a local test client or an explicitly configured MCP client:

```sh
grantfence mcp-proxy --config /path/to/operator-owned-proxy.json \
  --agent-token-file /path/to/agent.token
```

The proxy creates a durable queue entry, obtains a lease, reserves dispatch, and asks the broker to
revalidate authority immediately before it makes the upstream SDK call. Queue capacity is bounded
to four concurrent proxy calls here. A timeout is capped at ten seconds; it returns
`UPSTREAM_OUTCOME_UNKNOWN` and does not retry. A revocation rejection is returned as an MCP tool
error with `AUTHORITY_REVOKED`.

This is dispatch gating, not external-effect closure. After dispatch becomes in-flight, revocation,
timeout, cancellation, process exit, or an MCP response does not prove that the upstream sink
stopped or that a delayed effect cannot occur. Receipts therefore remain `UNKNOWN` for these remote
dispatches until a separately trusted terminal fence/evidence protocol exists. No user MCP
configuration is edited by GrantFence.

The executable CB21 test uses an official SDK client, the GrantFence stdio proxy, an independent broker
process, and a separate SDK server that fsyncs an append-only effect journal. Run it with:

```sh
uv run --extra dev --extra mcp pytest -q tests/test_mcp_stdio.py
```

Unsupported today: arbitrary tool/schema forwarding, resource and prompt forwarding, dynamic tool
schema updates, generic framework identity mapping, remote broker transports, authenticated
evidence of future-effect closure, production supervision, and isolation from same-UID host code.
