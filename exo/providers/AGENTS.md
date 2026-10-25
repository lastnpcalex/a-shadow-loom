# providers: agent map

Native harness and model-server client adapters. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [claude_client.py](claude_client.py) | Claude Code CLI subprocess wrapper; NDJSON stream parser, fork-every-turn sessions; also the umans launch path (`use_umans=True`, same CLI at `api.code.umans.ai`) |
| [codex_client.py](codex_client.py) | ChatGPT Codex app-server subprocess wrapper; JSONL protocol, generic MCP attachment |
| [gemini_client.py](gemini_client.py) | Antigravity (agy) CLI subprocess wrapper; plain text mode, log error scanning |
| [goose_client.py](goose_client.py) | Goose ACP subprocess wrapper for Loom. |
| [llama_client.py](llama_client.py) | llama-server client; OpenAI-compatible /v1/chat/completions, vision, model resolution |
| [dream_client.py](dream_client.py) | Async HTTP client for the Dream Hermes sidecar (nuspy DiffusionGemma OpenAI adapter). |
| [openrouter_client.py](openrouter_client.py) | OpenRouter helpers for remote Loom/Weave models. |
| [anthropic_dream_router.py](anthropic_dream_router.py) | Anthropic Messages API shim for the Dream DiffusionGemma sidecar. |
| [provider_quota_sources.py](provider_quota_sources.py) | Zero-generation quota readers for installed Claude and AGY. |
| [provider_usage.py](provider_usage.py) | Quota telemetry only: no prompts, threads, credentials, or raw errors in output. |


Validation: `C:\Python314\python.exe tools/check.py test --suite providers --suite lifecycle`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
