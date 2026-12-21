"""External, manifest-driven services managed by EXO's admin process.

The registry contains references only. Manifests and commands stay in the
workspace that owns them, so adding an extension never changes the EXO repo.
"""

from __future__ import annotations

from exo.paths import ROOT


from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import errno
import socket
import subprocess
import sys
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import httpx
import psutil

from exo.core.exo_state import state_path


_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{1,63}$")
_KINDS = {"service", "mcp"}
# Core-owned MCP surfaces. Extensions may not shadow them.
_RESERVED_MCP_NAMES = {"loom-agent-control", "loom-workspace", "loom-state-cards", "web-tools"}
# Session scopes an extension MCP may attach to. "operator" sessions run with
# Loom's operator lockdown (no file/shell writes); "ordinary" is every other
# agent session. Backstage and preparation launches never attach extensions.
_MCP_SCOPES = {"ordinary", "operator"}
_OPERATOR_PROVIDERS = {"claude", "codex", "gemini", "umans"}
_OPERATOR_KEYS = {"label", "instructions", "providers"}
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
# Loom writes these per session, after manifest values; a manifest may not set
# them (P2 of the extension plan: a manifest must not redirect Loom's gate).
_RESERVED_ENV_PREFIX = "LOOM_"
_ARG_TOKENS = ("{python}", "{workspace_root}", "{cwd}")
log = logging.getLogger(__name__)


class ExtensionError(RuntimeError):
    pass


def write_operator_role(workspace: Path, filename: str, instructions: str) -> None:
    """Replace only unchanged role files previously written by Loom.

    Digests live outside the workspace. Identical legacy files may be reused
    without adopting ownership; conflicting user files must never be erased.
    """
    try:
        _write_operator_role(workspace, filename, instructions)
    except OSError as exc:
        raise ExtensionError(f"Unable to prepare operator role {filename}: {exc}") from exc


def _write_operator_role(workspace: Path, filename: str, instructions: str) -> None:
    if filename not in {"AGENTS.md", "GEMINI.md"}:
        raise ExtensionError("Unsupported operator role filename")
    target = workspace.resolve() / filename
    if target.is_symlink():
        raise ExtensionError(f"Refusing to replace symlinked operator role {filename}")
    key = hashlib.sha256(str(target).encode("utf-8")).hexdigest()
    marker = state_path("operator-roles") / (key + ".json")
    try:
        record = json.loads(marker.read_text(encoding="utf-8"))
        owned_digest = record.get("sha256") if isinstance(record, dict) else None
    except (OSError, ValueError):
        owned_digest = None
    current = target.read_bytes() if target.exists() else None
    desired = instructions.encode("utf-8")
    if current is not None and hashlib.sha256(current).hexdigest() != owned_digest:
        if current == desired:
            return  # Reuse an identical unmarked file, without claiming it.
        raise ExtensionError(f"Refusing to replace existing {filename}: it is not an unchanged Loom-generated role. "
                             "Use a dedicated operator workspace or preserve and relocate the existing file first.")
    if current is None:
        # Exclusive creation also refuses a file created after the preimage read.
        with target.open("xb") as stream:
            stream.write(desired)
    else:
        target.write_bytes(desired)
    marker.parent.mkdir(parents=True, exist_ok=True)
    pending = marker.with_name(marker.name + "." + uuid.uuid4().hex + ".tmp")
    pending.write_text(json.dumps({"sha256": hashlib.sha256(desired).hexdigest()}), encoding="utf-8")
    os.replace(pending, marker)


def _resolved(base: Path, value: str | None, default: str = ".") -> Path:
    candidate = Path(value or default).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    return candidate.resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _norm_path(value: str | Path) -> Path:
    resolved = Path(value).expanduser().resolve()
    if os.name == "nt":
        return Path(os.path.normcase(str(resolved)))
    return resolved


def workspace_matches(workspace: str | Path, extension_root: str | Path) -> bool:
    """Return True when an extension workspace overlaps a conversation workfolder."""
    work = _norm_path(workspace)
    ext = _norm_path(extension_root)
    if work == ext:
        return True
    if work.parent == work:
        return False
    return work in ext.parents or ext in work.parents


def _command(value: Any, field: str, *, required: bool = False) -> list[str] | None:
    if value is None and not required:
        return None
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise ExtensionError(f"{field} must be a non-empty JSON string array")
    if any("\x00" in v for v in value):
        raise ExtensionError(f"{field} contains an invalid character")
    return list(value)


def _loopback_url(value: Any, field: str, *, required: bool = False) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise ExtensionError(f"{field} is required")
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ExtensionError(f"{field} must be an HTTP(S) loopback URL")
    try:
        if parsed.port == 0:
            raise ValueError("zero port")
    except ValueError as exc:
        raise ExtensionError(f"{field} has an invalid TCP port") from exc
    return raw


def _environment(value: Any, field: str) -> dict[str, str]:
    env = value or {}
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise ExtensionError(f"{field} must map string names to string values")
    for key, item in env.items():
        if not _ENV_NAME_RE.fullmatch(key) or "\x00" in item:
            raise ExtensionError(f"{field} contains an invalid variable name or value")
        if key.upper().startswith(_RESERVED_ENV_PREFIX):
            raise ExtensionError(f"{field} must not set Loom-owned variables ({key})")
    return dict(env)


def _expand_arg(value: str, *, root: Path, cwd: Path) -> str:
    return (value.replace("{python}", sys.executable)
            .replace("{workspace_root}", str(root))
            .replace("{cwd}", str(cwd)))


def _ports(value: Any, field: str) -> list[int]:
    if not isinstance(value, list) or any(type(p) is not int or not 1 <= p <= 65535 for p in value):
        raise ExtensionError(f"{field} must be an array of TCP ports (1-65535)")
    return sorted(set(value))


def _port_available(port: int) -> tuple[str, str | None]:
    """Conservative wildcard bind check across both IP families; never reserve."""
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                if os.name == "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                probe.bind((address, port))
        except OSError as exc:
            if family == socket.AF_INET6 and exc.errno in {errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT, errno.EADDRNOTAVAIL}:
                continue
            return ("occupied" if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048 else "unavailable", str(exc))
    return "available", None


@dataclass(frozen=True)
class ExtensionManifest:
    id: str
    name: str
    kind: str
    manifest_path: Path
    workspace_root: Path
    cwd: Path
    command: list[str]
    update_command: list[str] | None
    health_url: str | None
    environment: dict[str, str]
    description: str = ""
    version: str = ""
    dashboard_url: str | None = None
    dashboard_label: str | None = None
    dashboard_command: list[str] | None = None
    dashboard_cwd: Path | None = None
    ports: tuple[int, ...] = ()
    dashboard_ports: tuple[int, ...] = ()
    mcp: dict[str, Any] | None = None
    operator: dict[str, Any] | None = None

    def approval_digest(self) -> str:
        """Digest of everything an Admin approves when registering.

        Launch argv, environment, and the MCP/operator surfaces are pinned so a
        manifest edit made from inside the extension's workspace never reaches
        an agent session until a human re-registers it.
        """
        material = {
            "id": self.id, "kind": self.kind, "workspace_root": str(self.workspace_root),
            "cwd": str(self.cwd), "command": self.command, "environment": self.environment,
            "mcp": self.mcp, "operator": self.operator,
        }
        encoded = json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "description": self.description,
            "version": self.version,
            "manifest_path": str(self.manifest_path),
            "workspace_root": str(self.workspace_root),
            "cwd": str(self.cwd),
            "command": self.command,
            "can_update": bool(self.update_command),
            "health_url": self.health_url,
            "dashboard_url": self.dashboard_url,
            "dashboard_label": self.dashboard_label,
            "dashboard_command": self.dashboard_command,
            "dashboard_cwd": str(self.dashboard_cwd) if self.dashboard_cwd else None,
            "has_dashboard_process": bool(self.dashboard_command),
            "ports": list(self.ports),
            "dashboard_ports": list(self.dashboard_ports),
            "mcp": self.mcp,
            "operator": ({k: v for k, v in self.operator.items() if k != "instructions_text"}
                         if self.operator else None),
        }


def load_manifest(path: str | Path) -> ExtensionManifest:
    manifest_path = Path(path).expanduser().resolve()
    if not manifest_path.is_file():
        raise ExtensionError(f"Extension manifest not found: {manifest_path}")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ExtensionError(f"Could not read extension manifest: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ExtensionError("Extension manifest must have schema_version 1")
    extension_id = str(raw.get("id") or "").strip().lower()
    if not _ID_RE.fullmatch(extension_id):
        raise ExtensionError("Extension id must be 2-64 lowercase letters, digits, dots, dashes, or underscores")
    kind = str(raw.get("kind") or "service").strip().lower()
    if kind not in _KINDS:
        raise ExtensionError("Extension kind must be service or mcp")
    root = _resolved(manifest_path.parent, raw.get("workspace_root"))
    cwd = _resolved(manifest_path.parent, raw.get("cwd"))
    if not root.is_dir():
        raise ExtensionError(f"Extension workspace root does not exist: {root}")
    if not cwd.is_dir() or not _inside(cwd, root):
        raise ExtensionError("Extension cwd must be an existing directory inside workspace_root")
    start = raw.get("start") if isinstance(raw.get("start"), dict) else {}
    update = raw.get("update") if isinstance(raw.get("update"), dict) else {}
    health = raw.get("health") if isinstance(raw.get("health"), dict) else {}
    raw_mcp = raw.get("mcp")
    stdio_only = (kind == "mcp" and isinstance(raw_mcp, dict)
                  and str(raw_mcp.get("transport") or "").lower() == "stdio")
    # A stdio MCP extension is launched per agent session, so it needs no
    # long-running start command of its own.
    command = _command(start.get("command") or raw.get("command"), "start.command",
                       required=not stdio_only)
    if command:
        command = [_expand_arg(arg, root=root, cwd=cwd) for arg in command]
    update_command = _command(update.get("command"), "update.command")
    if update_command:
        update_command = [_expand_arg(arg, root=root, cwd=cwd) for arg in update_command]
    health_url = _loopback_url(health.get("url"), "health.url")

    dashboard_raw = raw.get("dashboard")
    dashboard_url: str | None = None
    dashboard_label: str | None = None
    dashboard_command: list[str] | None = None
    dashboard_cwd: Path | None = None
    if dashboard_raw is not None:
        if not isinstance(dashboard_raw, dict):
            raise ExtensionError("dashboard must be a JSON object")
        dashboard_url = _loopback_url(dashboard_raw.get("url"), "dashboard.url", required=True)
        dashboard_label = str(dashboard_raw.get("label") or "Dashboard").strip()[:80] or "Dashboard"
        dashboard_command = _command(dashboard_raw.get("command"), "dashboard.command")
        if dashboard_raw.get("cwd") is not None:
            dashboard_cwd = _resolved(manifest_path.parent, str(dashboard_raw.get("cwd")))
            if not dashboard_cwd.is_dir() or not _inside(dashboard_cwd, root):
                raise ExtensionError("Extension dashboard.cwd must be an existing directory inside workspace_root")
        elif dashboard_command:
            dashboard_cwd = cwd
        if dashboard_command:
            dash_expand_cwd = dashboard_cwd or cwd
            dashboard_command = [_expand_arg(arg, root=root, cwd=dash_expand_cwd) for arg in dashboard_command]

    env = {k: _expand_arg(v, root=root, cwd=cwd)
           for k, v in _environment(raw.get("environment"), "environment").items()}
    ports = _ports(start.get("ports", []), "start.ports")
    dashboard_ports = _ports((dashboard_raw or {}).get("ports", []), "dashboard.ports")
    if health_url:
        parsed = urlparse(health_url)
        ports.append(parsed.port or (443 if parsed.scheme == "https" else 80))
    if dashboard_url:
        parsed = urlparse(dashboard_url)
        target = dashboard_ports if dashboard_command else ports
        target.append(parsed.port or (443 if parsed.scheme == "https" else 80))
    if dashboard_ports and not dashboard_command:
        ports.extend(dashboard_ports)
        dashboard_ports = []
    mcp = raw_mcp
    if mcp is not None:
        if kind != "mcp" or not isinstance(mcp, dict):
            raise ExtensionError("mcp must be an object on a kind: mcp extension")
        name = mcp.get("name", extension_id)
        if not isinstance(name, str) or not _ID_RE.fullmatch(name) or name in _RESERVED_MCP_NAMES:
            raise ExtensionError("mcp.name must be a valid, non-reserved MCP server name")
        if type(mcp.get("attach", False)) is not bool:
            raise ExtensionError("mcp.attach must be a boolean")
        scope = mcp.get("scope", ["ordinary"])
        if isinstance(scope, str):
            scope = [scope]
        if (not isinstance(scope, list) or not scope
                or any(not isinstance(s, str) or s not in _MCP_SCOPES for s in scope)):
            raise ExtensionError("mcp.scope must list one or more of: " + ", ".join(sorted(_MCP_SCOPES)))
        transport = str(mcp.get("transport") or "http").strip().lower()
        if transport == "stdio":
            if mcp.get("url") is not None:
                raise ExtensionError("a stdio mcp block must not declare mcp.url")
            argv = _command(mcp.get("command"), "mcp.command", required=True)
            argv = [_expand_arg(arg, root=root, cwd=cwd) for arg in argv]
            mcp_cwd = _resolved(manifest_path.parent, mcp.get("cwd"), str(cwd))
            if not mcp_cwd.is_dir() or not _inside(mcp_cwd, root):
                raise ExtensionError("mcp.cwd must be an existing directory inside workspace_root")
            mcp = {
                "name": name, "transport": "stdio", "command": argv, "cwd": str(mcp_cwd),
                "environment": {k: _expand_arg(v, root=root, cwd=cwd) for k, v in
                                _environment(mcp.get("environment"), "mcp.environment").items()},
                "attach": mcp.get("attach", False), "scope": sorted(set(scope)),
            }
        elif transport == "http":
            url = _loopback_url(mcp.get("url"), "mcp.url", required=True)
            parsed = urlparse(url)
            if parsed.username or parsed.password or parsed.fragment or parsed.query:
                raise ExtensionError("mcp.url must not contain credentials, query parameters, or a fragment")
            ports.append(parsed.port or (443 if parsed.scheme == "https" else 80))
            mcp = {"name": name, "url": url, "attach": mcp.get("attach", False),
                   "scope": sorted(set(scope))}
        else:
            raise ExtensionError("mcp.transport must be http or stdio")
    operator = _operator_profile(raw.get("operator"), kind=kind, mcp=mcp, root=root,
                                 manifest_dir=manifest_path.parent)
    return ExtensionManifest(
        id=extension_id,
        name=str(raw.get("name") or extension_id).strip()[:120],
        kind=kind,
        description=str(raw.get("description") or "").strip()[:300],
        version=str(raw.get("version") or "").strip()[:40],
        manifest_path=manifest_path,
        workspace_root=root,
        cwd=cwd,
        command=command or [],
        update_command=update_command,
        health_url=health_url,
        environment=dict(env),
        dashboard_url=dashboard_url,
        dashboard_label=dashboard_label,
        dashboard_command=dashboard_command,
        dashboard_cwd=dashboard_cwd,
        ports=tuple(sorted(set(ports))),
        dashboard_ports=tuple(sorted(set(dashboard_ports))),
        mcp=mcp,
        operator=operator,
    )


def _operator_profile(value: Any, *, kind: str, mcp: dict | None, root: Path,
                      manifest_dir: Path) -> dict | None:
    """Parse the whitelisted operator profile an extension may declare.

    Only presentation and routing data is extension-controlled. The lockdown
    itself (stripped write tools, read-only sandbox, no auto-approval) stays in
    Loom code and cannot be widened from a manifest.
    """
    if value is None:
        return None
    if kind != "mcp" or not mcp or "operator" not in mcp["scope"]:
        raise ExtensionError("operator requires an mcp block whose scope includes operator")
    if not isinstance(value, dict) or set(value) - _OPERATOR_KEYS:
        raise ExtensionError("operator may only declare: " + ", ".join(sorted(_OPERATOR_KEYS)))
    providers = value.get("providers", sorted(_OPERATOR_PROVIDERS))
    if (not isinstance(providers, list) or not providers
            or any(not isinstance(p, str) or p not in _OPERATOR_PROVIDERS for p in providers)):
        raise ExtensionError("operator.providers must list supported operator providers: "
                             + ", ".join(sorted(_OPERATOR_PROVIDERS)))
    instructions_text = ""
    instructions = value.get("instructions")
    if instructions is not None:
        if not isinstance(instructions, str) or not instructions.strip():
            raise ExtensionError("operator.instructions must be a file path inside workspace_root")
        path = _resolved(manifest_dir, instructions)
        if not path.is_file() or not _inside(path, root):
            raise ExtensionError("operator.instructions must be an existing file inside workspace_root")
        instructions_text = path.read_text(encoding="utf-8")
        instructions = str(path)
    return {
        "label": str(value.get("label") or mcp["name"]).strip()[:80],
        "providers": sorted(set(providers)),
        "instructions": instructions,
        "instructions_sha256": hashlib.sha256(instructions_text.encode("utf-8")).hexdigest(),
        "instructions_text": instructions_text,
    }


def default_extensions_root() -> Path:
    """Return the shared extensions state directory.

    Named Loom instances override ``EXO_STATE_DIR`` for private state while
    Admin registers and tracks extensions in the machine-level state root.
    ``LOOM_EXTENSIONS_DIR`` lets named instances share Admin's registry and
    runtime state without losing private instance state.
    """
    override = os.environ.get("LOOM_EXTENSIONS_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return state_path("extensions")


class ExtensionRegistry:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root).resolve() if root else default_extensions_root()
        self.registry_path = self.root / "registry.json"
        self.runtime_path = self.root / "runtime.json"
        self.logs_dir = self.root / "logs"
        self._handles: dict[str, subprocess.Popen] = {}

    @staticmethod
    def _dashboard_key(extension_id: str) -> str:
        return f"{extension_id}:dashboard"

    def _read(self, path: Path, default: dict) -> dict:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else dict(default)
        except (OSError, json.JSONDecodeError):
            return dict(default)

    def _write(self, path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temp, path)

    def _refs(self) -> dict[str, str]:
        raw = self._read(self.registry_path, {"schema_version": 1, "extensions": {}})
        refs = raw.get("extensions") or {}
        return {str(k): str(v) for k, v in refs.items()} if isinstance(refs, dict) else {}

    def _approvals(self) -> dict[str, str]:
        raw = self._read(self.registry_path, {"schema_version": 1, "extensions": {}})
        approvals = raw.get("approvals") or {}
        return {str(k): str(v) for k, v in approvals.items()} if isinstance(approvals, dict) else {}

    def _disabled(self) -> set[str]:
        raw = self._read(self.registry_path, {"schema_version": 1, "extensions": {}})
        disabled = raw.get("disabled") or []
        return {str(item) for item in disabled} if isinstance(disabled, list) else set()

    def is_disabled(self, extension_id: str) -> bool:
        return extension_id in self._disabled()

    def _write_registry(
        self,
        refs: dict[str, str],
        approvals: dict[str, str],
        disabled: set[str] | list[str] | None = None,
    ) -> None:
        approvals = {k: v for k, v in approvals.items() if k in refs}
        disabled_list = sorted(self._disabled() if disabled is None else set(disabled))
        payload: dict[str, Any] = {
            "schema_version": 1,
            "extensions": refs,
            "approvals": approvals,
        }
        if disabled_list:
            payload["disabled"] = disabled_list
        self._write(self.registry_path, payload)

    def approval_state(self, manifest: ExtensionManifest) -> str:
        """approved, changed (manifest edited since registration), or unapproved."""
        approved = self._approvals().get(manifest.id)
        if not approved:
            return "unapproved"
        return "approved" if approved == manifest.approval_digest() else "changed"

    def _runtime(self) -> dict[str, dict]:
        raw = self._read(self.runtime_path, {"schema_version": 1, "processes": {}})
        procs = raw.get("processes") or {}
        return {str(k): dict(v) for k, v in procs.items() if isinstance(v, dict)} if isinstance(procs, dict) else {}

    def inspect_ports(self, ports: list[int] | None = None) -> dict:
        candidates = _ports(list(range(8100, 8132)) if ports is None else ports, "ports")
        if len(candidates) > 128:
            raise ExtensionError("Check at most 128 ports per request")
        claims: dict[int, list[dict]] = {}
        errors = []
        for extension_id in sorted(self._refs()):
            try:
                manifest = self.manifest(extension_id)
                for component, declared in (("main", manifest.ports), ("dashboard", manifest.dashboard_ports)):
                    for port in declared:
                        claims.setdefault(port, []).append({"extension_id": extension_id, "component": component})
            except ExtensionError as exc:
                errors.append({"extension_id": extension_id, "error": str(exc)})
        rows = []
        for port in sorted(set(candidates) | set(claims)):
            state, detail = _port_available(port)
            rows.append({"port": port, "state": state, "claims": claims.get(port, []), "detail": detail})
        return {"ports": rows, "available_ports": [r["port"] for r in rows
                if r["state"] == "available" and not r["claims"] and not errors],
                "registry_errors": errors, "point_in_time": True}

    def verify_ports(self, manifest: ExtensionManifest, component: str | None = None) -> dict:
        declared = set(manifest.ports if component == "main" else manifest.dashboard_ports
                       if component == "dashboard" else (*manifest.ports, *manifest.dashboard_ports))
        report = self.inspect_ports(sorted(declared))
        conflicts = []
        for row in report["ports"]:
            if row["port"] not in declared:
                continue
            own_component = "main" if row["port"] in manifest.ports else "dashboard"
            key = manifest.id if own_component == "main" else self._dashboard_key(manifest.id)
            identity = self._identity(key)
            owned = False
            if identity:
                try:
                    processes = [identity[0], *identity[0].children(recursive=True)]
                    owned = any(c.status == psutil.CONN_LISTEN and c.laddr.port == row["port"]
                                for proc in processes for c in proc.net_connections(kind="tcp"))
                except psutil.Error:
                    pass
            other = [c for c in row["claims"] if c["extension_id"] != manifest.id or c["component"] != own_component]
            internal = row["port"] in manifest.ports and row["port"] in manifest.dashboard_ports
            if other or internal or (row["state"] != "available" and not owned):
                conflicts.append({**row, "other_claims": other, "internal_conflict": internal})
        return {"ok": not conflicts and not report["registry_errors"], "conflicts": conflicts,
                "registry_errors": report["registry_errors"], "point_in_time": True}

    def _require_ports(self, manifest: ExtensionManifest, component: str) -> None:
        verification = self.verify_ports(manifest, component)
        if not verification["ok"]:
            raise ExtensionError("Extension port conflict: " + json.dumps(verification))

    def register(self, manifest_path: str | Path) -> dict:
        manifest = load_manifest(manifest_path)
        refs = self._refs()
        existing = refs.get(manifest.id)
        if existing and Path(existing).resolve() != manifest.manifest_path:
            raise ExtensionError(f"Extension id {manifest.id!r} is already registered from {existing}")
        refs[manifest.id] = str(manifest.manifest_path)
        # Registration is the human approval step (Admin-only route). Re-
        # registering the same path re-approves the manifest as it now reads.
        approvals = self._approvals()
        approvals[manifest.id] = manifest.approval_digest()
        disabled = self._disabled()
        disabled.discard(manifest.id)
        self._write_registry(refs, approvals, disabled)
        return self.describe(manifest.id)

    def unregister(self, extension_id: str) -> None:
        if self._identity(extension_id) or self._identity(self._dashboard_key(extension_id)):
            raise ExtensionError("Stop the extension before unregistering it")
        refs = self._refs()
        if refs.pop(extension_id, None) is None:
            raise ExtensionError("Extension is not registered")
        disabled = self._disabled()
        disabled.discard(extension_id)
        self._write_registry(refs, self._approvals(), disabled)

    def manifest(self, extension_id: str) -> ExtensionManifest:
        path = self._refs().get(extension_id)
        if not path:
            raise ExtensionError("Extension is not registered")
        return load_manifest(path)

    def _attached(self, scope: str, provider: str | None = None) -> list[ExtensionManifest]:
        """Approved, attached manifests for one session scope, unique by MCP name."""
        if scope not in _MCP_SCOPES:
            raise ExtensionError(f"Unknown MCP scope: {scope}")
        found: dict[str, ExtensionManifest] = {}
        duplicates: set[str] = set()
        for extension_id in sorted(self._refs()):
            if extension_id in self._disabled():
                continue
            try:
                manifest = self.manifest(extension_id)
                if manifest.id != extension_id:
                    raise ExtensionError("Registered extension id differs from manifest id")
                if not manifest.mcp or not manifest.mcp["attach"] or scope not in manifest.mcp["scope"]:
                    continue
                if self.approval_state(manifest) != "approved":
                    log.warning("Skipping extension MCP awaiting re-approval: %s", extension_id)
                    continue
                name = manifest.mcp["name"]
                if name in found or name in duplicates:
                    found.pop(name, None)
                    duplicates.add(name)
                    log.warning("Skipping duplicate extension MCP name: %s", name)
                else:
                    found[name] = manifest
            except (ExtensionError, OSError, ValueError):
                log.warning("Skipping invalid extension MCP registration: %s", extension_id)
        # MCP names remain unique across the scope, including profiles with
        # disjoint providers. Apply provider routing after ambiguity checks so
        # the server guard and the adapters reject the same collisions.
        return [manifest for manifest in found.values()
                if scope != "operator" or provider is None or not manifest.operator
                or provider in manifest.operator["providers"]]

    def mcp_servers(
        self,
        *,
        scope: str = "ordinary",
        provider: str | None = None,
        conv_id: int | str | None = None,
        loom_port: int | str | None = None,
        workspace_root: str | None = None,
        api_url: str | None = None,
        session_env: dict[str, str] | None = None,
    ) -> dict[str, dict]:
        """Harness-neutral MCP configs for one agent session; no I/O or starts.

        HTTP entries are ``{"url": ...}``. stdio entries are
        ``{"command", "args", "cwd", "env"}`` and are launched by the harness
        per session, so Loom's per-session identity (``LOOM_CONV_ID``,
        ``LOOM_PORT``...) reaches the server without a shared process. Loom's
        values are written last; manifests cannot set ``LOOM_*`` names.

        Manifests are read live, but anything changed since the Admin
        registration is skipped until re-registered. Ambiguous names and
        invalid manifests are skipped.
        Operator attachments require the actual destination ``provider``;
        ordinary attachments do not use the operator profile's provider list.
        """
        if scope == "operator" and provider not in _OPERATOR_PROVIDERS:
            raise ExtensionError("Operator MCP attachment requires a supported destination provider")
        servers: dict[str, dict] = {}
        loom_env = {
            "LOOM_CONV_ID": str(conv_id or ""),
            "LOOM_PORT": str(loom_port or os.environ.get("LOOM_PORT", "3000")),
            "LOOM_SESSION_SCOPE": scope,
        }
        if workspace_root:
            loom_env["LOOM_WORKSPACE_ROOT"] = str(workspace_root)
        if api_url:
            loom_env["LOOM_API_URL"] = str(api_url)
        try:  # Loom-owned local model routing, so extensions need no copy of config.json.
            from exo.core.config import config as _loom_config
            loom_env["LOOM_LLAMA_HOST"] = _loom_config.llama_host_url()
            if getattr(_loom_config, "llama_model", ""):
                loom_env["LOOM_LLAMA_MODEL"] = str(_loom_config.llama_model)
        except Exception:
            pass
        for key, value in (session_env or {}).items():
            if key.upper().startswith(_RESERVED_ENV_PREFIX) and value is not None:
                loom_env[key] = str(value)
        for manifest in self._attached(scope, provider):
            mcp = manifest.mcp or {}
            if mcp.get("transport") == "stdio":
                env = {**manifest.environment, **mcp.get("environment", {})}
                env.update(loom_env)
                env["LOOM_EXTENSION_ID"] = manifest.id
                env["LOOM_EXTENSION_ROOT"] = str(manifest.workspace_root)
                # Claude/Antigravity/ACP schemas do not carry an MCP cwd.
                # An argv-only wrapper gives every adapter the same directory
                # and leaves framing, streams and exit status untouched.
                servers[mcp["name"]] = {
                    "command": sys.executable,
                    "args": [str((ROOT / 'exo/extensions/extension_stdio.py')),
                             mcp["cwd"], *mcp["command"]],
                    "cwd": mcp["cwd"],
                    "env": env,
                }
            else:
                servers[mcp["name"]] = {"url": mcp["url"]}
        return servers

    def operator_profiles(self, provider: str | None = None) -> list[dict]:
        """Approved operator profiles. Lockdown policy stays in Loom code."""
        profiles = []
        for manifest in self._attached("operator", provider):
            if manifest.operator:
                profiles.append({
                    "extension_id": manifest.id,
                    "mcp_name": (manifest.mcp or {}).get("name"),
                    "label": manifest.operator["label"],
                    "providers": list(manifest.operator["providers"]),
                    "instructions": manifest.operator["instructions_text"],
                })
        return profiles

    def operator_instructions(self, provider: str) -> str:
        return "\n\n".join(p["instructions"] for p in self.operator_profiles(provider) if p["instructions"])

    def operator_providers(self) -> set[str]:
        providers: set[str] = set()
        for profile in self.operator_profiles():
            providers.update(profile["providers"])
        return providers

    def _identity(self, runtime_key: str) -> tuple[psutil.Process, dict] | None:
        record = self._runtime().get(runtime_key)
        if not record:
            return None
        try:
            proc = psutil.Process(int(record["pid"]))
            if abs(proc.create_time() - float(record["create_time"])) > 0.01 or not proc.is_running():
                return None
            return proc, record
        except (psutil.Error, KeyError, TypeError, ValueError):
            return None

    def _save_identity(self, runtime_key: str, proc: psutil.Process | None) -> None:
        runtime = self._runtime()
        if proc is None:
            runtime.pop(runtime_key, None)
        else:
            runtime[runtime_key] = {"pid": proc.pid, "create_time": proc.create_time(), "started_at": time.time()}
        self._write(self.runtime_path, {"schema_version": 1, "processes": runtime})

    def _health(self, manifest: ExtensionManifest) -> dict:
        if not manifest.health_url:
            identity = self._identity(manifest.id)
            return {"state": "running" if identity else "stopped", "detail": "process identity"}
        try:
            response = httpx.get(manifest.health_url, timeout=httpx.Timeout(2.0, connect=0.5))
            # A 404 or 401 means the health route isn't answering as declared.
            return {"state": "healthy" if 200 <= response.status_code < 400 else "unhealthy",
                    "http_status": response.status_code}
        except Exception as exc:
            return {"state": "unreachable", "detail": str(exc)[:300]}

    def _dashboard_info(
        self,
        manifest: ExtensionManifest,
        main_identity: tuple[psutil.Process, dict] | None,
    ) -> dict[str, Any] | None:
        if not manifest.dashboard_url:
            return None
        dash_identity = self._identity(self._dashboard_key(manifest.id))
        owner_identity = dash_identity if manifest.dashboard_command else main_identity
        try:
            response = httpx.get(manifest.dashboard_url, timeout=httpx.Timeout(2.0, connect=0.5))
            ok = 200 <= response.status_code < 400 or response.status_code in {401, 403}
            health: dict[str, Any] = {
                "state": "healthy" if ok else "unhealthy",
                "http_status": response.status_code,
            }
        except Exception as exc:
            if not owner_identity:
                health = {"state": "stopped", "detail": "process not running"}
            else:
                health = {"state": "unreachable", "detail": str(exc)[:300]}
        return {
            "url": manifest.dashboard_url,
            "label": manifest.dashboard_label or "Dashboard",
            "has_process": bool(manifest.dashboard_command),
            "command": manifest.dashboard_command,
            "cwd": str(manifest.dashboard_cwd) if manifest.dashboard_cwd else None,
            "pid": dash_identity[0].pid if dash_identity else None,
            "health": health,
        }

    def describe(self, extension_id: str) -> dict:
        manifest = self.manifest(extension_id)
        identity = self._identity(extension_id)
        return {
            **manifest.public(),
            "enabled": extension_id not in self._disabled(),
            "approval": self.approval_state(manifest),
            "pid": identity[0].pid if identity else None,
            "health": self._health(manifest),
            "dashboard": self._dashboard_info(manifest, identity),
            "port_verification": self.verify_ports(manifest),
        }

    def list(self) -> list[dict]:
        items = []
        for extension_id in sorted(self._refs()):
            try:
                items.append(self.describe(extension_id))
            except Exception as exc:
                items.append({"id": extension_id, "state": "invalid", "error": str(exc)})
        return items

    def list_for_workspace(self, workspace: str | Path) -> list[dict]:
        """Describe registered extensions whose workspace overlaps ``workspace``."""
        items = []
        for extension_id, raw_path in sorted(self._refs().items()):
            try:
                manifest = self.manifest(extension_id)
            except Exception as exc:
                try:
                    if workspace_matches(workspace, raw_path):
                        items.append({
                            "id": extension_id,
                            "state": "invalid",
                            "error": str(exc),
                            "manifest_path": raw_path,
                        })
                except OSError:
                    pass
                continue
            if workspace_matches(workspace, manifest.workspace_root):
                items.append(self.describe(extension_id))
        return items

    def require_for_workspace(self, extension_id: str, workspace: str | Path) -> ExtensionManifest:
        """Load ``extension_id`` and verify it belongs to ``workspace``."""
        manifest = self.manifest(extension_id)
        if not workspace_matches(workspace, manifest.workspace_root):
            raise ExtensionError(
                f"Extension {extension_id!r} is not associated with this workspace"
            )
        return manifest

    def _spawn_process(
        self,
        runtime_key: str,
        *,
        command: list[str],
        cwd: Path,
        environment: dict[str, str],
        log_name: str,
    ) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.logs_dir / log_name
        log = open(log_path, "ab", buffering=0)
        kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": {**os.environ, **environment},
            "stdin": subprocess.DEVNULL,
            "stdout": log,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        else:
            kwargs["start_new_session"] = True
        try:
            handle = subprocess.Popen(command, **kwargs)
        except Exception:
            log.close()
            raise
        self._handles[runtime_key] = handle
        proc = psutil.Process(handle.pid)
        self._save_identity(runtime_key, proc)

    def _stop_process(self, runtime_key: str, *, timeout: float = 8.0) -> None:
        identity = self._identity(runtime_key)
        if not identity:
            self._save_identity(runtime_key, None)
            self._handles.pop(runtime_key, None)
            return
        proc, _ = identity
        processes = proc.children(recursive=True) + [proc]
        for child in reversed(processes):
            try:
                child.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(processes, timeout=max(0.1, timeout))
        for child in alive:
            try:
                child.kill()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(alive, timeout=3.0)
        if alive:
            raise ExtensionError(f"Extension process tree did not exit: {[p.pid for p in alive]}")
        self._save_identity(runtime_key, None)
        self._handles.pop(runtime_key, None)

    def start(self, extension_id: str) -> dict:
        manifest = self.manifest(extension_id)
        if not manifest.command:
            raise ExtensionError("Extension has no start command; its stdio MCP is launched per agent session")
        if self._identity(extension_id):
            raise ExtensionError("Extension is already running")
        self._require_ports(manifest, "main")
        disabled = self._disabled()
        if extension_id in disabled:
            disabled.discard(extension_id)
            self._write_registry(self._refs(), self._approvals(), disabled)
        self._spawn_process(
            extension_id,
            command=manifest.command,
            cwd=manifest.cwd,
            environment=manifest.environment,
            log_name=f"{extension_id}.log",
        )
        return self.describe(extension_id)

    def _find_bundled_example(
        self, extension_id: str, examples_root: Path | None = None
    ) -> ExtensionManifest | None:
        base = examples_root or (ROOT / "extensions")
        if not base.is_dir():
            return None
        for child in sorted(base.iterdir()):
            manifest_path = child / "exo-extension.json"
            if not child.is_dir() or not manifest_path.is_file():
                continue
            try:
                manifest = load_manifest(manifest_path)
            except ExtensionError as exc:
                log.warning("Skipping invalid bundled example manifest %s: %s", manifest_path, exc)
                continue
            if manifest.id == extension_id:
                return manifest
        return None

    def bundled_examples(self, examples_root: Path | None = None) -> list[dict]:
        """Discover shipped reference extensions carrying an ``exo-extension.json``."""
        base = examples_root or (ROOT / "extensions")
        if not base.is_dir():
            return []
        refs = self._refs()
        disabled = self._disabled()
        items = []
        for child in sorted(base.iterdir()):
            manifest_path = child / "exo-extension.json"
            if not child.is_dir() or not manifest_path.is_file():
                continue
            try:
                manifest = load_manifest(manifest_path)
            except ExtensionError as exc:
                log.warning("Skipping invalid bundled example manifest %s: %s", manifest_path, exc)
                continue
            ext_id = manifest.id
            registered = ext_id in refs
            is_disabled = ext_id in disabled
            custom_override = False
            health: dict[str, Any] = {"state": "disabled" if is_disabled else "off"}
            dash_url = manifest.dashboard_url
            dash_label = manifest.dashboard_label
            running = False
            if registered:
                try:
                    reg_manifest = self.manifest(ext_id)
                    custom_override = Path(refs[ext_id]).resolve() != manifest.manifest_path
                    identity = self._identity(ext_id)
                    running = bool(identity)
                    health = self._health(reg_manifest)
                    dash_url = reg_manifest.dashboard_url
                    dash_label = reg_manifest.dashboard_label
                except ExtensionError as exc:
                    health = {"state": "invalid", "detail": str(exc)}
            items.append({
                "id": ext_id,
                "name": manifest.name,
                "version": manifest.version,
                "description": manifest.description,
                "kind": manifest.kind,
                "manifest_path": str(manifest.manifest_path),
                "workspace_root": str(manifest.workspace_root),
                "dashboard_url": dash_url,
                "dashboard_label": dash_label,
                "ports": list(manifest.ports),
                "bundled": True,
                "registered": registered,
                "disabled": is_disabled,
                "enabled": registered and not is_disabled,
                "custom_override": custom_override,
                "running": running,
                "health": health,
            })
        return items

    def enable(
        self,
        extension_id: str,
        *,
        start: bool = True,
        examples_root: Path | None = None,
    ) -> dict:
        """Enable a registered or bundled example extension and start its service."""
        refs = self._refs()
        if extension_id not in refs:
            example = self._find_bundled_example(extension_id, examples_root)
            if example is None:
                raise ExtensionError("Extension is not registered")
            self.register(example.manifest_path)
        disabled = self._disabled()
        if extension_id in disabled:
            disabled.discard(extension_id)
            self._write_registry(self._refs(), self._approvals(), disabled)
        manifest = self.manifest(extension_id)
        start_error: str | None = None
        if start and manifest.command and not self._identity(extension_id):
            try:
                self.start(extension_id)
            except (ExtensionError, OSError) as exc:
                start_error = str(exc)
        described = self.describe(extension_id)
        if start_error:
            described["start_error"] = start_error
        return described

    def disable(
        self,
        extension_id: str,
        *,
        timeout: float = 8.0,
        examples_root: Path | None = None,
    ) -> dict:
        """Stop an extension (if running) and mark it disabled in the registry."""
        refs = self._refs()
        registered = extension_id in refs
        example = self._find_bundled_example(extension_id, examples_root)
        if not registered and example is None:
            raise ExtensionError("Extension is not registered")
        if registered:
            self._stop_process(extension_id, timeout=timeout)
            self._stop_process(self._dashboard_key(extension_id), timeout=timeout)
        disabled = self._disabled()
        disabled.add(extension_id)
        self._write_registry(refs, self._approvals(), disabled)
        if registered:
            return self.describe(extension_id)
        return next(
            (item for item in self.bundled_examples(examples_root) if item["id"] == extension_id),
            {"id": extension_id, "enabled": False, "disabled": True},
        )

    def stop(self, extension_id: str, timeout: float = 8.0) -> dict:
        self.manifest(extension_id)
        self._stop_process(extension_id, timeout=timeout)
        return self.describe(extension_id)

    def restart(self, extension_id: str, timeout: float = 8.0) -> dict:
        manifest = self.manifest(extension_id)
        if not manifest.command:
            raise ExtensionError("Extension has no start command; its stdio MCP is launched per agent session")
        if self._identity(extension_id):
            self._stop_process(extension_id, timeout=timeout)
        return self.start(extension_id)

    def start_dashboard(self, extension_id: str) -> dict:
        manifest = self.manifest(extension_id)
        if not manifest.dashboard_command:
            raise ExtensionError("Extension manifest has no dashboard command")
        key = self._dashboard_key(extension_id)
        if self._identity(key):
            raise ExtensionError("Extension dashboard is already running")
        self._require_ports(manifest, "dashboard")
        self._spawn_process(
            key,
            command=manifest.dashboard_command,
            cwd=manifest.dashboard_cwd or manifest.cwd,
            environment=manifest.environment,
            log_name=f"{extension_id}.dashboard.log",
        )
        return self.describe(extension_id)

    def stop_dashboard(self, extension_id: str, timeout: float = 8.0) -> dict:
        manifest = self.manifest(extension_id)
        if not manifest.dashboard_command:
            raise ExtensionError("Extension manifest has no dashboard command")
        self._stop_process(self._dashboard_key(extension_id), timeout=timeout)
        return self.describe(extension_id)

    def restart_dashboard(self, extension_id: str, timeout: float = 8.0) -> dict:
        manifest = self.manifest(extension_id)
        if not manifest.dashboard_command:
            raise ExtensionError("Extension manifest has no dashboard command")
        key = self._dashboard_key(extension_id)
        if self._identity(key):
            self._stop_process(key, timeout=timeout)
        return self.start_dashboard(extension_id)

    def read_logs(
        self,
        extension_id: str,
        *,
        component: str = "main",
        lines: int = 120,
        max_chars: int = 16000,
    ) -> dict:
        """Read the tail of an extension's main or dashboard log file."""
        self.manifest(extension_id)
        comp = "dashboard" if component == "dashboard" else "main"
        log_name = f"{extension_id}.dashboard.log" if comp == "dashboard" else f"{extension_id}.log"
        log_path = self.logs_dir / log_name
        if not log_path.exists():
            return {"id": extension_id, "component": comp, "log_path": str(log_path), "exists": False, "text": ""}
        limit_lines = max(1, min(int(lines), 500))
        limit_chars = max(256, min(int(max_chars), 64000))
        with log_path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 262144))
            raw = stream.read().decode("utf-8", errors="replace")
        tail = "\n".join(raw.splitlines()[-limit_lines:])
        if len(tail) > limit_chars:
            tail = tail[-limit_chars:]
        return {"id": extension_id, "component": comp, "log_path": str(log_path), "exists": True, "text": tail}

    def update(self, extension_id: str, timeout: float = 300.0) -> dict:
        manifest = self.manifest(extension_id)
        if not manifest.update_command:
            raise ExtensionError("Extension manifest has no update command")
        if self._identity(extension_id) or self._identity(self._dashboard_key(extension_id)):
            raise ExtensionError("Stop the extension before updating it")
        result = subprocess.run(
            manifest.update_command,
            cwd=str(manifest.cwd),
            env={**os.environ, **manifest.environment},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        output = ((result.stdout or "") + (result.stderr or ""))[-8000:]
        return {"ok": result.returncode == 0, "returncode": result.returncode, "output": output}

