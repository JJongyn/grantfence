# Changelog

## 0.0.1a0 — local alpha candidate preparation

- Added fixture-scoped generic MCP stdio proxy integration using the official Python SDK 2.2.0.
- Added selected broker-backed integration paths for LangChain 1.6.0, LangGraph 1.3.2, and OpenAI Agents SDK 0.27.0.
- Added experimental fixture-only Connect/Disconnect and read-only Doctor commands.
- Added adapter conformance runner and local verification artifacts.
- Added the user-facing install-to-revoke guide, framework quick starts, compatibility, architecture,
  ControlBench scope, and third-party notice index.
- Migrated the approved project identity to GrantFence across distribution, import namespace, CLI,
  adapters, docs and examples; ControlBench remains unchanged.
- Applied the owner-selected MIT License to the source distribution and package metadata.
- Updated the pinned development pytest from 8.3.5 to 9.0.3 after the dependency audit identified
  CVE-2025-71176 in the previous version; the renamed full suite passes on 9.0.3.

This is an unpublished development changelog. The milestone is not a security audit or a claim of
universal framework mediation. See `docs/status.md` for tested subsets and known gaps.
