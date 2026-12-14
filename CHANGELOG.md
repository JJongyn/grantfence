# Changelog

This changelog describes local source candidates. Nothing listed here has been uploaded to PyPI.
See [qualification](docs/qualification.md) for test scope and current release limitations.

## 0.0.1a2 — local alpha candidate, unpublished

- Preserved a distinct candidate Wheel and sdist with recorded SHA-256 hashes.
- Added an installed-Wheel fixture demonstration with two independent grants, Control Center
  revocation, separate sink evidence, and historical/current state views.
- Reconciled scheduling denominators from raw scenario and policy-run records; production FIFO was
  left unchanged after a NO-GO result for verification-aware scheduling.
- Prepared an English README, Korean README, architecture diagram, screenshot walkthrough, and
  documentation index. These source documentation changes are not part of the frozen a2 Wheel.
- Prepared CI checks for Python, Ruff, package build and installed-Wheel smoke, and frontend
  lint/build. Hosted CI has not been run.

## 0.0.1a1 — local alpha candidate, unpublished

- Consolidated the installable source distribution to omit tests, ControlBench runners, frontend
  build inputs, local artifacts and development-only specifications. The Wheel includes prebuilt
  Control Center assets.
- Added receipt-core content binding and retained conservative `UNKNOWN` classification for legacy
  or unanchored receipts.
- Preserved containment scheduling findings; production delivery remains FIFO.

## 0.0.1a0 — local alpha preparation

- Added fixture-scoped generic MCP stdio proxy integration with the official Python SDK 2.2.0.
- Added selected Broker-backed integration paths for LangChain 1.6.0, LangGraph 1.3.2, and the
  OpenAI Agents SDK 0.27.0.
- Added fixture-only Connect/Disconnect and read-only Doctor commands.
- Added adapter conformance tooling and user documentation for installation, integrations,
  compatibility, architecture, ControlBench scope and third-party notices.
- Migrated the approved project identity to GrantFence across distribution, import namespace, CLI,
  adapters, docs and examples; ControlBench remains unchanged.
- Applied the owner-selected MIT license to project metadata and the source tree.

## Unreleased

Internal feature development is frozen. Future changes depend on reproducible external feedback,
concrete integration requirements, or confirmed defects. External LLM validation remains `BLOCKED`;
exact a2 Debian, actual Codex, hosted CI, and external security review remain `NOT_RUN`.
