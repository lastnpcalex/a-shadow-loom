"""Compose extracted classic scripts for focused source/DOM unit fixtures.

Production browsers load the actual scripts in index.html order. Source-level
fixtures instead expand each parent's explicit concern marker in place, so a
function's extraction does not erase its existing regression coverage. Missing
modules fail the fixture rather than returning an incomplete source string.
"""
from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / "static"
MARKER = re.compile(r"(?m)^// [^\n]*: see /static/((?:chat|ui)/[\w-]+\.js)[^\n]*$")


def read_frontend_source(path: Path) -> str:
    source = Path(path).read_text(encoding="utf-8")

    def expand(match):
        module = STATIC / match.group(1)
        text = module.read_text(encoding="utf-8")
        # Responsibility headers document the extraction; keep the actual
        # original concern comments and code for pre-existing fixture slices.
        return text.split("*/", 1)[1].lstrip("\n") if text.startswith("/**") else text

    return MARKER.sub(expand, source)
