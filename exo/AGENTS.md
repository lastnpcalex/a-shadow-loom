# Backend: agent map

Implementation lives in ordinary Python packages. Import modules through their
`exo.<subsystem>` names; do not add root-level aliases or modify `sys.path` for
normal imports. [Root entry points](../AGENTS.md) remain stable.

| Package | Responsibility |
| --- | --- |
| [core/](core/AGENTS.md) | Configuration, database, model metadata and machine state |
| [web/](web/AGENTS.md) | HTTP routers, authentication, named instances and browser settings |
| [providers/](providers/AGENTS.md) | Native harness and model-server client adapters |
| [runtime/](runtime/AGENTS.md) | Run ownership, event routing, child supervision and image jobs |
| [generation/](generation/AGENTS.md) | Agent turn execution, turn-preparation prompts, compaction and fresh-context handoff |
| [context/](context/AGENTS.md) | Context budgets, native continuity, checkpoints and recovery |
| [permissions/](permissions/AGENTS.md) | Permission policy, normalization, rules and command recognition |
| [workspace/](workspace/AGENTS.md) | Workspace preservation, Canvas, characters and agent instructions |
| [backup/](backup/AGENTS.md) | Optional Backrest/restic whole-workspace backups managed by Admin |
| [roleplay/](roleplay/AGENTS.md) | Weave, OODA, roleplay prompts and local-model dispatch |
| [metrics/](metrics/AGENTS.md) | Read-only usage aggregation, charts and child accounting |
| [extensions/](extensions/AGENTS.md) | Generic extension manifests and verified process management |
| [mcp/](mcp/AGENTS.md) | Stdio MCP entry points for workspace, children, search and state tools |
| [validation/](validation/AGENTS.md) | Acceptance source identity and report publication |

`paths.py` defines the checkout root. Machine data and environment overrides
retain their existing locations. The four root Python files are launch/HTTP/hook
entry points; `server.py` and `admin_server.py` compose routes, including focused
routers under `exo.web`.

Read [development.md](../docs/development.md), choose suites with
`C:\Python314\python.exe tools/check.py list`, and follow the nearest map.
Cross-package imports must refer to the same module object; no compatibility
copies may be imported from ignored files left by a running development host.
