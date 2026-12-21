"""The Exoloom default must read the same in the browser and on the server.

Reset appearance and a Loom with no saved look start from the browser's
`defaults`; the server fills missing keys from DEFAULTS. Choosing Exoloom writes
the browser `defaults` too. The published scene is one set of values in four
places: the server's FIELDS defaults, original-scene.json, the browser copy and
the server's DEFAULTS. This test keeps them in step without a browser.
"""
import json
import re
from pathlib import Path

from exo.web import appearance_settings, visual_settings

ROOT = Path(__file__).resolve().parents[1]
APPEARANCE_JS = (ROOT / "static" / "appearance.js").read_text(encoding="utf-8")
PUBLISHED = json.loads((ROOT / "static" / "exoloom" / "original-scene.json").read_text(encoding="utf-8"))

ENTRY = re.compile(
    r"^\s*(?:'([^']+)'|([A-Za-z_][A-Za-z0-9_]*))\s*:\s*"
    r"('(?:[^'\\]|\\.)*'|-?\d+(?:\.\d+)?|true|false|\{[^{}]*\})\s*,?\s*$"
)


def js_literal(opening):
    """Parse the `key: value` entries of the JS object that starts with `opening`."""
    start = APPEARANCE_JS.index(opening) + len(opening)
    depth = 1
    end = start
    while depth and end < len(APPEARANCE_JS):
        char = APPEARANCE_JS[end]
        depth += (char == "{") - (char == "}")
        end += 1
    values = {}
    for line in APPEARANCE_JS[start:end - 1].splitlines():
        match = ENTRY.match(line)
        if not match:
            continue
        key = match.group(1) or match.group(2)
        raw = match.group(3)
        if raw.startswith("'"):
            values[key] = raw[1:-1]
        elif raw in ("true", "false"):
            values[key] = raw == "true"
        elif raw.startswith("{"):
            values[key] = "<spread>"
        else:
            values[key] = float(raw) if "." in raw else int(raw)
    return values


def test_browser_defaults_match_the_server_defaults():
    browser = js_literal("const defaults = {")
    server = dict(appearance_settings.DEFAULTS)
    browser.pop("sceneProfile", None)
    server.pop("sceneProfile", None)
    assert set(browser) == set(server), sorted(set(browser) ^ set(server))
    differing = {key: (browser[key], server[key]) for key in server if browser[key] != server[key]}
    assert not differing, differing


def test_the_exoloom_scene_is_the_published_scene_everywhere():
    browser_scene = js_literal("const exoloomScene = {")
    server_scene = appearance_settings.DEFAULTS["sceneProfile"]
    fields = {key: default for key, _label, default, _low, _high in visual_settings.FIELDS}
    assert browser_scene == PUBLISHED
    assert server_scene == PUBLISHED
    assert fields == PUBLISHED


def test_choosing_exoloom_writes_the_browser_defaults():
    # The theme dropdown and the Exoloom preset both take the same object as Reset appearance.
    assert re.search(r"exoloom:\s*\{\s*\.\.\.defaults\s*\}", APPEARANCE_JS)
    assert "sceneProfile: {...exoloomScene}" in APPEARANCE_JS
