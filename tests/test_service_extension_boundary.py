"""Core admin must not carry bespoke ComfyUI/NROL controllers; both are extensions."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import admin_server
from exo.extensions.managed_extensions import load_manifest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "extensions" / "comfyui" / "exo-extension.template.json"


def _routes():
    return {r.path for r in admin_server.app.routes if hasattr(r, "path")}


def test_no_bespoke_service_routes():
    bad = [p for p in _routes() if re.search(r"comfy|nrol", p, re.I)]
    assert bad == []


def test_no_bespoke_service_symbols():
    for name in dir(admin_server):
        assert not re.search(r"comfy|nrol", name, re.I), name


def test_core_reserves_no_service_ports(monkeypatch):
    monkeypatch.setattr(admin_server, "_sync_instances", lambda: None)
    reserved = admin_server._reserved_instance_ports()
    assert 8188 not in reserved and 8098 not in reserved


def test_admin_assets_have_no_bespoke_service_references():
    files = [ROOT / "admin_server.py", ROOT / 'exo/web/admin_auth.py',
             ROOT / "static" / "admin" / "admin.js", ROOT / "static" / "admin" / "index.html"]
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"comfy|nrol", text, re.I), f.name


def test_legacy_tool_urls_match_no_route():
    from starlette.routing import Match
    for name in ("comfyui-start", "comfyui-stop", "comfyui-status", "comfyui-log",
                 "nrol-status", "nrol-dashboard-start", "nrol-mcp-activity", "nrol-mcp-register"):
        for method in ("GET", "POST"):
            scope = {"type": "http", "method": method, "path": f"/tools/{name}"}
            assert not any(r.matches(scope)[0] == Match.FULL for r in admin_server.app.routes), name


def test_comfyui_template_is_a_valid_portable_manifest(tmp_path):
    raw = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    assert raw["start"]["command"] == ["py", "-3.12", "main.py", "--listen",
                                       "--use-pytorch-cross-attention"]
    assert raw["workspace_root"] == "." and raw["cwd"] == "."
    owner = tmp_path / "ComfyUI"
    owner.mkdir()
    copied = owner / "exo-extension.json"
    shutil.copyfile(TEMPLATE, copied)
    manifest = load_manifest(copied)
    assert manifest.id == "comfyui" and manifest.kind == "service"
    assert manifest.workspace_root == owner.resolve()
    assert manifest.health_url == "http://127.0.0.1:8188/system_stats"
    assert 8188 in manifest.ports


def test_standalone_nrol_deliverable_keeps_its_tests_and_scan_helper():
    import pytest
    if not (ROOT / "extensions" / "nrol-ao").is_dir():
        pytest.skip("extensions/nrol-ao package is excluded from public checkout")
    paths = [f"extensions/nrol-ao/{name}" for name in (
        "bin/nrol_scan_tick.py", "tests/conftest.py", "tests/test_commit_gate.py",
        "tests/test_nrol_ao_engine_agent.py", "tests/test_nrol_ao_engine_agent_advocate.py",
        "tests/test_nrol_ao_engine_agent_deliberation.py", "tests/test_nrol_ao_mcp.py",
        "tests/test_synthetic_replay.py",
    )]
    for path in paths:
        assert (ROOT / path).is_file(), path
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin"], cwd=ROOT,
        input="\n".join(paths) + "\n", text=True, capture_output=True,
    )
    assert ignored.returncode == 1 and not ignored.stdout, ignored.stdout or ignored.stderr
