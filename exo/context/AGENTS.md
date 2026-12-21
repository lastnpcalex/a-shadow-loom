# context: agent map

Context budgets, native continuity, checkpoints and recovery. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [context_checkpoints.py](context_checkpoints.py) | Revision-bound checkpoint storage, cursor-checked manual boundaries and exact-branch evidence retrieval |
| [context_chunking.py](context_chunking.py) | Deterministic bounded chunking and fragment construction for portable context. |
| [context_manager.py](context_manager.py) | Token counting; context window management, incremental summarization routing |
| [context_preparation.py](context_preparation.py) | Destination-owned preparation transport and incremental coordinator. |
| [context_runtime.py](context_runtime.py) | Shared handoff/manual-checkpoint binding, native retrieval renewal, budgets, and fail-closed limit enforcement |
| [context_scope_lifetime.py](context_scope_lifetime.py) | Ephemeral task ownership for retrieval capabilities; long turns retain access, completion/cancel/restart revoke it |
| [context_summary.py](context_summary.py) | Bounded continuity summary requests against an explicit backend; automatic local GPU summarizer retired |
| [continuity_engine.py](continuity_engine.py) | Harness-neutral fresh-context/checkpoint planning; native continuation bypasses replay work |
| [replay_budget.py](replay_budget.py) | Fresh-agent payload admission; destination capacity, instruction/tool/output reserves; native resumes bypass the gate |
| [provider_contract.py](provider_contract.py) | Provider-independent native-session boundary selection; prevents A → B → A from reviving a stale harness session |
| [continuity_preview.py](continuity_preview.py) | Read-only pre-send preview of that same resume rule for the composer notice; never admits, launches or persists |
| [turn_recovery.py](turn_recovery.py) | Shared bounded overflow-continuation gate, recorded tool outcomes, teardown/stop checks and attempt-scoped tool identities |
| [child_context.py](child_context.py) | Child-owned event-prefix adapter for that same engine; explicit recovery, separate checkpoint/retrieval storage, no parent-tree replay |
| [local_context_guard.py](local_context_guard.py) | Per-run llama-server request admission and explicit context summaries. |
| [preparation_errors.py](preparation_errors.py) | Narrow preparation-failure taxonomy. |

Preserve native-session boundaries, budgets, exact branch retrieval and recorded outcomes.
Modeled changes require portable_context proofs and matching conformance tests.

Validation: `C:\Python314\python.exe tools/check.py test --suite continuity`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
