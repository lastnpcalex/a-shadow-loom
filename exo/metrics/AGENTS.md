# metrics: agent map

Read-only usage aggregation, charts and child accounting. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [usage_activity.py](usage_activity.py) | Modular footer-token activity dashboard and daily snapshots. |
| [usage_activity_chart.py](usage_activity_chart.py) | Bounded calendar chart buckets and independent harness/backend categories. |
| [usage_activity_children.py](usage_activity_children.py) | Token-only, deletion-safe projection of durable child attempts. |
| [usage_activity_store.py](usage_activity_store.py) | Token-only retention and immutable daily reports owned by Usage Activity. |


Validation: `C:\Python314\python.exe tools/check.py test --suite lifecycle`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
