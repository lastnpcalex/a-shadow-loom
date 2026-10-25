# runtime: agent map

Run ownership, event routing, child supervision and image jobs. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [agent_access.py](agent_access.py) | Child access declarations and disclosure projections. |
| [agent_events.py](agent_events.py) | Bounded child-output persistence/delivery batches; control flushes and cancellation drain |
| [agent_supervisor.py](agent_supervisor.py) | Durable Loom-owned child runs and event history, separate from the conversation message tree |
| [agent_tool_guard.py](agent_tool_guard.py) | Bound repeated failed requests from normalized child tool events. |
| [coordination.py](coordination.py) | Lean-conformant pure completion/teardown/queue decisions; `static/coordination.js` mirrors landed-view ordering |
| [event_router.py](event_router.py) | Typed WebSocket event envelopes and exact run subscriptions; generated content never falls back to conversation broadcast |
| [failure_text.py](failure_text.py) | Shared human-readable failure descriptions for provider transport errors. |
| [notification_permissions.py](notification_permissions.py) | Explicit authenticated human review and decisions from the notification bell. |
| [image_generation.py](image_generation.py) | AGY image-job request validation, native-tool evidence, bounded raster verification; exposed by `mcp_loom_agents.py` |

Preserve exact run identity and distinguish terminal outcome from provider exit.
Modeled lifecycle changes require coordination/agent_access proofs and isolated preflights.

Validation: `C:\Python314\python.exe tools/check.py test --suite lifecycle`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
