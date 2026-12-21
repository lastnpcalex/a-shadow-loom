# Handoff — turn-start latency, and the unresolved chat-item 403

**Date:** 2026-11-01 · **Branch:** `braid` @ `42f433d` · **Author of this record:** Goose (prior session)
**Status (2026-11-02):** B is resolved and verified from a live run; A's workspace-walk cost has been removed, but its end-to-end latency has not been re-measured. Read the "dead ends" section before revisiting either.

Two independent defects are live. A: turns take far too long to start. B: `attach_to_chat` /
`link_file` return `403` in at least one conversation, with no explanation the agent could report.
B is partly instrumented but not diagnosed. A is measured but not yet attributable.

---

## Host state you inherit

| | |
|---|---|
| Main | PID <redacted>, `server.py`, up since 09:50:40, listening 0.0.0.0:3000 |
| Admin | PID 61588, up since 09:50:40, :3002 |
| Code served | **pre-dates `6fc38ea`, `e2b4c48`, `42f433d`** — those commits are inert until the human restarts |
| Python | `C:\Python314\python.exe` (bare `python` may lack deps) |
| DB in use | `config.json` → `db_path` (`<db-dir>\loom.db`) |

**Do not restart, kill or reconfigure Main/Admin.** Activation is the human's call through Admin.
Every experiment below was designed to be run against the live hosts without mutating them.

---

## A. Turn start latency (primary concern)

### Measured

`messages.time_to_first_token_ms` for conversation 161 (this conversation — its project dir *is*
this checkout):

| message | t | TTFT |
|---|---|---|
| 34930 | 09:54:15 | 7.8 s |
| 34932 | 10:10:25 | 5.1 s |
| 34938 | 11:35:38 | **83.5 s** |
| 34944 | 11:58:41 | 7.0 s |
| 34953 | 12:22:37 | 7.0 s |
| 34958 | 12:31:23 | **68.8 s** ← the "took 67 s to start" complaint |
| 34960 | 12:39:42 | 7.4 s |

Last 20 turns with a recorded TTFT: **median 13.9 s**, 8 of 20 above 20 s
(`34958, 34938, 34921, 34912, 34910, 34898, 34896, 34894`).

So the 68 s is the tail of a distribution whose median is already ~14 s. Do not treat the outlier as
the whole bug: a fix that only explains 68 s and leaves a 14 s median will not satisfy the user.

### The one component measured concretely

The conversation's project dir holds **107,818 files**. Costs measured on this machine, now:

```
Path('.').rglob('*') + is_file()   9.80 s   107,818 entries
git ls-files                       0.04 s       888 entries
```

Caveat, state it honestly: that `rglob` does **not** apply Loom's real snapshot exclusions (`.git`,
`tmp/`, ignored trees), so 9.8 s is an **upper bound on one pass**, not the snapshot's exact cost.
The point stands that full enumeration of this workspace is O(10 s) per pass, and the launch path
makes several passes (walk → probe → read → hash) before the provider is even spawned.

The fast path is real and worth building: `git ls-files` is exact for tracked files at 0.04 s
(250×). Ignored-but-relevant files still need a bounded walk, or a cache keyed on `.git/index` mtime.

### The model-server leg is UNVERIFIED

Conv 161 runs `goose:llama:Qwen3.8-27B-…`, so `exo/providers/goose_client.py` takes the
`local_backend` path (≈ l.1014–1035): it constructs `LocalContextGuard` and calls
`context_guard.capacity(...)`, then `admit_rendered(...)`, both **before** the ACP process is
spawned. Those are two candidate stalls of exactly the right shape (a request queued behind another
generation on a single-slot llama-server would produce 20–80 s of dead time before first token).

I could not confirm it: `http://127.0.0.1:8080/{props,v1/models,health}` refuses connections
(instant `WinError 10061`, ~2 s), so `LLAMA_HOST`/the compat shim serving this model is elsewhere.
**Find where conv 161's model is actually served before you blame or exonerate it.** A refused
connection cannot produce 68 s, so the default-port endpoint is not it.

### Why this is not yet attributable

Nothing persists a stage breakdown. `messages` has only `generation_ms` and
`time_to_first_token_ms`; `generation_metadata` is empty on the rows inspected; there is no
timing/metric/perf table. So far everything above is inference from two timestamps.

**First task: add the spans.** Suggested stages to time and log per generation:
`snapshot_walk`, `snapshot_probe`, `snapshot_read`, `snapshot_hash`, `context_admit`,
`provider_launched`, `prompt_sent`, and a `prompt_released` marker at first token. One structured
line per turn is enough; it converts every future slow start into a number. This rides along free
on the restart the human already owes for B.

**Acceptance:** for a turn on a 100k-file workspace, one log line names which span dominates, and
the dominant span is <20 % of TTFT after the fix.

---

## B. Chat-item 403 (`attach_to_chat` / `link_file`)

**Resolved 2026-11-02.** `8c29466` keeps a run-bound capability alive for the
turn that mints it; revocation by the throwaway task that advanced the event
stream was the cause. Main restarted at 07:09 with that code. A live
`attach_to_chat` from conversation 161, run `gen:27`, returned 200 and stored
item `01c82f83-6048-4d04-9bfb-f03fa0a2ee84` for message 35143 with the
conversation's workspace. The `_goose_work_dir` fallback remains a latent
mismatch if a project directory disappears; it was not the observed failure.
The rest of this section is the historical investigation.

### Established facts

* The 403 is **Loom's own capability gate**, reproduced live from this machine:
  `POST https://127.0.0.1:3000/api/conversations/161/chat-items` with a bogus token returns
  `403 {"detail":"Chat publication requires this live run capability"}`.
* **The current Main writes no HTTP access lines at all.** That probe wrote **0 bytes** to
  `main_server.log`. The 123 `chat-items … 200` and 7 `… 400` lines in the 1.47 GB log belong to the
  *previous* process (pre-09:50 restart). Any future argument of the form "it isn't in the log
  therefore another server answered" is invalid on this host. (I made that exact mistake; see below.)
* Failing evidence, conv <id> `example-workspace` (`project_dir = G:\EXAMPLE-WORKSPACE`, goose mode,
  `parallel_agents_enabled=1`, **no `agent_runs` rows**, so top-level generations only):

  | msg | time | calls | result |
  |---|---|---|---|
  | 34950 | 12:20:05 | `attach_to_chat` ×2 | 403 |
  | 34951 | 12:22:26 | `attach_to_chat` ×2 | 403 |
  | 34954 | 12:23:35 | `attach_to_chat` ×2 | 403, then `link_file` → 403 |

  Same conversation, same day, **worked**: two items published on message 34937 (gen:4, ~11:35,
  workspace `G:\EXAMPLE-WORKSPACE`), and `retrieve_context` succeeded at 12:03 with the run's token.

* That last pair is the strongest signal in the whole investigation: **the capability was alive and
  usable for history seventeen minutes before it was refused for publication.** Publication is the
  only route that compares the token against a *live generation's* run id and that generation's
  workspace. So the refusal is a **binding mismatch, not a dead token** — this rules out the
  "stale token in a reused MCP process" theory I had been chasing.

### Gate order (matters for interpreting the status code)

`exo/web/hook_item_routes.py`, `_chat_presentation_owner` runs **before** the capability check:

* generation dead / no draft → **409** ("Generation is no longer active or has no draft")
* child run not running → 409; sensitive child → **403** ("Sensitive children require a
  human-released handoff")
* then the capability gate → **403** with one of four named bindings (after `6fc38ea`):
  missing/expired/revoked · another conversation · another run · **different workspace** ·
  another database.

Conv 219 has no child runs, so its 403 is the capability gate. The running host still emits the old
generic text, so we cannot retroactively say which of the four it was.

### Prime suspect (NOT yet proven — do not report it as the cause)

`exo/providers/goose_client.py` l.628–631:

```python
def _goose_work_dir(cwd: str | None) -> str:
    """ACP requires an absolute cwd in session/new and session/load."""
    candidate = cwd if cwd and os.path.isdir(cwd) else os.getcwd()
    return str(Path(candidate).resolve())
```

If the conversation's project dir is not a directory at launch, this **silently substitutes the Loom
server's own cwd**, and `_loom_mcp_servers(..., workspace_root=work_dir)` then issues a capability
bound to *that* path — while `_chat_presentation_owner` hands the route
`snapshot['project_dir']` (or the conversation's `project_dir`) as the workspace to compare against.
An agent sitting in the right folder, with the file right there, gets a 403 and no reason. That is
precisely the reported symptom.

I could not confirm it: the generation snapshot's `project_dir` is not persisted per turn, so the DB
cannot replay what the server compared against at 12:20. Treat as candidate #1, verify before fixing.

### How to close it (one line of output)

The tool now reports both halves (`42f433d`): the server's named binding plus
`[sent conv=… run=… workspace=…]`. After the human restarts Main, **ask for one attach attempt** in
conv 219. The refusal will name the binding. Then:

* `different workspace` → the `_goose_work_dir` fallback above; fix by never issuing a capability
  for a substituted cwd (fail loudly, or bind the capability to the workspace the server will
  compare).
* `another run` → compare `effective_parent_run_id` (`goose_client.py` l.986–992, 1120–1126) with the
  live generation key; a resumed session may be publishing under the wrong gen identity.
* `missing, expired or already-finished` → re-open the token-lifetime question
  (`search_space/scopes.py`: in-memory, `expires_at=inf` for task-owned, revoked via
  `owner.add_done_callback`, wiped by any Main restart).

### Second, smaller bug found on the way

`spawn_agent` in conv 161 returned `400 Bad Request` from `POST /api/conversations/161/agent-runs`
(message 34906). Unexamined. Probably shares the identity plumbing; check after B is closed.

---

## Dead ends — do not re-walk these

1. **"The agent's workspace differed from the conversation's project dir."** Wrong. The user
   corrected it: the agent was launched from that very folder, and `G:\EXAMPLE-WORKSPACE` is a real volume
   (`realpath` identity, not subst/junction). I lost credibility on this one; don't repeat it
   without new evidence.
2. **"No 403 in the access log, so another process/auth layer/proxy answered."** Invalid — the
   current Main logs no access lines at all. Proven by a reproducing 403 that wrote zero bytes.
3. **Proxy theory.** Dead: `ProxyEnable=0`, WinHTTP direct, no proxy env vars.
4. **"A stale token in a reused MCP stdio process."** Weakened to near-death: Goose spawns a fresh
   `goose acp` per turn and re-supplies `mcpServers` on `session/load`/`session/new`
   (`goose_client.py` l.1118–1156), *and* `retrieve_context` used a valid token 17 min before the
   failures.
5. **Blind-fixing the gate.** Don't. The four bindings are distinguishable now; guessing produces
   another round of instrumentation you'll have to walk back.

---

## Scratch tooling left behind (untracked, `tmp/ux-verify/`)

| script | what it does |
|---|---|
| `probe403.py` / `probe403b.py` | reproduce the 403 against live :3000; `b` also proves the server logs nothing |
| `diag403c.py` | dump tool-by-tool traffic of the failing turns from the DB |
| `scanlog403.py` | streaming scan of the 1.47 GB `main_server.log` (never load it whole) |
| `turn_timing.py` | TTFT / `generation_ms` per turn from the DB |
| `start_latency.py` | times llama endpoints and the workspace walk |

Useful SQL (`messages.content_blocks` holds tool results; the error text is **not** in `content`):

```sql
select id, created_at, role, generation_ms, time_to_first_token_ms
from messages where conversation_id = 161 and role = 'assistant' order by id desc limit 20;

select id, json_extract(value, '$.type') from messages, json_each(messages.content_blocks)
where messages.id = 34954;
```

---

## Constraints and conventions

* Never stop/restart/reconfigure Main or Admin; isolated fixtures only.
* `C:\Python314\python.exe tools/check.py audit|syntax|test --suite NAME` before handoff;
  `tests/suites.toml` owns suite names (there is no `chat` suite — use the file, e.g.
  `-m pytest tests/test_chat_presentations.py`).
* One focused local commit; stage only attributable hunks; no push, no history rewrite.
* Don't break: script load order in `static/`, theme/font vars, `config.json` (ignored),
  `model_catalog.json`, SQLite WAL, the `LOOM_*` env meanings.
* Recent relevant commits: `6fc38ea` (named refusal), `42f433d` (MCP reports the identity it sent),
  `e2b4c48` (picker labels/notes) — all three inert until restart.
