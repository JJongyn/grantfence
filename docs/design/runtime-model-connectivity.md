# Model connectivity for an isolated runtime

## Current implementation and validation boundary

The Linux Bubblewrap backend supports two distinct fixed UDS channels: the
Grant-bound MCP Execution Relay at `/run/grantfence/mcp.sock`, and a Model
Gateway at `/run/grantfence/model.sock`. The runtime still has no TCP egress.
Revoking protected-tool authority does not revoke inference permission.

Two gateway modes now exist:

- `OfflineFixtureGateway`: deterministic synthetic response only; no provider
  dependency or external request.
- `OpenAIResponsesGateway`: fixed OpenAI Responses endpoint and fixed
  `gpt-5.4-mini` model. Its OpenAI SDK client lives in the trusted process
  outside Bubblewrap; the Agent receives only a per-runtime model capability.
  Redirects, environment proxies and SDK retries are disabled. The gateway
  accepts only the exact registered function schemas, disables parallel
  function calls, and sends `store=false`.

The OpenAI adapter has not yet made a real provider request. The current shell
has no `OPENAI_API_KEY`; the authorized credential has not been supplied. Thus
availability/pricing were checked, but real provider responses, actual token
usage, real API cost, and the two-Agent experiment remain BLOCKED. `store=false`
does not assert a provider data-retention or zero-retention guarantee.

## Approved validation envelope

The owner authorized the official OpenAI Responses API, `gpt-5.4-mini`, a
dedicated owner-supplied credential, synthetic-only prompts/schemas/arguments/
results, at most 6 API requests, 8,000 input and 2,000 output tokens per
request, aggregate maxima of 48,000 input and 12,000 output tokens, and USD 1
maximum spend. The adapter enforces a single atomic six-request budget across
two registered runtimes. It reserves the per-call token maxima before dispatch;
ambiguous requests consume a request slot and are never automatically retried.

The request body has a conservative 8,000-byte preflight bound; provider usage
must also report token counts within the per-request cap or the gateway blocks
subsequent calls. Current standard rates are configured at USD 1.50 per million
input tokens and USD 9.00 per million output tokens. This yields a worst-case
reserved estimate of USD 0.18 for all six authorized calls, under the USD 1
ceiling. This is an application estimate using the checked price table, not a
provider-enforced billing cap or authoritative invoice.

The credential file reader requires an owner-owned regular file with mode 0600,
rejects symlinks, and never writes the key to the runtime environment, workspace,
checkpoint, Broker, receipts, or logs. The API key stays in the trusted Gateway
client process. Logs contain runtime/request IDs, status, and usage metadata only;
they omit prompts, function arguments/results, response bodies, and credentials.

## Tool-call and data boundary

The OpenAI Agents SDK `Model` adapter uses the Model UDS. The new relay-backed
FunctionTool adapter uses the independent MCP UDS and maps the SDK's actual
function-call ID into a stable logical operation ID. Every protected effect
still traverses the existing MCP relay and Broker authorization. Hosted provider
tools, arbitrary URLs, direct shell, direct network, and unregistered or changed
function schemas are unsupported in this profile.

The gateway cannot prevent an Agent from sending Agent-visible information in
an inference request. Validation must use only synthetic task text, one harmless
registered append tool, and synthetic results. Do not claim general data-loss
prevention. The Debian guest has no delegated cgroup v2 controls, so aggregate
CPU, memory, and process ceilings remain unsupported.

## Remaining real-run sequence

After the dedicated credential is securely supplied outside the repository, run
the actual two isolated Agent scenario within the approved envelope. Verify
actual Responses function-call IDs and arguments against MCP invocation records,
independently inspect the sink, revoke only Grant A while both runtimes remain
alive, and separate denial/zero new reservation from external-effect closure.
If the model does not issue a post-revocation function call, classify that part
as PARTIAL. Audit the cooperative receipt and fresh current sink challenge
before removing task-owned credential and VM material.
