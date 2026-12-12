# Compatibility and tested scope

| Profile | Pinned integration | Tested path | Status / exclusions |
|---|---|---|---|
| Core | Python 3.12.14; SQLite; uv-managed environment | Local Broker, CLI, transactional sink and demo | Scoped local profile; same-UID bypass is outside scope |
| MCP | Official Python SDK 2.2.0 | Official client → GrantFence stdio proxy → Broker → local SDK server and independent fixture sink | Tested stdio subset; dispatch control does not prove external closure |
| LangChain | 1.6.0 | Public `create_agent`, middleware and selected actual MCP bridge | Selected local paths; not all framework tools or hosted paths |
| LangGraph | 1.3.2 | `StateGraph`, `ToolNode`, checkpoint/resume and replay cases | Selected local paths; arbitrary/persistent checkpoint backends not certified |
| OpenAI Agents SDK | 0.27.0 | `Runner`, `FunctionTool`, deterministic `ScriptedModel` | Offline selected paths; hosted tools and native handoffs excluded |
| Connect/Doctor | `tomlkit` 0.15.3; Codex CLI 0.175.0 for isolated registration fixture | Fixture-root config plan/apply/disconnect, generated stdio config, read-only Doctor | Real Codex/Claude Code/Cursor tool invocation: NOT_TESTED |

Test counts and evidence snapshots are dated. Current milestone status is in [status.md](status.md).
These rows describe tested profiles, not universal compatibility guarantees. A local fixture is not
an actual user Agent installation. Full M4/M5/M6 remain PARTIAL in the current project status.
