# Architecture overview

```text
Agent / framework adapter / MCP client
                 |
        authenticated local API
                 |
       Broker + Security Kernel
                 |
       SQLite Authority Store
          /             \
 local transactional     durable dispatch queue
 effect sink              |
                    MCP stdio proxy
                          |
                    trusted upstream
```

The Security Kernel owns grants, delegation lineage, epochs, scope and revocation state. The
Broker serializes authorization, reservation and the supported local transactional commit through
SQLite. Framework adapters and the MCP proxy route explicitly registered operations to that Broker;
they do not make authorization decisions. Receipt and event-chain verification are evidence
integrity functions, not proof of arbitrary external termination.

## Trust and boundaries

- Operator credentials and agent credentials have separate routes and scopes.
- Grant scope and route registration are explicit. MCP schema revisions are pinned and rechecked.
- A revocation cutoff rejects new reservations for the revoked lineage. Previously dispatched work
  can still complete remotely and remains `UNKNOWN` without trusted terminal fencing evidence.
- Local `CLOSED` is limited to the synchronous same-database sink and the listed grant lineage.
- Same-UID arbitrary code, direct shell/Python/network paths, hosted tools, and compromised upstreams
  are outside the enforcement boundary.

See [Threat Model](threat-model.md), [Security Guarantees](security-guarantees.md), and
[operation recovery states](operation-recovery.md).
