import json
import sys

import httpx
import pytest

import admin_server
from exo.extensions.managed_extensions import ExtensionRegistry


@pytest.mark.asyncio
async def test_admin_extension_registry_is_generic_and_external(tmp_path, monkeypatch):
    owner = tmp_path / "owned-project"
    owner.mkdir()
    manifest = owner / "exo-extension.json"
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "id": "fixture.mcp",
        "name": "Fixture MCP",
        "kind": "mcp",
        "workspace_root": ".",
        "cwd": ".",
        "start": {"command": [sys.executable, "-c", "import time; time.sleep(60)"]},
        "dashboard": {
            "url": "http://127.0.0.1:9/ui",
            "label": "Fixture Dashboard",
            "command": [sys.executable, "-c", "import time; time.sleep(60)"],
        },
    }), encoding="utf-8")
    registry = ExtensionRegistry(tmp_path / "machine-state")
    monkeypatch.setattr(admin_server, "_extension_registry", registry)

    transport = httpx.ASGITransport(app=admin_server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://admin") as client:
        registered = await client.post("/api/extensions/register", json={"manifest_path": str(manifest)})
        assert registered.status_code == 200
        rows = (await client.get("/api/extensions")).json()["extensions"]
        assert len(rows) == 1 and rows[0]["id"] == "fixture.mcp"
        assert rows[0]["workspace_root"] == str(owner.resolve())
        started = await client.post("/api/extensions/fixture.mcp/start")
        assert started.status_code == 200 and started.json()["result"]["pid"]
        blocked = await client.delete("/api/extensions/fixture.mcp")
        assert blocked.status_code == 409
        stopped = await client.post("/api/extensions/fixture.mcp/stop")
        assert stopped.status_code == 200
        dash_started = await client.post("/api/extensions/fixture.mcp/start-dashboard")
        assert dash_started.status_code == 200 and dash_started.json()["result"]["dashboard"]["pid"]
        blocked_dash = await client.delete("/api/extensions/fixture.mcp")
        assert blocked_dash.status_code == 409
        dash_stopped = await client.post("/api/extensions/fixture.mcp/stop-dashboard")
        assert dash_stopped.status_code == 200 and dash_stopped.json()["result"]["dashboard"]["pid"] is None
        removed = await client.delete("/api/extensions/fixture.mcp")
        assert removed.status_code == 200


def test_admin_extension_frontend_has_no_per_service_wiring():
    html = open("static/admin/index.html", encoding="utf-8").read()
    js = open("static/admin/admin-extensions.js", encoding="utf-8").read()
    assert 'id="view-extensions"' in html
    assert '/api/extensions/register' in js
    assert 'data-extension-id' in js
    assert 'data-extension-dashboard-link' in js
    assert 'extensionDashboardHref' in js
    assert 'exo-extension.json' in html


@pytest.mark.asyncio
async def test_admin_extension_register_handles_quotes_and_os_errors(tmp_path, monkeypatch):
    owner = tmp_path / "owned-project"
    owner.mkdir()
    manifest = owner / "exo-extension.json"
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "id": "fixture.quoted",
        "name": "Fixture Quoted",
        "kind": "service",
        "workspace_root": ".",
        "cwd": ".",
        "start": {"command": [sys.executable, "-c", "pass"]},
    }), encoding="utf-8")
    registry = ExtensionRegistry(tmp_path / "machine-state")
    monkeypatch.setattr(admin_server, "_extension_registry", registry)

    transport = httpx.ASGITransport(app=admin_server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://admin") as client:
        quoted = await client.post("/api/extensions/register", json={"manifest_path": f'"{manifest}"'})
        assert quoted.status_code == 200
        assert quoted.json()["extension"]["id"] == "fixture.quoted"

        def _boom(_path):
            raise OSError("Access denied")

        monkeypatch.setattr(registry, "register", _boom)
        failed = await client.post("/api/extensions/register", json={"manifest_path": str(manifest)})
        assert failed.status_code == 400
        assert "Access denied" in failed.json()["error"]

