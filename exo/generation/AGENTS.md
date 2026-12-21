# generation: agent map

Agent turn execution and turn-preparation helpers. Read [the backend map](../AGENTS.md) and the relevant entries below before editing. Root [development checks](../../docs/development.md) and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [claude_turn.py](claude_turn.py) | Claude Code agent generation: provider session, streaming, tool and permission traffic, persistence and teardown. Draft lifecycle, fan-out, permission routing and the running-turn registry arrive as callbacks |
| [goose_turn.py](goose_turn.py) | Goose ACP turn: one agent session per generation with its own streaming and persistence. Lifecycle, fan-out, permission routing and the running-turn registry arrive as callbacks |
| [weave_turn.py](weave_turn.py) | Weave (local llama) single-pass generation, with character, lore and persona prompt assembly |
| [dream_turn.py](dream_turn.py) | Dream Engine one-shot completion: no agent loop, tools or session. Draft lifecycle, websocket fan-out and the running-turn registry arrive through `DreamTurnDeps` callbacks |
| [ooda_turn.py](ooda_turn.py) | OODA-enhanced Weave turn: one structured pass with repair fallback, reusing the roleplay prompt and OODA harness helpers. Server state arrives through `TurnDeps` callbacks |
| [compaction.py](compaction.py) | Claude `/compact` handoff, background summary patching of the marker, manual checkpoints and fresh-context preparation. Server-owned state (websocket fan-out, background tasks, generation snapshots, history renderer) arrives as keyword-only arguments; it never imports `server` |
| [turn_prompts.py](turn_prompts.py) | Pure turn-preparation helpers: error text, image path parsing, Claude Code result and failure notes, history replay prompts, Goose attachments and ACP permission feedback. Never imports `server` |

`server.py` keeps thin wrappers around `compaction.py` and `turn_prompts.py` names whose callers inject live state (`_handoff_payload_budget`, `_patch_marker_with_summary`, `_run_compact_handoff`, `_handle_compact`, `_prepare_agent_handoff`, `_recheck_completed_codex_boundary`). The wrappers read `server` globals at call time, so monkeypatching `server` names still takes effect. Keep their signatures stable when changing these modules.

Validation: list suites with `C:\Python314\python.exe tools/check.py list` and run those covering the touched behavior. Context replay and handoff are in `continuity`; turn lifecycle is in `lifecycle`. Run commands from the repository root. Tests use isolated state; never control the active Main/Admin processes.
