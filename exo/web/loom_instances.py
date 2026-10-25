"""Named Loom instances owned by one Admin; never copies a live database.

The registry is machine state. Instance data and workspace directories belong
to the instance, while executable code continues to come from this checkout.
"""
from __future__ import annotations

from exo.paths import ROOT


import json
import os
from pathlib import Path
import shutil
import threading
import uuid

from exo.core.exo_state import state_path

CODE_ROOT = ROOT
_lock = threading.RLock()


def registry_path():
    return Path(os.environ.get("LOOM_INSTANCE_REGISTRY") or state_path("instances", "registry.json"))


def read_registry():
    try:
        value = json.loads(registry_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("instances"), dict):
        raise ValueError("Invalid Loom instance registry")
    return value["instances"]


def _save(instances):
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"version": 1, "instances": instances}, indent=2), encoding="utf-8")
    temporary.replace(path)


def _absolute(value, label):
    if not isinstance(value, str) or not value.strip() or not Path(value).expanduser().is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    return Path(value).expanduser().resolve()


def _overlaps(left, right):
    return left == right or left in right.parents or right in left.parents


def validate_settings(data):
    label = data.get("label")
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 80:
        raise ValueError("Name must contain 1–80 characters")
    result = {"label": label.strip()}
    for key in ("enable_braid", "enable_weave"):
        value = data.get(key, False)
        if type(value) is not bool:
            raise ValueError(f"{key} must be a Boolean")
        result[key] = value
    theme = data.get("theme", "exoloom")
    if theme not in {"legacy", "exoloom", "studio"}:
        raise ValueError("Unknown appearance theme")
    result["theme"] = theme
    return result


def _copy_file_ignore_locks(src, dst, *, follow_symlinks=True):
    try:
        shutil.copy2(src, dst, follow_symlinks=follow_symlinks)
    except PermissionError:
        pass
    except OSError as e:
        if getattr(e, "winerror", None) in (32, 33):
            pass
        else:
            raise


def create_instance(data, *, occupied_ports=()):
    """Provision new directories only. Failure leaves files for inspection.

    Existing directories are deliberately refused, even when empty: creating a
    Loom must never overwrite an unrelated config, database or hidden file.
    """
    settings = validate_settings(data)
    port = data.get("port")
    if type(port) is not int or not 1024 <= port <= 65535 or port in occupied_ports:
        raise ValueError("Choose an unused, unclaimed port between 1024 and 65535")
    root = _absolute(data.get("data_root"), "Storage folder")
    workspace = _absolute(data.get("workspace_root"), "Workspace folder")
    source = _absolute(data["copy_from"], "Copy source") if data.get("copy_from") else None
    with _lock:
        instances = read_registry()
        if port in {info["port"] for info in instances.values()}:
            raise ValueError("Port already belongs to another Loom")
        if root.exists() or workspace.exists():
            raise ValueError("Storage and workspace destinations must be new folders")
        # A workspace inside its own data root is supported; a data root inside
        # the workspace would expose internal storage to ordinary agent tools.
        if root == workspace or workspace in root.parents:
            raise ValueError("Storage must not be inside the workspace")
        if root in workspace.parents and workspace.relative_to(root).parts[0] != "workspace":
            raise ValueError("Inside storage, use the workspace subfolder for workspaces")
        protected = [CODE_ROOT]
        for info in instances.values():
            protected.extend(Path(info[key]) for key in ("data_root", "workspace_root"))
        if any(_overlaps(candidate, other) for candidate in (root, workspace) for other in protected):
            raise ValueError("Instance folders must not overlap existing Loom folders or the installation")
        if source:
            if source.is_symlink() or source.is_junction() or not source.is_dir() or source == CODE_ROOT or source in CODE_ROOT.parents or any(_overlaps(source, p) for p in (root, workspace)):
                raise ValueError("Copy source must be an existing, separate workspace folder")
            # Do not follow junctions/symlinks into unrelated/private workspaces.
            for folder, dirs, files in os.walk(source, followlinks=False):
                for name in dirs + files:
                    path = Path(folder) / name
                    if path.is_symlink() or path.is_junction():
                        raise ValueError("Copy source contains a link/junction; copy ordinary files into a separate folder first")
        name = "loom-" + uuid.uuid4().hex[:12]
        root.mkdir(parents=True, exist_ok=False)
        if source:
            shutil.copytree(source, workspace, copy_function=_copy_file_ignore_locks)
        else:
            workspace.mkdir(parents=True, exist_ok=False)
        for folder in ("uploads", "characters", "personas", "lore", "state", "logs"):
            (root / folder).mkdir()
        info = {**settings, "port": port, "data_root": str(root),
                "workspace_root": str(workspace), "db": str(root / "loom.db")}
        (root / "config.json").write_text("{}\n", encoding="utf-8")
        instances[name] = info
        _save(instances)
        return name, info


def update_instance(name, data):
    with _lock:
        instances = read_registry()
        if name not in instances:
            raise ValueError("Unknown named Loom")
        settings = validate_settings({**instances[name], **data})
        instances[name].update(settings)
        _save(instances)
        return instances[name]


def launch_environment(name, info, inherited, *, relay_key):
    env = dict(inherited)
    env.pop("LOOM_PUBLIC_URL", None)  # Main's public origin is not this Loom's origin.
    root = Path(info["data_root"])
    env.update(LOOM_INSTANCE_ID=name, LOOM_INSTANCE_REGISTRY=str(registry_path().resolve()),
               LOOM_DATA_ROOT=str(root), LOOM_PORT=str(info["port"]), LOOM_DB=info["db"],
               EXO_STATE_DIR=str(root / "state"), LOOM_MACHINE_RELAY_KEY=str(relay_key),
               LOOM_WORKSPACE_RECOVERY_DIR=str(root / "state" / "workspace-recovery"),
               LOOM_SSL_CERT=str(CODE_ROOT / "certs" / "cert.pem"),
               LOOM_SSL_KEY=str(CODE_ROOT / "certs" / "key.pem"))
    return env


def current_instance():
    name = os.environ.get("LOOM_INSTANCE_ID")
    if not name:
        return None
    info = read_registry().get(name)
    if info is None:
        raise ValueError("This Loom is missing from the instance registry")
    return {"name": name, **info}


def require_workspace(path, *, browsing=False):
    """Enforce workspace selection, independent of browser controls."""
    current = current_instance()
    resolved = Path(path or (current["workspace_root"] if current else ".")).expanduser().resolve()
    if current:
        root = Path(current["workspace_root"]).resolve()
        if resolved != root and root not in resolved.parents:
            raise ValueError("Choose a workspace inside this Loom's workspace folder")
    else:
        for info in read_registry().values():
            for key in ("data_root", "workspace_root"):
                other = Path(info[key])
                blocked = resolved == other or other in resolved.parents if browsing else _overlaps(resolved, other)
                if blocked:
                    raise ValueError("That folder belongs to another Loom instance")
    return str(resolved)


def require_mode(mode):
    current = current_instance()
    if current and ((mode == "local" and not current["enable_braid"]) or
                    (mode == "weave" and not current["enable_weave"])):
        raise ValueError("This mode is disabled for this Loom")


def file_tool_error(arguments, workspace):
    """Check explicit structured paths. Shell effects still need OS isolation."""
    if isinstance(arguments, str):
        if arguments.startswith("*** Begin Patch"):
            arguments = {"input": arguments}
        else:
            try:
                decoded = json.loads(arguments)
            except ValueError:
                decoded = None
            arguments = decoded if isinstance(decoded, dict) else {"command": arguments}
    if not isinstance(arguments, dict):
        return ""
    try:
        from exo.permissions.permission_policy import request_paths
        from exo.permissions.permission_commands import literal_read_paths
        cwd = next((arguments[k] for k in ("cwd", "workdir", "working_directory")
                    if isinstance(arguments.get(k), str) and arguments[k]), None)
        base = (Path(workspace) / (cwd or ".")).resolve()
        if current_instance() or cwd:
            require_workspace(str(base))
        candidates = request_paths(arguments)
        command = next((arguments[k] for k in ("command", "cmd", "shell_command")
                        if isinstance(arguments.get(k), str)), None)
        if command:
            candidates.extend(literal_read_paths(command, arguments.get("command_argv")) or [])
        candidates.extend(arguments[k] for k in ("target_file", "directory", "dir")
                          if isinstance(arguments.get(k), str) and arguments[k])
        for key in ("pattern", "glob"):
            value = arguments.get(key)
            if isinstance(value, str) and (Path(value).is_absolute() or ".." in Path(value).parts):
                prefix = value
                for char in "*?[{":
                    prefix = prefix.split(char, 1)[0]
                candidates.append(prefix)
        for value in candidates:
            require_workspace(str(base / value))
    except ValueError as exc:
        return str(exc)
    return ""
