"""Machine-wide settings held in each Loom instance's own config.json.

One OpenRouter API key and one account-wide spend counter serve every Loom on
this machine, so the weekly/monthly budget guardrail, the base URL and the price
caps are machine-wide values even though each instance enforces them from its
own config file. Admin owns them on Main and carries a saved value into every
other instance: through the running instance's config API, or into its file
when it is stopped. Only these keys are ever written here.

The local llama-server settings are machine-wide for the same reason: one
llama-server process serves every Loom here, so which model it has loaded is a
fact about the machine. A named Loom created with an empty config.json used to
fall back to the code default model and then persist it on its first settings
save, so local children asked for a model the server never had.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any


OPENROUTER_SETTING_KEYS = (
    "openrouter_base_url",
    "openrouter_weekly_limit_usd",
    "openrouter_monthly_limit_usd",
    "openrouter_media_weekly_limit_usd",
    "openrouter_media_monthly_limit_usd",
    "openrouter_max_prompt_price_per_mtok",
    "openrouter_max_completion_price_per_mtok",
)
OPENROUTER_NUMERIC_KEYS = frozenset(
    key for key in OPENROUTER_SETTING_KEYS if key != "openrouter_base_url"
)
LOCAL_SERVER_SETTING_KEYS = (
    "llama_host",
    "llama_model",
    "llama_server_exe",
    "llama_models_dir",
    "llama_chat_template_file",
)
MACHINE_SETTING_KEYS = OPENROUTER_SETTING_KEYS + LOCAL_SERVER_SETTING_KEYS


def config_file(data_root: str | os.PathLike[str]) -> Path:
    """The config.json an instance reads when LOOM_DATA_ROOT is that folder."""
    return Path(data_root) / "config.json"


def normalize(values: dict[str, Any]) -> dict[str, Any]:
    """Keep known keys only; budgets become finite, non-negative floats."""
    clean: dict[str, Any] = {}
    for key, value in (values or {}).items():
        if key not in MACHINE_SETTING_KEYS or value is None or value == "":
            continue
        if key in OPENROUTER_NUMERIC_KEYS:
            if isinstance(value, bool):
                raise ValueError(f"{key} must be a number")
            try:
                number = float(value)
            except (TypeError, ValueError) as error:
                raise ValueError(f"{key} must be a number") from error
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"{key} must be a non-negative number")
            clean[key] = number
        else:
            text = str(value).strip()
            if text:
                clean[key] = text
    return clean


def same_value(key: str, left: Any, right: Any) -> bool:
    """Compare one saved value with what an instance reports for the same key."""
    if left is None or right is None:
        return left is None and right is None
    if key in OPENROUTER_NUMERIC_KEYS:
        try:
            return math.isclose(float(left), float(right), rel_tol=0, abs_tol=1e-9)
        except (TypeError, ValueError):
            return False
    # A trailing slash is not a different base URL.
    return str(left).strip().rstrip("/") == str(right).strip().rstrip("/")


def read_settings(
    data_root: str | os.PathLike[str] | None,
    keys: tuple[str, ...] = OPENROUTER_SETTING_KEYS,
) -> dict[str, Any]:
    """Saved values for these keys. A missing file and missing keys stay absent."""
    if not data_root:
        return {}
    path = config_file(data_root)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    if not isinstance(saved, dict):
        raise ValueError(f"{path} is not a JSON object")
    return {key: saved[key] for key in keys if key in saved}


def write_settings(
    data_root: str | os.PathLike[str] | None, values: dict[str, Any]
) -> dict[str, Any]:
    """Merge values into one instance's config.json, preserving every other key.

    Only an existing storage folder is written: a missing folder or an
    unreadable file is reported to the caller instead of being replaced.
    """
    clean = normalize(values)
    if not clean:
        return {}
    if not data_root:
        raise ValueError("instance has no storage folder")
    path = config_file(data_root)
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


def sync_openrouter_settings(
    source_root: str | os.PathLike[str], target_root: str | os.PathLike[str]
) -> dict[str, Any]:
    """Copy the machine-wide OpenRouter values between two instances' config files."""
    return sync_machine_settings(source_root, target_root, OPENROUTER_SETTING_KEYS)


def sync_machine_settings(
    source_root: str | os.PathLike[str],
    target_root: str | os.PathLike[str],
    keys: tuple[str, ...] = MACHINE_SETTING_KEYS,
) -> dict[str, Any]:
    """Copy machine-wide values (OpenRouter and llama-server) between config files.

    Main's saved values are the source of truth; a target with nothing saved
    still receives them, and a target that already matches is left as it is.
    """
    values = read_settings(source_root, keys)
    if not values:
        return {}
    current = read_settings(target_root, keys)
    if all(key in current and same_value(key, value, current[key])
           for key, value in values.items()):
        return {}
    return write_settings(target_root, values)
