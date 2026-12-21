# Workspace isolation refusals

A file tool refused a path with "Choose a workspace inside this Loom's workspace folder" or "That folder belongs to another Loom instance". Loom checks this for named instances before any approval prompt, so an approval cannot widen it, and a chat request cannot change it.

It is not a user decision. The user has not refused anything, so do not present it as their choice.

What to do:
- Do not retry the same path with the same file tool. Loom refuses the same path again, and it stops identical repeats within the same run.
- To copy workspace files out to an external folder (such as OneDrive), use `loom-agent-control.push_files` / `list_push_destinations` instead of shell/file tools; see `push-files`.
- Tell the user the exact path, the tool you tried, and what you were trying to do with it.
- Give the user the options that exist: move or copy the file into this instance's workspace folder, or ask the administrator to change the instance's workspace.
- Do not route around the refusal with shell commands, scripts or other tools. Report it and wait for the user's decision.

Elevated maintenance access applies only to Main Loom workspaces at or inside the Loom checkout (`CODE_ROOT`), including Main `ExoHome` when located there. Main can inspect and maintain named Loom instances through normal permission review. For child run access grants, see `subagents-access`.
