# static/ui: agent map

`conversation-cursors.js` owns tab-local cursor/draft memory; `branch-navigation.js` owns paths and pins. Conversation list/create, attachments, model controls, state cards, character library and home search each have one named source owner. Shared state/startup stays in `app.js`.

See [frontend rules](../AGENTS.md) and [source map](../../docs/frontend.md).
