"""Parse character .md files into structured data."""

import os
import re
from pathlib import Path
from typing import Optional

_INVALID_RESOURCE_ID_CHARS = frozenset('/\\:*?"<>|')
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def validate_resource_id(item_id: str) -> str:
    """Validate a single-segment character, persona, or lore identifier."""
    if not isinstance(item_id, str):
        raise ValueError("Resource ID must be a string")
    if not item_id or not item_id.strip() or item_id != item_id.strip():
        raise ValueError("Resource ID must be a non-empty trimmed string")
    if "\x00" in item_id or any(ord(ch) < 32 or ord(ch) == 127 for ch in item_id):
        raise ValueError("Resource ID contains invalid control characters")
    if any(ch in _INVALID_RESOURCE_ID_CHARS for ch in item_id):
        raise ValueError("Resource ID contains forbidden path characters")
    if (
        item_id in (".", "..")
        or ".." in item_id
        or item_id.startswith(".")
        or item_id.endswith(".")
    ):
        raise ValueError("Resource ID contains invalid path dots")
    if item_id.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise ValueError("Resource ID uses a reserved filename")
    segment = Path(item_id)
    if (
        segment.is_absolute()
        or bool(segment.drive)
        or bool(segment.root)
        or bool(segment.anchor)
        or segment.parts != (item_id,)
    ):
        raise ValueError("Resource ID must be a single path segment")
    return item_id


def resolve_resource_path(
    directory: str | Path,
    item_id: str,
    *,
    suffix: str = ".md",
) -> Path:
    """Validate item_id and resolve a contained path directly under directory."""
    valid_id = validate_resource_id(item_id)
    base_dir = Path(directory).resolve()
    resolved = (base_dir / f"{valid_id}{suffix}").resolve()
    if resolved == base_dir or resolved.parent != base_dir or not resolved.is_relative_to(base_dir):
        raise ValueError("Resource path escapes base directory")
    return resolved


def _validate_load_filepath(
    filepath: str | Path,
    base_dir: Optional[str | Path] = None,
) -> Path:
    """Reject null bytes, traversal segments, and escapes outside base_dir."""
    if not isinstance(filepath, (str, os.PathLike)):
        raise ValueError("Resource path must be a string or PathLike")
    raw = os.fspath(filepath)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ValueError("Invalid resource file path")
    path = Path(raw)
    if ".." in path.parts or "../" in raw or "..\\" in raw or "/.." in raw or "\\.." in raw:
        raise ValueError("Path traversal is not allowed in resource file path")
    resolved = path.resolve()
    if base_dir is not None:
        base = Path(base_dir).resolve()
        if resolved == base or resolved.parent != base or not resolved.is_relative_to(base):
            raise ValueError("Resource file path escapes base directory")
        validate_resource_id(resolved.stem)
    return resolved


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Extract YAML-like frontmatter and body from markdown."""
    match = re.match(r'^---\s*\n(.*?)\n---\s*\n(.*)$', text, re.DOTALL)
    if not match:
        return {}, text

    meta = {}
    for line in match.group(1).strip().splitlines():
        if ':' in line:
            key, val = line.split(':', 1)
            key = key.strip()
            val = val.strip()
            # Parse list values like [tag1, tag2]
            if val.startswith('[') and val.endswith(']'):
                val = [v.strip().strip('"\'') for v in val[1:-1].split(',')]
            meta[key] = val
    return meta, match.group(2)


def parse_sections(body: str) -> dict[str, str]:
    """Split markdown body into sections by # headers."""
    SECTION_NAMES = {'personality', 'scenario', 'greeting', 'example messages'}
    sections = {}
    current_key = None
    current_lines = []

    for line in body.splitlines():
        # Only treat # lines as section headers if they match known section names
        if line.startswith('# ') and not line.startswith('## '):
            header_name = line[2:].strip().lower()
            if header_name in SECTION_NAMES:
                if current_key:
                    sections[current_key] = '\n'.join(current_lines).strip()
                current_key = header_name
                current_lines = []
                continue
        # Unescape lines that were escaped during save (handles \#, \##, \###)
        if line.startswith('\\#'):
            line = line[1:]
        current_lines.append(line)

    if current_key:
        sections[current_key] = '\n'.join(current_lines).strip()
    return sections


def parse_example_messages(text: str) -> list[dict]:
    """Parse example message blocks into role/content pairs."""
    messages = []
    if not text:
        return messages

    # Split by ## Example headers
    blocks = re.split(r'## Example \d+\s*\n', text)
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        for line_block in re.split(r'\n(?=(?:user|assistant):)', block):
            line_block = line_block.strip()
            if line_block.startswith('user:'):
                messages.append({"role": "user", "content": line_block[5:].strip()})
            elif line_block.startswith('assistant:'):
                messages.append({"role": "assistant", "content": line_block[10:].strip()})
    return messages


def load_character(filepath: str, *, base_dir: Optional[str | Path] = None) -> Optional[dict]:
    """Load a single character from a .md file."""
    resolved = _validate_load_filepath(filepath, base_dir=base_dir)
    try:
        with open(resolved, 'r', encoding='utf-8') as f:
            text = f.read()
    except (IOError, UnicodeDecodeError):
        return None

    meta, body = parse_frontmatter(text)
    sections = parse_sections(body)

    char = {
        "id": resolved.stem,
        "name": meta.get("name", resolved.stem),
        "avatar": meta.get("avatar", None),
        "tags": meta.get("tags", []),
        "personality": sections.get("personality", ""),
        "scenario": sections.get("scenario", ""),
        "greeting": sections.get("greeting", ""),
        "example_messages": parse_example_messages(sections.get("example messages", "")),
        "filepath": str(resolved),
    }
    return char


def load_all_characters(directory: str = "characters") -> list[dict]:
    """Load all character .md files from a directory."""
    characters = []
    if not os.path.isdir(directory):
        return characters

    for fname in sorted(os.listdir(directory)):
        if fname.endswith('.md') and not fname.startswith('.'):
            try:
                char = load_character(os.path.join(directory, fname), base_dir=directory)
            except ValueError:
                continue
            if char:
                characters.append(char)
    return characters


def slugify(name: str) -> str:
    """Convert a name to a filename-safe slug."""
    slug = re.sub(r'[^\w\s-]', '', name.lower().strip())
    slug = re.sub(r'[\s_]+', '-', slug)
    slug = slug.strip('.') or 'unnamed'
    if slug.upper() in _WINDOWS_RESERVED_NAMES:
        slug = f"{slug}-item"
    return slug


def save_character(directory: str, data: dict) -> dict:
    """Save a character as a .md file and return the loaded character dict.

    data keys: name, tags (list or comma-string), personality, scenario,
               greeting, example_messages_raw (optional raw text block)
    """
    raw_id = data.get("id")
    char_id = slugify(data["name"]) if raw_id is None or raw_id == "" else raw_id
    filepath = resolve_resource_path(directory, char_id)
    os.makedirs(directory, exist_ok=True)
    filepath = resolve_resource_path(directory, char_id)
    name = data["name"]
    tags = data.get("tags", [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    # Build frontmatter
    tags_str = "[" + ", ".join(tags) + "]" if tags else "[]"
    lines = [
        "---",
        f"name: {name}",
        f"avatar: {data.get('avatar') or 'null'}",
        f"tags: {tags_str}",
        "---",
    ]

    # Sections
    personality = data.get("personality", "").strip()
    scenario = data.get("scenario", "").strip()
    greeting = data.get("greeting", "").strip()
    examples_raw = data.get("example_messages_raw", "").strip()

    # Escape any # headers in content so they don't break section parsing
    def escape_content(text):
        """Prefix standalone # headers in content with a backslash."""
        return re.sub(r'^(#{1,3}\s)', r'\\\1', text, flags=re.MULTILINE)

    if personality:
        lines.append(f"\n# Personality\n{escape_content(personality)}")
    if scenario:
        lines.append(f"\n# Scenario\n{escape_content(scenario)}")
    if greeting:
        lines.append(f"\n# Greeting\n{escape_content(greeting)}")
    if examples_raw:
        lines.append(f"\n# Example Messages\n{examples_raw}")

    with open(filepath, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines) + "\n")

    return load_character(str(filepath), base_dir=directory)


def delete_character(directory: str, char_id: str) -> bool:
    """Delete a character .md file. Returns True if deleted."""
    filepath = resolve_resource_path(directory, char_id)
    if filepath.is_file():
        filepath.unlink()
        return True
    return False


# ── Persona Files ──

def load_persona(filepath: str, *, base_dir: Optional[str | Path] = None) -> Optional[dict]:
    """Load a user persona from a .md file."""
    resolved = _validate_load_filepath(filepath, base_dir=base_dir)
    try:
        with open(resolved, 'r', encoding='utf-8') as f:
            text = f.read()
    except (IOError, UnicodeDecodeError):
        return None

    meta, body = parse_frontmatter(text)
    return {
        "id": resolved.stem,
        "name": meta.get("name", resolved.stem),
        "avatar": meta.get("avatar", None),
        "tags": meta.get("tags", []),
        "content": body.strip(),
        "filepath": str(resolved),
    }


def load_all_personas(directory: str = "personas") -> list[dict]:
    """Load all persona .md files from a directory."""
    personas = []
    if not os.path.isdir(directory):
        return personas
    for fname in sorted(os.listdir(directory)):
        if fname.endswith('.md') and not fname.startswith('.'):
            try:
                persona = load_persona(os.path.join(directory, fname), base_dir=directory)
            except ValueError:
                continue
            if persona:
                personas.append(persona)
    return personas


def save_persona(directory: str, data: dict) -> dict:
    """Save a persona as a .md file and return the loaded persona dict."""
    raw_id = data.get("id")
    persona_id = slugify(data["name"]) if raw_id is None or raw_id == "" else raw_id
    filepath = resolve_resource_path(directory, persona_id)
    os.makedirs(directory, exist_ok=True)
    filepath = resolve_resource_path(directory, persona_id)
    name = data["name"]
    tags = data.get("tags", [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    tags_str = "[" + ", ".join(tags) + "]" if tags else "[]"
    content = data.get("content", "").strip()

    avatar = data.get("avatar") or "null"
    text = f"---\nname: {name}\navatar: {avatar}\ntags: {tags_str}\n---\n{content}\n"

    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(text)

    return load_persona(str(filepath), base_dir=directory)


def delete_persona(directory: str, persona_id: str) -> bool:
    """Delete a persona .md file. Returns True if deleted."""
    filepath = resolve_resource_path(directory, persona_id)
    if filepath.is_file():
        filepath.unlink()
        return True
    return False


# ── Lore/History Files ──

def load_lore_entry(filepath: str, *, base_dir: Optional[str | Path] = None) -> Optional[dict]:
    """Load a lore/history file."""
    resolved = _validate_load_filepath(filepath, base_dir=base_dir)
    try:
        with open(resolved, 'r', encoding='utf-8') as f:
            text = f.read()
    except (IOError, UnicodeDecodeError):
        return None

    meta, body = parse_frontmatter(text)
    return {
        "id": resolved.stem,
        "name": meta.get("name", resolved.stem),
        "avatar": meta.get("avatar", None),
        "tags": meta.get("tags", []),
        "content": body.strip(),
        "filepath": str(resolved),
    }


def load_all_lore(directory: str = "lore") -> list[dict]:
    """Load all lore .md files from a directory."""
    entries = []
    if not os.path.isdir(directory):
        return entries
    for fname in sorted(os.listdir(directory)):
        if fname.endswith('.md') and not fname.startswith('.'):
            try:
                entry = load_lore_entry(os.path.join(directory, fname), base_dir=directory)
            except ValueError:
                continue
            if entry:
                entries.append(entry)
    return entries


def save_lore(directory: str, data: dict) -> dict:
    """Save a lore entry as a .md file and return the loaded dict."""
    raw_id = data.get("id")
    lore_id = slugify(data["name"]) if raw_id is None or raw_id == "" else raw_id
    filepath = resolve_resource_path(directory, lore_id)
    os.makedirs(directory, exist_ok=True)
    filepath = resolve_resource_path(directory, lore_id)
    name = data["name"]
    tags = data.get("tags", [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    tags_str = "[" + ", ".join(tags) + "]" if tags else "[]"
    content = data.get("content", "").strip()
    avatar = data.get("avatar") or "null"

    text = f"---\nname: {name}\navatar: {avatar}\ntags: {tags_str}\n---\n{content}\n"

    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(text)

    return load_lore_entry(str(filepath), base_dir=directory)


def delete_lore(directory: str, lore_id: str) -> bool:
    """Delete a lore .md file. Returns True if deleted."""
    filepath = resolve_resource_path(directory, lore_id)
    if filepath.is_file():
        filepath.unlink()
        return True
    return False
