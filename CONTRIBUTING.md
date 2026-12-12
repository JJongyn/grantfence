# Contributing

This repository is an unpublished local alpha candidate. Read [AGENTS.md](AGENTS.md),
[Threat Model](docs/threat-model.md), and [Compatibility](docs/compatibility.md) before changing
security-sensitive behavior.

## Local checks

```sh
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked pytest -q
uv run --locked ruff check src tests controlbench
```

Install optional extras only for the profile being changed, for example `--extra mcp`,
`--extra langgraph`, or `--extra agents`. Preserve unknown outcomes when cancellation, timeout,
process failure or transport loss leaves an effect uncertain. Never add credentials, local SQLite
files, user configuration, or experimental output to a source change. Do not weaken route checks,
schema drift checks, revoke serialization or evidence requirements to improve performance.

## Evidence and releases

Record the exact command, environment and raw output for new security claims. A fixture result must
be labeled as such; self-review is not independent audit. Never describe B0–B3 as products or
competitors. Do not publish or alter real user settings from this repository without explicit owner
authorization. GrantFence project/distribution/import/CLI identity is owner-approved. The project
license and source/IP provenance still require owner/legal review; see
[Third-party Notices](docs/third-party-notices.md) for the current dependency inventory and pending
license state.
