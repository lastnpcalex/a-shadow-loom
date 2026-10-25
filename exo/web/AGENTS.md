# web: agent map

Authentication, named instances and browser settings. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [admin_auth.py](admin_auth.py) | Password + Authy login for Admin, independent of Main's legacy pairing. |
| [admin_auth_store.py](admin_auth_store.py) | Independent Admin credentials, replay protection and persistent browser sessions. |
| [loom_auth.py](loom_auth.py) | Loopback/Tailscale network gate, opt-in paired-browser cookie, machine relay secret (always required for admin approvals); agent-channel route allowlist lives in `server.py` |
| [loom_auth_store.py](loom_auth_store.py) | Persistent, individually revocable browser sessions and one-use recovery codes. |
| [loom_instances.py](loom_instances.py) | Named Loom instances owned by one Admin; never copies a live database. |
| [visual_settings.py](visual_settings.py) | Non-secret shared background preset; only authenticated Admin can write. |


Validation: `C:\Python314\python.exe tools/check.py test --suite storage --suite interface`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
