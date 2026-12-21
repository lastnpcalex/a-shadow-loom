# Pushing files outside the workspace

Use `loom-agent-control.push_files` and `loom-agent-control.list_push_destinations`
when the user asks you to export or copy workspace files to an external folder
such as OneDrive.

This airlock works across every Loom harness (Codex, Claude Code, Antigravity,
and Goose) and in Named Looms without weakening general workspace isolation or
widening sandbox writable roots: Loom's backend validates and performs the copy
itself.

## Calling the tools

- `list_push_destinations()` lists destination folders already saved for the
  current workspace (with optional labels) and reports whether this workspace
  has elevated maintenance access.
- `push_files(destination_dir=..., sources=[...])` copies workspace files into
  `destination_dir`, preserving their filenames (use this for single or batch
  pushes).
- `push_files(items=[{"source": ..., "destination": ...}])` supports explicit
  per-file destination file or directory paths.

## Approvals and persistent grants

- Destinations covered by a saved workspace push grant (including subfolders
  and overwrites) run immediately; Loom retains a pre-overwrite recovery copy
  outside the workspace. Loom refuses to overwrite existing files larger than
  64 MiB because they exceed the recovery backup limit.
- Unapproved external destinations show an interactive **File Push Request**
  card (`Allow once`, `Allow always`, `Deny`). **Full Trust \*** never bypasses
  an unapproved push destination.
- `Allow always` persists the selected destination folder (and subfolders) in
  this workspace's database across restarts and future conversations. `Deny` is
  always a one-off refusal; do not retry the identical push immediately after a
  user denial without changing the request or asking the user.
- Non-sensitive child agents may call `push_files` for sources inside their
  declared read scope (`access.read`); sensitive children (`access.sensitive=true`)
  are refused because their outputs require a human-released handoff.

## Elevated maintenance access

- Elevated maintenance access applies only to Main Loom workspaces at or inside
  the Loom checkout (`CODE_ROOT`), including Main `ExoHome` when located there.
  `push_files` may target named Loom workspaces or storage folders with explicit
  warning badges and extra live-DB warnings. The same `Allow once` / `Allow always`
  / `Deny` review applies.
- Named Looms (such as Work Loom) and Main Loom workspaces outside `CODE_ROOT`
  cannot push into `CODE_ROOT`, their own `data_root`, or another Loom instance.
