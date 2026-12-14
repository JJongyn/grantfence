# Control Center

GrantFence ships a static React interface inside the Python package. Build tools are needed only to rebuild the source assets; installing and running the Python package does not require Node.js.

## Start the read-only view

1. Start the Broker using the private state directory you initialized:
   ```bash
   uv run --locked grantfence serve --state-dir ./.grantfence --port 8765
   ```
2. In another terminal, start the Control Center:
   ```bash
   uv run --locked grantfence console --state-dir ./.grantfence --endpoint http://127.0.0.1:8765
   ```
3. Open the printed `127.0.0.1` URL and enter the one-time code printed by the console.

The page fetches a bounded snapshot from the authenticated Broker. It does not receive the operator token. The browser session uses a short-lived HttpOnly cookie. Run the console as the same OS user as the Broker and keep it on loopback; do not expose it through a tunnel, reverse proxy, shared machine, or untrusted browser profile.

## Pages and source records

- **Overview:** counts and latest retained events from the Broker snapshot. Counts are not historical trend data.
- **Agents:** enrolled principals and grant counts. An operator may supply a display name and description when enrolling an identity through `POST /v1/operator/agents`; these are presentation metadata only. Existing stable principal IDs and grant authority remain unchanged. Older labels are carried forward from enrollment events during the schema upgrade. Names are displayed as text, never HTML.
- **Authority explorer:** parent/delegation relationships recorded by the Broker; independent roots remain separate. Search, status/scope filters, fit/zoom controls and descendant highlighting operate on the bounded snapshot. Truncated snapshots and missing/cyclic parents are flagged.
- **Operations:** bounded admission records, route identifiers, state and sequence numbers. Request payloads and credentials are not displayed.
- **Revocations:** recorded revoke requests, target epochs and cutoffs. A request is distinct from proof that an external job stopped. The impact preview summarizes descendants, independent grants, active queue work and dispatch reservations from one Broker snapshot. It displays the event sequence and observation time. Truncated data disables dashboard mutation. Between preview and mutation, the Broker performs an atomic sequence compare-and-revoke; a mismatch returns `STALE_SNAPSHOT` and requires a fresh preview.
- **Receipts & evidence:** immutable receipt versions and sanitized evidence metadata. `UNKNOWN` remains unresolved; the UI does not infer `CLOSED` from timeout, cancellation, process exit, or an ordinary tool response.
- **Incident replay:** retained Broker events ordered by sequence, with timestamps shown separately. Sequence gaps and truncated history are called out; missing events are never reconstructed.
- **Integrations:** registered tool routes, a read-only setup guide and a security coverage map. Actual client invocation states are separate from configured routes; Codex, Claude Code and Cursor remain `NOT_TESTED` here.
- **Settings & diagnostics:** local runtime/database facts and the supported control boundary.

Refresh retrieves a new snapshot. The theme, sidebar collapse, and refresh preference are local display preferences only.

## Optional dashboard revocation controls

The console remains read-only by default. To opt into the mutation flow, start it explicitly with:

```bash
uv run --locked grantfence console --state-dir ./.grantfence \
  --endpoint http://127.0.0.1:8765 --enable-revocation-controls
```

The console prints two separate one-time codes: one for the read session and a second mutation control code. First sign in with the read code, then unlock the separate control session with the control code in the Revocations page. Mutation uses a distinct HttpOnly, SameSite cookie, a short-lived in-memory CSRF token, strict loopback Host and same-origin checks, and the existing authenticated Broker revocation endpoint. The browser never receives the Broker operator token and never writes SQLite. The control code is one-use and the session expires after five minutes. The Broker records the operator revocation event.

The UI requires an explicit impact snapshot before showing Revoke. The Broker checks that snapshot sequence in the same transaction that changes the grant state. If the state changed, no new revocation is accepted and the operator must refresh and review again. A confirmed revocation means authority cutoff was committed; queued, reserved or dispatched external work can remain `UNKNOWN`. Use the CLI for recovery if the browser session expires.

## Demo Mode

The Demo button switches to a synthetic in-memory browser fixture labelled **DEMO MODE**. It does not write to the Broker, and synthetic records are not merged with live data. Use `grantfence demo` for the executable security demo and use Live Broker view for actual local state.

## Development and tests

From the `frontend/` directory:

```bash
npm ci
npm run build
npm run test:e2e
```

The E2E test starts a disposable Broker with its own SQLite fixture, authenticates using separate read and mutation codes, checks major pages at desktop, tablet and mobile widths, tests safe text rendering and Broker restart, captures a stale preview and verifies atomic rejection, then performs a real fixture revocation through the dashboard. It checks descendant reservation denial, an independent grant’s Effect Sink write, and an unresolved external receipt remaining `UNKNOWN`. Screenshots and fixture summaries are saved under `artifacts/`. Synthetic tokens are held only in a mode-0600 transient test runtime file and removed from the saved summary. The fixture may only terminate/restart its own Broker process. The test does not read or write user MCP configuration or use credentials.

The project includes selected locally validated runtime scopes, not comprehensive framework certification. See [Compatibility](compatibility.md) and the [threat model](threat-model.md).
