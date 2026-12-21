# web: agent map

HTTP routers, authentication, named instances and browser settings. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [admin_backups.py](admin_backups.py) | Backups page owner: Backrest install/start/stop (exact PID + create time), settings and secrets, scheduled backups that skip folders with a running turn and free space below the storage cap |
| [admin_auth.py](admin_auth.py) | Password + Authy login for Admin, independent of Main's legacy pairing. |
| [admin_dashboard.py](admin_dashboard.py) | Dashboard meta, instance registry writes, port dots, index/assets and database list; registry reconciliation stays in the entry point. |
| [admin_auth_store.py](admin_auth_store.py) | Independent Admin credentials, replay protection and persistent browser sessions. |
| [admin_classroom.py](admin_classroom.py) | Fixed FacultyOps controller routes and per-Admin action serialization. |
| [admin_claude_auth.py](admin_claude_auth.py) | Claude OAuth tools, serialized nonblocking probes, and owned login/reader cleanup. |
| [admin_database.py](admin_database.py) | Existing database selection/config persistence and optional instance restart via injected dependencies. |
| [admin_diagnostics.py](admin_diagnostics.py) | Disk, CPU, RAM and GPU reports; resource paths remain rooted in the checkout. |
| [admin_dream.py](admin_dream.py) | Dream sidecar controls, model-memory sampling and owned idle watcher; Admin lifespan drains the watcher without stopping sidecars. |
| [admin_terminal.py](admin_terminal.py) | Existing socket terminal and ttyd controls, checkout certificates/logs and shared process tracking. |
| [admin_llama.py](admin_llama.py) | llama-server launch planning, model/config paths, status, model lists and lifecycle controls. |
| [admin_processes.py](admin_processes.py) | Exact PID/create-time discovery, instance lifecycle locks/actions and Admin restart state/helper; launches the root entry point. |
| [admin_sidecar_process.py](admin_sidecar_process.py) | Shared windowless sidecar launcher with checkout logs and scoped parent log handles. |
| [admin_settings.py](admin_settings.py) | Admin visual profile, machine tuning and OpenRouter relays; Main lookup and instance transports injected per request. |
| [admin_usage.py](admin_usage.py) | Admin usage/quota relays with injected Main lookup and existing HTTP transports. |
| [appearance_settings.py](appearance_settings.py) | Per-Loom appearance record under the instance state root, including an optional Exoloom `sceneProfile`; Main GET/PUT `/api/appearance`, with browser-local migration. |
| [bookmark_state_routes.py](bookmark_state_routes.py) | Main bookmarks, agent notification dismissals, branch pins, state cards, state seeding and backstage conversation routes. |
| [canvas_routes.py](canvas_routes.py) | Main Canvas toggle/share/revision/static serving, SPA index, slug wrapper, health/server-status probes and Bluesky XRPC/token routes. |
| [conversation_tree_routes.py](conversation_tree_routes.py) | Main conversation list/create/update/delete, casual chats, Weave memory, tree/map, branch/thread/cursor, message, generation-queue, regenerate, stop, redescribe and fork routes; database, config and generation helpers injected as request-time callables. |
| [cron_routes.py](cron_routes.py) | Existing interval-job HTTP contract over injected cron service and conversation database. |
| [hook_item_routes.py](hook_item_routes.py) | Main permission-rule list/revoke, chat-item publication and download, and Claude Code permission hook routes; live permission/generation state and hook deps injected per request. |
| [loom_auth.py](loom_auth.py) | Loopback/Tailscale network gate, opt-in paired-browser cookie, machine relay secret (always required for admin approvals); agent-channel route allowlist lives in `server.py` |
| [loom_auth_store.py](loom_auth_store.py) | Persistent, individually revocable browser sessions and one-use recovery codes. |
| [loom_instances.py](loom_instances.py) | Named Loom instances owned by one Admin; never copies a live database. |
| [model_benchmarks.py](model_benchmarks.py) | Read-only proxy of the Pareto extension's leaderboard (AA score, traffic-weighted price, frontier status per model+effort) for picker ordering; the last good answer is persisted under the state root and served stale, so the extension is needed only to refresh. |
| [media_routes.py](media_routes.py) | Live-capability HTTP facade over the shared media service; ownership is server-derived |
| [model_picker_routes.py](model_picker_routes.py) | `/api/model-picker` read/save over Main's injected canonical catalog; 409 conflicts carry the winning record. |
| [resource_routes.py](resource_routes.py) | Main character/persona/lore CRUD and global character-state routes; existing file loaders and shared database retain storage ownership. |
| [router_support.py](router_support.py) | `endpoint_for`: the mounted endpoint behind a Main/Admin router, so the entry point keeps its original names without a second body. |
| [search_routes.py](search_routes.py) | Main conversation/message search, search-space workspace catalog/sessions/queries and capability-gated `/api/history/{tool}` routes. |
| [settings_model_routes.py](settings_model_routes.py) | Main local/all-engine model lists, models-config, config and visual settings, OpenRouter secrets/usage/models, CC catalog, Goose diagnostics and llama model routes; caches and model helpers injected from `server.py`. |
| [skill_module_routes.py](skill_module_routes.py) | Main skill discovery, CC hooks inspection, Codex launch diagnostics, module registry sync/toggle and custom user skills CRUD. |
| [supervision_agent_routes.py](supervision_agent_routes.py) | Main shutdown, generation status and kill, admin supervision and permission approvals, child-run spawn/list/control/resume, and debug stream state; process state and the agent supervisor injected through accessors. |
| [swarm_routes.py](swarm_routes.py) | Main `/api/swarms` workspace Mycelial Swarm discovery, Pareto + quota model recommendations, `/bundle` graph/board/narrator projections, and `action`/`post`/`read`/`wait` coordination routes. |
| [transfer_routes.py](transfer_routes.py) | Main conversation/character/persona/lore export-import and `/api/upload` routes. |
| [visual_settings.py](visual_settings.py) | Non-secret shared background preset; only authenticated Admin can write. |
| [workspace_extensions.py](workspace_extensions.py) | Main workspace-scoped extension listing and gentle lifecycle routes (start, stop, restart, update, dashboard, logs). |
| [workspace_routes.py](workspace_routes.py) | Read-only workspace directory browsing and file preview routes for Main. |
| [ws_chat.py](ws_chat.py) | The conversation socket's message loop: heartbeat, snapshot request, cancel/interrupt, run subscription, permission answer, compact and generate. Sockets, router, pending permissions and the launch routine are injected by Main |
| [ws_transport.py](ws_transport.py) | Conversation-socket envelope delivery, explicit run and cursor subscriptions, and live generation snapshots; sockets, sequencer, router, generation maps and database are injected by Main. |


Validation: `C:\Python314\python.exe tools/check.py test --suite storage --suite interface`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
