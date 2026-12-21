# network: agent map

Public HTTPS and search helpers. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [public_https.py](public_https.py) | Fail-closed TLS for Internet callers, independent of Windows' root store. |
| [public_search.py](public_search.py) | DDGS search with an exclusive certifi trust store. |
| [tls.py](tls.py) | TLS 1.3 enforcement and post-quantum key-agreement helpers for Loom servers/clients. |


Validation: `C:\Python314\python.exe tools/check.py test --suite storage`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
