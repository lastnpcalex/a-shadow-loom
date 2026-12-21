"""Frozen fleet usage snapshots owned by Admin.

The instance-side daily report (`usage_activity_reports`) is Main-only and
first-write-wins. These snapshots are the fleet equivalent: one record per
finished-or-running calendar day, ISO week and month, keyed by the window
label so re-freezing a running window replaces its own record instead of
accumulating duplicates.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()
_KEEP = 24


def _path() -> Path:
    from exo.core.exo_state import state_path
    return Path(state_path("usage", "fleet-snapshots.json"))


def _read() -> dict:
    try:
        value = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(value: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def save(kind: str, payload: dict) -> dict:
    """Freeze one window. Same label replaces; older labels are trimmed."""
    window = payload.get("window") or {}
    label = str(window.get("label") or "")
    if not label:
        raise ValueError("snapshot payload has no window label")
    record = {
        "kind": kind,
        "label": label,
        "partial": bool(window.get("partial")),
        "start": window.get("start"),
        "end": window.get("end"),
        "frozen_at": time.time(),
        "loom": payload.get("loom") or {},
        "account": payload.get("account") or {},
        "compute": payload.get("compute") or {},
        "providers": payload.get("providers") or {},
        "instances": [{key: item.get(key) for key in
                       ("label", "port", "turns", "input", "output", "available", "error")}
                      for item in (payload.get("instances") or [])],
    }
    with _LOCK:
        store = _read()
        bucket = store.setdefault(kind, {})
        bucket[label] = record
        for stale in sorted(bucket)[:-_KEEP]:
            bucket.pop(stale, None)
        _write(store)
    return record


def listing() -> dict:
    with _LOCK:
        store = _read()
    return {
        kind: [store[kind][label] for label in sorted(store.get(kind, {}), reverse=True)]
        for kind in ("day", "week", "month", "year")
    }
