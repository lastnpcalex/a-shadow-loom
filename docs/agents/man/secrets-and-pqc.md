# Shared secrets and post-quantum cryptography

## Admin-managed shared secrets

Admin owns the shared secrets vault under machine-local state (`EXO_STATE_DIR/secrets/`, encrypted at rest with AES-256-GCM + random 96-bit IV, AAD-bound to name, scope, and allowlists, with Windows DPAPI + owner ACL key protection). Agents cannot add, edit, delete, reveal, or re-scope secrets.

- **Scopes:** `wide` (default — full Loom), `repos` (selected workspace/repo paths), and `local_only` (local models only). Optional `allowed_commands` and `allowed_hosts` restrict executable basenames and target hosts.
- **Discover:** call `loom-agent-control.list_secrets` to list authorized names, short descriptions, kinds, scopes, and allowlists. No cleartext is ever returned.
- **Blind use:** call `loom-agent-control.run_with_secrets(command=[...], secret_names={"ENV_VAR": "SECRET_NAME"}, timeout_sec=60)`. Every call prompts for explicit Loom approval showing command and secret names (never values). The Admin broker runs an argument-array command (`shell=False`) with injected env vars and redacts raw, stripped, base64, URL-encoded, and JSON-escaped variants from output.
- Never print, commit, hardcode, or ask the user to paste cleartext secrets into chat or repository files.

## Post-quantum cryptography default

- **Transport:** enforce TLS 1.3 minimum (`ssl.TLSVersion.TLSv1_3`) with hybrid post-quantum key exchange (`X25519MLKEM768` with `X25519` fallback on OpenSSL 3.5+). Never downgrade TLS minimums or disable certificate verification outside documented loopback-only local relays (`# pqc-allow: <reason>`).
- **Asymmetric crypto:** prefer hybrid/PQ standards (ML-KEM, ML-DSA) over RSA < 3072 or standalone classical schemes for new designs.
- **Symmetric / hashing / passwords:** use AES-256-GCM, ChaCha20-Poly1305, SHA-256+, and scrypt/Argon2. Avoid MD5, SHA-1, DES, RC4, Blowfish, ECB mode, and PKCS1v15.
- **Lint:** run `tools/check.py pqc` after changing TLS, auth, crypto, or secret-handling code.
