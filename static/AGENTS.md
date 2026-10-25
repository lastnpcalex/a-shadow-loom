# Frontend: agent map

`index.html` loads ordinary scripts in order; there is no build step. `app.js` owns startup/state/settings, `chat.js` owns the run/send/branch coordinator, and `tree.js` owns the graph. Follow [the frontend source map](../docs/frontend.md) into `ui/`, `chat/` and `admin/`. Use existing theme tokens and the user font setting. Space Grotesk is ordinary UI text; Orbitron/ice chrome is display text.

Read [root rules](../AGENTS.md) and [development checks](../docs/development.md).
