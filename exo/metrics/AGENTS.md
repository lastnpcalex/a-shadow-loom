# metrics: agent map

Read-only usage aggregation, charts and child accounting. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [usage_activity.py](usage_activity.py) | Machine request dashboard, charts and automatic daily snapshots using the Fleet accounting sources. |
| [usage_activity_chart.py](usage_activity_chart.py) | Bounded calendar chart buckets and independent harness/backend categories. |
| [usage_activity_children.py](usage_activity_children.py) | Token-only, deletion-safe projection of durable child attempts. |
| [usage_activity_store.py](usage_activity_store.py) | Token-only retention and immutable daily reports owned by Usage Activity. |
| [usage_fleet.py](usage_fleet.py) | Fleet ledger across every registered instance DB plus the CLIs' own session logs; calendar day/ISO-week/month windows with a partial flag. |
| [provider_tally.py](provider_tally.py) | One small SQLite tally of what the provider CLIs spent: each session log read once under one canonical path, a forked Codex rollout's replayed history skipped, windows answered from the db, history survives pruning; a versioned one-time repair fixes rows stored before those rules. |
| [usage_compute.py](usage_compute.py) | Shared request history and Fleet totals: once per harness, cache included, with per-source provenance. |
| [usage_snapshots.py](usage_snapshots.py) | Admin-owned frozen fleet snapshots for day, week and month. |


Validation: `C:\Python314\python.exe tools/check.py test --suite lifecycle`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
