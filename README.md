<p align="center">
  <img src="static/exoloom/reference.png" alt="EXOLOOM — cyan black hole above a reflected grid in a purple nebula">
</p>

<p align="center"><img src="static/exoloom/wordmark.png" alt="EX umbra Omnia" width="900"></p>

# EX umbra Omnia

A self-hosted web app that stores AI coding and chat sessions as a **branching tree** instead of a straight line. Start a task on one agent, fork a reply, hand the same branch to a different harness or local model, and keep every attempt.

Browser tabs show `EXO: <workspace title>`. Under the hood, the repo (`a-shadow-loom`), `LOOM_*` environment variables, and API routes keep the project's earlier **Loom** name for compatibility.

**Who it's for:** people already running agent CLIs (`claude`, `codex`, `agy`, `goose`) or local `llama.cpp` models who want one browser UI across all of them. If you just want a hosted chat box, this is overkill.

---

## What makes it different

### <img src="static/exoloom/tree-root.svg" width="20" align="absmiddle" alt=""> Branching conversations

Every conversation is stored as a tree in SQLite. Regenerate without overwriting the old answer, edit an earlier message to create a fork, and compare runs from different models side by side.

### <img src="static/exoloom/tree-root.svg" width="20" align="absmiddle" alt=""> Working directories

Each chat attaches to a real local folder or git repo. Agents work directly inside that workspace, tool approvals route to your browser (even from a phone over Tailscale), and preimage/snapshot checks track edits during parallel runs.

### <img src="static/exoloom/icon.svg" width="20" align="absmiddle" alt=""> Multi-agent hand-offs

You are not locked to the model you started with. Fork or continue a branch across Claude Code, ChatGPT Codex, Antigravity (`agy`), Goose ACP, direct OpenRouter, Dream, or local `llama.cpp` GGUFs without starting over in a different terminal. Continuity, attachments, and permission prompts carry over between harnesses.

### <img src="static/exoloom/mycelium-fruiting-body.svg" width="20" align="absmiddle" alt=""> Multi-harness mycelium

Spawn durable subagents or coordinate a **mycelium** team across multiple harnesses and models in parallel. Workers share a message board, isolate write scopes in separate worktrees when editing code, and stay visible in the Agents panel after your main turn ends.

### <img src="static/exoloom/chrome-diamond.svg" width="20" align="absmiddle" alt=""> Agentic searchable space

Agents and users can search past conversations and recorded tool outputs across workspaces using SQLite FTS5 and optional local embeddings. Per-workspace disclosure policies control whether cloud models may retrieve local threads ([guide](docs/features/SEARCH_SPACE.md)).

### Canvas

Enable Canvas on a workspace and agents can build live, interactive HTML/JS pages right inside `canvas/index.html` with no extra dev server. Open it straight from the chat header to review prototypes, dashboards, or diagrams as they change ([guide](docs/features/CANVAS_GUIDE.md)). Older `Loom.send(` bridge calls are retired in favor of plain workspace pages.

### Extensions

Register workspace-owned services and MCP servers with an `exo-extension.json` manifest. Manifests pin launch commands and environment keys for approval, stay loopback-only, and work alongside custom skills and prompt modules ([guide](docs/features/EXTENSIONS.md)).

---

## Quick start

You need **Python 3.11+** (developed on Windows with Python 3.14), **Node.js 22+**, and **at least one provider** from the table below.

```powershell
git clone https://github.com/lastnpcalex/a-shadow-loom.git
cd a-shadow-loom

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

On macOS/Linux, use `.venv/bin/python` instead of `.\.venv\Scripts\python.exe`.

Open **`http://localhost:3000`**, pick a working directory, choose an installed harness/model, and send a message.

To run the optional Admin dashboard on port `3002` (requires HTTPS certs; see [Security & access](#security--access)):

```powershell
.\.venv\Scripts\python.exe admin_server.py
```

A fresh clone only includes source code, schemas, templates, and tests. You bring your own `.env` / API keys, provider CLI logins, `config.json`, model files, SQLite databases, and TLS certs.

---

## Providers

| Provider | How it runs | What you need |
| --- | --- | --- |
| **Claude Code** | `claude` CLI | Authenticated `claude` on `PATH` |
| **ChatGPT Codex** | `codex` app-server | Authenticated `codex` CLI |
| **Antigravity (`agy`)** | `agy` CLI over ACP | Authenticated `agy` CLI |
| **Goose ACP** | `goose` over ACP (OpenRouter, local, or Dream) | `goose` on `PATH` or `GOOSE_EXE` |
| **OpenRouter** | Direct API / Claude-compatible shim | `OPENROUTER_API_KEY` |
| **Local models** | `llama-server` (also powers Weave roleplay/writing mode) | `llama-server` + GGUF model |
| **Dream** | DiffusionGemma sidecar | Sidecar binary/model + `DREAM_*` config |

Older **Hermes**, **Dream Space**, and **Prometheus** modes are retired (old threads remain readable). The legacy **Umans** provider is hidden unless you set `LOOM_ENABLE_UMANS=true`.

---

## Security & access

- **Loopback and Tailscale by default.** Both servers bind `0.0.0.0`, but the network gate rejects non-loopback, non-Tailscale peers unless you turn it off (`LOOM_NETWORK_GATE=off`) or allow extra CIDRs (`LOOM_ALLOWED_NETWORKS`). Proxy headers are ignored so the real TCP peer wins.
- **HTTP vs. HTTPS.** Without SSL certs (`certs/cert.pem` + `certs/key.pem`, or `LOOM_SSL_CERT` / `LOOM_SSL_KEY`), the main chat server starts on HTTP (`:3000`). **Admin (`:3002`) refuses non-HTTPS requests** until certs are configured. When certs exist, both use **TLS 1.3 minimum** (with post-quantum `X25519MLKEM768` when OpenSSL 3.5+ is available).
- **Auth.** Main browser pairing is currently disabled in code (`PAIRING_ENABLED = False`). Admin uses its own mandatory password + TOTP login at `/login` over HTTPS.
- **Permissions.** New conversations default to `trusted` (configurable via `default_permission_profile` in `config.json`; older migrated rows default to `balanced`). Sensitive actions still route to the browser approval UI.
- **Shared secrets & broker.** Admin includes an encrypted AES-256-GCM secrets vault (DPAPI key wrapping on Windows) with scoped access (`wide`, `repos`, `local_only`) and an optional isolated `exo-secrets` broker for HTTP requests and flag-locked SSH ([guide](docs/agents/man/secrets-and-pqc.md)). Remember that processes running under the **same OS user** can still read local files — use the broker or a separate OS account for hard isolation.
- **PQC checks.** `tools/check.py pqc` checks runtime code for legacy TLS versions, weak hashes/ciphers, and unannotated `verify=False` / `CERT_NONE` calls.

---

## Project layout & docs

See [INDEX.md](INDEX.md) for the full map and subsystem guides. Configuration options and environment variables are documented in [docs/development.md](docs/development.md) and [exo/core/config.py](exo/core/config.py).

```text
server.py / admin_server.py   Main (:3000) and Admin (:3002) entry points
cc_permission_hook.py         Tool permission bridge for agent CLIs
exo/                          Core, providers, generation, runtime, permissions, web, secrets broker
search_space/                 Scoped FTS5 + local embedding search
static/                       Plain HTML/CSS/JS UI (no build step)
extensions/                   Bundled Pareto Frontier model group + ComfyUI service template
docs/                         Feature, architecture, operations & agent guides
tests/ / formal/ / tools/     Test suites, Lean 4 proofs, check runner
```

---

## Checks

Run checks with your virtual environment interpreter:

```powershell
.\.venv\Scripts\python.exe tools/check.py audit    # test, proof & doc link inventory
.\.venv\Scripts\python.exe tools/check.py syntax   # Python AST + Node JS checks
.\.venv\Scripts\python.exe tools/check.py pqc      # PQC & TLS hygiene lint
.\.venv\Scripts\python.exe tools/check.py test     # offline Python, JS & browser suites
.\.venv\Scripts\python.exe tools/check.py formal   # 6 Lean 4 proof projects + generated oracle diffs
```

CI ([checks.yml](.github/workflows/checks.yml)) runs `audit`, `syntax`, `pqc`, all 6 Lean proofs, and non-browser suites on every PR. The full Playwright browser and isolated lifecycle/permission acceptance checks run on `braid`/`main` pushes (the default branch is `braid`), PRs labeled `full-ci`, weekly schedule, or manual dispatch.

---

## Known rough edges

- **Windows-first defaults:** CI, default model paths, and the optional `setup_secret_broker.ps1` script target Windows. Override paths in `config.json` or `.env` on other platforms.
- **Optional heavy dependencies:** `fastembed`, `bcrypt`, and `qrcode` are imported lazily; `llama-cpp-python` is listed in `requirements.txt` but unused by runtime code.
- **TLS cert validation:** startup checks cert file existence and OpenSSL/PQ capability, not certificate expiry or chain validity.

---

## License

No license file is currently included in this repository. All rights remain with the author unless a license is added.

## Credits

- Black hole raytracer based on [pyokosmeme/black-hole](https://github.com/pyokosmeme/black-hole)
- Local roleplay reasoning loop inspired by [metacog](https://github.com/inanna-malick/metacog) and [popup-mcp](https://tidepool.leaflet.pub/3mcbegnuf2k2i)
