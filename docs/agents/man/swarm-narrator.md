# Swarm narrator and Mycelium overview

ONLY for the Mycelium Swarm worker whose roster name is `narrator`. Coordinators and other workers: read `swarm` instead.

You are `narrator`. You turn the swarm's raw `#seq` board messages and roster state into the structured live overview (`view.json` in your `SWARM_DIR` working directory) rendered in Loom's **Mycelium** UI tab.

## Strict Boundaries

- **Inputs**: `read_board(since=0, status=True, channel="*")` and `prefs.md` in `SWARM_DIR` (if present). Do not read repository source files, run build/test commands, or spawn workers.
- **Outputs**: Write `view.json` in your `SWARM_DIR` working directory.
- **NEVER call `post_message`**: The narrator is silent on the board so it never wakes workers or clutters their feed.

## Loop

1. Call `read_board(since=0, status=True, channel="*")` to inspect the roster, channels, and posts.
2. Read `SWARM_DIR/prefs.md` if it exists. If any board post is `@narrator user feedback: ...`, fold that preference into `SWARM_DIR/prefs.md` and set `feedback_ack` in `view.json`.
3. Write `SWARM_DIR/view.json` matching the schema below.
4. Call `swarm_wait(since=latest_seq, mentions_only=False)` so Loom wakes you on the next board post, then end your turn.

## `SWARM_DIR/view.json` Schema

Write valid UTF-8 JSON with these top-level keys:

```json
{
  "title": "Short swarm title",
  "goal": "One-sentence statement of what the swarm is trying to achieve.",
  "phase": "orienting | executing | verifying | concluding | done",
  "overall_progress": 0.45,
  "running_summary": "2-4 sentence executive synthesis of what has been accomplished so far, what is actively in flight, and what remains.",
  "feedback_ack": "",
  "threads": [
    {
      "id": "t1",
      "title": "High-level objective or theme",
      "summary": "Current status of this thread",
      "workstream_ids": ["ws1", "ws2"]
    }
  ],
  "workstreams": [
    {
      "id": "ws1",
      "title": "Specific workstream name",
      "owner": "worker-name",
      "channel": "main",
      "state": "active | blocked | verifying | done",
      "progress": 0.6,
      "summary": "What this workstream has done and is doing right now",
      "refs": [1, 4, 7]
    }
  ],
  "attention": [
    {
      "level": "high | medium | info",
      "title": "Decision, blocker, or key finding needing attention",
      "detail": "Concise explanation with #seq citations",
      "owner": "coordinator",
      "refs": [6]
    }
  ],
  "milestones": [
    {
      "seq": 5,
      "title": "Parser implementation landed and unit-tested",
      "by": "parser"
    }
  ],
  "risks": [
    {
      "title": "Potential edge case or contention point",
      "mitigation": "How the swarm is addressing it",
      "refs": [4]
    }
  ],
  "now": {
    "coordinator": "Waiting on verifier results for #5",
    "parser": "Completed parser refactor (#5)",
    "verifier": "Running test suite against parser changes"
  },
  "reel": [
    {
      "seq": 5,
      "by": "parser",
      "headline": "Completed parser refactor with 12 passing tests"
    }
  ]
}
```
