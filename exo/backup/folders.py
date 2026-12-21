"""Which folders to back up: discovery merge, defaults, nesting and plans.

Folders come from every Loom instance's workspace catalog (folders its
conversations used) plus each named instance's workspace root and anything
added by hand. The owner's choice per folder is a decision: ``on`` or ``off``.

Defaults are deliberately narrow: only folders that agents use heavily, that
are not synced by OneDrive (OneDrive keeps its own versions, and reading
online-only files downloads them), and that fit comfortably within the cap.
Folders first seen after the defaults were applied stay ``new`` until the
owner decides.

Nesting: a folder inside one that is on is *covered* by the parent's plan
unless its own decision is ``off``, in which case it is excluded from the
parent's backup. Only top-level ``on`` folders get plans of their own.
"""
from __future__ import annotations

import fnmatch
import os
import time
from pathlib import Path, PureWindowsPath
from typing import Iterable

from exo.backup.backrest import DEFAULT_EXCLUDES

AGENTIC_MESSAGES = 500         # conversation messages that make a folder "highly agentic"
MEASURE_MAX_FILES = 200_000
MEASURE_MAX_SECONDS = 90.0
_ONEDRIVE_ENV = ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")


def norm(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def valid(path: str) -> bool:
    """Absolute with a drive (or POSIX root). Rejects corrupt rows like ':\\x'."""
    if os.name == "nt":
        p = PureWindowsPath(path)
        return bool(p.drive) and bool(p.root) and len(p.drive) >= 2 and p.drive[0].isalpha()
    return Path(path).is_absolute()


def inside(child: str, parent: str) -> bool:
    c, p = norm(child), norm(parent)
    return c != p and c.startswith(p.rstrip(os.sep) + os.sep)


def on_onedrive(path: str, environ: dict | None = None) -> bool:
    environ = os.environ if environ is None else environ
    for var in _ONEDRIVE_ENV:
        root = (environ.get(var) or "").strip()
        if root and (norm(path) == norm(root) or inside(path, root)):
            return True
    return any(part.lower().startswith("onedrive") for part in Path(path).parts[1:])


def merge_catalogs(sources: dict[str, dict]) -> dict[str, dict]:
    """``sources``: instance name -> {"rows": catalog rows, "workspace_root": str|None}."""
    merged: dict[str, dict] = {}
    for instance, payload in sources.items():
        entries = [(row.get("project_dir"), row, False) for row in payload.get("rows") or []]
        if payload.get("workspace_root"):
            entries.append((payload["workspace_root"], {}, True))
        for path, row, is_root in entries:
            if not path or not str(path).strip():
                continue
            path = str(path).strip()
            item = merged.setdefault(norm(path), {
                "path": path, "sources": [], "conversations": 0, "messages": 0,
                "updated_at": 0.0, "instance_root": False})
            if instance not in item["sources"]:
                item["sources"].append(instance)
            item["conversations"] += int(row.get("conversation_count") or 0)
            item["messages"] += int(row.get("message_count") or 0)
            item["updated_at"] = max(float(item["updated_at"]), float(row.get("updated_at") or 0))
            item["instance_root"] = item["instance_root"] or is_root
    return merged


def measure(path: str, *, max_files: int = MEASURE_MAX_FILES,
            max_seconds: float = MEASURE_MAX_SECONDS, clock=time.monotonic) -> dict:
    """Bytes the backup would read, skipping the default excludes. Bounded."""
    started = clock()
    files = total = 0
    complete = True
    for current, dirs, names in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if not any(fnmatch.fnmatch(d, pat) for pat in DEFAULT_EXCLUDES)]
        for name in names:
            if any(fnmatch.fnmatch(name, pat) for pat in DEFAULT_EXCLUDES):
                continue
            try:
                total += os.lstat(os.path.join(current, name)).st_size
            except OSError:
                continue
            files += 1
            if files >= max_files or clock() - started > max_seconds:
                complete = False
                break
        if not complete:
            break
    return {"bytes": total, "files": files, "complete": complete}


def ineligible_reason(item: dict, size: dict | None, *, exists: bool,
                      environ: dict | None = None) -> str | None:
    """Why a folder is not a default candidate, or None if it is one."""
    if not valid(item["path"]):
        return "Not a valid folder path"
    if not exists:
        return "Folder no longer exists"
    if on_onedrive(item["path"], environ):
        return "Synced by OneDrive (OneDrive keeps versions)"
    if not (item.get("instance_root") or item.get("messages", 0) >= AGENTIC_MESSAGES):
        return "Little agent activity"
    if not size or not size.get("complete"):
        return "Too large to measure quickly"
    return None


def apply_defaults(catalog: dict, sizes: dict, decisions: dict, cap_bytes: int,
                   *, exists=os.path.isdir, environ: dict | None = None) -> dict:
    """Decide every undecided folder once.

    Candidates are taken in priority order (named Loom workspaces, then most
    agent messages) while their combined size stays within the cap. A folder
    inside a chosen one is covered by it, so its bytes are not counted twice.
    """
    decided = dict(decisions)
    reasons: dict[str, str] = {}
    undecided = [k for k in catalog if k not in decided]
    candidates = []
    for key in undecided:
        why = ineligible_reason(catalog[key], sizes.get(key),
                                exists=exists(catalog[key]["path"]), environ=environ)
        if why is None:
            candidates.append(key)
        else:
            reasons[key] = why
    candidates.sort(key=lambda k: (not catalog[k].get("instance_root"),
                                   -int(catalog[k].get("messages") or 0), len(k)))

    def chosen_bytes() -> int:
        roots = [k for k, d in decided.items() if d == "on" and k in catalog
                 and covering_parent(catalog[k]["path"], catalog, decided) is None]
        return sum(int((sizes.get(k) or {}).get("bytes", 0)) for k in roots)

    for key in candidates:
        if covering_parent(catalog[key]["path"], catalog, decided) is not None:
            continue  # decided below as covered
        trial = {**decided, key: "on"}
        roots = [k for k, d in trial.items() if d == "on" and k in catalog
                 and covering_parent(catalog[k]["path"], catalog, trial) is None]
        total = sum(int((sizes.get(k) or {}).get("bytes", 0)) for k in roots)
        if total <= cap_bytes:
            decided[key], reasons[key] = "on", (
                "Loom workspace" if catalog[key].get("instance_root") else "Highly agentic")
        else:
            gib = int(sizes[key]["bytes"]) / 1024 ** 3
            reasons[key] = f"Would exceed the cap ({gib:.1f} GiB; {chosen_bytes() / 1024 ** 3:.1f} GiB already chosen)"

    for key in sorted(undecided, key=len):
        covered = covering_parent(catalog[key]["path"], catalog, decided) is not None
        if covered and decided.get(key, "on") == "on":
            # Includes a busy child chosen before its parent turned on.
            decided[key], reasons[key] = "on", "Covered by parent"
        elif key not in decided:
            decided[key] = "off"
    return {"decisions": decided, "reasons": reasons}


def covering_parent(path: str, catalog: dict, decisions: dict) -> str | None:
    """Nearest ancestor folder that is on, if any."""
    best = None
    for key, item in catalog.items():
        if decisions.get(key) == "on" and inside(path, item["path"]):
            if best is None or len(key) > len(best):
                best = key
    return best


def plans(catalog: dict, decisions: dict, *, exists=os.path.isdir) -> tuple[list[str], dict[str, list[str]]]:
    """(top-level folders to back up, {folder: unchecked subfolders to exclude})."""
    roots = [item["path"] for key, item in catalog.items()
             if decisions.get(key) == "on" and valid(item["path"]) and exists(item["path"])
             and covering_parent(item["path"], catalog, decisions) is None]
    excludes: dict[str, list[str]] = {}
    for key, item in catalog.items():
        if decisions.get(key) != "off":
            continue
        for root in roots:
            if inside(item["path"], root):
                excludes.setdefault(root, []).append(item["path"])
    return sorted(roots, key=norm), excludes


def describe(catalog: dict, decisions: dict, sizes: dict, reasons: dict,
             *, exists=os.path.isdir, environ: dict | None = None) -> list[dict]:
    """Rows for the Backups page, parents before their children."""
    rows = []
    # Component-wise, so "C:\\a\\b" follows "C:\\a" before "C:\\a-b".
    for key in sorted(catalog, key=lambda k: [p.lower() for p in Path(catalog[k]["path"]).parts]):
        item = catalog[key]
        decision = decisions.get(key)
        parent = covering_parent(item["path"], catalog, decisions)
        if decision is None:
            state = "new"
        elif parent is not None:
            state = "excluded" if decision == "off" else "covered"
        else:
            state = "backed_up" if decision == "on" else "off"
        rows.append({
            **item, "key": key, "decision": decision, "state": state,
            "parent": catalog[parent]["path"] if parent else None,
            "exists": valid(item["path"]) and exists(item["path"]),
            "valid": valid(item["path"]), "onedrive": on_onedrive(item["path"], environ),
            "size": sizes.get(key), "reason": reasons.get(key),
        })
    return rows


def new_folders(catalog: dict, decisions: dict) -> list[str]:
    return [item["path"] for key, item in catalog.items() if key not in decisions]


def candidates_to_measure(catalog: dict, decisions: dict, sizes: dict, *, now: float,
                          max_age: float = 7 * 86400, exists=os.path.isdir,
                          environ: dict | None = None) -> Iterable[str]:
    """Folders whose size matters: possible defaults and anything switched on."""
    for key, item in catalog.items():
        if not valid(item["path"]) or not exists(item["path"]):
            continue
        relevant = decisions.get(key) == "on" or (
            key not in decisions and not on_onedrive(item["path"], environ))
        size = sizes.get(key)
        if relevant and (not size or now - size.get("measured_at", 0) > max_age):
            yield key
