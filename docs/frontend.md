# Frontend source map

The browser loads ordinary scripts from `static/index.html`; there is no bundle
or build step. `app.js` owns shared `State`, the API client, view lifecycle,
settings, and startup. It also decorates the model pickers with temporary
provider quota (`/api/provider-usage` 5-hour and weekly windows): a spent cap
greys a row and a near cap is left unmarked, but neither hides the model,
because caps reset and curation belongs to `model-picker-editor.js`.
The optional benchmark mode (the picker `order` preference) adds a Benchmark section above
the regular model list, ranked by Artificial Analysis score. Each measured effort
is a separate selectable preset; choosing it sets the model and effort together.
Frontier entries start with ★. Main persists the last good list under the state root, so the extension is needed only to refresh it. Only visible, routable catalog models are included;
fixed-effort routes match only their measured effort. The regular sections keep
their original order. Customize's “Show regular model list below benchmarks”
checkbox hides that secondary list. Order and this checkbox are Loom-wide preferences
saved through `/api/model-picker`, so every browser profile and tab shares them; a browser still carrying the retired `exo-picker-order` / `exo-picker-benchmark-providers` keys adopts them once, guarded by the revision check. The regular list returns when benchmarks are unavailable
or no visible routes match; the current selection is preserved even when hidden or
unmeasured at its current effort. Main's
`/api/model-benchmarks` proxy reads the Pareto extension's registered HTTP origin;
when data is unavailable the UI explicitly reports that custom order is shown.
Customize model list includes order selection, search over names/providers/notes,
visible/hidden filters and collapsible provider groups. Filtering preserves the
unsaved draft, and the model list scrolls separately from Save and Close.
`chat.js` owns WebSocket/run ownership, send/queue control,
branch loading, and the central event dispatcher. Their extraction markers point
to the file responsible for each moved concern.

| Directory | File | Responsibility |
| --- | --- | --- |
| `static/ui/` | `conversation-cursors.js` | Per-tab branch/model memory and composer drafts |
| | `attachments.js` | Pending image uploads, ownership, and previews |
| | `branch-navigation.js` | Branch paths, pins, and exact-path navigation |
| | `conversation-list.js` | Home conversation cards, folders, and list rendering |
| | `new-conversation.js` | Conversation creation and directory picker |
| | `model-controls.js` | Inline model, harness, effort, and branch-count controls |
| | `model-cascade.js` | Cascading `[Harness] -> [Model]` grouping, Antigravity effort collapsing, contextual `1M`/`Smart` pills, and cross-harness model carry-over across all 4 pickers |
| | `model-picker-editor.js` | Settings editor for pruning (hide/show, per-section Hide all), custom sections and order, per-entry display labels, notes and default effort (curated picker) |
| | `state-cards.js` | Roleplay state panel and editors |
| | `character-library.js` | Character, persona, and lore management |
| | `home-search.js` | Home search and Search Space interface |
| `static/chat/` | `live-draft.js` | In-flight draft reconstruction and state updates |
| | `agents.js` | Docked Subagents workspace, search/filter, tool/thinking/output tracking, event replay, and handoff cards |
| | `slash-goal.js` | Skills, slash commands, autocomplete, and goals |
| | `notifications.js` | Notification bell, branch activity, and permission notices |
| | `tool-render.js` | Tool results, diffs, and presentation blocks |
| | `markdown.js` | Sanitized Markdown, LaTeX, and system-tag formatting |
| | `attestation.js` | Harness/model evidence labels and badges |
| | `stream-render.js` | Streaming chunks, waiting states, tools, and finalization |
| | `message-actions.js` | Message edit, fork, copy, and highlight-to-reply |
| | `permissions.js` | Permission, question, and plan cards |
| | `canvas.js` | Canvas toggle, share-link slug pill, postMessage bridge, and code-block preview |
| | `mycelial.js` | Workspace-scoped Mycelial Swarm panel, topology graph, Narrator overview, board, and Pareto/Quota models |
| | `branch-map.js` | Docked Tree View branch map, root emblem, and inspector beside the transcript |

Each extracted file states its responsibilities and dependencies at the top.
Functions and shared state remain in the same global script environment. UI
modules load after `app.js`, chat modules after `chat.js`, and all load before
DOMContentLoaded startup. Do not add async/defer attributes or reorder scripts
without checking initialization dependencies and the actual browser tests.
Each top-level global has one source owner; shared model-name matching lives in
`ui/model-controls.js` rather than being overwritten again by `chat.js`.

To trace an event, begin at `handleWSMessage` in `chat.js`, follow its named
renderer/controller into the table above, then inspect the matching Python
event producer. Run identity, exact branch ownership, and stale snapshot guards
belong in the dispatcher; rendering a card must not grant event authority.

Connection recovery uses the Send button tooltip while idle and the existing
turn lifecycle status during generation. It must not add a second composer
status row or repeated reconnect toasts. HTTP reconciliation remains bounded
and preserves drafts while a socket reconnects.
Authentication-expired sockets stay stopped through focus, visibility and
page-resume events until a sign-in reload. Ordinary outages still reconnect;
the composer draft survives either path and reload.
Snapshot reconstruction retires the exact saved empty-draft card before adding
its live stream, so reload during a turn does not leave a duplicate Generating
card after completion. `test_mobile_turn_recovery_browser.py` drives real Send,
HTTP fallback and WebSocket recovery through admission and persistence while
replacing only native Codex execution/cancellation. It checks the next unsent
prompt, uploaded attachment, selected model and durable thread/leaf after reload;
touch Chromium does not establish physical-device suspension or native inference.
Socket retries retain a fresh HTTP run-status observation for up to ten seconds
of reuse in the same conversation view, thread, run and draft. Connection success,
sign-in expiry or a current HTTP error clears it. Late metadata/history results
and errors cannot replace a newer connection state or another view's status;
this presentation cache never authorizes a generation or changes its cursor.

The expanded message footer shows total turn time from the persisted
`generation_ms`, including provider calls and tool waits. Live browser timing
and provider duration are fallbacks; partial provider failures retain timing.

Claude Code (including hosted backends), Codex, Antigravity and Goose persist
their requested harness/model before provider startup. A failed launch retains
selection evidence without claiming runtime verification. Weave and OODA record
their direct backend configuration before requesting a completion. Runtime
evidence replaces selection; verified or mismatched evidence cannot be weakened
by a later selection-only update.
Older failure records use their stored session mode and message model as display
fallbacks. Missing identity renders as Assistant / Unknown harness / unknown model;
the current conversation's selection is never evidence about an older reply.
The retired direct Dream completion handler is not an active launch route.

Before Claude's first output, the waiting line reports observed CLI initialization
and response start together with the submitted effort. These updates survive
reconnect through the run snapshot; neither counts as a first token. Max effort
can generate substantial thinking before the CLI emits a visible summary, so a
long initial wait is not by itself evidence of a stalled connection. Lower effort
is the available control for reducing that thinking budget. The image-description
focus collapsible follows the composer's width at desktop and mobile sizes.

`tests/frontend_modules.test.cjs` checks load order, duplicate globals, script
execution, and representative helpers. `tests/test_frontend_modules.py` checks
module references and responsibility pointers. Existing browser tests exercise
the served scripts through the real HTML shell. See [development checks](development.md)
for suite selection and prerequisites.
