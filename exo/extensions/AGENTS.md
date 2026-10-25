# extensions: agent map

Generic extension manifests and verified process management. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [managed_extensions.py](managed_extensions.py) | User-registered workspace manifest references plus verified generic process lifecycle |
| [extension_stdio.py](extension_stdio.py) | Per-session stdio launcher; preserves an extension's cwd and standard streams across native harnesses |


Validation: `C:\Python314\python.exe tools/check.py test --suite extensions`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
