# core: agent map

Configuration, database, model metadata and machine state. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [config.py](config.py) | Configuration dataclass; env vars, config.json persistence, `_PERSISTED_KEYS`, and `refresh()` for a file changed by another writer |
| [instance_config.py](instance_config.py) | Machine-wide OpenRouter settings carried into every instance's config.json on save, creation and start |
| [subagent_order.py](subagent_order.py) | Validated machine-wide child-model order in each instance's config.json; merge-writes preserve other keys |
| [database.py](database.py) | SQLite schema; conversations, messages, summaries, branches, state tables |
| [exo_state.py](exo_state.py) | External machine-state root for features that must never write into a project checkout |
| [machine_settings.py](machine_settings.py) | Allowlisted Admin settings, with labels shared by API and browser. |
| [model_registry.py](model_registry.py) | Shared selector/harness routes, metadata validation, browser bootstrap, and catalog projections |
| [media_contract.py](media_contract.py), [media_store.py](media_store.py), [media_budget.py](media_budget.py) | Shared media validation, instance WAL jobs/pins/assets and machine-wide Decimal liabilities |
| [model_picker.py](model_picker.py) | User picker curation over the catalog: validation, projection, dormant references and revisioned per-instance storage |
| [model_context.py](model_context.py) | Registry-backed model classification and legacy context-threshold compatibility helpers |
| [asyncio_compat.py](asyncio_compat.py) | Bounded Windows asyncio workaround, shared by imported and CLI servers. |


Validation: `C:\Python314\python.exe tools/check.py test --suite storage --suite providers`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
