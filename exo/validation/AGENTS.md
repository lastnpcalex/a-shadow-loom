# validation: agent map

Acceptance source identity and report publication. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [acceptance_status.py](acceptance_status.py) | Lifecycle-acceptance identity and published-result status. |


Validation: `C:\Python314\python.exe tools/check.py test --suite contracts`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
