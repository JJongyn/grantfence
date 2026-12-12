# GrantFence development rules

The supplied master specification is `AEGIS-MASTER-DEVELOPMENT-SPEC.md`. It describes a proposed
product, not pre-existing implementation or audited guarantees. Preserve its scope and evidence
requirements.

## Non-negotiable rules

- GrantFence complements existing agent frameworks; it does not replace them or depend on a model.
- Authority is checked by the broker against SQLite on every admission and protected commit.
- The broker is a separate foreground process bound only to `127.0.0.1`; operator commands call its authenticated API. Only one daemon may own a state directory.
- Scopes are exact registered tool IDs. Agent input never supplies identity, registration, URL,
  command, filesystem path, or operator authority.
- Capabilities have at least 256 bits of random entropy. Persist only digests; never log them.
- Grant lineage is immutable and single-parent. Children cannot widen scope or expiry.
- Revoke, admission, and local protected effects serialize through short `BEGIN IMMEDIATE`
  transactions. Never hold a database transaction over external I/O.
- Unknown, unsupported, conflicting, stale, or missing evidence fails closed. A request to revoke
  is not evidence that an external effect stopped.
- The local same-UID demo is not an OS isolation boundary. Never claim arbitrary host or remote
  tool containment, rollback, exactly-once remote effects, or a security audit.
- Do not add model downloads, GPU, dashboard, host-wide changes, credentials, live services,
  publishing, or real user agent config edits as part of local development.
- No MCP/framework integration until the M1 deterministic security gate passes.

## Development and verification

Use Python 3.12+, stdlib SQLite, and the lightweight dev extra. Run serially on 8 GiB machines.
For reproducible interpreter selection (and to avoid the Anaconda `readline` crash seen during
the initial setup), use the uv-managed interpreter:

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked pytest -q
uv run --locked ruff check src tests controlbench
uv run --locked grantfence --help
uv run --locked grantfence demo --json
```

Record exact commands, exit codes, test outcomes, measured values, and limitations in
`artifacts/<run-id>/REPORT.md` and `docs/status.md`. Never turn an untested feature into a PASS.

