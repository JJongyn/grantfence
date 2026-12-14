# Cooperative local sink quick start

This is an experimental reference contract for a sink that owns the effect transaction. It is not
a generic wrapper that makes an arbitrary MCP server remotely fenceable. When a route is bound to a
cooperative sink, that sink receives the operation payload and owns the protected effect; the
ordinary upstream MCP `call_tool` handler is not invoked for that route. Use this only with a sink
whose transactional effect is the intended operation.

## Start the reference processes

Create a local Broker state and run the loopback Broker:

```sh
grantfence init --state-dir ./.grantfence
grantfence serve --state-dir ./.grantfence --port 8765
```

In another terminal, read the stable Broker identity and create an owner-only sink key:

```sh
BROKER_ID="$(grantfence status --state-dir ./.grantfence --endpoint http://127.0.0.1:8765 --json | python -c 'import json,sys; print(json.load(sys.stdin)["broker_id"])')"
grantfence-reference-sink create-key --output ./.grantfence/sink.key
grantfence-reference-sink serve --database ./.grantfence/remote-sink.sqlite3 \
  --sink-id local-reference --broker-id "$BROKER_ID" \
  --key-file "$(pwd)/.grantfence/sink.key" --port 8877
```

The Broker registration and route binding commands use the local operator token internally:

```sh
grantfence sink register --state-dir ./.grantfence --id local-reference \
  --endpoint http://127.0.0.1:8877 --key-file "$(pwd)/.grantfence/sink.key" \
  --credential-id local-reference-key-v1
grantfence sink bind --state-dir ./.grantfence \
  --tool YOUR_APPROVED_MCP_ROUTE --sink local-reference
grantfence sink list --state-dir ./.grantfence
```

The MCP route must already be explicitly approved with `grantfence mcp approve`. A grant must
contain that exact route. Grant creation remains operator authenticated and scoped as described in
the [MCP guide](install-quickstart.md). Route binding is rejected when unresolved obligations or
fence outbox entries exist. Diagnostics expose only the credential identifier, never key bytes or
the key file path.

## Execute, revoke, and verify

An official MCP SDK client can call the GrantFence stdio proxy as usual. Before a cooperative
binding, the proxy dispatches to the configured upstream. With the local reference binding, the
Broker instead sends the durable operation to the registered effect sink. Revocation commits the
Broker authority cutoff first, then delivers a durable sink fence and creates a new immutable
receipt revision after proof verification.

```sh
grantfence revoke --state-dir ./.grantfence --endpoint http://127.0.0.1:8765 \
  --grant GRANT_ID --reason operator_request --json
grantfence sink sync --state-dir ./.grantfence
grantfence receipt export --state-dir ./.grantfence \
  --revocation REVOCATION_ID --output ./receipt.json
grantfence receipt verify-file ./receipt.json
```

If the sink is unreachable or its evidence fails verification, the receipt remains `UNKNOWN`; retry
delivery with `grantfence sink sync`. A committed pre-fence effect is retained as historical and
cross-system ordering remains `UNORDERED`. The scoped `CLOSED` verdict only covers the registered
sink's atomic contract and the complete Broker obligation set. Generic MCP routes stay
`dispatch_only` and `UNKNOWN` for external closure.

## Reproduce the end-to-end reference test

The test launches an actual Broker process, official MCP Python SDK Client and stdio Proxy, a
separate sink process, and independent read-only sink SQLite observations. It needs no model API
key:

```sh
uv sync --locked --extra mcp --extra dev
uv run --locked pytest -q tests/test_verified_remote_closure.py
```

The suite also verifies unavailable-sink `UNKNOWN`, tampered proof rejection, stable-operation
reconciliation after a lost acknowledgement, route drift rejection, and independent Grant survival.
Multi-sink recovery is covered by a local two-process fixture test profile. It does not imply
internet-facing distributed operation. Generic MCP routes in the same grant scope remain UNKNOWN
unless they implement the trusted cooperative fence contract. Real Codex Tool Calls are not verified.
