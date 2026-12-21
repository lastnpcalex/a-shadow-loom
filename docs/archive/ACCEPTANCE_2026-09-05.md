# EXO acceptance check — 2026-09-05

Application baseline: `20033b0f151a21353397ddd2add926f9ef98d12d`.
The initial check changed tests and this report only. The subsequent frontend
repair and its verification are recorded under **Follow-up repair** below.

## Initial verdict (before repair)

**Not fully green.** The live Codex Interrupt/queued-continuation case fails
reproducibly because a paused queue does not expose its Resume button.
The backend retains the native session and pauses the queue correctly, but the
browser's existing row still says `queued`. No queued successor is launched in
that failing case. Native fork after Interrupt is therefore **not verified by
this live run**, even though the stored session identity is retained.

## Results

| Layer | Result | Scope |
| --- | --- | --- |
| Broad offline suite | 639 passed, 1 skipped | Policy/grants, child outcomes and nesting, recovery budgets, snapshots, routing, API/database, isolated host lifecycle, provider protocol doubles |
| Additional adapter checks | 12 passed, 17 other checks deselected | Antigravity resume/replay, tool inputs, stalled-process handling, and Codex/Dream continuity fixtures |
| Chromium scenarios | 6 passed | Two-window queue/reconnect/stop/parallel control; loading/mobile UI; child-event replay and DOM preservation; model pickers including stale-host compatibility |
| Live Codex Cancel | Passed twice | User prompt retained, partial/native context discarded, queue paused until explicit Resume, fresh successor completes |
| Live Codex Interrupt | Failed twice | Session and paused state persist, but the queued row has no Resume button |

The OpenRouter upstream catalog check is opt-in and was skipped. NROL engine,
operator-role, and synthetic-replay tests were excluded. Non-NROL adapter tests
stored in `test_operator_parity.py` are run separately from operator-role tests.

Live model: `gpt-5.6-luna`, low effort. Cancel-successor first-output measurements
were 4,215 ms and 4,512 ms. The final successful case sampled the OS 203 times
and observed at most one live test-provider tree. Monitoring retains launcher
and observed descendant PID/create-time identities independently of Loom's run
registry. Sampling is not a mathematical proof that no shorter overlap occurred.

The existing live test had an obsolete expectation: it invoked Cancel and then
required native fork. It now checks Interrupt/fork and Cancel/rebuild separately,
captures failure diagnostics, disables optional NROL MCP injection in the test,
and keeps recovery copies in temporary test storage.

## Reproduced queue UI failure

Sequence: start a real Codex turn, queue a continuation, press Interrupt, wait
through multiple scheduler ticks, try to click Resume. In both runs the click
timed out after 30 seconds. The second run captured:

```json
{
  "streaming": false,
  "queueStatus": "paused",
  "rows": [{"label": "queued", "resume": false}]
}
```

Source inspection in `static/chat.js` explains a path to this mismatch:

- `_applyGenerationQueueState` updates the in-memory queue status.
- `_placeQueuedMessageAfterDraftInDom` repositions an existing queued row but
  does not refresh its status label or controls.
- `queue_changed` defers a message reload while streaming.
- The `interrupted` handler can finalize the assistant without repainting the
  queued row; `loadMessages` also omits queue status from its cheap change check.

Next repair should reconcile the queued row's status/actions in place, including
after interruption, without replacing an active editor, moving the selected
branch, or relaxing queue scheduling. Add an offline browser reproduction of
this ordering before relying on the live test alone. Do not change the failing
test to invoke the Resume API directly: that would bypass the user-facing bug.

## Performance and proof limits

A repeated synthetic recovery benchmark (128 files, 32 MiB) measured 3.901 s
cold and 0.044 s warm, with workspace bytes read falling from 33,554,432 to zero.
It is not a benchmark of a user's actual workspace or end-to-end launch latency.

Claude, Antigravity, Goose, Hermes, Dream, and local/Weave paths have offline
coverage here, not a complete live-provider parity certification. Real cross-
harness handoffs, live nested children, live permission feedback/grant behavior,
provider-specific performance, and prolonged browser CPU/memory use still need
dedicated acceptance scenarios. Weave's chat-completion interface was unchanged.

Tests use temporary databases/workspaces and random-port fixture servers, never
the active main/admin hosts or user conversations. Existing unrelated edits in
`.gitignore` and `models_config.json` were preserved. Raw logs and synthetic UI
diagnostics remain in external temporary test storage, not in Git.

The [official app-server lifecycle documentation](https://learn.chatgpt.com/docs/app-server)
distinguishes interrupt completion and native fork. It informed the live test's
protocol expectations; the failing UI evidence comes from EXO itself.

## Repeating the live cases

Run only with access to the installed Codex CLI and explicit permission to spend
test-provider usage. Set `LOOM_RUN_LIVE_CODEX_VERIFY=1`, then run pytest against
`tests/test_fullstack_queue_isolation.py -k live_codex`. Use a new external
`--basetemp` directory each time. Pytest replaces an existing basetemp directory;
never point it at a workspace or other valuable directory. The failure above
was kept as a real failing assertion, not skipped or changed to bypass the UI.

## Follow-up repair — queue presentation

The frontend now reconciles the existing queued row's label, paused styling,
and Resume button whenever authoritative queue state changes, even while the
assistant streams or its parent is outside the rendered window. The row,
content, and existing Edit/Cancel buttons are not replaced. An open queued editor
retains its text, selection, and focus; finishing the edit restores the latest
queue status rather than the stale status captured when editing began.

Resume refreshes authoritative queue state in place rather than repainting the
whole chat. No scheduler, lease, provider, or host lifecycle code was changed.
This browser fix loads with `chat.js?v=172`; it requires a tab refresh, not a
host restart. The unrelated configuration edits remain untouched.

Verification on the repaired source:

- A new offline Chromium test reproduced the old `queued` label while state was
  `paused`, then passed after the fix.
- 85 focused queue-presentation, frontend, parallel, and topology tests passed.
  Five browser cases cover idle/streaming status changes, an unrendered parent,
  repeated events, queue removal, and saving/cancelling an active queued edit.
- Both **unchanged** opt-in live Codex cases passed. Interrupt exposed Resume and
  the successor used a native fork (`reason=resume`), with 5,470 ms to first output.
  Cancel discarded native continuity and its successor rebuilt, with 4,489 ms
  to first output. Both completed through the visible Resume control.
- Independent OS process-tree monitoring observed at most one live test-provider
  tree in each case (257 and 222 samples respectively).
- 49 additional browser/API/permission-UI checks passed, including the existing
  two-window queue/reconnect scenario, mobile loading controls, child-panel
  preservation, and model-picker scenarios. JavaScript/Python syntax checks and
  the staged diff check passed.

These results close the specific UI failure reported above, not the untested
cross-harness/live-provider coverage gaps listed under proof limits.
