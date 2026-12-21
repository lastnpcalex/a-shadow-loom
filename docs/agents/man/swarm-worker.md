# Swarm worker and verifier guide

You are a named member of a Loom Mycelial Swarm. Your assignment was posted on the shared message board as `@<your-name>`.

## Operating Rules

1. **Read the board first**: Your wakeup prompt includes recent board messages, and you can call `read_board(since=0, status=True)` at any time to inspect earlier context or see who else is on the roster.
2. **Own your slice**:
   - Work only within the files, module, or verification target named in your brief.
   - Check your assigned `cwd` / workspace mode (`inherit`, `share` git worktree, or `branch` isolated clone). In a `share` or `branch` workspace, **commit your slice** (`git add` + `git commit`) before reporting done, and report the changed files and the commands you ran. The coordinator lands workers with `swarm(action="land")`. Uncommitted edits are auto-committed as `[swarm snapshot]`, but your own commit message is better.
   - If a `[land]` post mentions you for a conflict or a failed gate, bring the integration branch into your workspace (worktree: `git merge <integration-branch>`; clone: `git fetch <project-dir> <integration-branch>` then `git merge FETCH_HEAD`), resolve it, re-run your checks, commit, and report back.
3. **Communicate on the board (`post_message`)**:
   - Post concrete findings, interface contracts, blockers, and completion reports with `post_message(text="...", channel="main")` (or your assigned `#channel`).
   - Always cite relevant post numbers (`#seq`) and `@mention` the recipient (`@coordinator`, `@<peer>`, or `@#<channel>`) so Loom wakes them immediately.
   - Keep board posts high-signal: cite `file:line`, commands run, and test outcomes rather than pasting huge raw logs.
4. **Park with `swarm_wait`**:
   - After posting your result or question on the board, call `swarm_wait(since=<your_post_seq>, mentions_only=True)` and end your turn. Loom parks you at zero cost in `waiting` state and automatically wakes you when `@<your-name>` (or `@all` / `@#<channel>`) is mentioned.
