# Handoff — independent audit of the refactored Loom

**Date:** 2026-11-04
**Branch:** `braid`
**Status:** not started as a tracked deliverable; the original attempt was interrupted.
**Author of this handoff:** Goose, after reconciling the branch.

This is a handoff for a separate audit. It is not a feature request and not a
claim that the listed questions are answered.

---

## Why this exists

The original request (conversation 161, message 35003, 2026-11-01) asked for
five Gemini 3.8 Flash High subagents to investigate the recently refactored
Loom: **bugs, attestation, actual behavior, and the actual code environments**.
That investigation was interrupted almost immediately by a socket-reconnection
emergency. The later branch work fixed concrete issues, but it never produced a
single audit report with evidence.

This handoff defines that report, what is already known, what not to repeat, and
where to start.

---

## What has already landed

Treat these as prior fixes to verify, not work to redo.

| Area | Commit(s) | What to verify |
|---|---|---|
| Workspace backups | `0b2ed8c`, `948d7d0`, `ec9f4f1` | Backrest is installed/running; last restic snapshot, folder coverage, restore drill |
| Turn-start snapshot | `4021ae4` | Pre-turn workspace walk is opt-in/off by default; structured-write preimages and pre-delete captures still run |
| Chat-item 403 | `8c29466`, `6389139` | Run capability outlives the task that mints it; one live attach succeeded |
| Model picker curation | `22510f4`, `93d6971`, `e2b4c48`, `b62379a` | Hidden models, ordered sections, labels, notes, default effort; compare-and-set revisions |
| Quota visibility | `6605440`, `ee5d436` | Temporary quota gray-out; 99.6% counts as spent |
| Model ordering | `03a35d2` | Artificial Analysis ordering/frontier marks |
| Token accounting | `2a30dbb` and preceding metrics commits | `machine-requests-v1`; panel/Fleet/daily reports share one record set |
| OpenRouter budgets | `d47c31b` | Admin values reach every Loom; hot reload |
| Compaction markers | `e884728` | Full producer coverage (Claude/Codex/Goose/local/Weave/OODA), child events, export/import |
| Subagent order + usage | `6a22568` | Admin order reaches every Loom; `list_subagent_models` returns guidance and cached quota |
| Usage fast path | `d3f74df` | Five-minute snapshot, live today/5h only, charts reuse cached records |
| Per-Loom appearance, quiet sockets | `db91696`, `80604af` | Shared appearance state; socket disconnects do not surface as application failures |

The running hosts **do not include** `e884728`, `6a22568`, `db91696`, `80604af`
or `d3f74df`. Main started at 11:08 and Admin at 11:01; those commits landed
after 11:32. A live behavioral audit needs a human-administered reload first.
Do not restart either host from the audit.

---

## Audit questions

### 1. Attestation and effective identity

The original request explicitly named attestation. Answer with code and runtime
evidence, not model consensus.

- Which adapters produce `model_attestation` from the **runtime** provider
  session, and which merely echo launch configuration?
- What does `verification_level` actually establish for each harness? Where is
  it set, and what test pins it?
- Can a child run with a different model or harness than the one requested?
  Check inheritance, `openrouter:` routing, Goose `auto`/`smart` modes, local
  fallback, and `dream-claude`.
- Are refused/unknown models rejected before side effects? Is the refusal
  message based on the live catalog?
- Does the UI distinguish **requested**, **configured**, and **attested**
  identity without inflating any of them?

### 2. Actual behavior under real use

- Run ownership, queue admission, cursor revision and reconnect: does one live
  run own a branch, and can a stale page move another? Re-test the 409 cursor
  case that was fixed earlier.
- Compaction: after reload, do Claude, Codex, Goose, local, Weave and OODA all
  produce one durable boundary in the right place? Do child boundaries stay in
  the Agents card? Does export/import preserve the chain without resuming the
  imported native session?
- Subagent list: after reload, does `list_subagent_models` return the saved
  order, `recommended`, `guidance`, and the usage block? Does an admin order
  reach Main and WorkLoom?
- Usage: after reload, is the panel readable in under ~2 seconds, is the live
  today card current, and is a year chart under the 30-second UI budget?
- Daily report: does the next report use `machine-requests-v1`? Are old reports
  still labelled “old accounting” and left unchanged?

### 3. Actual code environments

- Live Python is `C:\Python314\python.exe`. Bare `python` may lack dependencies.
- What code is actually served by the running Main/Admin, versus the checkout?
  Compare process start times with `git log`.
- Which `native` tests are opt-in and remain skipped? Do not treat skipped
  native checks as passing evidence.
- Do tests use isolated databases/state, or can a leaked task reach the live DB?
- Is the frontend script order and cache-busted asset version current for the
  panel being tested?

### 4. Turn-start latency

The existing handoff is
`docs/operations/2026-11-01-turn-start-latency-and-chat-item-403.md`. Read its
“dead ends” before forming a theory.

- Pre-turn workspace walking was removed/opted out in `4021ae4`, but the
  **end-to-end TTFT distribution has not been re-measured**.
- Measure conversation 161 and a 100k-file workspace after reload. Record
  `time_to_first_token_ms`, `generation_ms`, and a stage breakdown if one is
  added.
- Acceptance from the prior handoff: one log line names the dominant span, and
  that span is under 20% of TTFT after the fix.

### 5. Operational state, not just code

- Backrest: last restic snapshot, selected folders, storage cap, and a restore
  drill. A running process is not proof that backups are current.
- Codex prune: 2,736 rollout files (30.13 GB decimal) were moved to
  `~/.codex/sessions_pruned`, verified unreferenced and already tallied, then
  deleted on 2026-11-04. About 27.8 GiB were freed; the tally still reports the
  pruned dates. The manifest was retained at
  `tmp/codex-pruned-manifest-2026-11-04.jsonl`; restore is no longer possible.
- OpenRouter: the live list is three models (GLM 5.3 Flash, Kimi K3.1 Pro,
  DeepSeek V4.1 Flash 1017); GLM 5.2 and three other shipped models are hidden.
  Verify the picker and saved conversations, not just `model_overrides.json`.

---

## Method

1. **Evidence first.** Every finding needs a file/line, a command, a database
   query, or a live observation. “Several models agreed” is not evidence.
2. **Independent subagents.** Give each a separate question and a narrow path
   scope. A reader can inspect; only one writer may touch a target. Do not let
   five agents repeat the same task and call it independent verification.
3. **No host lifecycle actions.** Never stop, restart, kill or reconfigure
   Main/Admin. Use isolated fixtures. A reload is the human’s action through
   Admin.
4. **Level-4 exploratory pass.** For user-facing flows, drive the real running
   instance and report observations; do not just read the diff.
5. **One findings table.** For each item: severity, claim, evidence, whether it
   reproduces, confidence, existing test coverage, and a proposed fix. Separate
   “verified bug”, “unverified suspicion”, and “works as designed”.
6. **Do not blind-fix.** The prior chat-item 403 investigation lists dead ends;
   repeating them wastes the audit. Name the binding before changing the gate.

---

## Suggested first five steps

```text
1. git log -6 --format='%h %ad %s' --date=iso
   git status --short
   Get-CimInstance Win32_Process ... server.py / admin_server.py
2. Read AGENTS.md, docs/development.md, docs/agents/verification.md,
   docs/operations/2026-11-01-turn-start-latency-and-chat-item-403.md.
3. Inventory attestation: grep model_attestation, verification_level,
   requested_model, effective_model, model_provider in exo/ and tests/.
   List which harnesses provide runtime evidence and which are configured-only.
4. Run `C:\Python314\python.exe tools/check.py list`, then the focused suites
   for providers, lifecycle, continuity and interface. Record skips.
5. After the human reloads Main/Admin, re-measure:
   - /api/usage/activity latency and today’s live value
   - week/month/year chart latency
   - one compaction per harness
   - list_subagent_models output for an ordered harness
   - one TTFT sample from a 100k-file workspace
```

---

## Deliverable

Write `docs/operations/2026-11-XX-loom-refactor-audit.md` with:

- environment and live-process identity;
- the findings table;
- what was verified live versus only in fixtures;
- what remains unverified;
- a prioritized fix list with owners.

Do not change production behavior as part of the audit unless the human
explicitly approves a finding. If a fix is approved, add regression coverage and
update `tests/suites.toml`.

**Acceptance:** a reader can tell which claims are proven, which are inferred,
and which are still open; no finding rests only on model consensus; no live host
was restarted by the auditor.
