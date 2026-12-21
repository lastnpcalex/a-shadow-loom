"""Machine-wide subagent model preferences stored in each Loom's config.json.

The order decides which launchable selector an agent sees first, and therefore
which selector is marked recommended. Disabled selectors and disabled harnesses
are hidden from ``list_subagent_models`` and refused at launch. Disfavored
harnesses stay usable but sort after favored ones. Selectors that are no longer
in a harness's list stay in the saved record as dormant entries; the picker
ignores them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

KEY = "subagent_model_order"
DISABLED_MODELS_KEY = "subagent_disabled_models"
DISABLED_HARNESSES_KEY = "subagent_disabled_harnesses"
DISFAVORED_HARNESSES_KEY = "subagent_disfavored_harnesses"
MAX_SELECTORS = 500
MAX_SELECTOR_LENGTH = 300
MAX_HARNESSES = 64
MAX_HARNESS_LENGTH = 64
HARNESS_ALIASES = {"cc": "claude", "agy": "gemini", "antigravity": "gemini",
                   "dream_claude": "dream-claude"}


def normalize(value: Any) -> list[str]:
    """Return a clean ordered selector list, or raise ValueError."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("subagent_model_order must be a list of selector strings")
    out: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError("each subagent_model_order entry must be a selector string")
        selector = raw.strip()
        if not selector:
            continue
        if len(selector) > MAX_SELECTOR_LENGTH:
            raise ValueError(
                f"subagent_model_order entries must be at most {MAX_SELECTOR_LENGTH} characters"
            )
        if selector in seen:
            continue
        seen.add(selector)
        out.append(selector)
        if len(out) > MAX_SELECTORS:
            raise ValueError(f"subagent_model_order accepts at most {MAX_SELECTORS} entries")
    return out


def normalize_harnesses(value: Any, key: str) -> list[str]:
    """Return a clean harness-key list, or raise ValueError."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{key} must be a list of harness names")
    out: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError(f"each {key} entry must be a harness name")
        name = raw.strip().lower()
        if not name:
            continue
        name = HARNESS_ALIASES.get(name, name)
        if len(name) > MAX_HARNESS_LENGTH:
            raise ValueError(
                f"{key} entries must be at most {MAX_HARNESS_LENGTH} characters"
            )
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
        if len(out) > MAX_HARNESSES:
            raise ValueError(f"{key} accepts at most {MAX_HARNESSES} entries")
    return out


def normalize_disabled_models(value: Any) -> list[str]:
    return normalize(value)


def normalize_disabled_harnesses(value: Any) -> list[str]:
    return normalize_harnesses(value, DISABLED_HARNESSES_KEY)


def normalize_disfavored_harnesses(value: Any) -> list[str]:
    return normalize_harnesses(value, DISFAVORED_HARNESSES_KEY)


NORMALIZERS = {
    KEY: normalize,
    DISABLED_MODELS_KEY: normalize_disabled_models,
    DISABLED_HARNESSES_KEY: normalize_disabled_harnesses,
    DISFAVORED_HARNESSES_KEY: normalize_disfavored_harnesses,
}


def normalize_fields(values: dict[str, Any] | None) -> dict[str, list[str]]:
    """Validate a partial preference payload; only provided keys are returned."""
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise ValueError("subagent preferences must be an object")
    out: dict[str, list[str]] = {}
    for key, normalizer in NORMALIZERS.items():
        if key in values:
            out[key] = normalizer(values[key])
    return out


def config_file(data_root: str | os.PathLike[str] | None) -> Path | None:
    if not data_root:
        return None
    return Path(data_root) / "config.json"


def read(data_root: str | os.PathLike[str] | None) -> list[str]:
    """Saved order for one instance; a missing file means no preference."""
    fields = read_fields(data_root)
    return fields[KEY]


def read_fields(data_root: str | os.PathLike[str] | None) -> dict[str, list[str]]:
    """Saved preferences for one instance; a missing file means no preference."""
    path = config_file(data_root)
    empty = {key: [] for key in NORMALIZERS}
    if path is None:
        return empty
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    if not isinstance(saved, dict):
        raise ValueError(f"{path} is not a JSON object")
    out = dict(empty)
    for key, normalizer in NORMALIZERS.items():
        if key in saved:
            try:
                out[key] = normalizer(saved[key])
            except ValueError:
                out[key] = []
    return out


def write(data_root: str | os.PathLike[str] | None, order: Any) -> list[str]:
    """Merge the order into one instance's config.json, preserving every other key."""
    written = write_fields(data_root, {KEY: order})
    return written[KEY]


def write_fields(data_root: str | os.PathLike[str] | None,
                 values: dict[str, Any]) -> dict[str, list[str]]:
    """Merge preference fields into config.json, preserving every other key."""
    clean = normalize_fields(values)
    path = config_file(data_root)
    if path is None:
        raise ValueError("instance has no storage folder")
    if not path.parent.is_dir():
        raise ValueError(f"{path.parent} does not exist")
    saved: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"cannot read {path}: {error}") from error
        if not isinstance(loaded, dict):
            raise ValueError(f"{path} is not a JSON object")
        saved = loaded
    saved.update(clean)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return clean
