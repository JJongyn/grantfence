# Compatibility and tested scope

| Profile | Pinned integration | Tested path | Status / exclusions |
|---|---|---|---|
| Core | Python 3.12.14; SQLite; uv-managed environment | Local Broker, CLI, transactional sink and demo | Scoped local profile; same-UID bypass is outside scope |
| MCP | Official Python SDK 2.2.0 | Official client → GrantFence stdio proxy → Broker → local SDK server and independent fixture sink | Tested stdio subset; dispatch control does not prove external closure |
| LangChain | 1.6.0 | Public `create_agent`, middleware and selected actual MCP bridge | Selected local paths; not all framework tools or hosted paths |
| LangGraph | 1.3.2 | `StateGraph`, `ToolNode`, checkpoint/resume and replay cases | Selected local paths; arbitrary/persistent checkpoint backends not certified |
| OpenAI Agents SDK | 0.27.0 | `Runner`, `FunctionTool`, deterministic `ScriptedModel` | Offline selected paths; hosted tools and native handoffs excluded |
| Connect/Doctor | `tomlkit` 0.15.3; Codex CLI 0.175.0 for isolated registration fixture | Fixture-root config plan/apply/disconnect, generated stdio config, read-only Doctor | Real Codex/Claude Code/Cursor tool invocation: NOT_TESTED |
| Runtime isolation prototype | macOS 14.6 arm64 Seatbelt; previous Debian 13.8 ARM64 Lima guest with Bubblewrap 0.12.0 | Mac: two MCP clients through relay/Broker/sink. Debian: installed prior Wheel, UDS relay, Broker, independent sink, namespace/filesystem/network/env/lifecycle checks | Experimental and scoped; macOS utility deprecated; no cgroup ceilings, real framework Agent/Codex, VM escape or arbitrary upstream closure guarantee. Exact a2 Debian qualification: **NOT_RUN** |

Test counts and evidence snapshots are dated. Current milestone status is in [status.md](status.md).
These rows describe tested profiles, not universal compatibility guarantees. A local fixture is not
an actual user Agent installation. See the [local 0.0.1a2 qualification summary](qualification.md).
The exact Wheel was installed under all eight profiles; selected Core and MCP Wheel browser flows
were also exercised. Actual Codex-generated Tool Calls remain **NOT_RUN** for this candidate.
