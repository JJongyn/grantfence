# Focused Local Security Review — 2026-12

Scope: local source review, local fixture tests, and an isolated official MCP filesystem server run
during the GrantFence product sprint. This is a maintainer review, not an independent audit,
penetration test, or production security certification. Only synthetic credentials and a temporary
workspace were used; no user settings or model APIs were accessed.

## Findings

### GF-2026-12-01 — Source archive omitted the selected license

- Severity: Low (release/package completeness; not an authorization bypass).
- Threat assumption: a consumer installs or redistributes the sdist instead of the wheel.
- Evidence: the `pyproject.toml` sdist `only-include` list (before correction at lines 37–39)
  excluded `LICENSE` while project metadata
  declared MIT. This was found by source inspection before the final build; no pre-fix archive was
  retained, so an archive-level pre-fix reproduction is NOT_RUN.
- Fix: add `LICENSE` to the explicit sdist allowlist. Rebuilt wheel and sdist and inspected members;
  both now include the license text.
- Regression: final package build plus clean installed-wheel MCP flow. See current sprint evidence.

### GF-2026-12-02 — Default core demo left generated local operator state behind

- Severity: Low (temporary credential hygiene; default temporary directory was owner-only, and
  credentials were synthetic).
- Threat assumption: a user or local process can later discover an abandoned demo state directory
  and use its operator token against that retained fixture state.
- Evidence: the default `grantfence demo` path generated a temporary state directory and operator
  token without removing them after completion. Reproduced by inspecting the output `state_database`
  path and its generated token file from the pre-fix run.
- Fix: `src/grantfence/cli.py:489–514` now removes only the auto-created temp directory in a `finally`
  clause and reports that temporary state was removed. Explicit `--state-dir` data is preserved.
- Regression: `tests/test_cli.py:12–48` checks cleanup on success and raised error; a fresh real
  `grantfence demo --json` was run after the fix and its raw output is in `local-demo.json`.

### GF-2026-12-03 — Doctor used a stale database schema constant

- Severity: Low (diagnostic false failure; no authority bypass).
- Evidence: after the profile metadata migration advanced the schema to version 7, `D011_DATABASE_SCHEMA`
  still compared readiness to a hard-coded version 6. Full regression reproduced `FAIL` for a
  healthy Broker.
- Fix: Doctor now compares against the shared `SCHEMA_VERSION` constant. The same live fixture test
  passed after correction.

## Reviewed boundaries and tests

| Area | Reviewed controls / source | Evidence in this checkout | Result and remaining boundary |
|---|---|---|---|
| Operator vs agent | `runtime.py` routes; `store.py` `_operator`; token digest lookup | `tests/test_runtime.py`; new console-snapshot agent-token denial | PASS for tested routes. Same-UID process can access local files. |
| Grant attenuation / replay | grant epochs, parent lineage, unique operation keys in `store.py` | `tests/test_authority.py`, `test_races.py`, `test_queue.py`, `test_mcp_races.py` | PASS for suite paths; not universal framework coverage. |
| Dispatch/revoke ordering | `BEGIN IMMEDIATE`, admission and sink transaction | `tests/test_races.py`, `test_mcp_races.py`; 73-test regression | Local admission is serialized. Previously accepted remote dispatch may arrive later. |
| Descriptor trust | registry revision/hash and per-call proxy checks | `tests/test_mcp_generic.py`, `test_mcp_stdio.py` | Unknown/stale route denied in tested paths. Does not attest upstream behavior after discovery. |
| Timeout / process loss | remote queue state, ambiguous recovery | `tests/test_queue.py`, `test_runtime.py`; MCP demo receipt | UNKNOWN retained where terminal external evidence is absent. |
| Receipt integrity | immutable revisions, event chain and anchors | `tests/test_receipt_integrity.py`, `test_closure.py` | Integrity is not proof of live closure; independent anchor retention is required. |
| Loopback and browser boundary | Broker Host/Origin/body/worker checks; optional console mutation session | `tests/test_runtime.py`, `tests/test_console.py`, `tests/test_console_controls.py` | Default view is read-only. Explicit control mode uses separate short session, CSRF, exact Origin/Host, snapshot sequence compare-and-revoke, and Broker API. Same-UID is not isolated. |
| Config and credential handling | explicit fixture roots, private files, conflict hashes | `tests/test_connect.py`, `test_mcp_config.py`, `test_connect_mcp_e2e.py` | Fixture scope only; concurrent non-cooperating writers remain a race. |
| Resource limits / state integrity | bounded request threads/body, SQLite schema readiness | `tests/test_runtime.py`, `test_queue.py`, `test_doctor.py` | Tested limits remain in place. No claim against host-level resource exhaustion. |

## Control Center boundary

The new snapshot is fetched through the operator-authenticated
`runtime.py:172–174` endpoint and `store.py:1529–1604` query. It includes bounded
grant, route, operation, dispatch, receipt and event metadata; it omits request payloads and tokens.
The browser never receives the Broker operator token. A one-time code establishes a five-minute
HttpOnly/SameSite cookie and is consumed after first successful exchange. Reload revalidates the
HttpOnly cookie without exposing it to page script. Login requires exact loopback Host and same-origin POST; there is no CORS,
mutation route, revocation button, external asset, or telemetry. Dynamic values are written via
`textContent`. Tests cover unauthenticated snapshot denial, agent-token denial, cross-origin login
rejection, one-time-code replay rejection, revoked grant display and token/payload absence.

The loopback console is still not safe for hostile same-user code. The one-time code appears in the
console process terminal; keep that terminal private. Do not forward the port through a tunnel or
proxy. Mutation remains opt-in and depends on local operator-session secrecy; it is not a remotely
exposed control plane.

## Unresolved limitations

- Independent external security review remains unperformed.
- No real Codex MCP Tool Call was executed; only isolated Codex configuration smoke was run.
- Generic MCP and non-cooperating remote effects can complete after revocation; receipts stay
  UNKNOWN without a tested terminal fencing contract.
- No direct shell, Python, arbitrary network, hosted tool, same-UID, OS sandbox, or distributed
  boundary is provided.
- Existing upstream MCP TOCTOU and framework-specific untested paths remain outside the verified
  surface.

## 2026-12-13 follow-up evidence

- The isolated `@modelcontextprotocol/server-filesystem@2026.1.14` process was called through the
  official MCP SDK Client, GrantFence Proxy, and Broker. The temporary file oracle observed a real
  write before revocation, no file after revocation, and a successful write under an independent
  grant. The affected dispatch receipt remained `UNKNOWN` because this generic route has no trusted
  remote terminal evidence contract.
- The experimental local fencing reference uses a separate SQLite sink and loopback process. It is
  not integrated into Broker receipt verification and must not be described as production remote
  closure.
- npm audit for this temporary upstream package resolved two moderate findings in `glob` and
  `minimatch`; the package is not a GrantFence runtime dependency and no forced major-version
  override was used. The GrantFence frontend npm audit reported zero findings. See the dated run
  evidence under `artifacts/2026-12-13-realworld-remote-fencing/evidence/`.
