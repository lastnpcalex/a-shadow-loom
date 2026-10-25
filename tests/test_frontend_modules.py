"""Guards for the split static/chat.js + static/app.js modules (no build step, classic scripts)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
SPLIT_DIRS = ("chat", "ui")


def _module_files():
    return sorted(p for d in SPLIT_DIRS for p in (STATIC / d).glob("*.js"))


def test_index_references_every_module_with_cache_bust_version():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for path in _module_files():
        rel = path.relative_to(STATIC).as_posix()
        assert re.search(rf'<script src="/static/{re.escape(rel)}\?v=\d+"></script>', html), rel


def test_modules_document_responsibilities_and_are_not_empty():
    for path in _module_files():
        text = path.read_text(encoding="utf-8")
        assert "Responsibilities:" in text[:900] and "Depends on:" in text[:900], path.name
        assert len(text.splitlines()) > 100, f"{path.name} is too small to justify a module"


def test_parent_scripts_point_at_their_extracted_blocks():
    for parent, prefix in (("chat.js", "chat/"), ("app.js", "ui/")):
        text = (STATIC / parent).read_text(encoding="utf-8")
        for path in _module_files():
            rel = path.relative_to(STATIC).as_posix()
            if rel.startswith(prefix):
                assert f"see /static/{rel}" in text, f"{parent} lacks a pointer to {rel}"


def test_node_load_order_suite():
    assert shutil.which("node"), "Node is required for frontend load-order checks"
    result = subprocess.run(
        ["node", "--test", str(ROOT / "tests" / "frontend_modules.test.cjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
