# Security policy

GrantFence is an unpublished public-alpha candidate. It has not received an independent third-party security audit. Do not rely on it as an OS sandbox or use it to protect production credentials or consequential external actions.

## Supported security scope

The tested profiles and exact runtime versions are listed in [the compatibility matrix](docs/compatibility.md) and [qualification status](docs/status.md). They describe fixture-scoped paths only. In particular, Debian Linux qualification is scoped to the recorded Debian ARM64 environment; Ubuntu remains BLOCKED. The macOS Seatbelt backend is experimental and uses Apple's deprecated `sandbox-exec` utility. Resource-exhaustion protection is not qualified.

Revocation blocks new Broker reservations for the revoked grant lineage. It does not reverse an already committed external effect. Generic external MCP closure can remain `UNKNOWN`; timeout, cancellation, client response, and process exit are not terminal-effect evidence. Same-UID rewriting of the full local database and event chain is outside the local receipt-integrity guarantee because the chain has no independent external anchor. Current-enforcement evidence is a time-bounded observation, not continuous proof.

Actual isolated LLM/Agent validation remains BLOCKED or NOT_TESTED as described in the compatibility matrix. No external model/API calls are needed for the deterministic fixture demonstrations. No claim is made that hosted tools, direct shell/network access, arbitrary framework paths, or all MCP transports are controlled.

## Reporting vulnerabilities

This source checkout does not configure a private vulnerability-reporting endpoint or public issue tracker. Do not post credentials, private data, or sensitive exploit details in public artifacts. Before publication, the maintainers must configure a private reporting channel and document its response process; until then, no supported private intake route is available.

See the [threat model](docs/threat-model.md) for trust assumptions, excluded attack paths, and the evidence boundary.

Framework adapters and MCP Connect are alpha and only tested on bounded local fixtures. Connect applies only under an explicitly supplied fixture root; its digest check cannot prevent a concurrent non-cooperating writer. The local demo does not defend against arbitrary code running as the same user, direct tool bypass, or external credentials. See [the threat model](docs/threat-model.md).

