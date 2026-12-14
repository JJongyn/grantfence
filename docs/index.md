# GrantFence documentation

This index separates the first-run path, integration guides, security boundaries, operations, and
research evidence. GrantFence is an experimental alpha; local fixture results are not production
certification.

## Start here

1. [Install and run the API-key-free demo](install-quickstart.md)
2. [Connect a trusted MCP stdio server](mcp-stdio.md)
3. [Inspect compatibility and qualification states](compatibility.md)
4. [Understand security guarantees and limitations](security-guarantees.md)
5. [Walk through the flagship fixture demo](demo.md)

## Concepts and operations

- [Architecture and trust boundaries](architecture.md)
- [Authority, protocol, and registered scopes](protocol.md)
- [Generic MCP proxy](generic-mcp-proxy.md)
- [Delegation and framework adapters](adapters.md)
- [Operation recovery and ambiguous outcomes](operation-recovery.md)
- [Control Center and read-only operations](control-center.md)
- [Connect and Doctor](connect-doctor.md)

## Security and evidence

- [Threat model](threat-model.md)
- [Scoped security guarantees](security-guarantees.md)
- [Terminal evidence contract](contracts/terminal-evidence.md)
- [Cooperative remote closure protocol](contracts/remote-closure-v1.md)
- [Cooperative sink quickstart](cooperative-sink-quickstart.md)
- [Final local qualification record](qualification.md)
- [Compatibility matrix](compatibility.md)

## Framework guides

- [Framework quickstarts](framework-quickstarts.md)
- [LangChain](langchain.md)
- [Adapter guide](adapters.md)

Framework examples use local scripted fixtures where stated. Those do not establish actual
provider-backed model execution, arbitrary tool interception, or full framework security.

## Research and reproducibility

- [ControlBench scope and results](controlbench.md)
- [Containment prior-art and method](research/containment-prior-art-and-method.md)
- [Containment tools](research/containment-tools.md)
- [Verified containment scheduling study](research/verified-containment-scheduling.md)
- [Runtime isolation profiles](runtime-isolation.md)

The scheduling result was NO-GO for changing production behavior; FIFO remains in use. Research
simulations are synthetic and not calibrated to production workloads.

## Project

- [Contributing](../CONTRIBUTING.md)
- [Security reporting policy](../SECURITY.md)
- [Third-party notices](third-party-notices.md)
- [MIT license](../LICENSE)

No private vulnerability intake endpoint is currently configured. Do not disclose sensitive
vulnerability details in a public issue.
