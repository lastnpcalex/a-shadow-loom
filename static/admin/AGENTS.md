# static/admin: agent map

`index.html` and `admin.js` own the shell/startup. `admin-supervision.js`, `admin-landed.js`, `admin-extensions.js`, `admin-openrouter.js`, `admin-subagents.js`, `admin-backups.js` and `admin-tools.js` own focused panels. Retain note-preserving polling and exact-instance actions. Tests must use disposable fixture servers, never the active Admin host.

`provider-usage.js` and `provider-usage.css` render the segmented subscription meters shared by Admin Quotas and Main’s Usage panel.

`media-usage.js` and `media-usage.css` render Media usage in both panels using the OpenRouter usage response already fetched by each host.

See [frontend rules](../AGENTS.md) and [source map](../../docs/frontend.md).
