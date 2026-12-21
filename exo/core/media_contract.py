"""Shared, side-effect-free media selection primitives.

This module does not authorize or dispatch jobs. Callers must establish the
scope of any pin before resolving it and validate capabilities before use.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path, PureWindowsPath

_PIN_NAME = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?\Z")
BACKENDS = frozenset({"openrouter", "antigravity", "codex"})
MEDIA_PARAMETER_CONSTRAINTS = [
    {"not": {"required": ["size", "resolution"]}},
    {"not": {"required": ["size", "aspect_ratio"]}},
    {"if": {"properties": {"background": {"const": "transparent"}}, "required": ["background"]},
     "then": {"properties": {"output_format": {"enum": ["png", "webp"]}}, "required": ["output_format"]}},
]


def normalize_pin_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("pin name must be text")
    name = value.strip().lower()
    if not _PIN_NAME.fullmatch(name):
        raise ValueError("pin name must contain 1-64 ASCII letters, digits, hyphens or underscores")
    return name


def resolve_selection(request: dict, workspace_pins: dict, global_pins: dict) -> dict:
    """Resolve exactly one selector to an isolated selection snapshot."""
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    pin = request.get("pin")
    backend, model = request.get("backend"), request.get("model")
    if pin is not None:
        if backend is not None or model is not None:
            raise ValueError("choose a pin or an explicit backend and model")
        name = normalize_pin_name(pin)
        entry = workspace_pins.get(name)
        scope = "workspace"
        if entry is None:
            entry = global_pins.get(name)
            scope = "global"
        if entry is None:
            raise ValueError("pin not found")
        selected = copy.deepcopy(entry)
        if not isinstance(selected, dict):
            raise ValueError("invalid pin record")
        backend, model = selected.get("backend"), selected.get("model")
        result = {"backend": backend, "model": model, "pin": name,
                  "pin_scope": scope, "pin_revision": selected.get("revision"),
                  "defaults": selected.get("defaults", {})}
    else:
        result = {"backend": backend, "model": model}
    if not isinstance(backend, str) or backend not in BACKENDS:
        raise ValueError("unknown media backend")
    if not isinstance(model, str) or not model.strip() or model != model.strip():
        raise ValueError("model must be a nonempty exact identifier")
    if pin is not None and (not isinstance(result["pin_revision"], int)
                            or isinstance(result["pin_revision"], bool)
                            or result["pin_revision"] < 1
                            or not isinstance(result["defaults"], dict)):
        raise ValueError("invalid pin revision or defaults")
    return result


def request_digest(effective_request: dict) -> str:
    """Hash a JSON request deterministically; reject non-JSON numbers."""
    if not isinstance(effective_request, dict):
        raise ValueError("effective request must be an object")
    try:
        serialized = json.dumps(effective_request, sort_keys=True, separators=(",", ":"),
                                ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("effective request must contain valid JSON") from exc
    return hashlib.sha256(serialized).hexdigest()


class MediaError(ValueError):
    """Safe public errors; provider text and secrets never belong here."""

    def __init__(self, category, message, *, status=400, retryable=False, duplicate_risk=False):
        super().__init__(message)
        self.status = status
        self.public = {"category": category, "message": message, "retryable": retryable,
                       "duplicate_risk": duplicate_risk}


@dataclass(frozen=True)
class MediaContext:
    conversation_id: int
    workspace: str
    workspace_key: str
    requester: str
    anchor_id: int | None = None
    child: dict | None = None
    client_id: str | None = None


def money(value, field="max_cost_usd") -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,12})?", value):
        raise MediaError("invalid_request", f"{field} must be a nonnegative decimal string")
    return Decimal(value)


def relative_path(root, value, *, directory=False) -> Path:
    if not isinstance(value, str) or not value or len(value) > 600:
        raise MediaError("invalid_request", "A bounded workspace-relative path is required")
    win = PureWindowsPath(value)
    parts = value.replace("\\", "/").split("/")
    if (win.drive or win.root or value.startswith("/") or ":" in value
            or any(p in {"", ".."} or p.endswith((" ", ".")) and p != "." for p in parts)):
        raise MediaError("permission_denied", "Media paths must stay within the workspace", status=403)
    base = Path(root).resolve()
    target = base.joinpath(*parts).resolve()
    if not target.is_relative_to(base) or (target == base and not directory):
        raise MediaError("permission_denied", "Media path escapes the workspace", status=403)
    return target


def validate_parameters(value, schema, prefix="parameters"):
    """Validate the deliberately bounded schema subset published by adapters."""
    kind = schema.get("type")
    matches = {"object": isinstance(value, dict), "array": isinstance(value, list),
               "string": isinstance(value, str), "boolean": type(value) is bool,
               "integer": type(value) is int,
               "number": type(value) in (int, float)}
    if kind not in matches or not matches[kind]:
        raise MediaError("invalid_request", f"{prefix} must be {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise MediaError("invalid_request", f"{prefix} is outside the supported enum")
    if kind == "object":
        properties = schema.get("properties", {})
        if set(value) - set(properties):
            raise MediaError("invalid_request", f"{prefix} contains unsupported fields")
        if set(schema.get("required", [])) - set(value):
            raise MediaError("invalid_request", f"{prefix} is missing required fields")
        for key, child in value.items():
            validate_parameters(child, properties[key], f"{prefix}.{key}")
    if kind in {"number", "integer"}:
        import math
        if not math.isfinite(value) or value < schema.get("minimum", value) or value > schema.get("maximum", value):
            raise MediaError("invalid_request", f"{prefix} is outside the supported range")
    if kind == "string" and not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 12000):
        raise MediaError("invalid_request", f"{prefix} has invalid length")
    if kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 4):
            raise MediaError("invalid_request", f"{prefix} has invalid cardinality")
        for child in value:
            validate_parameters(child, schema["items"], prefix + "[]")


def validate_media_parameters(value, schema, prefix="parameters"):
    validate_parameters(value, schema, prefix)
    if "size" in value and ("resolution" in value or "aspect_ratio" in value):
        raise MediaError("invalid_request", f"{prefix}: use size alone or resolution/aspect_ratio")
    if value.get("background") == "transparent" and value.get("output_format") not in {"png", "webp"}:
        raise MediaError("invalid_request", f"{prefix}: transparent output requires explicit PNG or WebP format")
