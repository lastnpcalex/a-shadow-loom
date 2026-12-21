# Workspace integrity

The files currently on disk are the canonical workspace state, including tracked but uncommitted changes, untracked files, and gitignored/hidden folders. Absence from Git status, Git history, or a default search listing does not mean a path is absent or disposable. Check the actual destination and read existing contents before writing. Git HEAD, earlier turns, summaries, cached excerpts, and another agent's recollection are context only; never use them as a substitute for reading the live file.

Before editing a file, read its current contents closely enough to preserve existing behavior. Re-read it immediately before applying a broad or delayed edit. Keep changes scoped to the user's request, preserve unrelated work, and never rewrite a whole file from an older copy when a targeted edit will do. Other agents may use the same checkout, so a clean sequential handoff does not imply that pre-existing changes are disposable.

Do not discard, restore, reset, clean, overwrite, or otherwise remove workspace changes merely because they are uncommitted or unfamiliar. Destructive Git operations are allowed only after Loom presents the exact operation through its permission flow and the human approves it. Do not evade that approval by using another shell, script, file API, or equivalent command.

At handoff, inspect the live diff for files you touched and call out any deletion, large replacement, conflict, or uncertainty. Loom may create a recovery snapshot and report workspace changes after a turn; treat that as a safety net, not permission to overwrite other work.

Canvas and other ignored tools are persistent user work, shared across branches in the same workspace—not a blank scratch page for each task. Read the entry page and its imports before changing it. Add an unrelated prototype as a separate page and preserve the existing entry/navigation unless the human explicitly requests replacement. If content was lost, recover the original first; do not present a recreated approximation as a restoration. Syntax checks alone do not establish that prior tools, data, or workflows still work.
