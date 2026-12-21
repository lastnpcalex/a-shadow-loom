"""Bundled example extensions, enable/disable toggle, and Pareto Frontier integration.

All checks run against disposable registries, temporary manifests, and ephemeral
ports so live Main/Admin/extension hosts are never touched.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

import admin_server
from exo.extensions import managed_extensions as me
from exo.extensions.managed_extensions import ExtensionRegistry, load_manifest
from exo.runtime.model_discovery import ModelCatalog, visible_groups
from exo.web import model_benchmarks as mb
from tests.test_fullstack_queue_isolation import _free_port


def test_bundled_examples_discovers_pareto_and_ignores_templates(tmp_path):
    manifest_path = me.ROOT / "extensions" / "pareto-frontier" / "exo-extension.json"
    assert manifest_path.is_file()

    manifest = load_manifest(manifest_path)
    assert manifest.id == "exo.pareto-frontier"
    assert manifest.command[0] == sys.executable

    registry = ExtensionRegistry(tmp_path / "ext-state")
    examples = registry.bundled_examples()
    ids = [item["id"] for item in examples]
    assert "exo.pareto-frontier" in ids
    # Template files like comfyui/nrol-ao must not appear as runnable examples.
    assert not any("comfy" in eid or "nrol" in eid for eid in ids)

    pareto = next(item for item in examples if item["id"] == "exo.pareto-frontier")
    assert pareto["bundled"] is True
    assert pareto["registered"] is False
    assert pareto["enabled"] is False
    assert pareto["disabled"] is False


def test_enable_disable_lifecycle_and_custom_override_preservation(tmp_path):
    state_dir = tmp_path / "ext-state"
    registry = ExtensionRegistry(state_dir)

    enabled = registry.enable("exo.pareto-frontier", start=False)
    assert enabled["id"] == "exo.pareto-frontier"
    assert enabled["enabled"] is True

    reg_data = json.loads((state_dir / "registry.json").read_text(encoding="utf-8"))
    assert "exo.pareto-frontier" in reg_data["extensions"]
    assert "disabled" not in reg_data

    disabled = registry.disable("exo.pareto-frontier")
    assert disabled["enabled"] is False
    assert registry.is_disabled("exo.pareto-frontier") is True

    reg_data = json.loads((state_dir / "registry.json").read_text(encoding="utf-8"))
    assert "exo.pareto-frontier" in reg_data.get("disabled", [])

    # A custom registered manifest for the same ID stays registered when re-enabled.
    custom_dir = tmp_path / "custom-pareto"
    custom_dir.mkdir()
    custom_manifest = custom_dir / "exo-extension.json"
    custom_port = _free_port()
    custom_manifest.write_text(json.dumps({
        "schema_version": 1,
        "id": "exo.pareto-frontier",
        "name": "Custom Pareto Override",
        "kind": "service",
        "workspace_root": ".",
        "cwd": ".",
        "start": {"command": [sys.executable, "-c", "import time; time.sleep(1)"], "ports": [custom_port]},
        "dashboard": {"url": f"http://127.0.0.1:{custom_port}/", "label": "Custom Dashboard"},
    }), encoding="utf-8")

    # Point registry at custom manifest, disable, then re-enable.
    reg_raw = json.loads((state_dir / "registry.json").read_text(encoding="utf-8"))
    reg_raw["extensions"]["exo.pareto-frontier"] = str(custom_manifest)
    (state_dir / "registry.json").write_text(json.dumps(reg_raw), encoding="utf-8")

    registry.disable("exo.pareto-frontier")
    re_enabled = registry.enable("exo.pareto-frontier", start=False)
    assert re_enabled["enabled"] is True
    assert re_enabled["name"] == "Custom Pareto Override"
    examples = registry.bundled_examples()
    pareto = next(item for item in examples if item["id"] == "exo.pareto-frontier")
    assert pareto["custom_override"] is True
    assert pareto["enabled"] is True


@pytest.mark.asyncio
async def test_admin_extensions_api_lists_and_toggles_examples(tmp_path, monkeypatch):
    examples_root = tmp_path / "extensions"
    ext_dir = examples_root / "fixture-example"
    ext_dir.mkdir(parents=True)
    port = _free_port()
    (ext_dir / "exo-extension.json").write_text(json.dumps({
        "schema_version": 1,
        "id": "fixture.example",
        "name": "Fixture Example",
        "version": "1.2.3",
        "description": "Disposable test example extension.",
        "kind": "service",
        "workspace_root": ".",
        "cwd": ".",
        "start": {"command": ["{python}", "-c", "import time; time.sleep(60)"], "ports": [port]},
        "dashboard": {"url": f"http://127.0.0.1:{port}/", "label": "Open Fixture"},
    }), encoding="utf-8")

    registry = ExtensionRegistry(tmp_path / "machine-state")
    monkeypatch.setattr(admin_server, "_extension_registry", registry)
    monkeypatch.setattr(me, "ROOT", tmp_path)

    transport = httpx.ASGITransport(app=admin_server.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="https://127.0.0.1",
        headers={"Origin": "https://127.0.0.1"},
    ) as client:
        listing = await client.get("/api/extensions")
        assert listing.status_code == 200
        payload = listing.json()
        assert payload["extensions"] == []
        assert len(payload["examples"]) == 1
        assert payload["examples"][0]["id"] == "fixture.example"
        assert payload["examples"][0]["enabled"] is False
        assert payload["examples"][0]["version"] == "1.2.3"

        try:
            en_resp = await client.post("/api/extensions/fixture.example/enable")
            assert en_resp.status_code == 200
            result = en_resp.json()["result"]
            assert result["enabled"] is True
            assert result["pid"] is not None

            listing2 = (await client.get("/api/extensions")).json()
            assert len(listing2["extensions"]) == 1
            assert listing2["examples"][0]["enabled"] is True
            assert listing2["examples"][0]["running"] is True

            dis_resp = await client.post("/api/extensions/fixture.example/disable")
            assert dis_resp.status_code == 200
            assert dis_resp.json()["result"]["enabled"] is False

            listing3 = (await client.get("/api/extensions")).json()
            assert listing3["examples"][0]["enabled"] is False
            assert listing3["examples"][0]["disabled"] is True
            assert listing3["examples"][0]["running"] is False
        finally:
            registry.disable("fixture.example")


def test_pareto_disable_suppresses_benchmarks_and_pareto_group(tmp_path, monkeypatch):
    ext_dir = tmp_path / "ext-state"
    state_dir = tmp_path / "loom-state"
    monkeypatch.setenv("LOOM_EXTENSIONS_DIR", str(ext_dir))
    monkeypatch.setattr(mb, "state_path", lambda *parts: state_dir.joinpath(*parts))
    mb.reset_cache()

    try:
        # Seed persisted leaderboard cache to prove disabled status ignores stale disk cache.
        monkeypatch.setattr(mb, "_fetch", lambda: {
            "available": True,
            "index_version": "v5.0",
            "rows": [{"id": "gpt-6.1-sol-max", "aa": 55, "status": "frontier"}],
        })
        enabled_board = asyncio.run(mb.leaderboard())
        assert enabled_board["available"] is True
        assert len(enabled_board["rows"]) == 1

        catalog = ModelCatalog([
            {"group": "Pareto", "models": [{"value": "claude-opus-5-5", "label": "Opus 5.5"}]},
            {"group": "Anthropic", "models": [{"value": "sonnet", "label": "Sonnet"}]},
        ])
        assert [g["group"] for g in visible_groups(catalog, dream_available=True)] == ["Pareto", "Anthropic"]

        registry = ExtensionRegistry(ext_dir)
        registry.enable("exo.pareto-frontier", start=False)
        registry.disable("exo.pareto-frontier")

        mb.reset_cache()
        disabled_board = asyncio.run(mb.leaderboard())
        assert disabled_board["available"] is False
        assert disabled_board.get("disabled") is True
        assert disabled_board["rows"] == []
        assert [g["group"] for g in visible_groups(catalog, dream_available=True)] == ["Anthropic"]

        registry.enable("exo.pareto-frontier", start=False)
        mb.reset_cache()
        restored_board = asyncio.run(mb.leaderboard())
        assert restored_board["available"] is True
        assert [g["group"] for g in visible_groups(catalog, dream_available=True)] == ["Pareto", "Anthropic"]
    finally:
        mb.reset_cache()


def test_admin_extension_ui_contains_no_service_specific_tokens():
    for path in (
        Path("static/admin/index.html"),
        Path("static/admin/admin.js"),
        Path("static/admin/admin-extensions.js"),
    ):
        text = path.read_text(encoding="utf-8").lower()
        for forbidden in ("pareto", "comfy", "nrol"):
            assert forbidden not in text, f"{path} leaked service-specific token {forbidden!r}"
