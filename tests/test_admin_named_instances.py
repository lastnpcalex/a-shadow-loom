"""Named instances use disposable paths and mocked lifecycle; never the host."""
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from exo.web import loom_instances as instances


@pytest.fixture
def registry(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOM_INSTANCE_REGISTRY", str(tmp_path / "registry.json"))
    monkeypatch.delenv("LOOM_INSTANCE_ID", raising=False)
    return tmp_path


def provision(root, **extra):
    return instances.create_instance({"label": "Work <Agents>", "port": 61041,
        "data_root": str(root / "data"), "workspace_root": str(root / "work"), **extra})


def test_studio_initial_appearance_survives_unrelated_admin_edits(registry):
    name, info = provision(registry, theme="studio")
    assert info["theme"] == "studio"
    instances.update_instance(name, {"label": "New name"})
    assert instances.read_registry()[name]["theme"] == "studio"


def test_provision_copies_files_preserves_original_and_rejects_reuse(registry):
    source = registry / "source"
    source.mkdir()
    (source / ".instructions").write_text("preserve hidden work", encoding="utf-8")
    (source / "AGENTS.md").write_text("work rules", encoding="utf-8")
    name, info = provision(registry, copy_from=str(source))
    assert instances.read_registry()[name] == info
    assert (Path(info["workspace_root"]) / ".instructions").read_text() == "preserve hidden work"
    assert (source / "AGENTS.md").read_text() == "work rules"
    assert not Path(info["db"]).exists()  # not a copy of Main's private chats
    assert not info["enable_braid"] and not info["enable_weave"]
    with pytest.raises(ValueError, match="Port already"):
        provision(registry)
    with pytest.raises(ValueError, match="new folders"):
        provision(registry, port=61042)


def test_overlapping_storage_and_reserved_folders_are_rejected(registry):
    name, info = provision(registry)
    with pytest.raises(ValueError, match="overlap"):
        instances.create_instance({"label": "Other", "port": 61042,
            "data_root": str(registry / "other-data"), "workspace_root": str(Path(info["workspace_root"]) / "child")})
    with pytest.raises(ValueError, match="workspace subfolder"):
        instances.create_instance({"label": "Other", "port": 61042,
            "data_root": str(registry / "other-data"), "workspace_root": str(registry / "other-data" / "state")})
    with pytest.raises(ValueError, match="installation"):
        instances.create_instance({"label": "Other", "port": 61042,
            "data_root": str(instances.CODE_ROOT / "named-loom"), "workspace_root": str(registry / "other-work")})


def test_workspace_and_mode_boundaries_apply_in_both_directions(registry, monkeypatch):
    name, info = provision(registry)
    root = info["workspace_root"]
    with pytest.raises(ValueError, match="another Loom"):
        instances.require_workspace(root)
    assert instances.file_tool_error({"path": root}, str(registry))
    assert instances.file_tool_error({"cwd": root, "command": "pwd"}, str(registry))
    assert instances.file_tool_error({"command": f'powershell -NoProfile -Command \'Get-Content -LiteralPath "{root}\\notes.md"\''}, str(registry))
    assert instances.require_workspace(str(registry), browsing=True) == str(registry)
    monkeypatch.setenv("LOOM_INSTANCE_ID", name)
    assert instances.require_workspace(None) == root
    assert instances.require_workspace(str(Path(root) / "subfolder"))
    with pytest.raises(ValueError, match="inside"):
        instances.require_workspace(str(registry))
    refusal = instances.file_tool_error({"file_path": str(instances.CODE_ROOT / "loom.db")}, root)
    assert refusal.startswith("Path '") and "not a user decision" in refusal
    assert "loom_man workspace-isolation" in refusal
    assert instances.file_tool_error({"changes": {str(instances.CODE_ROOT / "loom.db"): {"type":"delete"}}}, root)
    assert instances.file_tool_error({"command": "*** Begin Patch\n*** Delete File: " + str(instances.CODE_ROOT / "loom.db") + "\n*** End Patch"}, root)
    assert instances.file_tool_error("*** Begin Patch\n*** Delete File: " + str(instances.CODE_ROOT / "loom.db") + "\n*** End Patch", root)
    assert instances.file_tool_error({"pattern": str(instances.CODE_ROOT / "*.py")}, root)
    assert not instances.file_tool_error({"file_path": "notes.md"}, root)
    with pytest.raises(ValueError, match="disabled"):
        instances.require_mode("weave")
    with pytest.raises(ValueError, match="disabled"):
        instances.require_mode("local")
    instances.require_mode("codex")
    instances.update_instance(name, {"label": "Renamed", "enable_braid": True})
    instances.require_mode("local")
    assert instances.current_instance()["label"] == "Renamed"


async def test_admin_creation_checks_claims_and_does_not_start(registry, monkeypatch):
    import admin_server as admin
    from unittest.mock import Mock
    monkeypatch.setattr(admin, "INSTANCES", {key: dict(value) for key, value in admin.INSTANCES.items()})
    monkeypatch.setattr(admin._extension_registry, "inspect_ports", lambda ports=None: {
        "available_ports": [61041], "registry_errors": []})
    spawn = Mock(side_effect=AssertionError("Creation must not start a server"))
    monkeypatch.setattr(admin.subprocess, "Popen", spawn)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin") as client:
        data = {"label": "Work", "port": 61041, "data_root": str(registry / "data"), "workspace_root": str(registry / "work")}
        rejected = await client.post("/api/instances", json={**data, "port": 61042})
        assert rejected.status_code == 400
        assert not (registry / "data").exists()
        response = await client.post("/api/instances", json=data)
        assert response.status_code == 201, response.text
        instance = response.json()
        assert admin.INSTANCES[instance["name"]]["label"] == "Work"
        updated = await client.put("/api/instances/" + instance["name"], json={"label": "Office", "enable_weave": True})
        assert updated.status_code == 200
        assert instances.read_registry()[instance["name"]]["enable_weave"]
        assert (await client.put("/api/instances/main", json={"label":"Changed"})).status_code == 400
    spawn.assert_not_called()


async def test_server_rejects_disabled_modes_and_external_workspace(client, registry, monkeypatch):
    name, info = provision(registry)
    monkeypatch.setenv("LOOM_INSTANCE_ID", name)
    rejected = await client.post('/api/conversations', json={"mode": "weave"})
    assert rejected.status_code == 403
    rejected = await client.post('/api/conversations', json={"mode":"claude", "project_dir": str(registry)})
    assert rejected.status_code == 403
    accepted = await client.post('/api/conversations', json={"mode":"claude", "cc_model":"sonnet"})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["project_dir"] == info["workspace_root"]
    assert (await client.put('/api/config', json={"db_path":"another.db"})).status_code == 403
    browse = await client.get('/api/browse-dirs')
    assert browse.json()["current"] == info["workspace_root"]
    assert browse.json()["parent"] is None
    diagnostics = await client.get('/api/codex-diagnostics', params={'project_dir':str(registry)})
    assert diagnostics.status_code == 403


def test_private_runtime_import_serves_shared_assets_and_private_db(registry):
    name, info = provision(registry)
    env = instances.launch_environment(name, info, os.environ, relay_key=registry / "machine.key")
    # Run the import in another process so module globals/cwd cannot contaminate
    # pytest or the Loom hosting it. No listening server or lifecycle calls.
    script = "\nimport asyncio, os, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nos.chdir(os.environ['LOOM_DATA_ROOT'])\nimport server, httpx\nfrom exo.core import database\nfrom exo.core.config import config\nasync def check():\n    await database.init_db()\n    assert await database.list_conversations() == []\n    await database.create_conversation('Private fixture', mode='codex', project_dir=os.environ['LOOM_DATA_ROOT'])\n    assert len(await database.list_conversations()) == 1\n    config.update_from_dict({'temperature':0.42})\n    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://localhost') as client:\n        assert (await client.get('/')).status_code == 200\n        assert (await client.get('/static/app.js')).status_code == 200\n        value = (await client.get('/api/config')).json()\n        assert value['instance']['label'] == 'Work <Agents>'\n        assert value['db_path'] == os.environ['LOOM_DB']\n        assert value['temperature'] == 0.42\n    assert server._CASUAL_CHAT_ROOT == Path(value['instance']['workspace_root']) / 'ExoHome'\n    await database.close_db()\nasyncio.run(check())\n"
    result = subprocess.run([sys.executable, "-c", script, str(instances.CODE_ROOT)], env=env,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(info['db']).is_file()
    assert json.loads((Path(info['data_root']) / 'config.json').read_text())['temperature'] == 0.42
    second_name, second = provision(registry / 'second', port=61042)
    second_env = instances.launch_environment(second_name, second, os.environ, relay_key=registry / 'machine.key')
    result = subprocess.run([sys.executable, '-c', script, str(instances.CODE_ROOT)], env=second_env,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert second['db'] != info['db']


async def test_named_launcher_uses_bootstrap_private_logs_and_environment(registry, monkeypatch):
    import admin_server as admin
    from unittest.mock import AsyncMock, Mock
    name, info = provision(registry)
    monkeypatch.setattr(admin, 'INSTANCES', {name: info})
    monkeypatch.setattr(admin, '_child_procs', {})
    monkeypatch.setattr(admin._process_service, '_collect_instance_processes', lambda _: admin._InstanceProcessDiscovery(identities=(), errors=()))
    monkeypatch.setattr(admin._extension_registry, 'inspect_ports', lambda ports: {'available_ports':ports})
    monkeypatch.setattr(admin.asyncio, 'sleep', AsyncMock())
    process = Mock(pid=99999999)
    process.poll.return_value = None
    spawn = Mock(return_value=process)
    monkeypatch.setattr(admin.subprocess, 'Popen', spawn)
    response = await admin._process_service._start_instance_locked(name)
    assert response.status_code == 200
    command = spawn.call_args.args[0]
    assert Path(command[1]).name == 'instance_runtime.py'
    options = spawn.call_args.kwargs
    assert options['env']['LOOM_DB'] == info['db']
    assert options['env']['EXO_STATE_DIR'] == str(Path(info['data_root']) / 'state')
    assert options['env']['LOOM_EXTENSIONS_DIR'] == str(instances.default_extensions_root().resolve())
    assert options['env']['LOOM_MACHINE_RELAY_KEY'] == str(admin.loom_auth.secret_file())
    assert Path(options['stdout'].name).parent == Path(info['data_root']) / 'logs'
    # Admin must not keep the child's log open (Windows file lock).
    assert options['stdout'].closed


@pytest.mark.parametrize("origin,host,allowed", [
    ("https://loom.example.ts.net:3000", "loom.example.ts.net:3002", True),
    ("https://LOOM.example.ts.net:3000", "loom.example.ts.net:3002", True),
    ("https://evil.example:3000", "loom.example.ts.net:3002", False),
    ("https://loom.example.ts.net:4444", "loom.example.ts.net:3002", False),
])
async def test_admin_cors_requires_same_host_and_instance_port(origin, host, allowed):
    import admin_server as admin
    async def ok(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    app = admin.InstanceCORSMiddleware(ok, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
    headers = {"origin": origin, "host": host, "access-control-request-method": "POST"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"https://{host}") as client:
        response = await client.options("/action/x/start", headers=headers)
    assert (response.headers.get("access-control-allow-origin") == origin) is allowed


async def test_named_lifecycle_refuses_an_unrelated_port_listener(registry, monkeypatch):
    import admin_server as admin
    import psutil
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    name, info = provision(registry)
    monkeypatch.setattr(admin, 'INSTANCES', {name:info})
    monkeypatch.setattr(admin, '_child_procs', {})
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: [SimpleNamespace(
        pid=99999999, status=psutil.CONN_LISTEN, laddr=SimpleNamespace(port=info['port']))])
    monkeypatch.setattr(psutil, 'process_iter', lambda *_: [])
    unrelated = Mock()
    unrelated.cwd.return_value = str(registry)
    unrelated.cmdline.return_value = ['python', 'another-service.py']
    monkeypatch.setattr(psutil, 'Process', lambda _:unrelated)
    post = AsyncMock()
    monkeypatch.setattr(admin, '_post_instance', post)
    discovery = admin._process_service._collect_instance_processes(name)
    assert not discovery.complete and not discovery.identities
    with pytest.raises(RuntimeError, match='different service'):
        await admin._process_service._stop_instance_and_verify(name)
    post.assert_not_called()


def test_sync_instances_discovers_registry_changes(registry, monkeypatch):
    import admin_server as admin
    monkeypatch.setattr(admin, "INSTANCES", {"main": {"port": 3000, "label": "Main Loom", "db": "loom.db"}})
    name, info = provision(registry)
    assert name not in admin.INSTANCES
    admin._sync_instances()
    assert name in admin.INSTANCES
    assert admin.INSTANCES[name]["label"] == info["label"]


@pytest.mark.parametrize("owner", ["target", "other", "unknown"])
async def test_named_shutdown_does_not_require_open_file_inspection(registry, monkeypatch, owner):
    import admin_server as admin
    import psutil
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    name, info = provision(registry)
    service = admin._process_service
    monkeypatch.setattr(admin, "INSTANCES", {name: info})
    monkeypatch.setattr(admin, "_child_procs", {})
    monkeypatch.setattr(psutil, "net_connections", lambda **_: [])
    cwd = {"target": info["data_root"], "other": str(registry / "other"), "unknown": None}[owner]
    open_files = Mock(side_effect=psutil.AccessDenied(pid=34268))
    proc = SimpleNamespace(info={"pid": 34268, "cwd": cwd,
        "cmdline": [sys.executable, str(service.root / "instance_runtime.py")]},
        open_files=open_files)
    monkeypatch.setattr(psutil, "process_iter", lambda *_: [proc])
    identity = (34268, 200.0)
    monkeypatch.setattr(service, "_process_identity", lambda pid, **_: identity if pid else None)
    monkeypatch.setattr(admin, "_get_instance", AsyncMock(side_effect=ConnectionError))
    post = AsyncMock()
    monkeypatch.setattr(admin, "_post_instance", post)
    wait = AsyncMock(return_value=[])
    monkeypatch.setattr(service, "_wait_for_instance_exit", wait)

    if owner == "unknown":
        with pytest.raises(RuntimeError, match="working directory"):
            await service._stop_instance_and_verify(name)
        post.assert_not_called()
    else:
        result = await service._stop_instance_and_verify(name)
        assert result["pids"] == ([34268] if owner == "target" else [])
        assert result["graceful_requested"] is (owner == "target")
        if owner == "target":
            post.assert_awaited_once_with(info["port"], "/shutdown")
            assert wait.await_args.args[0] == [identity]
        else:
            post.assert_not_called()
    open_files.assert_not_called()


def test_provision_ignores_locked_files(registry, monkeypatch):
    source = registry / "source_locked"
    source.mkdir()
    (source / "normal.txt").write_text("ok", encoding="utf-8")
    (source / "locked.txt").write_text("locked", encoding="utf-8")
    real_copy2 = instances.shutil.copy2
    def mock_copy2(src, dst, **kw):
        if "locked.txt" in str(src):
            raise PermissionError("[WinError 32] File locked")
        return real_copy2(src, dst, **kw)
    monkeypatch.setattr(instances.shutil, "copy2", mock_copy2)
    name, info = provision(registry, port=61043, data_root=str(registry / "data_l"), workspace_root=str(registry / "work_l"), copy_from=str(source))
    work = Path(info["workspace_root"])
    assert (work / "normal.txt").read_text() == "ok"
    assert not (work / "locked.txt").exists()
