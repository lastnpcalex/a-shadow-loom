# backup: agent map

Optional whole-workspace backups through an existing engine. Loom never
implements backup storage itself. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [folders.py](folders.py) | Which folders: merge of instance workspace catalogs, OneDrive/validity checks, bounded size measurement, one-time narrow defaults, nesting (covered / excluded) and plan derivation |
| [backrest.py](backrest.py) | Pinned, checksum-verified Backrest + restic install; Backrest config generation that preserves generated fields; loopback launch argv; GetOperations status summary; repository disk size |

Validation: `C:\Python314\python.exe tools/check.py test --suite permissions` (workspace preservation).
Run commands from the repository root. Tests use isolated state and fake
downloads; never fetch releases or start Backrest from a test.
