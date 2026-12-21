"""Backrest (restic web UI) as an optional Admin-managed backup component.

Loom does not implement backups. Admin installs pinned, checksum-verified
Backrest and restic binaries, writes Backrest's configuration so each protected
workspace has a plan, triggers backups itself (plans carry no schedule, so Loom
can skip workspaces with a running agent turn) and reads status through
Backrest's documented ``Backup``/``GetOperations`` RPCs. Restores happen in
Backrest's own dashboard.

Facts this module relies on (Backrest v1.14.1, commit 875c9cb):
- Windows builds never download restic; ``--restic-cmd`` must name it.
- Windows defaults to tray mode; ``--windows-tray=false`` runs the server.
- A bare port binds every interface; always pass ``127.0.0.1:PORT``.
- Config edits are not hot-reloaded; restart after writing the file.
- Startup fills in generated fields (repo ``guid``, sync identity, ``modno``);
  later writes must preserve them.

This module has no web or process-lifetime code; Admin composes those.
"""
from __future__ import annotations

import base64
import bz2
import copy
import hashlib
import io
import ipaddress
import json
import os
import platform
import re
import secrets
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

BACKREST_VERSION = "1.14.1"
RESTIC_VERSION = "0.19.1"  # the version Backrest 1.14.1 requires

_BACKREST_URL = "https://github.com/garethgeorge/backrest/releases/download/v{v}/{asset}"
_RESTIC_URL = "https://github.com/restic/restic/releases/download/v{v}/{asset}"

# SHA-256 digests pinned 2026-11-02. Backrest: GitHub asset digests, matched
# against backrest_1.14.1_checksums.txt. restic: the release SHA256SUMS.
_BACKREST_ASSETS = {
    "windows-x86_64": ("backrest_Windows_x86_64.zip", "16b6d902303df77c14601325eada8656158e8a0531973d6094d22638ff45f545"),
    "windows-arm64": ("backrest_Windows_arm64.zip", "7776a47e4ebd04f5fecf9fe23ef243124001954135b30d5391c7a5b3633a90ac"),
    "linux-x86_64": ("backrest_Linux_x86_64.tar.gz", "acc7835a9c55b3d254f0fa285cacbe87ac912cb7e069d0211924838020e6921c"),
    "linux-arm64": ("backrest_Linux_arm64.tar.gz", "b53718cd6e042e7d99538cb652968ab966a5c53fabd556785648ceb13320a320"),
    "darwin-x86_64": ("backrest_Darwin_x86_64.tar.gz", "d59cb358f05ddcd265122091f249b0a1df493498909ea91d54f98fe84de27ebb"),
    "darwin-arm64": ("backrest_Darwin_arm64.tar.gz", "ee938b56d796c96a8aaa5e40f8e8deb8c435f152992c541a5f53120892275695"),
}
# restic publishes no Windows ARM64 build; that platform runs the x64 binary
# under emulation (unverified for VSS).
_RESTIC_ASSETS = {
    "windows-x86_64": ("restic_0.19.1_windows_amd64.zip", "da948ad707ed690426473aaba2046cd61f8f90f6f0e7dab6be0d5796531de67d"),
    "windows-arm64": ("restic_0.19.1_windows_amd64.zip", "da948ad707ed690426473aaba2046cd61f8f90f6f0e7dab6be0d5796531de67d"),
    "linux-x86_64": ("restic_0.19.1_linux_amd64.bz2", "f415415624dcc452f2a02b8c33641791a8c6d6d3b65bbb3543fcf9a25151585c"),
    "linux-arm64": ("restic_0.19.1_linux_arm64.bz2", "a5f64aaab53d51e311fa3829124c5b703f2d14cf187d8640b6be3b2b49376465"),
    "darwin-x86_64": ("restic_0.19.1_darwin_amd64.bz2", "c38d579622cf602f665234c5a8c315030b6cf70656028fe6dc29a786b60e5f35"),
    "darwin-arm64": ("restic_0.19.1_darwin_arm64.bz2", "7be0a144ccc377880f294204aa271d76e4b79554b42a751151d425ce6ebac143"),
}

# Rebuildable or generated content. Matched by restic against path components.
DEFAULT_EXCLUDES = (
    "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", ".tox", "scratch", ".tmp*", "pytest-of-*",
)

DEFAULT_PORT = 9898
CONFIG_VERSION = 6


class BackrestError(RuntimeError):
    pass


def platform_key(system: str | None = None, machine: str | None = None) -> str:
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "x64": "x86_64",
            "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    key = f"{system}-{arch}"
    if arch is None or key not in _BACKREST_ASSETS:
        raise BackrestError(f"Backrest is not available for {system}/{machine}")
    return key


def default_root() -> Path:
    """Machine-level Backrest state: binaries, config, data. Never in a checkout."""
    override = os.environ.get("LOOM_BACKREST_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data).expanduser().resolve() / "A Shadow Loom" / "backrest"
    state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    if state_home:
        return Path(state_home).expanduser().resolve() / "a-shadow-loom" / "backrest"
    return Path.home().resolve() / ".local" / "state" / "a-shadow-loom" / "backrest"


def default_repository() -> Path:
    """Default repository on the system drive, outside any workspace."""
    if os.name == "nt":
        return Path(os.environ.get("SystemDrive", "C:") + "\\") / "LoomBackups" / "repo"
    return default_root() / "repo"


@dataclass(frozen=True)
class Installation:
    root: Path
    backrest: Path
    restic: Path

    @property
    def config_file(self) -> Path:
        return self.root / "config.json"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"


def installation(root: Path | None = None, key: str | None = None) -> Installation:
    root = Path(root or default_root())
    key = key or platform_key()
    suffix = ".exe" if key.startswith("windows") else ""
    bin_dir = root / "bin" / f"backrest-{BACKREST_VERSION}"
    return Installation(root, bin_dir / f"backrest{suffix}", bin_dir / f"restic{suffix}")


def is_installed(inst: Installation) -> bool:
    return inst.backrest.is_file() and inst.restic.is_file()


def _verified(data: bytes, expected: str, label: str) -> bytes:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise BackrestError(f"{label} checksum mismatch: expected {expected}, got {actual}")
    return data


def _member(names: Iterable[str], wanted: str) -> str:
    for name in names:
        if Path(name).name == wanted:
            return name
    raise BackrestError(f"{wanted} not found in archive")


def _extract_backrest(data: bytes, asset: str, target: Path) -> None:
    if asset.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            payload = archive.read(_member(archive.namelist(), target.name))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            member = archive.getmember(_member(archive.getnames(), target.name))
            handle = archive.extractfile(member)
            if handle is None:
                raise BackrestError(f"{target.name} is not a regular file in {asset}")
            payload = handle.read()
    _write_executable(target, payload)


def _extract_restic(data: bytes, asset: str, target: Path) -> None:
    if asset.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".exe")]
            if len(names) != 1:
                raise BackrestError(f"expected one executable in {asset}, found {names}")
            payload = archive.read(names[0])
    else:
        payload = bz2.decompress(data)
    _write_executable(target, payload)


def _write_executable(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.chmod(tmp, 0o755)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def install(inst: Installation, *, fetch: Callable[[str], bytes], key: str | None = None) -> Installation:
    """Download, verify and place both binaries. Nothing is written unless verified."""
    key = key or platform_key()
    backrest_asset, backrest_sha = _BACKREST_ASSETS[key]
    restic_asset, restic_sha = _RESTIC_ASSETS[key]
    backrest_data = _verified(fetch(_BACKREST_URL.format(v=BACKREST_VERSION, asset=backrest_asset)),
                              backrest_sha, backrest_asset)
    restic_data = _verified(fetch(_RESTIC_URL.format(v=RESTIC_VERSION, asset=restic_asset)),
                            restic_sha, restic_asset)
    _extract_backrest(backrest_data, backrest_asset, inst.backrest)
    _extract_restic(restic_data, restic_asset, inst.restic)
    return inst


def plan_id(workspace: str | Path) -> str:
    """Stable, readable plan ID for a workspace path."""
    path = str(Path(workspace).resolve())
    slug = re.sub(r"[^a-z0-9]+", "-", Path(path).name.lower()).strip("-")[:32] or "workspace"
    digest = hashlib.sha256(os.path.normcase(path).encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


def new_repository_password() -> str:
    return secrets.token_urlsafe(32)


LOGIN_USER = "loom"


def bcrypt_field(secret: str) -> str:
    """Backrest's ``passwordBcrypt``: standard Base64 of the bcrypt hash."""
    import bcrypt  # imported lazily so the rest of the module needs no extra package
    return base64.b64encode(bcrypt.hashpw(secret.encode("utf-8"), bcrypt.gensalt())).decode("ascii")


def build_config(*, instance: str, repository: str | Path, password: str,
                 workspaces: Iterable[str | Path], login_hash: str,
                 excludes: Iterable[str] = DEFAULT_EXCLUDES,
                 plan_excludes: dict[str, Iterable[str]] | None = None,
                 keep_last: int = 48, existing: dict | None = None) -> dict:
    """Backrest config with one local repo and one unscheduled plan per workspace.

    Fields Backrest generated in ``existing`` (repo ``guid``, sync identity,
    ``modno``, version migrations, extra plans or users the owner added in the
    dashboard) are preserved. Loom only owns repo ``loom``, user ``loom`` and
    plans whose IDs it derives from workspace paths. Authentication is always
    on: the dashboard can restore and run commands, so it must never be open,
    even on loopback.
    """
    config = copy.deepcopy(existing) if existing else {}
    config.setdefault("version", CONFIG_VERSION)
    config.setdefault("modno", 0)
    config["instance"] = config.get("instance") or instance
    users = [u for u in (config.get("auth") or {}).get("users", []) if u.get("name") != LOGIN_USER]
    config["auth"] = {**(config.get("auth") or {}), "disabled": False,
                      "users": [{"name": LOGIN_USER, "passwordBcrypt": login_hash}, *users]}

    repos = [r for r in config.get("repos", []) if r.get("id") != "loom"]
    previous = next((r for r in config.get("repos", []) if r.get("id") == "loom"), {})
    repo = {**previous, "id": "loom", "uri": str(repository), "password": password}
    if not previous.get("guid"):
        repo["autoInitialize"] = True
    config["repos"] = [repo, *repos]

    owned = {plan_id(w): str(Path(w).resolve()) for w in workspaces}
    # Absolute subfolders the owner unchecked inside a protected folder.
    extra = {plan_id(w): [str(Path(p).resolve()) for p in paths]
             for w, paths in (plan_excludes or {}).items()}
    kept = [p for p in config.get("plans", []) if p.get("repo") != "loom" or p.get("id") in owned]
    by_id = {p["id"]: p for p in kept if p.get("repo") == "loom"}
    others = [p for p in kept if p.get("repo") != "loom"]
    plans = []
    for pid, path in owned.items():
        plan = dict(by_id.get(pid, {}))
        plan.update({
            "id": pid, "repo": "loom", "paths": [path],
            "excludes": [*excludes, *extra.get(pid, [])],
            # Loom triggers backups so it can skip workspaces with a live turn.
            "schedule": {"disabled": True},
            "retention": {"policyKeepLastN": int(keep_last)},
        })
        plans.append(plan)
    config["plans"] = plans + others
    return config


def read_config(inst: Installation) -> dict | None:
    try:
        return json.loads(inst.config_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def write_config(inst: Installation, config: dict) -> None:
    inst.config_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=inst.config_file.parent, prefix=".config.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2)
        os.replace(tmp, inst.config_file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def bind_address(host: str, port: int) -> str:
    """An explicit IP:port. Backrest treats a bare port as every interface."""
    address = ipaddress.ip_address(str(host).strip())
    if address.is_unspecified:
        raise BackrestError("Backrest must bind a specific address, not every interface")
    port = int(port)
    if not 1 <= port <= 65535:
        raise BackrestError(f"invalid port {port}")
    return f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"


def command(inst: Installation, *, port: int = DEFAULT_PORT, host: str = "127.0.0.1",
            key: str | None = None) -> list[str]:
    argv = [str(inst.backrest),
            "--bind-address", bind_address(host, port),
            "--config-file", str(inst.config_file),
            "--data-dir", str(inst.data_dir),
            "--restic-cmd", str(inst.restic)]
    if (key or platform_key()).startswith("windows"):
        argv.append("--windows-tray=false")
    return argv


def summarize_operations(operations: list[dict]) -> dict:
    """Latest backup attempt and latest success from GetOperations output.

    int64 fields arrive as strings; dry runs and non-backup operations are ignored.
    """
    backups = [op for op in operations if "operationBackup" in op and not op.get("dryRun")]
    def started(op):
        try:
            return int(op.get("unixTimeStartMs") or 0)
        except (TypeError, ValueError):
            return 0
    backups.sort(key=started)
    latest = backups[-1] if backups else None
    succeeded = [op for op in backups if op.get("status") in ("STATUS_SUCCESS", "STATUS_WARNING")]
    last_ok = succeeded[-1] if succeeded else None
    def brief(op):
        if op is None:
            return None
        return {"status": op.get("status"), "started_ms": started(op),
                "ended_ms": int(op.get("unixTimeEndMs") or 0) or None,
                "snapshot_id": op.get("snapshotId"), "message": op.get("displayMessage")}
    return {"latest": brief(latest), "last_success": brief(last_ok)}


def repository_bytes(repository: str | Path) -> int:
    """On-disk size of the repository, which is what the storage cap is about."""
    total = 0
    for current, _dirs, files in os.walk(repository):
        for name in files:
            try:
                total += os.lstat(os.path.join(current, name)).st_size
            except OSError:
                pass
    return total
