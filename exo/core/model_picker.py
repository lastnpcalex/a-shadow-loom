"""User-curated model picker preferences over the canonical model catalog.

The catalog (``/api/cc-models``) remains the single source of launchable
selectors. Preferences only choose presentation: hidden selectors, and, once
curated, user-titled sections with an explicit order; plus, per selector, an
optional default effort, a display label and a short note. A label changes what
the pickers show, never the selector itself: preferences never add a route or
change routing, permissions or attestation. A default effort only preselects
the same level the user could choose in the effort control.

Storage is one row (``model_picker_preferences`` in database.SCHEMA) in the
instance's own SQLite database, so named instances
are isolated by construction. Writes are compare-and-set on ``revision``: a
stale editor gets a conflict carrying the current record instead of silently
overwriting another tab or device.

Selectors missing from the current catalog stay in the record as dormant
references. A failed or partial discovery therefore cannot erase a user's
choices, and a dormant reference never becomes an executable picker entry.
"""
from __future__ import annotations

import json
import re
import time

SCHEMA_VERSION = 1
MAX_SECTIONS = 40
MAX_TITLE = 80
MAX_SELECTOR = 300
MAX_REFERENCES = 2000
MAX_LABEL = 80
MAX_NOTE = 200
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_SECTION_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

class RevisionConflict(Exception):
    """The stored revision moved since the editor loaded it."""

    def __init__(self, revision: int, preferences: dict):
        super().__init__("Model picker preferences changed in another editor")
        self.revision = revision
        self.preferences = preferences


def empty() -> dict:
    return {"schema_version": SCHEMA_VERSION, "curated": False, "sections": [],
            "hidden": [], "efforts": {}, "labels": {}, "notes": {},
            "order": "custom", "benchmark_providers": True}


def _selector(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_SELECTOR:
        raise ValueError(f"{where} must be a non-empty selector of at most {MAX_SELECTOR} characters")
    return value


def _annotations(body, field: str, where: str, limit: int) -> dict[str, str]:
    """Validate a selector -> presentation-text map, collapsing whitespace."""
    if not isinstance(body, dict):
        raise ValueError(f"{field} must be an object mapping selectors to text")
    annotations = {}
    for value, text in body.items():
        value = _selector(value, f"a selector with {where}")
        if not isinstance(text, str):
            raise ValueError(f"{where} for {value!r} must be text")
        text = " ".join(text.split())
        if not text or len(text) > limit:
            raise ValueError(f"{where} for {value!r} must be 1-{limit} characters")
        annotations[value] = text
    return annotations


def validate(body) -> dict:
    """Return a normalized preference record or raise ValueError."""
    if not isinstance(body, dict):
        raise ValueError("preferences must be an object")
    if body.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version; expected {SCHEMA_VERSION}")
    curated = body.get("curated", False)
    if not isinstance(curated, bool):
        raise ValueError("curated must be a boolean")
    sections_in = body.get("sections", [])
    hidden_in = body.get("hidden", [])
    if not isinstance(sections_in, list) or not isinstance(hidden_in, list):
        raise ValueError("sections and hidden must be lists")
    if len(sections_in) > MAX_SECTIONS:
        raise ValueError(f"at most {MAX_SECTIONS} sections are allowed")
    sections, ids, members, total = [], set(), set(), 0
    for index, section in enumerate(sections_in):
        if not isinstance(section, dict):
            raise ValueError(f"section {index} must be an object")
        section_id = section.get("id")
        if not isinstance(section_id, str) or not _SECTION_ID.fullmatch(section_id):
            raise ValueError(f"section {index} needs an id of letters, digits, '-' or '_'")
        if section_id in ids:
            raise ValueError(f"duplicate section id {section_id!r}")
        ids.add(section_id)
        title = section.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE:
            raise ValueError(f"section {section_id!r} needs a title of at most {MAX_TITLE} characters")
        models = section.get("models", [])
        if not isinstance(models, list):
            raise ValueError(f"section {section_id!r} models must be a list")
        normalized = []
        for model in models:
            value = _selector(model, f"a model in section {section_id!r}")
            # One selector, one place: the picker never shows a route twice.
            if value in members:
                raise ValueError(f"{value!r} appears in more than one section")
            members.add(value)
            normalized.append(value)
        total += len(normalized)
        sections.append({"id": section_id, "title": title.strip(), "models": normalized})
    hidden = []
    for value in hidden_in:
        value = _selector(value, "a hidden entry")
        if value not in hidden:
            hidden.append(value)
    efforts_in = body.get("efforts", {})
    if not isinstance(efforts_in, dict):
        raise ValueError("efforts must be an object mapping selectors to effort levels")
    efforts = {}
    for value, effort in efforts_in.items():
        value = _selector(value, "a selector with a default effort")
        if effort not in EFFORT_LEVELS:
            raise ValueError(f"default effort for {value!r} must be one of "
                             f"{', '.join(EFFORT_LEVELS)}")
        efforts[value] = effort
    labels = _annotations(body.get("labels", {}), "labels", "a display name", MAX_LABEL)
    notes = _annotations(body.get("notes", {}), "notes", "a note", MAX_NOTE)
    if total + len(hidden) + len(efforts) + len(labels) + len(notes) > MAX_REFERENCES:
        raise ValueError(f"at most {MAX_REFERENCES} model references are allowed")
    order = body.get("order", "custom")
    providers = body.get("benchmark_providers", True)
    if order not in ("custom", "benchmark"):
        raise ValueError("order must be custom or benchmark")
    if type(providers) is not bool:
        raise ValueError("benchmark_providers must be a boolean")
    return {"schema_version": SCHEMA_VERSION, "curated": curated,
            # Sections survive switching back to provider groups, so turning
            # curation off and on again does not discard the user's layout.
            "sections": sections, "hidden": hidden, "efforts": efforts,
            "labels": labels, "notes": notes, "order": order,
            "benchmark_providers": providers}


def _catalog_index(groups: list[dict]) -> dict[str, tuple[str, dict]]:
    index = {}
    for group in groups:
        for model in group.get("models", []):
            value = model.get("value")
            if isinstance(value, str) and value not in index:
                index[value] = (group.get("group", ""), model)
    return index


def _row(model: dict, preferences: dict) -> dict:
    """Copy one catalog row, applying the user's presentation overrides."""
    row = dict(model)
    value = model.get("value")
    effort = preferences.get("efforts", {}).get(value)
    if effort:
        row["effort"] = effort
    label = preferences.get("labels", {}).get(value)
    if label:
        # Only the displayed name changes. Keep the catalog name so clients can
        # still identify the selector in a tooltip or in the editor.
        row["catalog_label"] = model.get("label", "")
        row["label"] = label
    note = preferences.get("notes", {}).get(value)
    if note:
        row["note"] = note
    return row


def project(groups: list[dict], preferences: dict) -> list[dict]:
    """Picker groups the user sees; rows carry the user's default effort.

    Curation never leaves the pickers empty while the catalog has models: if
    discovery later drops every curated entry, the provider groups return.
    """
    projected = _project(groups, preferences)
    if not projected and any(group.get("models") for group in groups):
        return [{**group, "models": [_row(m, preferences) for m in group["models"]]}
                for group in groups if group.get("models")]
    return projected


def empty_projection(groups: list[dict], preferences: dict) -> bool:
    """True when these preferences would hide every launchable catalog entry."""
    return not _project(groups, preferences) and any(group.get("models") for group in groups)


def _project(groups: list[dict], preferences: dict) -> list[dict]:
    hidden = set(preferences.get("hidden", []))
    if not preferences.get("curated"):
        projected = []
        for group in groups:
            models = [_row(m, preferences) for m in group.get("models", [])
                      if m.get("value") not in hidden]
            if models:
                projected.append({**group, "models": models})
        return projected
    index = _catalog_index(groups)
    projected = []
    for section in preferences.get("sections", []):
        models = []
        for value in section["models"]:
            if value in hidden or value not in index:
                continue  # hidden, or dormant until discovery returns it
            source, row = index[value]
            models.append({**_row(row, preferences), "source_group": source})
        if models:
            projected.append({"group": section["title"], "section_id": section["id"], "models": models})
    return projected


def editor_view(groups: list[dict], preferences: dict) -> dict:
    """Catalog entries the editor must surface beyond the projected picker."""
    index = _catalog_index(groups)
    in_sections = {v for s in preferences.get("sections", []) for v in s["models"]}
    hidden = set(preferences.get("hidden", []))
    unassigned = []
    if preferences.get("curated"):
        unassigned = [{**row, "source_group": source} for value, (source, row) in index.items()
                      if value not in in_sections and value not in hidden]
    # Annotations and efforts also pin a selector in the record: keep it
    # visible as dormant so a stale label can be forgotten, not silently kept.
    remembered = (in_sections | hidden
                  | set(preferences.get("efforts", {}))
                  | set(preferences.get("labels", {}))
                  | set(preferences.get("notes", {})))
    dormant = sorted(v for v in remembered if v not in index)
    return {"unassigned": unassigned, "dormant": dormant}


async def load(connection) -> tuple[int, dict]:
    rows = await connection.execute_fetchall(
        "SELECT revision, body FROM model_picker_preferences WHERE id = 1")
    if not rows:
        return 0, empty()
    revision, body = rows[0][0], rows[0][1]
    try:
        return int(revision), validate(json.loads(body))
    except (ValueError, TypeError):
        # An unreadable record must not break every picker; show defaults and
        # keep the row so the next save still has to match its revision.
        return int(revision), empty()


async def needs_order_migration(connection) -> bool:
    rows = await connection.execute_fetchall(
        "SELECT body FROM model_picker_preferences WHERE id = 1")
    if not rows:
        return True
    try:
        body = json.loads(rows[0][0])
        return isinstance(body, dict) and "order" not in body and "benchmark_providers" not in body
    except (ValueError, TypeError):
        return False


async def save(connection, expected_revision: int, preferences: dict) -> int:
    """Compare-and-set write; returns the new revision or raises RevisionConflict."""
    body = json.dumps(validate(preferences), separators=(",", ":"))
    now = time.time()
    if expected_revision == 0:
        cursor = await connection.execute(
            "INSERT OR IGNORE INTO model_picker_preferences (id, revision, body, updated_at)"
            " VALUES (1, 1, ?, ?)", (body, now))
    else:
        cursor = await connection.execute(
            "UPDATE model_picker_preferences SET revision = revision + 1, body = ?, updated_at = ?"
            " WHERE id = 1 AND revision = ?", (body, now, expected_revision))
    changed = cursor.rowcount
    await connection.commit()
    if changed != 1:
        revision, current = await load(connection)
        raise RevisionConflict(revision, current)
    return expected_revision + 1
