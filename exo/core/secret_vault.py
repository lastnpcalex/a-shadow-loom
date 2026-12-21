"""Admin-managed shared secrets vault with AES-256-GCM encryption at rest and blind execution."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from exo.core import exo_state

SECRET_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
HOST_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
CMD_RE = re.compile(r"^[a-z0-9._+-]{1,64}$")

ALLOWED_SCOPES = frozenset({"wide", "repos", "local_only", "trees"})
ALLOWED_KINDS = frozenset({"env", "token", "ssh_credential", "api_key"})

MAX_SECRETS = 256
MAX_VALUE_BYTES = 32 * 1024
MAX_DESC_CHARS = 240
MAX_OUTPUT_BYTES = 128 * 1024
MAX_TIMEOUT_SEC = 300
MAX_ALLOWLIST_ITEMS = 32

_RESERVED_ENV_PREFIXES = ("LOOM_AUTH", "LOOM_RELAY", "EXO_ADMIN")
_RESERVED_ENV_NAMES = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
    "PYTHONPATH", "PYTHONSTARTUP", "NODE_OPTIONS", "COMSPEC", "PATH",
})
_WIN_EXEC_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
_DPAPI_PREFIX = b"dpapi:"

_LOCK = threading.RLock()


class SecretVaultError(ValueError):
    """Safe error message that never includes secret cleartext."""


def _vault_dir() -> Path:
    return exo_state.state_path("secrets")


def _vault_key_path() -> Path:
    return _vault_dir() / "vault.key"


def _vault_file_path() -> Path:
    return _vault_dir() / "vault.json"


def _chmod_private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _secure_vault_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            from exo.web import admin_auth_store

            admin_auth_store._secure_directory(directory)
        except Exception:
            # Best-effort hardening; DPAPI still wraps the key bytes on Windows.
            pass
    else:
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass


def _wrap_key_bytes(key: bytes) -> bytes:
    if os.name == "nt":
        try:
            from exo.web import admin_auth_store

            protected = admin_auth_store._protect(key, decrypt=False)
            return _DPAPI_PREFIX + base64.b64encode(protected)
        except Exception:
            pass
    return base64.b64encode(key)


def _unwrap_key_bytes(raw: bytes) -> tuple[bytes, bool]:
    """Return `(key_bytes, needs_migration)` for DPAPI-wrapped or legacy base64 keys."""
    stripped = raw.strip()
    if stripped.startswith(_DPAPI_PREFIX):
        if os.name != "nt":
            raise SecretVaultError("Vault key is DPAPI-protected and can only be unlocked on Windows")
        from exo.web import admin_auth_store

        blob = base64.b64decode(stripped[len(_DPAPI_PREFIX):], validate=True)
        key = admin_auth_store._protect(blob, decrypt=True)
        if len(key) != 32:
            raise SecretVaultError("Vault key must be 32 bytes (AES-256)")
        return key, False
    key = base64.b64decode(stripped, validate=True)
    if len(key) != 32:
        raise SecretVaultError("Vault key must be 32 bytes (AES-256)")
    return key, (os.name == "nt")


def _write_atomic(path: Path, encoded: bytes, *, prefix: str) -> None:
    _secure_vault_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        _chmod_private(Path(tmp_name))
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    _chmod_private(path)


def _load_or_create_key(*, create: bool) -> bytes | None:
    key_path = _vault_key_path()
    if key_path.is_file():
        try:
            key, needs_migration = _unwrap_key_bytes(key_path.read_bytes())
        except SecretVaultError:
            raise
        except Exception as exc:
            raise SecretVaultError("Vault key is corrupted") from exc
        if needs_migration:
            try:
                _write_atomic(key_path, _wrap_key_bytes(key), prefix=".vault-key-")
            except Exception:
                pass
        return key
    if not create:
        return None
    key = os.urandom(32)
    _write_atomic(key_path, _wrap_key_bytes(key), prefix=".vault-key-")
    return key


def key_protection_status() -> str:
    key_path = _vault_key_path()
    if key_path.is_file() and key_path.read_bytes().strip().startswith(_DPAPI_PREFIX):
        return "Windows DPAPI + owner ACL"
    return "DPAPI on Windows / owner-only perms elsewhere" if os.name == "nt" else "owner-only perms (0600)"


def normalize_repo_path(value: str) -> str:
    resolved = str(Path(value).expanduser().resolve(strict=False))
    if resolved.endswith(("\\", "/")) and len(resolved) > 3:
        resolved = resolved.rstrip("\\/")
    return os.path.normcase(resolved)


def _aad(
    name: str,
    scope: str,
    allowed_trees: list[int],
    allowed_repos: list[str],
    allowed_commands: list[str],
    allowed_hosts: list[str],
    *,
    legacy: bool = False,
) -> bytes:
    if legacy:
        return json.dumps(
            [name, scope, sorted(set(int(t) for t in allowed_trees))],
            separators=(",", ":"),
        ).encode("utf-8")
    return json.dumps(
        [
            name,
            scope,
            sorted(set(int(t) for t in allowed_trees)),
            sorted(set(normalize_repo_path(r) for r in allowed_repos)),
            sorted(set(c.lower() for c in allowed_commands)),
            sorted(set(h.lower() for h in allowed_hosts)),
        ],
        separators=(",", ":"),
    ).encode("utf-8")


def _encrypt(
    key: bytes,
    name: str,
    scope: str,
    allowed_trees: list[int],
    allowed_repos: list[str],
    allowed_commands: list[str],
    allowed_hosts: list[str],
    value: str,
) -> tuple[str, str]:
    nonce = os.urandom(12)
    aad = _aad(name, scope, allowed_trees, allowed_repos, allowed_commands, allowed_hosts)
    ct = AESGCM(key).encrypt(nonce, value.encode("utf-8"), aad)
    return base64.b64encode(nonce).decode("ascii"), base64.b64encode(ct).decode("ascii")


def _decrypt(
    key: bytes,
    name: str,
    scope: str,
    allowed_trees: list[int],
    allowed_repos: list[str],
    allowed_commands: list[str],
    allowed_hosts: list[str],
    nonce_b64: str,
    ct_b64: str,
    *,
    aad_version: int = 2,
) -> str:
    nonce = base64.b64decode(nonce_b64, validate=True)
    ct = base64.b64decode(ct_b64, validate=True)
    aad = _aad(
        name,
        scope,
        allowed_trees,
        allowed_repos,
        allowed_commands,
        allowed_hosts,
        legacy=(aad_version < 2),
    )
    try:
        plain = AESGCM(key).decrypt(nonce, ct, aad)
    except Exception as exc:
        raise SecretVaultError(f"Secret '{name}' failed integrity verification") from exc
    return plain.decode("utf-8")


def _load_raw() -> dict[str, Any]:
    path = _vault_file_path()
    if not path.is_file():
        return {"version": 2, "cipher": "AES-256-GCM", "secrets": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SecretVaultError("Vault file is unreadable") from exc
    if not isinstance(data, dict) or not isinstance(data.get("secrets"), dict):
        raise SecretVaultError("Vault file has unexpected structure")
    return data


def _save_raw(data: dict[str, Any]) -> None:
    encoded = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _write_atomic(_vault_file_path(), encoded, prefix=".vault-")


def validate_name(name: Any) -> str:
    if not isinstance(name, str):
        raise SecretVaultError("Secret name must be a string")
    cleaned = name.strip().upper()
    if not SECRET_NAME_RE.fullmatch(cleaned):
        raise SecretVaultError("Secret name must match ^[A-Z][A-Z0-9_]{1,63}$")
    return cleaned


def validate_description(description: Any) -> str:
    if description is None:
        return ""
    if not isinstance(description, str):
        raise SecretVaultError("Description must be a string")
    cleaned = " ".join(description.replace("\r", " ").replace("\n", " ").split())
    if len(cleaned) > MAX_DESC_CHARS:
        raise SecretVaultError(f"Description must be at most {MAX_DESC_CHARS} characters")
    return cleaned


def validate_allowed_repos(allowed_repos: Any) -> list[str]:
    if allowed_repos is None:
        return []
    if not isinstance(allowed_repos, list):
        raise SecretVaultError("allowed_repos must be a list of directory paths")
    seen: dict[str, str] = {}
    for item in allowed_repos:
        if not isinstance(item, str) or not item.strip() or "\x00" in item:
            raise SecretVaultError("allowed_repos entries must be non-empty paths")
        display = str(Path(item.strip()).expanduser().resolve(strict=False))
        norm = normalize_repo_path(display)
        seen.setdefault(norm, display)
    if len(seen) > MAX_ALLOWLIST_ITEMS:
        raise SecretVaultError(f"At most {MAX_ALLOWLIST_ITEMS} allowed repos")
    return [seen[k] for k in sorted(seen)]


def validate_allowed_commands(allowed_commands: Any) -> list[str]:
    if allowed_commands is None:
        return []
    if isinstance(allowed_commands, str):
        allowed_commands = [x.strip() for x in allowed_commands.split(",") if x.strip()]
    if not isinstance(allowed_commands, list):
        raise SecretVaultError("allowed_commands must be a list of executable names")
    out: list[str] = []
    for item in allowed_commands:
        if not isinstance(item, str):
            raise SecretVaultError("allowed_commands entries must be strings")
        base = Path(item.strip()).name.lower()
        if not base or not CMD_RE.fullmatch(base):
            raise SecretVaultError(f"Invalid allowed command name: {item!r}")
        if base not in out:
            out.append(base)
    if len(out) > MAX_ALLOWLIST_ITEMS:
        raise SecretVaultError(f"At most {MAX_ALLOWLIST_ITEMS} allowed commands")
    return sorted(out)


def validate_allowed_hosts(allowed_hosts: Any) -> list[str]:
    if allowed_hosts is None:
        return []
    if isinstance(allowed_hosts, str):
        allowed_hosts = [x.strip() for x in allowed_hosts.split(",") if x.strip()]
    if not isinstance(allowed_hosts, list):
        raise SecretVaultError("allowed_hosts must be a list of hostnames")
    out: list[str] = []
    for item in allowed_hosts:
        if not isinstance(item, str):
            raise SecretVaultError("allowed_hosts entries must be strings")
        host = item.strip().lower().rstrip(".")
        if not host or not HOST_RE.fullmatch(host):
            raise SecretVaultError(f"Invalid allowed host: {item!r}")
        if host not in out:
            out.append(host)
    if len(out) > MAX_ALLOWLIST_ITEMS:
        raise SecretVaultError(f"At most {MAX_ALLOWLIST_ITEMS} allowed hosts")
    return sorted(out)


def validate_scope(
    scope: Any,
    allowed_trees: Any = None,
    allowed_repos: Any = None,
) -> tuple[str, list[int], list[str]]:
    cleaned = str(scope if scope not in (None, "") else "wide").strip().lower()
    if cleaned not in ALLOWED_SCOPES:
        raise SecretVaultError("Scope must be one of: wide, repos, local_only")
    trees: list[int] = []
    if allowed_trees is not None:
        if not isinstance(allowed_trees, list):
            raise SecretVaultError("allowed_trees must be a list of conversation IDs")
        for item in allowed_trees:
            try:
                cid = int(item)
            except (TypeError, ValueError) as exc:
                raise SecretVaultError("allowed_trees entries must be integers") from exc
            if cid <= 0:
                raise SecretVaultError("allowed_trees entries must be positive integers")
            if cid not in trees:
                trees.append(cid)
    repos = validate_allowed_repos(allowed_repos)
    if cleaned != "trees":
        trees = []
    if cleaned != "repos":
        repos = []
    return cleaned, sorted(trees), repos


def validate_kind(kind: Any) -> str:
    cleaned = str(kind or "env").strip().lower()
    if cleaned not in ALLOWED_KINDS:
        raise SecretVaultError(f"Kind must be one of: {', '.join(sorted(ALLOWED_KINDS))}")
    return cleaned


def validate_value(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise SecretVaultError("Secret value must be a non-empty string")
    if "\x00" in value:
        raise SecretVaultError("Secret value cannot contain null bytes")
    if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        raise SecretVaultError(f"Secret value exceeds {MAX_VALUE_BYTES} bytes")
    return value


def _command_matches_allowlist(exe: str, allowed_commands: list[str]) -> bool:
    if not allowed_commands:
        return True
    name = Path(exe).name.lower()
    stem = name
    for suffix in _WIN_EXEC_SUFFIXES:
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    allowed_set = set(allowed_commands)
    return name in allowed_set or stem in allowed_set


def _public_entry(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "description": entry.get("description", ""),
        "kind": entry.get("kind", "env"),
        "scope": entry.get("scope", "wide"),
        "allowed_repos": list(entry.get("allowed_repos") or []),
        "allowed_trees": list(entry.get("allowed_trees") or []),
        "allowed_commands": list(entry.get("allowed_commands") or []),
        "allowed_hosts": list(entry.get("allowed_hosts") or []),
        "created_at": entry.get("created_at"),
        "updated_at": entry.get("updated_at"),
        "value_length": int(entry.get("value_length") or 0),
    }


def is_authorized(
    entry: dict[str, Any],
    *,
    conversation_id: int | None,
    is_local: bool,
    workspace_dir: str | None = None,
) -> bool:
    scope = entry.get("scope", "wide")
    if scope == "wide":
        return True
    if scope == "local_only":
        return bool(is_local)
    if scope == "repos":
        if not workspace_dir:
            return False
        target = normalize_repo_path(workspace_dir)
        allowed = {normalize_repo_path(r) for r in (entry.get("allowed_repos") or [])}
        return target in allowed
    if scope == "trees":
        if conversation_id is None:
            return False
        return int(conversation_id) in {int(t) for t in (entry.get("allowed_trees") or [])}
    return False


def list_metadata() -> list[dict[str, Any]]:
    with _LOCK:
        raw = _load_raw()
        return [_public_entry(name, entry) for name, entry in sorted(raw["secrets"].items())]


def list_for_agent(
    *,
    conversation_id: int | None,
    is_local: bool,
    workspace_dir: str | None = None,
) -> list[dict[str, Any]]:
    """Return ONLY non-secret metadata authorized for the caller's repo/locality."""
    with _LOCK:
        raw = _load_raw()
        items = []
        for name, entry in sorted(raw["secrets"].items()):
            if not is_authorized(
                entry,
                conversation_id=conversation_id,
                is_local=is_local,
                workspace_dir=workspace_dir,
            ):
                continue
            item: dict[str, Any] = {
                "name": name,
                "description": entry.get("description", ""),
                "kind": entry.get("kind", "env"),
                "scope": entry.get("scope", "wide"),
            }
            if entry.get("allowed_commands"):
                item["allowed_commands"] = list(entry["allowed_commands"])
            if entry.get("allowed_hosts"):
                item["allowed_hosts"] = list(entry["allowed_hosts"])
            items.append(item)
        return items


def upsert_secret(
    *,
    name: str,
    value: str | None,
    description: str = "",
    kind: str = "env",
    scope: str = "wide",
    allowed_trees: list[int] | None = None,
    allowed_repos: list[str] | None = None,
    allowed_commands: list[str] | str | None = None,
    allowed_hosts: list[str] | str | None = None,
    allow_create: bool = True,
) -> dict[str, Any]:
    with _LOCK:
        clean_name = validate_name(name)
        clean_desc = validate_description(description)
        clean_kind = validate_kind(kind)
        clean_scope, clean_trees, clean_repos = validate_scope(scope, allowed_trees, allowed_repos)
        clean_cmds = validate_allowed_commands(allowed_commands)
        clean_hosts = validate_allowed_hosts(allowed_hosts)
        raw = _load_raw()
        existing = raw["secrets"].get(clean_name)
        if existing is None and not allow_create:
            raise SecretVaultError(f"Secret '{clean_name}' not found")
        if existing is None and len(raw["secrets"]) >= MAX_SECRETS:
            raise SecretVaultError(f"Vault limit reached ({MAX_SECRETS} secrets)")

        key = _load_or_create_key(create=True)
        assert key is not None

        if value is not None and value != "":
            plain = validate_value(value)
        elif existing is not None:
            # Re-encrypt under updated v2 AAD if scope or allowlists changed.
            plain = _decrypt(
                key,
                clean_name,
                existing.get("scope", "local_only"),
                list(existing.get("allowed_trees") or []),
                list(existing.get("allowed_repos") or []),
                list(existing.get("allowed_commands") or []),
                list(existing.get("allowed_hosts") or []),
                existing["nonce"],
                existing["ciphertext"],
                aad_version=int(existing.get("aad_version") or 1),
            )
        else:
            raise SecretVaultError("Secret value is required when creating a new secret")

        nonce_b64, ct_b64 = _encrypt(
            key, clean_name, clean_scope, clean_trees, clean_repos, clean_cmds, clean_hosts, plain
        )
        now = time.time()
        entry = {
            "description": clean_desc,
            "kind": clean_kind,
            "scope": clean_scope,
            "allowed_trees": clean_trees,
            "allowed_repos": clean_repos,
            "allowed_commands": clean_cmds,
            "allowed_hosts": clean_hosts,
            "aad_version": 2,
            "nonce": nonce_b64,
            "ciphertext": ct_b64,
            "value_length": len(plain),
            "created_at": existing.get("created_at", now) if existing else now,
            "updated_at": now,
        }
        raw["secrets"][clean_name] = entry
        raw["version"] = 2
        raw["cipher"] = "AES-256-GCM"
        _save_raw(raw)
        return _public_entry(clean_name, entry)


def reveal_secret(name: str) -> dict[str, Any]:
    """Return cleartext for Admin human viewing ONLY. Never expose to agents."""
    with _LOCK:
        clean_name = validate_name(name)
        raw = _load_raw()
        entry = raw["secrets"].get(clean_name)
        if entry is None:
            raise SecretVaultError(f"Secret '{clean_name}' not found")
        key = _load_or_create_key(create=False)
        if key is None:
            raise SecretVaultError("Vault key is missing")
        plain = _decrypt(
            key,
            clean_name,
            entry.get("scope", "local_only"),
            list(entry.get("allowed_trees") or []),
            list(entry.get("allowed_repos") or []),
            list(entry.get("allowed_commands") or []),
            list(entry.get("allowed_hosts") or []),
            entry["nonce"],
            entry["ciphertext"],
            aad_version=int(entry.get("aad_version") or 1),
        )
        return {**_public_entry(clean_name, entry), "value": plain}


def delete_secret(name: str) -> bool:
    with _LOCK:
        clean_name = validate_name(name)
        raw = _load_raw()
        if clean_name not in raw["secrets"]:
            return False
        del raw["secrets"][clean_name]
        _save_raw(raw)
        return True


def _secret_variants(value: str) -> list[str]:
    candidates = {value}
    stripped = value.strip()
    if stripped:
        candidates.add(stripped)
    out: list[str] = []
    for item in candidates:
        if len(item) < 4:
            continue
        out.append(item)
        encoded_b64 = base64.b64encode(item.encode("utf-8")).decode("ascii")
        out.append(encoded_b64)
        out.append(encoded_b64.rstrip("="))
        out.append(urllib.parse.quote(item, safe=""))
        escaped = json.dumps(item)[1:-1]
        if escaped != item:
            out.append(escaped)
    return sorted(set(out), key=len, reverse=True)


def redact_secrets(text: str, values: list[str]) -> tuple[str, int]:
    """Redact raw, stripped, base64, URL-encoded, and JSON-escaped secret forms."""
    redacted = text
    total = 0
    for val in values:
        for variant in _secret_variants(val):
            count = redacted.count(variant)
            if count:
                redacted = redacted.replace(variant, "[REDACTED]")
                total += count
    return redacted, total


def _resolve_authorized_values(
    *,
    conversation_id: int | None,
    is_local: bool,
    workspace_dir: str | None,
    exe: str,
    secret_map: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    if not isinstance(secret_map, dict) or not secret_map:
        raise SecretVaultError("secret_names must be a non-empty mapping of ENV_VAR -> SECRET_NAME")
    if len(secret_map) > 16:
        raise SecretVaultError("At most 16 secrets may be injected into one command")

    resolved_env: dict[str, str] = {}
    values: list[str] = []
    with _LOCK:
        raw = _load_raw()
        key = _load_or_create_key(create=False)
        for env_var, secret_name in secret_map.items():
            if not isinstance(env_var, str) or not ENV_VAR_RE.fullmatch(env_var):
                raise SecretVaultError(f"Invalid environment variable name: {env_var!r}")
            upper_env = env_var.upper()
            if upper_env in _RESERVED_ENV_NAMES or upper_env.startswith(_RESERVED_ENV_PREFIXES):
                raise SecretVaultError(f"Environment variable '{env_var}' cannot be overridden")
            clean_name = validate_name(secret_name)
            entry = raw["secrets"].get(clean_name)
            if entry is None:
                raise SecretVaultError(f"Secret '{clean_name}' not found")
            if not is_authorized(
                entry,
                conversation_id=conversation_id,
                is_local=is_local,
                workspace_dir=workspace_dir,
            ):
                raise SecretVaultError(f"Secret '{clean_name}' is not authorized for this repo/model")
            allowed_cmds = list(entry.get("allowed_commands") or [])
            if not _command_matches_allowlist(exe, allowed_cmds):
                raise SecretVaultError(
                    f"Secret '{clean_name}' is not allowed with command '{Path(exe).name}'"
                )
            if key is None:
                raise SecretVaultError("Vault key is missing")
            plain = _decrypt(
                key,
                clean_name,
                entry.get("scope", "local_only"),
                list(entry.get("allowed_trees") or []),
                list(entry.get("allowed_repos") or []),
                allowed_cmds,
                list(entry.get("allowed_hosts") or []),
                entry["nonce"],
                entry["ciphertext"],
                aad_version=int(entry.get("aad_version") or 1),
            )
            resolved_env[env_var] = plain
            values.append(plain)
    return resolved_env, values


def exec_with_secrets(
    *,
    conversation_id: int | None,
    is_local: bool,
    argv: list[str],
    secret_map: dict[str, str],
    cwd: str | None = None,
    timeout_sec: int = 60,
) -> dict[str, Any]:
    """Run an argument-array command with authorized secrets injected and output redacted."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a and "\x00" not in a for a in argv):
        raise SecretVaultError("command must be a non-empty list of non-empty strings")
    if len(argv) > 64:
        raise SecretVaultError("command has too many arguments (max 64)")
    timeout = max(1, min(int(timeout_sec or 60), MAX_TIMEOUT_SEC))
    work_dir: str | None = None
    if cwd:
        resolved_cwd = Path(cwd).expanduser().resolve(strict=False)
        if not resolved_cwd.is_dir():
            raise SecretVaultError("Working directory does not exist")
        work_dir = str(resolved_cwd)

    injected_env, secret_values = _resolve_authorized_values(
        conversation_id=conversation_id,
        is_local=is_local,
        workspace_dir=work_dir,
        exe=argv[0],
        secret_map=secret_map,
    )

    child_env = {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(_RESERVED_ENV_PREFIXES)
    }
    child_env.update(injected_env)

    kwargs: dict[str, Any] = {
        "cwd": work_dir,
        "env": child_env,
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    timed_out = False
    try:
        proc = subprocess.run(argv, **kwargs)
        raw_out = proc.stdout or b""
        raw_err = proc.stderr or b""
        exit_code: int | None = proc.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        raw_out = exc.stdout if isinstance(exc.stdout, bytes) else (exc.stdout or "").encode("utf-8", errors="replace")
        raw_err = exc.stderr if isinstance(exc.stderr, bytes) else (exc.stderr or "").encode("utf-8", errors="replace")
        exit_code = None
    except FileNotFoundError:
        raise SecretVaultError(f"Executable not found: {argv[0]}") from None

    truncated = len(raw_out) > MAX_OUTPUT_BYTES or len(raw_err) > MAX_OUTPUT_BYTES
    stdout_text = raw_out[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    stderr_text = raw_err[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    stdout_redacted, c1 = redact_secrets(stdout_text, secret_values)
    stderr_redacted, c2 = redact_secrets(stderr_text, secret_values)
    return {
        "exit_code": exit_code,
        "stdout": stdout_redacted,
        "stderr": stderr_redacted,
        "redacted_count": c1 + c2,
        "truncated": truncated,
        "timed_out": timed_out,
        "injected_vars": sorted(injected_env.keys()),
    }
