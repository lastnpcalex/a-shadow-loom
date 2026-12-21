# workspace: agent map

Workspace preservation, Canvas, characters and agent instructions. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [workspace_browser.py](workspace_browser.py) | Read-only, bounded workspace inventory and exact-root Git summaries. |
| [workspace_fingerprint.py](workspace_fingerprint.py) | File identity/change metadata for cache reuse; Windows change-time and open-writer checks; failure forces rereads |
| [workspace_integrity.py](workspace_integrity.py) | Shared structured-write preimages, one-time replacement review, stale-approval checks; limits in `WORKSPACE_INTEGRITY.md` |
| [workspace_safety.py](workspace_safety.py) | Incremental external recovery blobs, immutable before/after manifests, and per-turn change reports |
| [recovery_retention.py](recovery_retention.py) | Recovery-store budgets: newest-N/byte cap for turn snapshots, separate age/byte budget for write journals and pre-delete captures, reference-counted blob collection |
| [predelete_capture.py](predelete_capture.py) | Copies what a recognised destructive shell command would remove (including ignored files and `.git`) before it runs; over-budget or unbounded targets become `NOT BACKED UP` review reasons |
| [turn_preparation.py](turn_preparation.py) | Per-turn recovery (opt-in via `turn_start_snapshot`, off by default)/Canvas deadlines, capture cancellation signals and final reports; finalization defers cancellation until worker exit; caller owns admission, run events and leases |
| [canvas_links.py](canvas_links.py) | Canvas sharing uses this device's verified Tailscale DNS identity. |
| [canvas_slug.py](canvas_slug.py) | Human-readable slug generator for canvas URLs (adjective-noun-suffix pattern) |
| [canvas_workspace.py](canvas_workspace.py) | Harness-neutral Canvas bootstrap, concise launch notices, safe root resolution, bounded metadata revisions |
| [chat_presentations.py](chat_presentations.py) | Explicit chat snapshots and live workspace file references, shared by harnesses. |
| [file_push.py](file_push.py) | Workspace-to-external file push airlock: path validation, persistent grant matching, overwrite recovery backup, and atomic OneDrive-safe copy. |
| [character_loader.py](character_loader.py) | Parse/save character, persona, and lore .md files with YAML frontmatter |
| [skill_scanner.py](skill_scanner.py) | Scan Claude Code skills, built-in commands, user skills for slash-command autocomplete |
| [loom_agent_prompt.py](loom_agent_prompt.py) | Shared Loom agent contract loader; `prepend_loom_agent_context()`, prompt merging |


Validation: `C:\Python314\python.exe tools/check.py test --suite permissions --suite interface`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
