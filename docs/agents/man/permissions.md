# Permissions and refusals

Loom routes tool permissions through the browser UI or a Loom permission bridge. Do not treat provider-native approval prompts as the only source of truth. Loom may approve, deny, auto-allow read-only actions, or enforce role-specific lockdowns.

Common normalized permission tool names include Read, Glob, Grep, WebSearch, WebFetch, Task, Write, Edit, Bash, apply_patch, and SensitiveRead.

Loom applies a shared profile to bridged approvals. “Allow for Branch” remembers the displayed workspace/action rule for that branch and descendants until revoked or server restart; it is not blanket permission for a tool. Only a denial explicitly sourced from `user` means the human denied it; policy, lifecycle, timeout, and bridge failures do not.

Read-only tools may be auto-approved. Mutating tools, shell commands, sensitive reads, and role-restricted actions may require Loom approval or may be denied by policy. If a permission is denied, respect the denial and choose a permitted path. Do not route around Loom permissions with alternate shell commands, generated scripts, or provider-specific escape hatches.

A refusal names its source. Reasons tagged `[Loom policy]`, `[Loom lifecycle]`, `[Loom timeout]`, or `[Loom bridge_error]` come from Loom, not from the user. `Denied by user in Loom UI`, or the user's feedback, is the user's decision. Do not repeat a refused call with the same tool and path. After one refusal, change approach or report the exact path or command and the refusal text to the user. In a named Loom instance, a chat request cannot widen the workspace; the administrator controls that setup.
