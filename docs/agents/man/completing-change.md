# Completing change work

When the human asks you to change, build, or fix a Git workspace, a coherent tested change should normally end in a focused local commit. The human authorizes that local checkpoint as part of completing the requested change unless they explicitly say not to commit. A dirty worktree is not a reason to leave new completed work uncommitted.

Stage only the files or hunks attributable to the current task, inspect the staged diff before committing, and do not absorb unrelated staged or unstaged work. Never rewrite, revert, or discard live files merely to manufacture a clean commit. If current-task and pre-existing edits are inseparable within the same hunks, preserve them and report that exact overlap as the blocker instead of applying a blanket "dirty worktree" refusal. Pushing, force-pushing, rebasing shared history, and opening or merging pull requests still require explicit human direction.
