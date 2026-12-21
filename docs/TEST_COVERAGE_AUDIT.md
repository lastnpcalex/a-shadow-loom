# Behavior coverage audit, 2026-10-25

This is a source audit of the reported stop/resume, mobile, picker, goal and
startup problems at `f23630b`, plus two read-only startup measurements. It is
not a claim that every test was audited or that these user reports are fixed.
No native inference or live-host lifecycle action was performed for this audit.

## Findings

| Area | Concrete test boundary | What a pass does not establish |
| --- | --- | --- |
| Cross-harness stop | [test_harness_stop_browser.py](../tests/test_harness_stop_browser.py) replaces all four `run_*` and `cancel_*` adapters. Its process has no PID; cancellation sets an Event after 0.1 seconds. Handoff preparation is also replaced. | Installed CLI exit, descendant cleanup, pending native approvals, retained-session validity, or actual resume. The real SPA, WebSocket handlers and persistence still run. |
| Codex cancellation | `test_cancelling_codex_event_stream_waits_for_process_exit` in [test_codex_permissions.py](../tests/test_codex_permissions.py) supplies `FakeProcess`/`FakeStdin`, invents JSON-RPC replies and forces the Linux branch. | Windows `taskkill`, installed app-server shutdown or native session recovery. It does exercise the adapter's cancellation/finalizer logic against its simulated protocol. |
| Antigravity cancellation | [test_gemini_lifecycle.py](../tests/test_gemini_lifecycle.py) includes an actual Python parent/child tree and the production tree killer. Its adapter stream test replaces agy with a sleeping Python process and mocks rendered admission. | Actual agy session behavior. The process-tree and pipe-cleanup checks are real and useful. |
| Mobile regeneration | `test_mobile_regenerate_reconnects_and_preserves_action` in [test_exoloom_mobile_browser.py](../tests/test_exoloom_mobile_browser.py) intercepts `WebSocket.prototype.send` and returns before the generation packet reaches the server. | Server admission, provider execution, completion or reload after that regeneration. It proves packet identity and preservation of the old answer before acknowledgment. |
| Mobile recovery | [test_mobile_landing_browser.py](../tests/test_mobile_landing_browser.py) and [test_mobile_reconnect_load_browser.py](../tests/test_mobile_reconnect_load_browser.py) use real Chromium connection failures and HTTP recovery, but seed streaming state and write completion directly to SQLite. Mobile contexts emulate touch Chromium; `/app/` is rewritten to loopback by a Playwright route. | Real mobile OS suspension, virtual keyboard behavior, device networking, portal/proxy transport or a provider's completion. The HTTP recovery and DOM/draft preservation checks exercise production browser/server code. |
| Selected model on Send | [test_send_picker_authority_browser.py](../tests/test_send_picker_authority_browser.py) inserts a fixture option and fulfills the actual message POST with 503 after capturing its body. | Successful launch or that the selected model actually runs. It verifies which value the browser sends. |
| Model catalog updates | [test_model_registry_browser.py](../tests/test_model_registry_browser.py) uses a canary registry and substituted discovery/health responses. `test_codex_picker_tracks_cache_updates_after_startup_without_provider_call` in [test_model_registry.py](../tests/test_model_registry.py) writes real cache files but explicitly forbids native discovery. | Installed CLI discovery, actual provider availability, or complete discovery-to-picker-to-attested-launch behavior. Cache reload and DOM selection preservation are exercised. |
| Goals | [test_agent_goals_layout.py](../tests/test_agent_goals_layout.py) assigns goal fields directly in JS. The goal-set endpoint test in [test_api.py](../tests/test_api.py) replaces `manage_codex_goal` with a function that echoes the requested objective/status and invented usage. [test_codex_permissions.py](../tests/test_codex_permissions.py) checks goal parameter shape. | Installed app-server acceptance/persistence, actual goal status across pause/resume, continued work, truthful budget accounting or model adherence. Layout, HTTP persistence and request shape are distinct covered behaviors. |
| Turn startup | [test_generation_timer_browser.py](../tests/test_generation_timer_browser.py) supplies clock values and persisted durations. The snapshot benchmark in [test_workspace_safety.py](../tests/test_workspace_safety.py) forces `_git_bytes` to return None and uses 128 generated files. Controlled-provider browser scenarios replace provider execution. | End-to-end startup latency for an actual workspace, CLI, configured MCP services and native resumed session. Numeric preflight observations are validated for schema/completeness, not a startup latency ceiling. |

These are specific limits, not evidence that all mocks are invalid. A failure
in a real browser can be caught while the provider is controlled. The problem
is reporting that pass as proof of the replaced provider behavior.

## Production observations requiring follow-through

1. **Stop can block the event loop.** `cancel_claude` in
   [claude_client.py](../exo/providers/claude_client.py) and `cancel_goose` in
   [goose_client.py](../exo/providers/goose_client.py) call synchronous
   `subprocess.run(taskkill, timeout=5)` inside async functions. Other requests
   on that loop cannot progress while that call is running. Codex already
   offloads its corresponding call with `asyncio.to_thread`. This is a code
   finding; the length of an actual stall was not measured in this audit.
2. **The pause glyph means interrupt.** [chat.js](../static/chat.js) connects
   the pause-shaped button to `interruptGeneration`, which sends `interrupt`.
   The stop test asserts the persisted state `interrupted`, not a suspended
   native process that can resume in place. This differs from pausing a queued
   message, a goal, or a durable child. Acceptance must specify which operation
   is intended instead of treating them as interchangeable.
3. **A disconnected browser cannot send Stop through the current path.**
   `_stopGeneration` in `chat.js` requires an open WebSocket and otherwise shows
   a reconnecting toast and returns. HTTP answer recovery tests do not establish
   that cancellation works during the same outage.
4. **Goal synchronization is advisory on failure.** In `run_codex`, errors
   returned by `thread/goal/set`, or exceptions during synchronization, produce
   a status event; execution then proceeds to `turn/start`. Thus a running turn
   does not establish that its requested goal was installed. Whether to refuse
   launch on that failure is a product decision, not established by echo tests.
5. **Snapshot work is serialized before launch.**
   `_handle_generation_with_workspace_safety` in [server.py](../server.py)
   awaits snapshot capture before invoking the provider handler. Its default
   soft limit is 60 seconds and its outer wait allows 15 seconds more. Snapshot
   Git enumeration calls have separate 30-second subprocess limits. This is a
   possible delay path, not a diagnosis of the reported 30–60 second waits.

## Measurements on the actual checkout

Read-only production `_workspace_paths(Path.cwd())`, including all five real
Git commands, took **174.1 ms** for 793 paths. Individual Git calls took
29.1–44.6 ms. No Git output contents were printed.

Production `capture_workspace_snapshot` then ran twice against the actual
checkout with a five-second soft deadline and a new OS-temporary recovery root:

| Measurement | Elapsed | Files read | Files reused | Bytes read | Skipped entries |
| --- | ---: | ---: | ---: | ---: | ---: |
| First capture | 1,741.2 ms | 894 | 0 | 39,568,375 | 196 |
| Second capture | 612.3 ms | 196 | 698 | 23,413,817 | 0 |

Neither hit the deadline. The first capture was partial; this audit did not
investigate its skip reasons. Temporary recovery data was removed by the owned
temporary-directory context; workspace files were only read. These are two
observations on this checkout, not a weekly latency distribution or a benchmark
of other workspaces. They do not explain a 30–60 second wait here. No live turn
was launched or timed.

## Acceptance work in priority order

1. **Stop/resume:** real installed harness and actual process descendants,
   a blocked local API/tool boundary, actual browser Stop, independent PID exit
   observation, persisted partial/discard semantics, then native continuation.
   Include disconnected Stop and stop during preparation/permission/tool waits.
   A local receiver can hold inference without consuming model output tokens.
2. **Startup:** record Send accepted, snapshot start/end, context preparation,
   CLI spawn, initialize/config/thread calls, MCP readiness, turn submission,
   and first provider event separately. Set a measured Loom-owned latency gate;
   keep external inference time separate. Include a large history and real
   workspace, not only an empty temporary directory.
3. **Mobile:** tap controls on the production-rendered row, drive the real
   message route through completion/reload, verify branch/draft/selected model,
   then add a physical-device check for backgrounding and keyboard handling.
   Retain the cheaper CSS/packet tests with their narrower claims.
4. **Picker:** installed discovery/cache refresh -> existing page refresh ->
   user selection -> actual adapter -> native attestation. Assert that discovery
   cannot overwrite an explicit choice during an outstanding launch.
5. **Goals:** actual app-server set/get/pause/resume/clear with isolated native
   state, followed by recorded goal installation before `turn/start`. Test
   rejected/unsupported goal APIs and budget/status updates. Model adherence
   needs a separate bounded behavioral evaluation; an API round trip does not
   prove it.

Existing genuine native Codex/Goose stop checks in
[test_fullstack_queue_isolation.py](../tests/test_fullstack_queue_isolation.py)
and [test_native_child_lifecycle.py](../tests/test_native_child_lifecycle.py)
must not be overlooked. They sample actual process trees but are opt-in;
default [lifecycle_preflight.py](../tools/lifecycle_preflight.py) runs controlled
providers. Some native fixtures also narrow MCP configuration. Presence of these
tests, or a default offline pass, is not evidence they ran against the user's
complete installed configuration. No such native stop check was run in this audit.

## Audit validation

`tools/check.py audit` and `tools/check.py syntax` passed (502 source files).
`tools/check.py test --suite contracts -- --tb=short` passed 95 tests with no
skips and two dependency deprecation warnings. These checks validate repository
contracts and the documentation-only checkpoint; they do not resolve the
behavioral gaps above. Production code, existing test assertions and unrelated
workspace changes were left intact.
