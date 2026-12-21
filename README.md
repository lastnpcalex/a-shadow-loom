<p align="center">
  <img src="static/exoloom/reference.png" alt="EXOLOOM — cyan black hole above a reflected grid in a purple nebula">
</p>

<p align="center"><img src="static/exoloom/wordmark.png" alt="EX umbra Omnia" width="900"></p>

# EX umbra Omnia

![Python](https://img.shields.io/badge/python-3.11+-blue)

**EX umbra Omnia (EXO)** is a self-hosted web interface for branching AI conversations across **Claude Code**, **ChatGPT Codex**, **Antigravity (`agy`)**, **Goose ACP**, **direct OpenRouter**, **Dream**, and local **llama.cpp** models — with mid-conversation handoff, durable subagents, parallel multi-agent **Mycelium Swarms**, unified permission proxying, and a full-text searchable archive in one SQLite database.

Every conversation is a **tree, not a linear thread**: regenerate, branch, compare models side-by-side on alternate forks, and search across every path without losing earlier work.

> **Compatibility & status:** Browser tabs show `EXO: <workspace title>`. Existing API names, `Loom` mode names, `LOOM_*` environment variables, and SQLite paths stay compatible with earlier versions. EXO is an active experimental project built around real provider CLIs and local servers (not official vendor SDK wrappers) — expect sharp edges and fast-moving workflows.

---

## Contents

- [Why a loom?](#why-a-loom)
- [Quick start](#quick-start)
- [Supported providers & lanes](#supported-providers--lanes)
- [Core features](#core-features)
  - [Branching tree, Leaves & chat workspace](#branching-tree-leaves--chat-workspace)
  - [Model picker, Pareto Frontier, effort & attestation](#model-picker-pareto-frontier-effort--attestation)
  - [Mycelium Swarm & durable subagents](#mycelium-swarm--durable-subagents)
  - [Permissions & workspace safety](#permissions--workspace-safety)
  - [Context continuity & recovery](#context-continuity--recovery)
  - [Weave (roleplay & creative writing)](#weave-roleplay--creative-writing)
  - [Search Space](#search-space)
  - [Appearance, Studio & Braille black hole](#appearance-studio--braille-black-hole)
  - [Media generation & Canvas](#media-generation--canvas)
  - [Extensions & custom skills](#extensions--custom-skills)
- [Admin dashboard](#admin-dashboard)
- [Configuration & environment variables](#configuration--environment-variables)
- [Access control & security](#access-control--security)
- [Project structure](#project-structure)
- [Validation & formal proofs](#validation--formal-proofs)
- [Known limitations & rough edges](#known-limitations--rough-edges)
- [Credits](#credits)

---

## Why a loom?

LLM outputs are non-deterministic. A linear chat hides that variance — regenerate and you overwrite the previous answer; switch models and you start over in another app.

EXO treats every message as a node in a tree stored in SQLite:

- **One tree, many engines.** Start a refactor on Claude Code, fork the branch, retry on Codex or a local GGUF model, and compare the results.
- **No lost history.** Edit a user message, regenerate five replies, switch branches with Unicode Greek labels (alpha, beta, gamma, extending to multi-letter labels past 24), and search across every conversation regardless of harness.
- **Shared infrastructure.** Permissions, attachments, image paste, highlight-to-reply, queueing, and subagent control work consistently across supported harnesses.

---

## Quick start

EXO is developed and tested primarily on **Windows** with **Python 3.14** (CI runs `windows-latest`, Python 3.14, Node.js 22). `pyproject.toml` does not enforce a strict `requires-python` pin; Python 3.11+ is needed for `tomllib` in `tools/check.py`. `requirements.txt` uses minimum compatible versions rather than a lockfile.

```powershell
# Clone
git clone https://github.com/lastnpcalex/a-shadow-loom.git
cd a-shadow-loom

# Create a virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Start the main chat server (default port 3000)
.\.venv\Scripts\python.exe server.py
```

On POSIX systems, use `.venv/bin/python` in place of `.\.venv\Scripts\python.exe`. Admin tooling, default model paths, and CI remain Windows-oriented.

Optional Admin dashboard (default port 3002):

```powershell
.\.venv\Scripts\python.exe admin_server.py
```

Additional tooling for development and checks:

- **Node.js 22+** — JavaScript syntax checks and CJS unit tests
- **Playwright Chromium** — `python -m playwright install chromium` for browser tests
- **Lean / elan** — only if running `tools/check.py formal`
- **`.env` file** — `exo/providers/openrouter_client.py` reads/writes repo-local `.env` for OpenRouter keys

By default, both servers bind `0.0.0.0` and start over **HTTP** unless both configured SSL certificate and key files exist (`certs/cert.pem` and `certs/key.pem`, or `LOOM_SSL_CERT` / `LOOM_SSL_KEY`), in which case **HTTPS** activates with **TLS 1.3 minimum** (and post-quantum `X25519MLKEM768` reported when OpenSSL >= 3.5).

### What a clone does not include

Git tracks source code, schemas, default characters/templates, tests, and formal proofs — not runtime state. Provision these separately:

- `.env`, API keys, and provider CLI logins/home directories
- `config.json` and machine-specific executable/model paths (`llama-server`, GGUFs, Dream)
- SQLite databases (`loom.db`, `loom_cron.db`), uploads, generated canvases, and recovery stores
- SSL certificates and external extension repositories

---

## Supported providers & lanes

The base web server starts without every provider installed. Each lane has its own runtime prerequisite:

| Lane / mode | How EXO runs it | Requirement |
| --- | --- | --- |
| **Claude Code (`anthropic`)** | `claude` CLI subprocess with `--resume ... --fork-session` | Authenticated `claude` CLI on `PATH` |
| **ChatGPT Codex (`codex`)** | `codex` CLI app-server protocol | Authenticated `codex` CLI |
| **Antigravity (`gemini`)** | `agy` CLI over ACP | Authenticated `agy` CLI |
| **Goose ACP (`goose`, `goose_smart`)** | Goose over ACP (OpenRouter, local llama-server, or Dream) | `goose` on `PATH` or `GOOSE_EXE` (`LOOM_ENABLE_GOOSE`) |
| **Direct OpenRouter (`openrouter`)** | Claude Code-compatible shim via base-URL env | `OPENROUTER_API_KEY` |
| **Local models (`local` / Braid)** | Local GGUFs routed under the Claude Code picker (`*.gguf` / `@llama-server`) | `llama-server`, compatible GGUF, chat template |
| **Weave (`weave`)** | Chat-completion roleplay & creative writing on local llama-server (or legacy Dream/OpenRouter) | `llama-server` + GGUF (or OpenRouter/Dream) |
| **Dream (`dream:<model>`)** | DiffusionGemma sidecar via `anthropic_dream_router.py` shim (used by Claude Code, Goose, Weave) | DiffusionGemma binary/model + `DREAM_*` settings |

**Retired / deprecated lanes:**

- **Hermes**, **Dream Space**, and **Prometheus** are retired (`retirement_reason` rejects new launches while keeping historical conversations readable). `LOOM_ENABLE_DREAM` is a legacy flag with no active consumer.
- **Umans** is deprecated and hidden by default unless explicitly enabled with `LOOM_ENABLE_UMANS`.

---

## Core features

### Branching tree, Leaves & chat workspace

- **Interactive tree (`static/tree.js`)** — radial (default), wrapped, horizontal, or vertical layouts; `auto`/`skeleton`/`compact`/`fine` grain; semantic-zoom galaxy view for large trees (>8 roots or >160 messages); minimap, search, Jump menu (Pins & Threads), ghost nodes for active runs, and a node inspector (Open/Run/Pin/Save Leaf/Delete).
- **Docked Tree View branch map (`static/chat/branch-map.js`)** — compact in-workspace branch navigator.
- **Leaves (`static/message-pins.js`)** — save and organize messages across *This tree*, *Pinned leaves*, and *Other trees* (`/api/bookmarks`), with preview inspector, Go/Branch/Copy/Edit/Unpin, and localStorage star shelf. Branch pins live in the *Saved pins* popup.
- **Highlight-to-reply (`static/chat/message-actions.js`)** — select text inside any bubble to quote it in your next prompt.
- **Edit & fork** — inline edit is supported for **user messages** (with drag/drop attachments); **fork** moves the cursor to that branch point inside the same conversation; regenerate creates a sibling branch from any assistant turn.
- **Queueing & streaming** — progressive draft saving and one queued continuation while a turn is streaming (with Edit/Cancel/Resume).
- **Slash commands (`static/chat/slash-goal.js`)** — autocomplete from `/api/skills` plus meta commands (`plan`, `tasks`, `goal` for Codex, `artifact`/`artifacts`, `help`, `skills`, `status`, `stats`, `usage`, `permissions`, `export`, `settings`, `fast`, `passes`, `privacy`, `hooks`, `compact`, `clear`).
- **Workspace pane & ExoHome** — inspect workspace artifacts, bounded files, git state, and managed extensions; **ExoHome** provides a clean blank chat view with model picker and session draft recovery. Collapsible top header saves vertical space.
- **Codex Goals pane** — visible when running Codex conversations.

### Model picker, Pareto Frontier, effort & attestation

- **Curated catalog + hot-reloaded overrides** — `model_catalog.json` defines base models, routes, context lengths, and capability flags (`tools`, `vision`, `effort`, `xhigh`, `max`). Changes to `model_catalog.json` load on host restart; OpenRouter overrides in `model_overrides.json` hot-reload via `GET/POST /api/models/openrouter` (including hiding models).
- **Live discovery (`GET /api/cc-models`, `POST /api/cc-models/refresh`)** — discovers Anthropic, Gemini (`agy`), and Codex models with stale-refresh guards and status reporting (complete/cached/failed/skipped).
- **Customizable picker (`static/ui/model-picker-editor.js`, `GET/PUT /api/model-picker`)** — per-instance DB preferences with CAS conflict detection (`409` returns winning revision). Hide models, organize custom sections (up to 40 sections / 2,000 refs), set per-model default effort, custom display labels/notes, and toggle `custom` vs `benchmark` (AA) ordering.
- **Pareto Frontier group (`/api/model-benchmarks`)** — pulls live benchmark rankings from the bundled `pareto-frontier` extension on port `8775` (60s cache + stale disk fallback).
- **Effort controls (`static/ui/model-controls.js`)** — honors catalog `capabilities.effort/xhigh/max` across Anthropic, Codex, OpenRouter, and Goose models (Gemini variants encode effort directly in the selector).
- **Per-turn model attestation (`static/chat/attestation.js`)** — stores harness, requested model, launch model, effective model, source, and verification level per message (`verified`, `mismatch`, `configured`, `unverified`, `requested`).
- **Subagent model ordering (`static/admin/admin-subagents.js`)** — configure `subagent_model_order`, `subagent_disabled_models`, `subagent_disabled_harnesses`, and `subagent_disfavored_harnesses`. `list_subagent_models` returns the ordered list plus cached account-wide quota.

Example `model_catalog.json` entry (use a verified provider ID and context size):

```json
{
  "backend": "openrouter",
  "id": "example/model-id",
  "label": "Example Model",
  "context_length": 262144,
  "capabilities": {"tools": true},
  "routes": ["openrouter", "goose", "goose_smart", "weave"]
}
```

### Mycelium Swarm & durable subagents

- **Docked Subagents workspace (`static/chat/agents.js`)** — resizable right-side pane replacing the old Canvas side pane. Shows durable child runs with live batched output (50 ms / 64 events / 64 KiB flush), hierarchy, harness/effective model, cancel/resume, and airlock review queues.
- **Durable child agents (`exo/runtime/agent_supervisor.py`)** — spawned through `loom-agent-control` (`spawn_agent`, `list_agents`, `get_agent`, `wait_agent`, `cancel_agent`, `resume_agent`). Runs persist in SQLite outside the parent transcript and survive parent turn completion. Defaults: `max_concurrent=8` (clamp `1..32`), `max_local_concurrent=1`, `max_depth=4`. Failed stopped runs expose **Resume** after confirmed process exit (never auto-retried).
- **Mycelium Swarm (`exo/runtime/swarm_manager.py`, `static/chat/mycelial.js`)** — multi-agent coordination on a shared monotonic `#seq` message board with channels, roles (`worker`, `verifier`, `grinder`, `narrator`, `monitor`), lifecycle actions (`status`, `models`, `list`, `add`, `model`, `kill`, `title`, `channel`, `archive`, `reopen`, `fork`, `delete`, `land`), and up to 32 shards per `add`.
  - **Workspace isolation:** `inherit` (shared checkout, serialized for writers / parallel for read-only `verifier`), `share` (git worktree), or `branch` (isolated clone).
  - **Guarded landing (`exo/runtime/swarm_land.py`):** auto-commits worker edits, merges `--no-ff` into an integration worktree, runs the configured `gate` command (default 900 s, max 3600 s), bisects failures to eject the first breaking member, and fast-forwards only when clean and green.
  - **Pareto + live-quota model selection:** ranks launchable models into `heavy_author`, `bounded_author_or_verifier`, `monitor_or_narrator`, and `grinder` tiers and refuses exhausted, unavailable, or restricted paid routes.
- **Cooperative sensitive agent airlock (`exo/runtime/airlock_scanner.py`)** — three modes: `strict` (default; always requires human release), `guarded` (auto-releases clean local completions), and `trusted_local`. Scans up to 32,000 chars against a configurable blocklist (up to 200 terms) and detects private keys, tokens, SSNs, emails, phones, external paths, and obfuscated variants (up to 50 findings). Supports dismiss and release-with-continuation.
- **Run-scoped WebSocket event bus (`exo/runtime/event_router.py`)** — 29 run-scoped event kinds routed only to sockets subscribed to that exact run, plus 5 content-free global notifications.

### Permissions & workspace safety

- **Permission profiles (`exo/permissions/permission_policy.py`)** — `strict`, `balanced` (DB default), `trusted` (config default), and `trust_review` (**Full Trust \***: auto-allows all non-destructive bridged requests including `ExitPlanMode`; prompts only on recognized destructive targets).
- **Hook & browser bridge (`cc_permission_hook.py`, `exo/permissions/cc_hook.py`)** — handles `PreToolUse`, `BeforeTool`, `PermissionRequest`, and `PostToolUse` across Claude Code, Antigravity, and Codex. Checks repeat-refusal blocks, workspace isolation, child access grants, session-local *Allow for Branch* literal rules, policy audit, and integrity prechecks before bridging to the UI.
- **MCP servers injected per harness:**
  - `loom-agent-control` — injected into Claude, Codex, AGY, and Goose (subagents, swarms, media jobs/pins, history retrieval)
  - `loom-workspace` — injected into ordinary Claude turns and Codex child runs (`write_file`, `replace_in_file`, `apply_unified_patch`, `run_command`, `read_text_file`, `describe_image`)
  - `loom-web-tools` — injected into local/Umans/Dream/OpenRouter Claude turns, Goose, and Codex operator turns (`web_search`, `web_fetch`)
  - `loom-image-tools` — injected into AGY (`describe_image`)
  - `loom-state-cards` — injected into Backstage turns (6 state-card CRUD tools)
  - Deprecated stubs (`mcp_loom_actions.py`, `mcp_loom_file_edits.py`) raise `RuntimeError`.
- **`AskUserQuestion` disabled in Claude Code** — headless `-p` mode cannot send interactive answers back to stdin.
- **Workspace protection:** pre-write preimages (`workspace_integrity.py`) and pre-delete captures (`predelete_capture.py`) always run. Full pre-turn workspace snapshots (`turn_start_snapshot`) are **off by default** since 2026-11-02 (`exo/core/config.py:188`) because walking large folders delayed launches and excluded ignored files/`.git`. When enabled, snapshots store blobs outside the checkout (`LOOM_WORKSPACE_RECOVERY_DIR`, 8 MiB/file, 256 MiB new-read, 60 s timeout, 20 snapshots/conv / 2 GiB cap). For full-folder protection including `.git`, use Admin **Backups**.

### Context continuity & recovery

- **Shared resume contract (`exo/context/provider_contract.py`)** — native resume/fork stops at the nearest compatible assistant boundary; provider or model boundaries trigger bounded rebuilds (except Goose ACP in-place model switches when the window does not shrink).
- **Fresh payload admission (`exo/context/replay_budget.py`)** — native resumes bypass preflight. Fresh replays estimate the full rendered prompt with reserves (8,192 tool, 4,096/image, 8,192 output, 10% safety) and enforce a **64,000 estimated-token cap** even on million-token destinations (`MAX_FRESH_REPLAY_TOKENS = 64000`). Oversized replays fail cleanly rather than silently truncating history.
- **Destination-owned preparation & checkpoints** — revision-bound SQLite checkpoints and tool-free destination preparation replace the retired local auto-summarizer. Scoped retrieval routes keep original evidence accessible.
- **Local context guard (`exo/context/local_context_guard.py`)** — outbound-view compaction with `compact_boundary` markers while preserving original messages.
- **One-attempt failure recovery (`exo/context/turn_recovery.py`)** — partial text and tool outcomes are preserved; failed turns never silently retry after activity, and queued successors stay paused until resumed.

### Weave (roleplay & creative writing)

- **Full Weave (`exo/generation/weave_turn.py`, `exo/roleplay/weave_runtime.py`)** — on local llama-server with `ooda_enabled=1` (default), uses **native world tools** (`inspect_scene`, `recall`, `record_changes`): up to 3 tool rounds, 4 calls/round, 16 changes/turn, exact-quote evidence (up to 500 chars), secret visibility filtering by viewpoint, immutable human-controlled cast, and atomic `weave_state_events` commits (nothing committed on truncated turns).
- **Minimal Weave** — `system_only` drops character/persona/lore/examples; keeps your system prompt plus optional private OODA guidance (`minimal_ooda_enabled`, default true); turns off world tools and defaults thinking off where supported.
- **Legacy XML OODA (`exo/generation/ooda_turn.py`)** — used only when `full_mode=legacy` or on Dream/OpenRouter full-Weave runs: single-pass `<ooda>` block + prose, with reads resolved after prose and updates saved as `messages.state_deltas`.
- **Per-conversation Weave controls (`static/weave-settings.js`)** — sampling, `thinking` (`auto`/`on`/`off`), `reasoning_effort`, `reasoning_budget` (`0-32768`), `response_length` (`short`/`medium`/`long`/`free`), `full_mode` (`world`/`legacy`), `cast` (up to 24), viewpoint, and narration. Includes capability probe routes (`GET /api/conversations/{id}/weave/capabilities`, `POST .../verify-budget`) and memory endpoint (`GET/PUT .../weave/memory`).
- **State cards (3 tiers) & Backstage** — Tier 1 global (`character_state_cards`), Tier 2 conversation (`state_cards`), Tier 3 branch deltas (`messages.state_deltas` inline-editable via `static/ui/state-cards.js`). **Backstage** opens a linked Claude side conversation scoped to edit the parent's state cards without touching the RP branch.
- **Resources & transfer** — create, edit, duplicate, and import/export characters, personas, and lore from the home UI (`exo/web/transfer_routes.py`).

### Search Space

- **Sidebar workspace controls (`static/index.html`, `static/ui/home-search.js`)** — lists workspaces with up to 4 titles, folder/title filtering, select-all, per-row policy (`Excluded` default, `Cloud`, or `Sensitive/local-only`), bulk *Set visible*, and active route badge. Setting a workspace back to `Excluded` purges its indexed docs/sync/sessions.
- **Hybrid retrieval (`search_space/index.py`, `search_space/embeddings.py`)** — SQLite FTS5 combined with local `BAAI/bge-small-en-v1.5` embeddings via optional `fastembed` (graceful keyword fallback if not installed).
- **Ephemeral Search Space chat (`search_space/chat.py`)** — in-memory sessions (30m idle, 4h cap, 64 chats, 10 turns, 4 tool steps). Cloud-only queries use `openrouter:z-ai/glm-5.3-flash`; any sensitive workspace forces the entire request through local `llama-server` and fails closed if unavailable.
- **Agent history scoping** — `POST /api/history/{tool}` uses ephemeral `x-loom-history` tokens and returns explicit `403` refusal reasons (stale token, restricted mode, inactive run, changed assignment, excluded workspace, or sensitive+cloud mismatch).

### Appearance, Studio & Braille black hole

- **Three visual styles (`static/appearance.js`)** — `exoloom` (**default**: animated portal black hole scene `static/exoloom/scene.html` / `engine.js`, artwork fallback for reduced motion, desktop/mobile video loops, metallic lettering), `legacy`, and `studio`.
- **Studio editor (`static/studio-editor.js`, `static/studio-picker.js`)** — live scene/camera/disk controls, element picker, presets (`blackhole`, `legacy`, `exoloom`, `custom`, `acidburnDark`, `acidburnLight`), up to 50 browser-local saved states, 50-step undo, theme export/import (up to 128 KB), custom workspace icon (up to 256 KB), and server-synced `/api/appearance`.
- **Braille ambience & shaders (`static/studio-braille-bh.js`, `static/braille-loader.js`)** — `flat`/`braille`/`dim`/`full` ambience, scenes (`contours`, `swell`, `aurora`, `peaks`, `blackhole`), WebGL2 Schwarzschild braille black hole with 2D fallback, configurable FPS (`20`/`30`/`60`), and shared braille loading spinners. Asset provenance and font licenses are in [static/exoloom/SOURCE.md](static/exoloom/SOURCE.md).

### Media generation & Canvas

- **Durable media jobs & named model pins ([guide](docs/features/MEDIA_GENERATION.md))** — exposed to tool-capable agents via `loom-agent-control` (15 job/pin tools in `exo/mcp/media_tools.py`), including OpenRouter image/speech/video/music (`OPENROUTER_MEDIA_API_KEY`, separate `$12.50`/`$50` weekly/monthly budgets) and native Antigravity `generate_image` (PNG/JPEG/WebP, verified file + SHA-256). There is currently no standalone browser composer UI for media jobs; Codex native media is unavailable.
- **Interactive Canvas (current behavior)** — the in-UI Canvas iframe pane, meta-root tree thumbnail, progressive LOD zoom, and live `postMessage` SDK (`Loom.send()`, etc.) were **removed** when the docked Subagents workspace replaced the side pane. Backend routes (`exo/web/canvas_routes.py`) remain active: enable/disable Canvas, mint slugs, Tailscale share links, file serving with dotfile and key/cert blocking (`.env`, `.git`, `.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`), and 2,048-entry revision scans. Open Canvas in a separate tab from the Workspace pane (**Open Canvas**). The Canvas toggle inside `#cc-inline-controls` is hidden in Weave mode; Workspace-pane Enable remains available. Code-block preview/popout and artifact preview modals remain active in chat.

### Extensions & custom skills

- **Extension registry (`exo/extensions/`, [guide](docs/features/EXTENSIONS.md))** — manifest schema v1 supporting `service` and `mcp` (http/stdio) entries, approval digests pinning argv/env/MCP/operator config (edits require re-registration), loopback-only URLs, blocked reserved MCP names and `LOOM_*` env keys, and operator profiles for Claude, Codex, Gemini, and Umans.
- **Bundled vs templates:** `extensions/pareto-frontier/exo-extension.json` ships in the repo and powers the Pareto model group. `extensions/comfyui/` is a separate service template, not a built-in attached mode.
- **Custom skills & modules (`exo/web/skill_module_routes.py`)** — browse, create, and delete user skills (`/api/skills`, `/api/skills/create`, `/api/skills/user`), sync/toggle modules (`/api/modules`), and discover builtin commands per harness plus `~/.claude/commands`.

---

## Admin dashboard

`admin_server.py` (default port `3002`) serves a separate single-page dashboard with **11 views** (`static/admin/index.html` + `static/admin/admin-layout.js`):

- **Overview** — instance lifecycle (Main, Test, Named Looms), llama-server controls, **Add Loom instance** ([Named Looms](docs/features/NAMED_LOOMS.md)), and Activity shortcut.
- **Activity** — unified live permission approvals, tracked turns/children across reachable instances, and the **Landed generations** review inbox (latest turn per root thread, up to 100/instance, 2,000 browser-local review keys).
- **Quotas** — subscription quota pools (segmented 5-hour/weekly bars, AGY split into `AGY · Gemini` and `ExoGoo`, burn-rate pace overlay, 80%/90% warnings), **OpenRouter monitoring** (daily 00:00 UTC, weekly aligned to `min(next Monday, 1st 00:00 UTC)`, monthly 1st, provider key cap, optional account credits), and separate **media-key budgets** (`OPENROUTER_MEDIA_API_KEY`).
- **Models & OR** — OpenRouter model overrides and pricing/visibility controls (`model_overrides.json`) plus subagent model order/disabled lists.
- **Usage** — Fleet usage (`day`/`week`/`month`/`year`, frozen snapshots keeping 24), token history chart, all-time provider breakdown, and *"My day in tokens"* scheduled snapshots with PNG/Markdown/JSON export.
- **Extensions** — register, start, stop, and update external workspace extensions.
- **Secrets** — Admin-only **Shared Secrets Vault** (`exo/core/secret_vault.py`, `exo/web/admin_secrets.py`, `static/admin/admin-secrets.js`). Secrets are encrypted at rest with **AES-256-GCM** (random 96-bit IV, AAD-bound to name, scope, and allowlists) in `EXO_STATE_DIR/secrets/`, with Windows DPAPI + owner ACL key protection. Three core scopes: `wide` (default — full Loom), `repos` (selected workspace paths), and `local_only` (local models only), plus optional `allowed_commands` and `allowed_hosts` allowlists. Agents can only discover names/descriptions (`list_secrets`) and execute argument-array commands blindly (`run_with_secrets`) behind a mandatory Loom approval prompt showing command and secret names (never values), with automatic output redaction.
- **Backups** — optional pinned, SHA-256-verified **Backrest 1.14.1** / **restic 0.19.1** ([guide](docs/features/BACKUPS.md)). Disabled by default; 30m interval (5-1440), 20 GiB cap, 0.85/0.70 high/low watermarks, `127.0.0.1:9898`; skips folders while an agent turn is active.
- **Settings** — database folder and Admin access card (`static/admin/admin-security.js`, wired to `/api/admin-auth/*` for password + Authy TOTP setup and browser session management).
- **Diagnostics** — acceptance status, Claude CLI OAuth check/login, disk usage, GGUF list, clear VRAM, `ttyd` status, TLS/PQ runtime report, and legacy Dream controls.
- **Guide** — built-in operating reference *(parts lag behind the current layout)*.

> **Host safety:** Restarting Admin replaces only the dashboard backend; restarting Main controls the chat server. Agents running inside Loom must leave host restarts to the human operator.

---

## Configuration & environment variables

Settings persist in the gitignored `config.json` (under `LOOM_DATA_ROOT` or repo root) and are editable from the UI or Admin. Key source defaults from `exo/core/config.py`:

| Setting | Source default | Description |
| --- | --- | --- |
| `llama_host` | `http://localhost:8000` | Local `llama-server` endpoint |
| `llama_server_exe` | `llama-server` | Path to `llama-server` binary |
| `llama_models_dir` | `C:\LlamaServer\models` | Directory scanned for `.gguf` files (Windows default) |
| `max_context_tokens` | `32768` | Default context budget |
| `verbatim_window` | `6` | Recent turns kept verbatim |
| `temperature` / `top_p` / `top_k` / `min_p` | `1.0` / `0.95` / `20` / `0.0` | Default generation sampling (`nonthinking_*`: `0.7` / `0.8` / `presence_penalty 1.5`) |
| `repeat_penalty` / `presence_penalty` | `1.0` / `0.0` | Repetition and presence penalties |
| `max_tokens` / `weave_max_tokens` | `16384` / `2048` | Default output caps |
| `turn_start_snapshot` | `false` | Pre-turn whole-workspace snapshot (opt-in) |
| `workspace_snapshot_timeout_seconds` | `60` | Snapshot and Canvas preparation timeout |
| `agent_max_concurrent` | `0` (uses env/8) | Override leaf subagent concurrency (`1..32`) |
| `swarm_land_gate` | `""` | Default test command for guarded Mycelium landing |
| `context_preparation_max_calls` / `timeout_seconds` | `32` / `120` | Bounds for destination-owned context preparation |
| `dream_host` | `http://127.0.0.1:8787` | Dream sidecar endpoint |
| `db_path` | `loom.db` | SQLite database path |

Per-model `llama-server` tuning lives in `models_config.json`.

Important environment variables:

| Variable | Default / purpose |
| --- | --- |
| `LOOM_PORT` / `ADMIN_PORT` | Main (`3000`) and Admin (`3002`) ports |
| `LOOM_DB` | Override SQLite database path |
| `LOOM_DATA_ROOT` / `LOOM_INSTANCE_REGISTRY` | Named-instance data directory and registry path |
| `EXO_STATE_DIR` | External state root (`%LOCALAPPDATA%\A Shadow Loom` on Windows; `$XDG_STATE_HOME/a-shadow-loom` or `~/.local/state/a-shadow-loom` elsewhere) |
| `LOOM_SSL_CERT` / `LOOM_SSL_KEY` | Both must exist to enable HTTPS (`certs/cert.pem`, `certs/key.pem`) |
| `LOOM_NETWORK_GATE` / `LOOM_ALLOWED_NETWORKS` | Gate defaults on (loopback + Tailscale `100.64.0.0/10`, `fd7a:115c:a1e0::/48`); `off` disables; add extra CIDRs comma-separated |
| `LOOM_WORKSPACE_RECOVERY_DIR` | External storage for opt-in workspace snapshots |
| `LOOM_EXTENSIONS_DIR` | Override extensions discovery directory |
| `LLAMA_HOST`, `LLAMA_MODEL`, `LLAMA_SERVER_EXE`, `LLAMA_MODELS_DIR`, `LLAMA_CHAT_TEMPLATE_FILE` | Local `llama-server` connection, model, and template |
| `OPENROUTER_API_KEY`, `OPENROUTER_MEDIA_API_KEY`, `OPENROUTER_MANAGEMENT_KEY`, `OPENROUTER_BASE_URL` | OpenRouter LLM key, dedicated media key, optional management key, base URL |
| `OPENROUTER_WEEKLY_LIMIT_USD` / `OPENROUTER_MONTHLY_LIMIT_USD` | OpenRouter LLM spend caps (defaults `$12.50` / `$50.00`) |
| `OPENROUTER_MEDIA_WEEKLY_LIMIT_USD` / `OPENROUTER_MEDIA_MONTHLY_LIMIT_USD` | Separate media-key caps (defaults `$12.50` / `$50.00`; `0` defers to key cap) |
| `OPENROUTER_MAX_PROMPT_PRICE_PER_MTOK` / `OPENROUTER_MAX_COMPLETION_PRICE_PER_MTOK` | Price guards (defaults `$1.00` / `$4.00` per M tokens) |
| `LOOM_ENABLE_GOOSE`, `GOOSE_EXE`, `GOOSE_MODEL_LOOM`, `LOOM_GOOSE_FAST_MODEL`, `LOOM_GOOSE_MODE`, `LOOM_GOOSE_BUILTINS`, `LOOM_GOOSE_PROGRESS_TIMEOUT_SECONDS` | Goose ACP enablement, binary, model override, fast model (`z-ai/glm-5.3-flash`), mode (`approve`), builtins (`developer`), watchdog (`900` s, `0` disables) |
| `LOOM_AGENT_MAX_CONCURRENT`, `LOOM_AGENT_MAX_LOCAL_CONCURRENT`, `LOOM_AGENT_MAX_DEPTH` | Subagent concurrency (`0->8`, clamp `1..32`), local concurrency (`1`), depth (`4`) |
| `LOOM_ENABLE_UMANS` | Opt-in for deprecated Umans models (default `false`) |
| `LOOM_PREPARATION_DURABILITY`, `VISION_MODEL`, `WEAVE_MAX_TOKENS`, `DREAM_*` | Context prep durability, vision helper, Weave output cap (`2048`), Dream sidecar tuning |
| `LOOM_AUTH` | Legacy setting — **cannot** re-enable Main browser pairing while `PAIRING_ENABLED = False` |

---

## Access control & security

- **Network gate (on by default):** both Main and Admin admit only loopback and Tailscale address ranges (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) unless `LOOM_NETWORK_GATE=off` or extra CIDRs are added via `LOOM_ALLOWED_NETWORKS`. Both launchers run Uvicorn with `proxy_headers=False` so the real TCP peer stays authoritative.
- **Main browser pairing is currently disabled in code:** `PAIRING_ENABLED = False` in `exo/web/loom_auth.py:65`. `LOOM_AUTH=on` cannot re-enable pairing without changing that constant. Compatibility routes (`/pair`, `/api/auth/*`) remain in place.
- **Admin authentication (`exo/web/admin_auth.py`):** Admin enforces its own **independent** gate — loopback/Tailscale-only (proxy headers rejected), HTTPS-only, same-origin, password (>=12 chars, scrypt `n=2^17`) + Authy TOTP (replay-guarded counter), 5-code recovery rotation, and revocable sessions (30d TTL / 7d idle). Open `/login` directly on Admin to set it up or sign in.
- **TLS 1.3 + post-quantum KEX (`exo/network/tls.py`):** enforces TLS 1.3 minimum and negotiates/reports `X25519MLKEM768` when OpenSSL >= 3.5. Verified by `tools/check.py pqc` (`tools/pqc_lint.py`), which checks maintained runtime code for legacy TLS versions, weak hashes/ciphers/RSA keys, and unjustified `verify=False` / `CERT_NONE` calls. Loopback-only self-signed local relays require explicit `# pqc-allow: <reason>` annotations.
- **Admin Shared Secrets Vault:** encrypted at rest with Grover-resistant **AES-256-GCM** outside the checkout (`EXO_STATE_DIR/secrets/`). Agents never receive cleartext and cannot mutate vault entries.
- **Relay & agent isolation:** Admin relays approvals using the machine secret (`EXO_STATE_DIR/auth/loom-auth.key`). Agents never receive browser cookies; however, processes running under the **same OS user account** can access local files outside the checkout — use separate OS accounts or a separate gateway if you need hard local isolation.
- **Database safety:** SQLite runs in **WAL mode** with `foreign_keys=ON`, `busy_timeout=30000`, separate `BEGIN IMMEDIATE` write connection, and `wal_checkpoint(TRUNCATE)` on graceful `/shutdown`.

---

## Project structure

See [INDEX.md](INDEX.md) for the full navigation map and `AGENTS.md` files in each subsystem.

```text
server.py / admin_server.py   Main and Admin HTTP/WebSocket entry points
cc_permission_hook.py         Native harness permission-hook entry point
instance_runtime.py           Named-instance launcher (requires LOOM_DATA_ROOT)
exo/
  core/                       Config, SQLite DB, model registry/picker, media contracts
  providers/                  Claude, Codex, AGY, Goose, OpenRouter, Dream, llama.cpp
  generation/                 Turn runners (Claude, Goose, Dream, Weave, OODA, compaction)
  runtime/                    Event bus, subagents, Mycelium Swarm, airlock, media service
  context/                    Replay budgets, checkpoints, continuity, turn recovery
  permissions/                Policy profiles, rules, destructive targets, ACP/CC hooks
  workspace/                  Preimages, pre-delete captures, Canvas, turn preparation
  web/                        HTTP/WS routes, Admin/Main auth, named instances, appearance
  roleplay/                   Weave runtime, world tools, state cards, prompt engine
  metrics/                    Usage activity, fleet compute, snapshots, charts
  backup/                     Backrest/restic installation and supervision
  network/                    TLS 1.3 / PQ helpers, public HTTPS/search
  extensions/                 Extension manifest & lifecycle management
  mcp/                        Stdio MCP servers (agent control, workspace, web, image, cards)
  validation/                 Acceptance identity and report storage
static/                       Plain HTML/CSS/JS frontend (no build step)
search_space/                 Workspace disclosure policy, FTS5 + local embeddings, chat
extensions/                   pareto-frontier (bundled); comfyui (template)
characters/ personas/ lore/   Default Markdown roleplay resources
templates/                    Prompt & chat templates
vendored/                     Read-only diffusion-gemma-server C++ snapshot (not built by Loom)
docs/                         Development, feature, architecture, operations & agent guides
tests/ / formal/ / tools/     12 test suites, 6 Lean 4.33.1 proof projects, check runner
```

---

## Validation & formal proofs

Use `C:\Python314\python.exe` on Windows (see [docs/development.md](docs/development.md)):

```powershell
C:\Python314\python.exe tools/check.py audit    # test & proof inventory check
C:\Python314\python.exe tools/check.py syntax   # Python AST + Node JS syntax
C:\Python314\python.exe tools/check.py pqc      # post-quantum crypto & TLS hygiene lint
C:\Python314\python.exe tools/check.py test     # offline Python/browser + Node suites
C:\Python314\python.exe tools/check.py formal   # Lean 4.33.1 proofs + exact oracle diff
```

- **Test inventory (`tests/suites.toml`):** 12 suites (11 offline + opt-in `native`).
- **Formal proofs (`formal/projects.toml`):** 6 Lean 4.33.1 projects — `permission_policy`, `coordination`, `agent_access`, `search_space`, `portable_context`, and `media_jobs`.
- **Isolated acceptance:** `tools/check.py acceptance lifecycle permission` ([lifecycle](docs/operations/LIFECYCLE_PREFLIGHT.md), [permission](docs/features/PERMISSION_POLICY.md#pre-deployment-acceptance)).
- **CI (`.github/workflows/checks.yml`):** runs on `windows-latest` with Python 3.14 and Node.js 22 across inventory, syntax, offline suite matrix, Lean proofs, and both acceptance preflights.
- **Optional model review:** [Adversarial review](docs/features/ADVERSARIAL_REVIEW.md) (`tools/adversarial_review.py`).

---

## Known limitations & rough edges

This list reflects the live code as audited:

- **Plan/Act UI toggle removed:** `static/index.html` has no permission-mode selector and frontend code forces `cc_permission_mode='default'` (backend still honors stored mode and renders `plan_ready`).
- **Weave repetition detection:** config thresholds remain, but active repetition detection is not implemented (commented vestige in `weave_turn.py`).
- **Character card parser:** supports `personality`, `scenario`, `greeting`, and `example messages` (not `appearance`, `goals`, or `relationships` headings).
- **Canvas iframe dead code:** `static/chat/canvas.js` retains unreachable iframe/poll/postMessage code; use **Open Canvas** to view generated Canvas sites in a separate tab.
- **Browser pairing disabled:** Main pairing is turned off via `PAIRING_ENABLED = False` (`exo/web/loom_auth.py:65`).
- **`mcp_search_space.py` wiring:** standalone server helper has no server launch path setting `LOOM_SEARCH_WORKSPACE_KEYS`.
- **Hardcoded Windows defaults:** `llama_models_dir` and `dream_*` defaults point to Windows-specific paths; override them in `config.json` or `.env`.
- **Packaging & deps:** `llama-cpp-python` is listed in `requirements.txt` but unused by runtime code; `pytest`/`pytest-asyncio` are included in `requirements.txt`; `fastembed`, `bcrypt`, and `qrcode` are lazy-imported optional dependencies.
- **Cert checks:** server TLS checks test file existence and OpenSSL/PQ capability, not certificate expiry or chain validity.

---

## Credits

- Black hole raytracer based on [pyokosmeme/black-hole](https://github.com/pyokosmeme/black-hole)
- OODA scaffolding inspired by [metacog](https://github.com/inanna-malick/metacog) and [popup-mcp](https://tidepool.leaflet.pub/3mcbegnuf2k2i)
