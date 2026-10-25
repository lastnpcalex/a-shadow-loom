# Frontend source map

The browser loads ordinary scripts from `static/index.html`; there is no bundle
or build step. `app.js` owns shared `State`, the API client, view lifecycle,
settings, and startup. `chat.js` owns WebSocket/run ownership, send/queue control,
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
| | `state-cards.js` | Roleplay state panel and editors |
| | `character-library.js` | Character, persona, and lore management |
| | `home-search.js` | Home search and Search Space interface |
| `static/chat/` | `live-draft.js` | In-flight draft reconstruction and state updates |
| | `agents.js` | Durable child activity, replay, manager, and handoff cards |
| | `slash-goal.js` | Skills, slash commands, autocomplete, and goals |
| | `notifications.js` | Notification bell, branch activity, and permission notices |
| | `tool-render.js` | Tool results, diffs, and presentation blocks |
| | `markdown.js` | Sanitized Markdown, LaTeX, and system-tag formatting |
| | `attestation.js` | Harness/model evidence labels and badges |
| | `stream-render.js` | Streaming chunks, waiting states, tools, and finalization |
| | `message-actions.js` | Message edit, fork, copy, and highlight-to-reply |
| | `permissions.js` | Permission, question, and plan cards |
| | `canvas.js` | Canvas panel, revisions, iframe bridge, and preview |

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

The expanded message footer shows total turn time from the persisted
`generation_ms`, including provider calls and tool waits. Live browser timing
and provider duration are fallbacks; partial provider failures retain timing.

`tests/frontend_modules.test.cjs` checks load order, duplicate globals, script
execution, and representative helpers. `tests/test_frontend_modules.py` checks
module references and responsibility pointers. Existing browser tests exercise
the served scripts through the real HTML shell. See [development checks](development.md)
for suite selection and prerequisites.
