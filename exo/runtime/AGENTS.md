# runtime: agent map

Run ownership, event routing, child supervision and image jobs. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [agent_access.py](agent_access.py) | Child access declarations and disclosure projections. |
| [application_lifespan.py](application_lifespan.py) | Main's startup reconciliation and shutdown order (admission barrier, scheduler stop, supervisor stop, drains, database close last); `server.py` supplies a `LifespanDeps` bundle |
| [application_state.py](application_state.py) | Single owner of Main's auxiliary tasks/shutdown flag, launch admission lock, child supervisor, child control locks and uvicorn handle; legacy `server._name` attributes are descriptor aliases |
| [agent_events.py](agent_events.py) | Bounded child-output persistence/delivery batches; control flushes and cancellation drain |
| [child_launch.py](child_launch.py) | Child-agent target resolution, inheritance context, event publication, teardown and launch orchestration; collaborators injected from `server.py` |
| [model_config_helpers.py](model_config_helpers.py) | `ModelCacheState` (Main's served local/vision/all-engine lists and refresh lock), cache refresh, `models_config.json` persistence, OpenRouter projection, CC visibility and canonical picker catalog builders |
| [model_discovery.py](model_discovery.py) | Canonical picker catalog and its only writer: ticketed per-provider refresh (later-started wins), complete/cached/failed/skipped outcomes, served projection |
| [model_routing.py](model_routing.py) | Selector-to-harness routing, Dream shim launch, operator profile lockdown and per-turn model attestation; collaborators injected by `server.py` through keyword-only overrides |
| [agent_supervisor.py](agent_supervisor.py) | Durable Loom-owned child runs and event history, separate from the conversation message tree |
| [agent_tool_guard.py](agent_tool_guard.py) | Bound repeated failed requests from normalized child tool events. |
| [background_tasks.py](background_tasks.py) | Application-owned auxiliary tasks/schedulers and cancellation-safe draining. |
| [cron.py](cron.py) | Existing interval-script validation, injected cwd-backed repository and process/overlap lifetime. |
| [coordination.py](coordination.py) | Lean-conformant pure completion/teardown/queue decisions; `static/coordination.js` mirrors landed-view ordering |
| [event_router.py](event_router.py) | Typed WebSocket event envelopes and exact run subscriptions; generated content never falls back to conversation broadcast |
| [failure_text.py](failure_text.py) | Shared human-readable failure descriptions for provider transport errors. |
| [generation_dispatch.py](generation_dispatch.py) | Turn admission and durable queue dispatch: lane lease before task, queue advance only after an acknowledged provider exit; Main owns the counter, locks and registries and passes them in per call |
| [generation_state.py](generation_state.py) | Single owner of Main's generation tasks, provider processes, sockets, event router/sequencer, snapshots, permission registries, generation counter and queue-dispatch lock; legacy `server._name` attributes are descriptor aliases so replacement reaches the live state |
| [generation_timing.py](generation_timing.py) | Monotonic run timings with bounded identifiers, independent spans and non-fatal sinks. |
| [subagent_usage.py](subagent_usage.py) | Cached, credential-free provider quota and OpenRouter budget attached to `list_subagent_models`; never starts a model turn. |
| [notification_permissions.py](notification_permissions.py) | Explicit authenticated human review and decisions from the notification bell; registry and answer path injected by `server.py`. |
| [process_reconcile.py](process_reconcile.py) | Startup/shutdown reconciliation extracted from `server.py`: PID liveness with optional identity binding, orphan generation reaping, stale-draft repair, pending-permission reload, llama probe and shutdown drain. Collaborators are keyword-only injection points; `application_lifespan.py` orders the calls. |
| [media_service.py](media_service.py), [media_state.py](media_state.py), [media_files.py](media_files.py) | Authenticated durable media service, supervised workers, transitions and bounded artifact verification |
| [image_generation.py](image_generation.py) | AGY image-job request validation, native-tool evidence, bounded raster verification; exposed by `mcp_loom_agents.py` |
| [state_aliases.py](state_aliases.py) | Installs legacy module attributes as data descriptors over a state owner so `monkeypatch.setattr(server, name, ...)` reaches the live field; refuses shadowing globals and double aliases |
| [swarm_manager.py](swarm_manager.py) | Workspace-scoped Mycelial Swarm manager (`swarms`, `swarm_members`, `swarm_channels`, `swarm_posts`), Pareto + live quota model selector, `SWARM_DIR/view.json` synthesis, and child-run wakeup dispatch |
| [swarm_land.py](swarm_land.py) | Swarm fan-in: snapshots `share`/`branch` worker workspaces, merges them into an isolated integration worktree from the recorded base, attributes conflicts, runs and bisects the gate, optional fast-forward, and the unlanded-work cleanup guard |
| [turn_lifecycle.py](turn_lifecycle.py) | Serial-lane occupancy, Stop/cancel/interrupt resolution, queue-target resolution, lease-bound draft creation and deferred provider-exit teardown extracted from `server.py`; registries, sockets and the permission resolver are keyword-only injection points |
| [windows_shutdown.py](windows_shutdown.py) | Best-effort Windows `SetConsoleCtrlHandler` guard for `CTRL_CLOSE_EVENT`, `CTRL_LOGOFF_EVENT`, and `CTRL_SHUTDOWN_EVENT` around Uvicorn `server.run()` |

Preserve exact run identity and distinguish terminal outcome from provider exit.
Modeled lifecycle changes require coordination/agent_access proofs and isolated preflights.

Validation: `C:\Python314\python.exe tools/check.py test --suite lifecycle`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
