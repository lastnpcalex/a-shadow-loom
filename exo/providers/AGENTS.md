# providers: agent map

Native harness and model-server client adapters. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [claude_client.py](claude_client.py) | Claude Code CLI subprocess wrapper; NDJSON stream parser, fork-every-turn sessions; also the umans launch path (`use_umans=True`, same CLI at `api.code.umans.ai`) |
| [codex_client.py](codex_client.py) | ChatGPT Codex app-server subprocess wrapper; JSONL protocol, generic MCP attachment |
| [workspace_mcp.py](workspace_mcp.py) | Explicit run identity and workspace bridge configuration for ordinary Codex children |
| [codex_capabilities.py](codex_capabilities.py) | Thread-scoped, bounded required-reader advertisement check before Codex child task submission; not execution or permission evidence |
| [gemini_client.py](gemini_client.py) | Antigravity (agy) ACP JSON-RPC subprocess wrapper; PreToolUse hook boundary, per-session MCPs, log error scanning |
| [goose_client.py](goose_client.py) | Goose ACP subprocess wrapper for Loom. |
| [llama_client.py](llama_client.py) | llama-server client; OpenAI-compatible /v1/chat/completions, vision, model resolution |
| [dream_client.py](dream_client.py) | Async HTTP client for the Dream sidecar (DiffusionGemma OpenAI adapter). |
| [media_openrouter.py](media_openrouter.py) | Endpoint-specific image, speech and asynchronous video contracts, discovery and credential-safe bounded transport |
| [media_audio.py](media_audio.py) | Ordered chat-audio SSE collection and explicit music-model semantics; verified binary output required |
| [openrouter_client.py](openrouter_client.py) | OpenRouter helpers for remote Loom/Weave models. |
| [anthropic_dream_router.py](anthropic_dream_router.py) | Anthropic Messages API shim for the Dream DiffusionGemma sidecar. |
| [provider_quota_sources.py](provider_quota_sources.py) | Zero-generation quota readers for installed Claude and AGY. |
| [provider_usage.py](provider_usage.py) | Quota telemetry only: no prompts, threads, credentials, or raw errors in output. |


Validation: `C:\Python314\python.exe tools/check.py test --suite providers --suite lifecycle`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
