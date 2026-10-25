# roleplay: agent map

Weave, OODA, roleplay prompts and local-model dispatch. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [prompt_engine.py](prompt_engine.py) | System prompt assembly; style nudges, repetition detection, `assemble_prompt()` |
| [local_llm.py](local_llm.py) | Dispatcher for local-model backend (Weave/OODA); routes to llama_client |
| [local_tools.py](local_tools.py) | Tool definitions for local-mode agents; read_file, write_file, list_dir |
| [local_summary.py](local_summary.py) | Deprecated/retired stub; superseded by local_context_guard for local llama-server compactification |
| [ooda_harness.py](ooda_harness.py) | OODA loop harness for Weave RP; XML parser, state executors, single-pass generation with repair fallback |
| [weave_capabilities.py](weave_capabilities.py) | Explicit bounded probes for reasoning-budget API variants. |
| [weave_runtime.py](weave_runtime.py) | Direct llama-server RP runtime: admitted requests and bounded native tools. |
| [weave_settings.py](weave_settings.py) | Validated, inheritable local RP controls. No model calls or persistence. |
| [weave_store.py](weave_store.py) | Versioned, source-bound RP memory; writes are atomic with the finished prose. |


Validation: `C:\Python314\python.exe tools/check.py test --suite roleplay`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
