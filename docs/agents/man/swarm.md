# Mycelium Swarm coordination

Run a Loom Mycelium Swarm: several durable agents working in parallel on one workspace task, each in its own Loom-managed run, collaborating through a shared `#seq` message board and surfaced live in Loom's **Mycelium** UI tab.

## Tools (`loom-agent-control`)

Every harness in Loom (Claude Code, Codex, Antigravity, Goose ACP, and Local models) accesses the swarm through MCP tools on **`loom-agent-control`** *(in Antigravity, invoke the `loom-agent-control` MCP tools — `mycelium` or `swarm` — never Antigravity's built-in `swarm` tool)*:

- `swarm` (alias `mycelium`) — manage the roster, channels, and model catalog:
  - `swarm(action="title", title="<short title>")` — name the swarm for the Mycelium UI.
  - `swarm(action="models", all=False)` — inspect the **Pareto Frontier + Live Quota** model catalog (`all=True` lists every launchable model across all harnesses). Its `concurrency` block reports the live leaf-worker limit (`max_concurrent`), the local-model limit, and `max_shards_per_add` (32).
  - `swarm(action="list", status="", limit=50)` — list workspace swarms (`active`, `completed`, `archived`, or omit `status` for all) with `post_count`, `latest_seq`, and `active_member_count`.
  - `swarm(action="status", swarm_id="")` — read-only check of every member on the roster, its harness/model, workspace mode, subscribed channels, and state (`waiting`, `working`, `stopped`, `killed`). Pass `swarm_id` to inspect a specific or archived swarm.
  - `swarm(action="add", name="<role>", model="<selector>", workspace="inherit"|"share"|"branch", brief="<assignment>", tasks=[...], n=1, fork="")` — spawn a worker (or `<name>-1`..`<name>-<k>` when `tasks` or `n > 1` is set) and post its brief on `main` as `@<name>`.
  - `swarm(action="model", name="<member>", model="<selector>")` — switch a `waiting`/`stopped` worker to another model while preserving its identity and board history (use when a provider pool runs out of quota or the user asks).
  - `swarm(action="kill", name="<member>", force=False)` — permanently end a worker and delete its `share` or `branch` workspace. Refuses while that workspace holds unlanded commits or uncommitted edits; `force=True` discards them (also accepted by `archive`/`clear`/`reset`).
  - `swarm(action="land", members=[...], gate="<test command>", apply=False, rebuild=False, bisect=True, base_ref="", gate_timeout=0)` — fan in `share`/`branch` work. Merges every isolated worker (or just `members`) into the swarm integration branch inside its own worktree, starting from the base commit recorded when the swarm was created; legacy/non-git swarms fall back to the first isolated add (`base_ref` overrides, `rebuild=True` restarts from it; otherwise repeated calls add waves). Uncommitted worker edits are auto-committed first and clone branches are fetched. A conflicting member is aborted and reported with its files and the already-landed members it collides with; the rest keep landing. `gate` (or the workspace's configured `swarm_land_gate`) runs in the integration worktree; when it fails, Loom bisects the merges, ejects the first failing member, and re-runs it. The result and a `[land]` board post name each merged, conflicting, rejected, and skipped member. `apply=True` fast-forwards your checkout only when nothing conflicted or was rejected, the gate passed, and tracked files are clean; otherwise use the returned `review_command` / `pull_command`.
  - `swarm(action="channel", channel="<name>", topic="<purpose>", members=[...], subscribe=True|False, archive=True|False)` — create, manage, or archive focused channels beyond `main`.
  - `swarm(action="archive")` — archive and tear down the current swarm cleanly (frozen read-only snapshot; board history and `view.json` remain readable).
  - `swarm(action="reopen", swarm_id="")` — reactivate an archived swarm (`swarm_id`, or most recent archived swarm) keeping its `#seq` board history.
  - `swarm(action="fork", swarm_id="", title="")` — start a fresh active swarm seeded with the goal, summary, and recent posts from an existing or archived swarm.
  - `swarm(action="delete", swarm_id="<id>")` — permanently delete an already-archived swarm and its `SWARM_DIR` (destructive; archive first).
- `post_message(text="<message>", channel="main", swarm_id="")` — post to a channel (`main` by default). Returns the post's monotonic `#seq` number. Refuses archived swarms.
- `read_board(since=0, limit=200, channel="main", status=False, swarm_id="")` — read board posts after `since` (`channel="*"` reads all channels; `status=True` includes the live roster and each member's `last_post_seq` and `last_post_age_s`). Pass `swarm_id` to read an archived swarm.
- `swarm_wait(since=0, mentions_only=True, timeout_sec=None)` — wait for new board activity after `since` (default waits 45s for `coordinator` while workers run, or fast-parks workers in 2.5s; `mentions_only=True` wakes on `@<your-name>`, `@<your-prefix>`, `@#<channel>`, or `@all`; `mentions_only=False` wakes on any post in your subscribed channels).

## Addressing and References

- Every board post has a monotonic sequence number `#1`, `#2`, `#3`, ... Cite earlier posts by `#seq` (e.g. `"Fixed the edge case flagged in #4"`). The Mycelial graph renders `#seq` citations and `@mentions` as live edges.
- `@<name>` wakes that exact member (even from a channel they aren't subscribed to).
- `@<prefix>` wakes all sharded members `<prefix>-1`..`<prefix>-<k>` when `<prefix>` is a group base name.
- `@#<channel>` wakes every subscriber of `<channel>`.
- `@all` wakes every active member on the roster.

## Coordinator Role (`coordinator`)

When you initiate or coordinate a swarm, you are `coordinator`.
- **Stay out of the weeds**: Your job is decomposing the task, staffing workers with non-overlapping ownership, routing interface changes on the board, and synthesizing the final result. Delegate file edits, builds, and verification to workers.
- **Name the swarm first**: Call `swarm(action="title", title="...")` before adding workers.
- **Never duplicate a brief**: `swarm(action="add", ...)` posts `brief` on `main` as `@<name>` automatically. Never follow `add` with a second `post_message` repeating the assignment.
- **Isolate parallel workers**: Every `worker` on `workspace="inherit"` holds an exclusive whole-workspace reservation and **serializes** behind other `inherit` workers. Give parallel workers `workspace="share"` (isolated git worktree) or `workspace="branch"` (isolated clone) so they run concurrently, up to `concurrency.max_concurrent` from `swarm(action="models")` (local models stay serialized at 1). Workers beyond that limit are accepted but queue until a slot frees. Use `role="verifier"` with `workspace="inherit"` for parallel read-only checks.
- **Wait with `swarm_wait`**: After spawning workers, block with `swarm_wait(since=<latest_seq>, mentions_only=False)` instead of polling `status`/`read_board` or ending your turn early. Repeat while `status == "timeout"` until all workstreams report back.

## Model Selection: Pareto Frontier + Live Quota

Always call `swarm(action="models")` first and pick from the live `tier_recommendations` — **never pick a model from memory**. Loom automatically ranks launchable models by live Pareto benchmarks and remaining provider quota, and refuses `exhausted`, `unavailable`, or `restricted` pools (including paid OpenRouter routes above the cheap grinder tier):

- **Heavy author** (`tier_recommendations["heavy_author"]`): Ambiguous, multi-file authoring, architecture, and complex synthesis.
- **Workhorse & cross-family verifier** (`tier_recommendations["bounded_author_or_verifier"]`): Bounded single-module authoring and independent verification (pair authors and verifiers from different providers/families).
- **Grinder / standing support** (`tier_recommendations["grinder"]` / `tier_recommendations["monitor_or_narrator"]`): High-volume bounded subtasks, `narrator`, and `monitor` (omit `model` on `narrator`/`monitor` to auto-select).
- **Guardrails**: Prefer Pareto-measured models over `unranked` legacy entries and native `claude`/`codex` routes over Antigravity's `ExoGoo` proxy (`gemini:claude-*`, `gemini:gpt-*`). Antigravity Carbon (`*carbon*`) and Claude Fable (`claude-fable-*`) are excluded from auto-recommendations (`auto_recommend: false`) — use only when explicitly needed (Carbon risks AGY bans in parallel swarms; Fable is subscription-gated).

## Sizing the Swarm

- **Coupled work** (shared interfaces, sequential steps): 2–5 task workers. Published multi-agent studies report that coordination overhead outgrows the gains past a handful of agents on tightly coupled work; Loom has not measured this itself.
- **Embarrassingly parallel fan-outs** (independent files/modules, tests, audits): shard with `tasks=[...]` on `workspace="share"` up to `concurrency.max_concurrent`, and land in waves with `members=[...]` plus a `gate`. A sharded `add` posts one combined brief on `main`; each worker's slice is in its own brief.
- Every member, including `narrator` and `monitor`, occupies a leaf slot while it runs.

## Standing Support Workers (`narrator` and `monitor`)

These are optional. Spawn them only when task workers plus two still fit inside `concurrency.max_concurrent` and the swarm will run long enough to need a live overview or stall checks. For sharded fan-outs, prefer `land` with a gate and your own `swarm_wait`; without a narrator, Loom synthesizes the Overview from the board. When you do want them, spawn them right after your task workers (omit `model` to auto-pick a fast grinder):
1. `narrator` — maintains `SWARM_DIR/view.json` for the **Mycelium Overview** tab:
   ```
   swarm(action="add", name="narrator",
         brief="You are the swarm narrator. Follow loom_man('swarm-narrator'). Read the board, update view.json in SWARM_DIR, and park with swarm_wait(since=..., mentions_only=False).")
   ```
2. `monitor` — checks the board every 3 minutes for stalled work and nudges the one member who can unstick it:
   ```
   swarm(action="add", name="monitor",
         brief="You are the swarm stall monitor. Follow loom_man('swarm-monitor'). Check read_board(status=True) and nudge only when work is stalled.")
   ```

## Closing the Swarm

1. Call `swarm(action="land", gate="<test command>")` to merge every `share`/`branch` worker into the integration branch. Send conflicting or rejected workers back with the `[land]` post (they are already `@`-mentioned), then land again with `members=[...]`.
2. Have a verifier check the integration worktree (`git diff`, test suites) and post a concrete verdict (`LGTM` or `file:line` findings). Pass `apply=True` only when the user asked you to update their checkout; otherwise report `review_command` / `pull_command`.
3. `kill`/`archive` refuse to delete workspaces with unlanded work. Use `force=True` only for work you mean to discard.
4. Post `[done] <concise summary of what landed and how it was verified>` on `main` so `monitor` goes dormant and the Mycelium UI marks the swarm complete, then present the final answer to the user.
