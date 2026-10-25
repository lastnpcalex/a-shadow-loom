# static/chat: agent map

`live-draft.js` mirrors stream state; `stream-render.js` finalizes replies; `tool-render.js` and `markdown.js` present content. `agents.js`, `permissions.js`, `notifications.js`, `message-actions.js`, `slash-goal.js`, `attestation.js` and `canvas.js` own their named surfaces. Keep exact run authority in the parent `chat.js` dispatcher.

See [frontend rules](../AGENTS.md) and [source map](../../docs/frontend.md).
