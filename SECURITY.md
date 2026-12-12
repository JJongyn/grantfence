# Security policy

GrantFence is an alpha project and has not received an independent security audit. Do not use it to protect production credentials or consequential external actions.

The current repository has no configured public issue tracker or private vulnerability intake endpoint. Until a repository is published and a private reporting channel is configured, do not include secrets or sensitive exploit details in public artifacts. The project maintainers should add a private reporting route before public release.

Framework adapters and MCP Connect are alpha and only tested on bounded local fixtures. Connect applies only under an explicitly supplied fixture root; its digest check cannot prevent a concurrent non-cooperating writer. The local demo does not defend against arbitrary code running as the same user, direct tool bypass, or external credentials. See [the threat model](docs/threat-model.md).

