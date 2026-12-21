# Isolated secrets broker: agent map

Runs as a dedicated locked-down Windows standard user (`exo-secrets`) installed
under an admin-owned read-only directory (`C:\Program Files\ExoSecretBroker\`).
Loom and agents may only submit requests and poll with a per-request `poll_token`;
only the human in the broker's own authenticated TLS 1.3 UI may approve, deny, or
manage secrets and SSH host aliases.

| File | Responsibility |
| --- | --- |
| [core.py](core.py) | DPAPI+AES-256-GCM vault, TOTP auth, canonical request state machine, pinned-IP HTTP/TLS 1.3 executor, flag-locked SSH executor, redaction, manifest check |
| [server.py](server.py) | Standalone stdlib HTTPS TLS 1.3 server with minimal Approve & Manage UI |
| [client.py](client.py) | SPKI-pinned loopback client for Loom to submit/poll requests and read metadata |

Setup script: [setup_secret_broker.ps1](../../tools/setup_secret_broker.ps1).
Tests: [test_secrets_broker.py](../../tests/test_secrets_broker.py).
Read [root rules](../../AGENTS.md) and [exo/AGENTS.md](../AGENTS.md).
