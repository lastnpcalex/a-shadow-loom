# mcp: agent map

Stdio MCP entry points for workspace, children, search and state tools. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [mcp_loom_actions.py](mcp_loom_actions.py) | Deprecated stub; raises RuntimeError (replaced by mcp_loom_workspace) |
| [media_tools.py](media_tools.py) | Named media pins and durable job MCP tools over the authenticated HTTP service |
| [mcp_loom_agents.py](mcp_loom_agents.py) | MCP control surface for durable Loom child-agent runs. |
| [mcp_loom_file_edits.py](mcp_loom_file_edits.py) | Deprecated stub; raises RuntimeError (replaced by mcp_loom_workspace) |
| [mcp_loom_workspace.py](mcp_loom_workspace.py) | MCP workspace server; file edits, shell commands, approved/paged text reads via Loom HTTP |
| [mcp_image_tools.py](mcp_image_tools.py) | Narrow MCP image surface; local-vision `describe_image` for text-only harnesses such as agy |
| [mcp_search_space.py](mcp_search_space.py) | Locked Search Space facade; scoped natural-language search and excerpt retrieval only |
| [mcp_state_cards.py](mcp_state_cards.py) | MCP server for Backstage agent; state-card CRUD scoped to parent conversation |
| [mcp_web_tools.py](mcp_web_tools.py) | MCP stdio server; web_search (DuckDuckGo) + web_fetch (trafilatura) for local models |


Validation: `C:\Python314\python.exe tools/check.py test --suite permissions --suite search`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
