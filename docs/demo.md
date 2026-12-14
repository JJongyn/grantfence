# Flagship local demo

This is a sequence of real screenshots and observations from the installed 0.0.1a2 candidate
connected to the local Broker and cooperative reference sinks. Agent A and Agent B are deterministic
fixture clients, not LLM sessions. There is no external model call.

## 60–90 second walkthrough

| Time | Show | Explain |
|---|---|---|
| 0:00–0:10 | [Authority graph](assets/alpha-demo-authority.png) | Two independent root grants and one delegated grant. Scope and lineage are stored by the Broker. |
| 0:10–0:20 | [Blast-radius preview](assets/alpha-demo-blast-radius.png) | The selected grant is revoked. The preview distinguishes its descendants, unrelated active grants, and ambiguous work. It is a snapshot, not the revocation decision. |
| 0:20–0:35 | Broker and independent sink observations | Agent A's protected tool call succeeds before revocation. The local sink records the effect independently. |
| 0:35–0:48 | Post-revocation result | The recorded follow-up from A returned `403 / AUTHORITY_REVOKED`; its new reservation count stayed `2 → 2`. The UI message states that a revocation cutoff is not external cancellation. |
| 0:48–1:00 | Independent Agent B effect | B's separate grant remains active and its subsequent protected call is committed and independently observed. |
| 1:00–1:14 | [Scoped CLOSED and UNKNOWN receipts](assets/alpha-demo-closed.png) | The registered cooperative sink supplied terminal evidence for its contract. Generic MCP work without that contract remains `UNKNOWN`. |
| 1:14–1:25 | [Historical/current mismatch](assets/alpha-demo-history-current.png) | A later intentional sink rollback changes current state to `MISMATCH`. It does not rewrite the earlier receipt revisions. |
| 1:25–1:30 | Reproduction commands | Run the quickstart below; the MCP example needs package-index access to install the optional SDK. |

The post-revocation denial, reservation count, independent-grant result and sink evidence are from
the same recorded fixture run as the screenshots, documented in
[qualification](qualification.md). Do not splice separate runs together and present them as a
single trace. Receipt `CLOSED` is limited to the cooperative contract. Previously committed effects
are never described as undone.

## Reproduce

From a source checkout with Python 3.12 and `uv`:

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked grantfence demo --json
DEMO_OUT="/tmp/grantfence-mcp-demo-$(date +%Y%m%d-%H%M%S)"
examples/installed-mcp-demo.sh "$DEMO_OUT"
# Inspect the transcript and independent sink observations, then remove only this fixture output.
rm -rf "$DEMO_OUT"
```

The first demo is local and API-key-free. The MCP script builds and installs a new temporary Wheel
from the checkout and exercises local fixture tools. That temporary build is not the frozen,
qualified 0.0.1a2 artifact. It does not use Codex, another live Agent, an external model API, a user
MCP configuration, or production data. It records a JSON transcript and independent sink JSONL in a
new evidence directory; the script refuses to overwrite an existing directory.

## Screenshot provenance

The screenshots in this guide were captured from the application and recorded local fixture
sessions. The Authority, blast-radius, receipt and mismatch images are included in this repository
under `docs/assets/`. Raw browser traces, databases, and effect sink records remain local release
evidence and are not included in the public source tree.
