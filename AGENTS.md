# AGENTS.md — repository map and change contract

EX umbra Omnia (EXO) is a self-hosted branching conversation UI across Claude
Code, Codex, Antigravity, Goose ACP and local llama-server. Existing Loom mode
names, APIs, environment variables and data paths remain compatible.

## Orient

Read [INDEX.md](INDEX.md), [development checks](docs/development.md), and the
nearest subsystem `AGENTS.md` before editing. The index links every major area;
subfolder maps list source owners instead of repeating the entire codebase here.

| Concern | Start here |
| --- | --- |
| HTTP/WebSocket generation and tree/cursor routes | `server.py` |
| Admin instances, servers and supervision | `admin_server.py` |
| Backend helpers and client adapters | [exo/AGENTS.md](exo/AGENTS.md) |
| UI, renderers, styles and script load order | [static/AGENTS.md](static/AGENTS.md), [docs/frontend.md](docs/frontend.md) |
| Feature/operations guides and historical records | [docs/AGENTS.md](docs/AGENTS.md) |
| Test/proof inventories and checks | [tests/AGENTS.md](tests/AGENTS.md), [formal/AGENTS.md](formal/AGENTS.md), [tools/AGENTS.md](tools/AGENTS.md) |
| Workspace-owned service packages | [extensions/AGENTS.md](extensions/AGENTS.md) |

Root Python entry points stay `server.py`, `admin_server.py`,
`cc_permission_hook.py` and `instance_runtime.py`. Import implementation helpers
through `exo.<subsystem>`. `exo/paths.py` defines the checkout resource root;
moving code must not relocate configuration, databases, templates or provider state.

## Required validation

Use `C:\Python314\python.exe` on this machine; bare `python` may lack dependencies.
Read [docs/development.md](docs/development.md). Select maintained suites with
`C:\Python314\python.exe tools/check.py list`. Before handoff run:

```powershell
C:\Python314\python.exe tools/check.py audit
C:\Python314\python.exe tools/check.py syntax
C:\Python314\python.exe tools/check.py test --suite NAME
```

`tests/suites.toml` owns every core Python/Node test; update it with test additions,
moves or removals. Never omit a failing test. Modeled policy, coordination,
access, search and context changes also require `tools/check.py formal PROJECT`
and matching Python/JS conformance. `formal/projects.toml` pins proof ownership
and exact oracle mappings. Run isolated lifecycle/permission preflights when
changing those production boundaries. Levels 0-3 are not sufficient for a change to a
user-facing flow: also run a **level-4 exploratory pass** — spawn an exploratory
subagent, give it the user's goal and the running instance (never the diff), and have it
drive the real system and report what it observed. See
[docs/agents/verification.md](docs/agents/verification.md). A check never observed
failing is not evidence that it passes. Report commands, outcomes, failures,
unavailable prerequisites and skips; native checks are explicit opt-ins.

## Runtime and workspace invariants

- Never stop, restart, kill or reconfigure the active Main/Admin hosts for
  development or validation. Use isolated fixtures; leave activation to the
  human through Admin. Model sidecars are separate and need task authorization.
- Preserve current files, staged/unstaged edits, hidden/ignored workspaces,
  Canvas entry/navigation and external state. Read live files before editing.
- Make a focused local commit for completed change work. Stage only attributable
  hunks and inspect the staged diff. Push, shared-history rewrite and PR actions
  require explicit direction. Never reset/clean/discard unrelated work.
- Preserve exact run/thread/cursor ownership, native-session boundaries,
  permission routing and the distinction between terminal result and provider
  exit. Reconnect must not launch another generation. Paused work requires resume.
- Config remains `config.json` (ignored); model defaults live in
  `model_catalog.json`, local tuning in `models_config.json`. SQLite uses WAL.
  `LOOM_PORT`, `ADMIN_PORT`, `LLAMA_HOST`, `LOOM_DB`, `LOOM_SSL_CERT` and
  `LOOM_SSL_KEY` retain their meanings. No production DB or credentials in tests.
- The frontend is plain HTML/CSS/JS with no build step. Preserve script order,
  global ownership and theme/font settings. Ordinary text uses Space Grotesk via
  `--font-main`/`--font-body`; display treatments use `--font-display`.
  Folder labels use 18px, weight 600 and `--text-secondary`.
- Hermes, Dream Space and Prometheus execution are retired; historical labels
  remain readable. Dream through Claude/Goose/Weave remains supported. Do not
  restore Ollama/vLLM or deprecated MCP action/file-edit stubs.

## Development entry points

```powershell
C:\Python314\python.exe server.py
C:\Python314\python.exe admin_server.py
```

Main defaults to HTTPS on 3000; Admin to HTTPS on 3002. Provider prerequisites
and installation are in [README.md](README.md). The bundled harness-neutral
agent contract is [docs/agents/loom_agent.md](docs/agents/loom_agent.md).
