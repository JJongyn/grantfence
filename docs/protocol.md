# Local broker API v1 (alpha)

The broker is a separate foreground process. It binds only to `127.0.0.1`; this API is not a remote service. Requests use JSON over HTTP/1.1. The server requires the exact loopback `Host`, rejects any `Origin`, accepts no query parameters, caps request bodies at 128 KiB, waits at most five seconds per socket, and admits at most four concurrent handler threads. One daemon owns a state directory at a time.

Operator and agent capabilities are independent bearer tokens sent in the `Authorization` header. Never put tokens in URLs, prompts, tool schemas, traces, checkpoints, or logs. `grantfence init` creates an operator token file with mode `0600`; `grantfence run create` prints a scoped agent token once. Agent requests cannot access operator routes. Localhost and a bearer token do not protect against arbitrary code running as the same OS user.

## Routes implemented

| Method | Route | Auth | Purpose |
|---|---|---|---|
| GET | `/healthz` | loopback / valid Host | minimal process liveness |
| GET | `/readyz` | loopback / valid Host | SQLite/schema readiness only |
| GET | `/v1/operator/status` | operator | local state counts |
| GET | `/v1/operator/revocations/{id}` | operator | latest persisted receipt revision |
| POST | `/v1/operator/agents` | operator | enroll an agent principal |
| POST | `/v1/operator/runs` | operator | create a run, root grant, and one-time agent token |
| POST | `/v1/operator/revocations` | operator | revoke a grant and return the initial receipt |
| POST | `/v1/agent/delegations` | parent agent capability | issue a narrower child grant |
| POST | `/v1/agent/operations` | agent capability | call the registered local transactional tool |
| POST | `/v1/agent/remote-dispatches` | agent capability | reserve a dispatch to the local non-cooperative mock sink |
| POST | `/v1/operator/test/mock-remote/{id}/evidence` | operator | import correlated evidence from that local mock sink |

The `/test/mock-remote/` routes and separate SQLite sink are test fixtures, not upstream integrations. Unknown routes fail closed. There is no generic proxy, arbitrary tool registration, or agent-selected URL/command/path.

## Example request body

```json
{
  "tool_id": "demo.document.write",
  "arguments": {"document_id": "report", "content": "hello"},
  "idempotency_key": "report-step-1"
}
```

The broker derives principal, grant, run and workspace from the hashed token lookup. Identity fields are rejected if included in a request body. Error responses have the stable form `{"error":{"code":"AUTHORITY_REVOKED","message":"..."}}`; current status mapping is 401 unauthenticated, 403 denied/revoked, 404 not found, 409 idempotency conflict, and 422 invalid request. This endpoint set is still alpha and not a stable public compatibility promise.

