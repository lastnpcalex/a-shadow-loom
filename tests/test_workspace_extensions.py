"""Tests for workspace-scoped extension discovery, lifecycle routes, and MCP tools."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from exo.extensions.managed_extensions import ExtensionError, ExtensionRegistry, workspace_matches
from exo.mcp import mcp_loom_agents
from exo.permissions.permission_policy import ActionEffect, normalize_permission_request
from exo.web.workspace_extensions import create_workspace_extensions_router


def _write_manifest(workspace: Path, ext_id: str, *, with_dashboard: bool = False) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    script = workspace / "svc.py"
    script.write_text(
        "import time\nwhile True:\n    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    manifest: dict = {
        "schema_version": 1,
        "id": ext_id,
        "name": f"Ext {ext_id}",
        "kind": "service",
        "workspace_root": ".",
        "cwd": ".",
        "start": {"command": [sys.executable, str(script)]},
        "update": {"command": [sys.executable, "-c", "print('updated-ok')"]},
    }
    if with_dashboard:
        dash_script = workspace / "dash.py"
        dash_script.write_text(
            "import time\nwhile True:\n    time.sleep(0.2)\n",
            encoding="utf-8",
        )
        manifest["dashboard"] = {
            "url": "http://127.0.0.1:8199/",
            "label": "Open Ext Dashboard",
            "command": [sys.executable, str(dash_script)],
            "cwd": ".",
        }
    manifest_path = workspace / "exo-extension.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


class _FakeDB:
    def __init__(self, conversations: dict[int, dict]):
        self._conversations = conversations

    async def get_conversation(self, conv_id: int) -> dict | None:
        return self._conversations.get(conv_id)


def _build_client(registry: ExtensionRegistry, conversations: dict[int, dict]) -> TestClient:
    app = FastAPI()
    locks: dict[str, asyncio.Lock] = {}

    def _lock_for(ext_id: str) -> asyncio.Lock:
        return locks.setdefault(ext_id, asyncio.Lock())

    app.include_router(
        create_workspace_extensions_router(
            database=_FakeDB(conversations),
            registry=lambda: registry,
            lock_for=_lock_for,
        )
    )
    return TestClient(app)


def test_workspace_matches_and_filtering(tmp_path: Path):
    parent = tmp_path / "work"
    ext_dir = parent / "sub-ext"
    sub_dir = ext_dir / "nested"
    other_dir = tmp_path / "other"
    ext_dir.mkdir(parents=True)
    sub_dir.mkdir(parents=True)
    other_dir.mkdir(parents=True)

    assert workspace_matches(ext_dir, ext_dir)
    assert workspace_matches(parent, ext_dir)
    assert workspace_matches(sub_dir, ext_dir)
    assert not workspace_matches(other_dir, ext_dir)

    reg = ExtensionRegistry(tmp_path / "state")
    reg.register(_write_manifest(ext_dir, "alpha.svc"))
    reg.register(_write_manifest(other_dir, "beta.svc"))

    alpha_ids = [item["id"] for item in reg.list_for_workspace(ext_dir)]
    assert alpha_ids == ["alpha.svc"]
    parent_ids = [item["id"] for item in reg.list_for_workspace(parent)]
    assert parent_ids == ["alpha.svc"]
    other_ids = [item["id"] for item in reg.list_for_workspace(other_dir)]
    assert other_ids == ["beta.svc"]


def test_workspace_extension_routes_lifecycle_and_containment(tmp_path: Path):
    work_a = tmp_path / "proj-a"
    work_b = tmp_path / "proj-b"
    reg = ExtensionRegistry(tmp_path / "state")
    reg.register(_write_manifest(work_a, "alpha.svc", with_dashboard=True))
    reg.register(_write_manifest(work_b, "beta.svc"))

    client = _build_client(
        reg,
        {
            1: {"id": 1, "project_dir": str(work_a)},
            2: {"id": 2, "project_dir": ""},
        },
    )

    try:
        # Missing / unconfigured conversations
        assert client.get("/api/conversations/999/extensions").status_code == 404
        assert client.get("/api/conversations/2/extensions").status_code == 400

        # Lists only proj-a's extension
        resp = client.get("/api/conversations/1/extensions")
        assert resp.status_code == 200
        rows = resp.json()["extensions"]
        assert [r["id"] for r in rows] == ["alpha.svc"]
        assert rows[0]["dashboard"]["url"] == "http://127.0.0.1:8199/"

        # Refuses managing proj-b's extension from proj-a's conversation
        forbidden = client.post("/api/conversations/1/extensions/beta.svc/start")
        assert forbidden.status_code == 403

        # Start -> Restart -> Update refused while running -> Stop -> Update succeeds
        started = client.post("/api/conversations/1/extensions/alpha.svc/start")
        assert started.status_code == 200
        first_pid = started.json()["result"]["pid"]
        assert first_pid

        restarted = client.post("/api/conversations/1/extensions/alpha.svc/restart")
        assert restarted.status_code == 200
        second_pid = restarted.json()["result"]["pid"]
        assert second_pid and second_pid != first_pid

        update_running = client.post("/api/conversations/1/extensions/alpha.svc/update")
        assert update_running.status_code == 409

        stopped = client.post("/api/conversations/1/extensions/alpha.svc/stop")
        assert stopped.status_code == 200
        assert stopped.json()["result"]["pid"] is None

        updated = client.post("/api/conversations/1/extensions/alpha.svc/update")
        assert updated.status_code == 200
        assert updated.json()["result"]["ok"] is True
        assert "updated-ok" in updated.json()["result"]["output"]

        # Dashboard start / restart / stop
        d_start = client.post("/api/conversations/1/extensions/alpha.svc/start-dashboard")
        assert d_start.status_code == 200
        d_pid1 = d_start.json()["result"]["dashboard"]["pid"]
        assert d_pid1

        d_restart = client.post("/api/conversations/1/extensions/alpha.svc/restart-dashboard")
        assert d_restart.status_code == 200
        d_pid2 = d_restart.json()["result"]["dashboard"]["pid"]
        assert d_pid2 and d_pid2 != d_pid1

        d_stop = client.post("/api/conversations/1/extensions/alpha.svc/stop-dashboard")
        assert d_stop.status_code == 200
        assert d_stop.json()["result"]["dashboard"]["pid"] is None

        # Logs
        logs = client.get("/api/conversations/1/extensions/alpha.svc/logs")
        assert logs.status_code == 200
        assert logs.json()["id"] == "alpha.svc"
    finally:
        try:
            reg.stop("alpha.svc")
        except ExtensionError:
            pass
        try:
            reg.stop_dashboard("alpha.svc")
        except ExtensionError:
            pass


def test_mcp_workspace_extension_tools_and_permissions(monkeypatch, tmp_path: Path):
    work = tmp_path / "proj"
    reg = ExtensionRegistry(tmp_path / "state")
    reg.register(_write_manifest(work, "alpha.svc"))

    monkeypatch.setenv("LOOM_PORT", "3999")
    monkeypatch.setenv("LOOM_CONV_ID", "12")
    monkeypatch.setenv("LOOM_WORKSPACE_ROOT", str(work))

    calls: list[tuple[str, str]] = []

    def fake_get(port: str, path: str):
        calls.append(("GET", path))
        if path.endswith("/extensions"):
            return {"extensions": [{"id": "alpha.svc", "name": "Ext alpha.svc"}]}
        return {"id": "alpha.svc", "component": "main", "exists": True, "text": "hello"}

    def fake_post(port: str, path: str, payload=None):
        calls.append(("POST", path))
        return {"result": {"id": "alpha.svc", "pid": 1234}}

    monkeypatch.setattr(mcp_loom_agents, "_get", fake_get)
    monkeypatch.setattr(mcp_loom_agents, "_post", fake_post)

    listed = json.loads(mcp_loom_agents.list_workspace_extensions())
    assert listed["extensions"][0]["id"] == "alpha.svc"

    restarted = json.loads(mcp_loom_agents.manage_workspace_extension("alpha.svc", "restart"))
    assert restarted["result"]["pid"] == 1234

    dash_started = json.loads(
        mcp_loom_agents.manage_workspace_extension("alpha.svc", "start", component="dashboard")
    )
    assert dash_started["result"]["pid"] == 1234

    logs = json.loads(mcp_loom_agents.manage_workspace_extension("alpha.svc", "logs", lines=50))
    assert logs["text"] == "hello"

    assert calls == [
        ("GET", "/api/conversations/12/extensions"),
        ("POST", "/api/conversations/12/extensions/alpha.svc/restart"),
        ("POST", "/api/conversations/12/extensions/alpha.svc/start-dashboard"),
        ("GET", "/api/conversations/12/extensions/alpha.svc/logs?component=main&lines=50"),
    ]

    # Permission classification: list and logs are READ; start/restart/update are EXECUTE
    read_action = normalize_permission_request(
        tool_name="mcp__loom-agent-control__list_workspace_extensions",
        tool_input={},
        workspace_root=str(work),
    )
    assert read_action.effect is ActionEffect.READ

    logs_action = normalize_permission_request(
        tool_name="mcp__loom-agent-control__manage_workspace_extension",
        tool_input={"extension_id": "alpha.svc", "action": "logs"},
        workspace_root=str(work),
    )
    assert logs_action.effect is ActionEffect.READ

    mut_action = normalize_permission_request(
        tool_name="mcp__loom-agent-control__manage_workspace_extension",
        tool_input={"extension_id": "alpha.svc", "action": "restart"},
        workspace_root=str(work),
    )
    assert mut_action.effect is ActionEffect.EXECUTE


def test_named_instance_uses_shared_extensions_dir_over_private_state_dir(monkeypatch, tmp_path: Path):
    admin_ext_dir = tmp_path / "admin-state" / "extensions"
    instance_state_dir = tmp_path / "work-loom-data" / "state"
    work_dir = tmp_path / "work-loom"
    other_dir = tmp_path / "other-loom"

    admin_reg = ExtensionRegistry(admin_ext_dir)
    admin_reg.register(_write_manifest(work_dir, "work.svc"))
    admin_reg.register(_write_manifest(other_dir, "other.svc"))

    monkeypatch.setenv("EXO_STATE_DIR", str(instance_state_dir))
    monkeypatch.setenv("LOOM_EXTENSIONS_DIR", str(admin_ext_dir))

    instance_reg = ExtensionRegistry()
    assert instance_reg.root == admin_ext_dir.resolve()
    assert [item["id"] for item in instance_reg.list_for_workspace(work_dir)] == ["work.svc"]

    client = _build_client(
        instance_reg,
        {1: {"id": 1, "project_dir": str(work_dir)}},
    )
    resp = client.get("/api/conversations/1/extensions")
    assert resp.status_code == 200
    assert [row["id"] for row in resp.json()["extensions"]] == ["work.svc"]
    assert client.post("/api/conversations/1/extensions/other.svc/start").status_code == 403
