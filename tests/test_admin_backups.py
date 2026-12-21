"""Admin backup coordinator: settings safety, skip/cap/run decisions, routes."""
import os

import httpx
import pytest
from fastapi import FastAPI

from exo.backup import backrest
from exo.web import admin_backups


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def _service(tmp_path, *, generations=None, clock=None, catalog=None, instances=None):
    async def get_instance(port, path, **kwargs):
        if generations is None and catalog is None:
            raise httpx.ConnectError("instance offline")
        if path == "/api/search-space/workspaces":
            return httpx.Response(200, json=(catalog or {}).get(port, []))
        assert path == "/api/generations"
        return httpx.Response(200, json=generations or [])

    return admin_backups.BackupService(
        list_instances=lambda: instances or {"main": {"port": 39990}},
        get_instance=get_instance, root=tmp_path / "backrest", key="windows-x86_64",
        fetch=lambda url: pytest.fail("tests never download"), clock=clock or Clock(),
        environ={})


def _enable(service, workspaces, repository, **extra):
    state = service.validate_settings({"enabled": True, "workspaces": [str(w) for w in workspaces],
                                       "repository": str(repository), **extra}, service.load_state())
    service._ensure_secrets(state)
    service.save_state(state)
    return state


def test_test_runs_never_see_the_real_backrest_root():
    assert "loom-pytest-guard" in str(backrest.default_root())


def test_settings_reject_unsafe_values(tmp_path):
    service = _service(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    state = service.load_state()
    for payload, message in [
        ({"workspaces": ["relative/path"]}, "existing folder"),
        ({"workspaces": [str(tmp_path / "missing")]}, "existing folder"),
        ({"workspaces": [str(workspace)], "repository": str(workspace / "repo")}, "inside"),
        ({"repository": "relative"}, "absolute"),
    ]:
        with pytest.raises(ValueError, match=message):
            service.validate_settings(payload, state)
    with pytest.raises(backrest.BackrestError):
        service.validate_settings({"host": "0.0.0.0"}, state)


def test_settings_normalise_and_bound(tmp_path):
    service = _service(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    state = service.validate_settings({
        "workspaces": [str(workspace), str(workspace) + os.sep],
        "repository": str(tmp_path / "repo"), "interval_minutes": 1, "cap_gb": 0,
    }, service.load_state())
    assert state["workspaces"] == [str(workspace.resolve())]
    assert state["interval_minutes"] == 5 and state["cap_gb"] == 1


def test_secrets_are_generated_once_and_hash_matches(tmp_path):
    import base64
    import bcrypt
    service = _service(tmp_path)
    state = service.load_state()
    service._ensure_secrets(state)
    first = dict(state)
    service._ensure_secrets(state)
    assert state["repo_password"] == first["repo_password"]
    assert state["login_password"] == first["login_password"]
    assert bcrypt.checkpw(state["login_password"].encode(), base64.b64decode(state["login_hash"]))


async def test_backup_skips_a_workspace_with_a_running_turn(tmp_path, monkeypatch):
    workspace, other = tmp_path / "ws", tmp_path / "other"
    workspace.mkdir()
    other.mkdir()
    service = _service(tmp_path, generations=[{"conv_id": 1, "project_dir": str(workspace / "sub")}])
    _enable(service, [workspace, other], tmp_path / "repo")
    monkeypatch.setattr(service, "is_running", lambda state=None: True)
    calls = []

    async def rpc(state, method, body, **kwargs):
        calls.append((method, body))
        return {}

    monkeypatch.setattr(service, "rpc", rpc)
    skipped = await service.backup(str(workspace), reason="scheduled")
    assert skipped["status"] == "skipped" and "agent turn" in skipped["message"]
    ran = await service.backup(str(other), reason="scheduled")
    assert ran["status"] == "ok"
    assert calls == [("Backup", {"value": backrest.plan_id(other)})]


class FakeRepo:
    """Backrest double: each snapshot costs a fixed size; prune reclaims forgotten ones."""

    def __init__(self, snapshots, *, gib_each, base_gib=0.0, retention_drops=0):
        self.snapshots = {plan: [f"{plan}-{i}" for i in range(n)] for plan, n in snapshots.items()}
        self.forgotten, self.gib_each, self.base = set(), gib_each, base_gib
        self.retention_drops = retention_drops
        self.calls = []

    def size(self, path=None):
        live = sum(len(v) for v in self.snapshots.values())
        return int((self.base + live * self.gib_each) * admin_backups.GIB)

    async def rpc(self, state, method, body, **kwargs):
        self.calls.append((method, body))
        if method == "DoRepoTask":
            assert body["task"] == "TASK_PRUNE", "real Backrest refuses repo-level TASK_FORGET"
            # Prune reclaims what plan retention already forgot.
            for plan, snaps in self.snapshots.items():
                del snaps[:min(self.retention_drops, max(0, len(snaps) - 1))]
            self.retention_drops = 0
            return {"operationId": "2"}
        if method == "GetOperations":
            # Like real Backrest, a finished snapshot-forget's record vanishes.
            if body["selector"].get("ids") == ["3"]:
                return {}
            return {"operations": [{"status": "STATUS_SUCCESS"}]}
        if method == "ListSnapshots":
            return {"snapshots": [{"id": s, "unixTimeMs": str(i)} for i, s in
                                  enumerate(self.snapshots.get(body["planId"], []))]}
        if method == "Forget":
            self.snapshots[body["planId"]].remove(body["snapshotId"])
            return {"operationId": "3"}
        if method == "Backup":
            return {}
        raise AssertionError(method)


def _capped(tmp_path, monkeypatch, repo, workspaces, cap_gb):
    service = _service(tmp_path, generations=[])
    _enable(service, workspaces, tmp_path / "repo", cap_gb=cap_gb)
    monkeypatch.setattr(service, "is_running", lambda state=None: True)
    monkeypatch.setattr(backrest, "repository_bytes", repo.size)
    monkeypatch.setattr(service, "rpc", repo.rpc)
    service.poll_seconds = 0
    return service


async def test_under_the_cap_no_cleanup_runs(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = FakeRepo({backrest.plan_id(ws): 3}, gib_each=1)
    service = _capped(tmp_path, monkeypatch, repo, [ws], cap_gb=20)
    assert (await service.backup(str(ws), reason="manual"))["status"] == "ok"
    assert [m for m, _ in repo.calls] == ["Backup"]


async def test_prune_runs_first_and_may_be_enough(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = FakeRepo({backrest.plan_id(ws): 18}, gib_each=1, retention_drops=6)
    service = _capped(tmp_path, monkeypatch, repo, [ws], cap_gb=20)
    assert (await service.backup(str(ws), reason="manual"))["status"] == "ok"
    methods = [m for m, _ in repo.calls]
    assert methods[:2] == ["DoRepoTask", "GetOperations"] and "Forget" not in methods
    assert repo.calls[0][1] == {"repoId": "loom", "task": "TASK_PRUNE"}
    assert "Freed 6.0 GiB" in service.load_state()["maintenance"]["message"]


async def test_oldest_snapshots_go_but_each_folders_newest_stays(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    pa, pb = backrest.plan_id(a), backrest.plan_id(b)
    repo = FakeRepo({pa: 12, pb: 6}, gib_each=1)
    service = _capped(tmp_path, monkeypatch, repo, [a, b], cap_gb=20)
    assert (await service.backup(str(a), reason="manual"))["status"] == "ok"
    assert repo.size() < 20 * 0.70 * admin_backups.GIB
    assert repo.snapshots[pa][-1] == f"{pa}-11" and repo.snapshots[pb][-1] == f"{pb}-5"
    forgotten = [b["snapshotId"] for m, b in repo.calls if m == "Forget"]
    assert f"{pa}-11" not in forgotten and f"{pb}-5" not in forgotten
    assert forgotten[0] in (f"{pa}-0", f"{pb}-0"), "oldest first"


async def test_refuses_when_even_the_newest_backups_do_not_fit(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    repo = FakeRepo({backrest.plan_id(a): 3, backrest.plan_id(b): 2}, gib_each=11)
    service = _capped(tmp_path, monkeypatch, repo, [a, b], cap_gb=20)
    result = await service.backup(str(a), reason="manual")
    assert result["status"] == "not_backed_up"
    assert "Raise the cap or uncheck a folder" in result["message"]
    assert all(len(v) == 1 for v in repo.snapshots.values()), "only newest snapshots remain"
    assert "Backup" not in [m for m, _ in repo.calls]
    assert service._active_plan is None


async def test_a_forget_that_does_not_take_effect_stops_cleanup(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = FakeRepo({backrest.plan_id(ws): 19}, gib_each=1)
    real = repo.rpc

    async def ignoring_forget(state, method, body, **kwargs):
        if method == "Forget":
            repo.calls.append((method, body))
            return {"operationId": "3"}  # accepted, but nothing is removed
        return await real(state, method, body)

    service = _capped(tmp_path, monkeypatch, repo, [ws], cap_gb=20)
    monkeypatch.setattr(service, "rpc", ignoring_forget)
    result = await service.backup(str(ws), reason="manual")
    assert result["status"] == "not_backed_up" and "were not removed" in result["message"]


async def test_cleanup_failure_is_reported_not_raised(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = FakeRepo({backrest.plan_id(ws): 19}, gib_each=1)

    async def broken(state, method, body, **kwargs):
        if method == "DoRepoTask":
            raise httpx.ConnectError("backrest went away")
        return await repo.rpc(state, method, body)

    service = _capped(tmp_path, monkeypatch, repo, [ws], cap_gb=20)
    monkeypatch.setattr(service, "rpc", broken)
    result = await service.backup(str(ws), reason="manual")
    assert result["status"] == "not_backed_up" and "Could not free space" in result["message"]


async def test_backup_reports_backrest_down_and_failures(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    service = _service(tmp_path, generations=[])
    _enable(service, [workspace], tmp_path / "repo")
    monkeypatch.setattr(service, "is_running", lambda state=None: False)
    assert (await service.backup(str(workspace), reason="manual"))["status"] == "error"

    monkeypatch.setattr(service, "is_running", lambda state=None: True)

    async def failing(*args, **kwargs):
        raise httpx.HTTPStatusError("500", request=httpx.Request("POST", "http://x"),
                                    response=httpx.Response(500))

    monkeypatch.setattr(service, "rpc", failing)
    result = await service.backup(str(workspace), reason="manual")
    assert result["status"] == "error" and "Backup failed" in result["message"]
    assert service._active_plan is None
    with pytest.raises(ValueError):
        await service.backup(str(tmp_path / "not-protected"), reason="manual")


async def test_offline_instances_do_not_block_backups(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    service = _service(tmp_path, generations=None)  # every instance unreachable
    _enable(service, [workspace], tmp_path / "repo")
    monkeypatch.setattr(service, "is_running", lambda state=None: True)

    async def rpc(*args, **kwargs):
        return {}

    monkeypatch.setattr(service, "rpc", rpc)
    assert (await service.backup(str(workspace), reason="scheduled"))["status"] == "ok"


async def test_tick_runs_only_due_workspaces_and_respects_disable(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    clock = Clock()
    service = _service(tmp_path, generations=[], clock=clock)
    monkeypatch.setattr(backrest, "is_installed", lambda inst: True)
    monkeypatch.setattr(service, "is_running", lambda state=None: True)
    runs = []

    async def rpc(state, method, body, **kwargs):
        runs.append(body["value"])
        return {}

    monkeypatch.setattr(service, "rpc", rpc)
    _enable(service, [workspace], tmp_path / "repo", interval_minutes=30)
    await service.tick()
    await service.tick()
    assert len(runs) == 1, "second tick is not due yet"
    clock.now += 31 * 60
    await service.tick()
    assert len(runs) == 2
    state = service.load_state()
    state["enabled"] = False
    service.save_state(state)
    clock.now += 31 * 60
    await service.tick()
    assert len(runs) == 2


def test_owned_process_requires_matching_create_time(tmp_path):
    import psutil
    service = _service(tmp_path)
    me = psutil.Process()
    assert service._owned_process({"pid": me.pid, "pid_create_time": me.create_time()}) is not None
    assert service._owned_process({"pid": me.pid, "pid_create_time": me.create_time() - 100}) is None
    assert service._owned_process({"pid": None, "pid_create_time": None}) is None


async def test_start_refuses_without_install_or_folders(tmp_path):
    service = _service(tmp_path)
    with pytest.raises(RuntimeError, match="not installed"):
        await service._start_locked(service.load_state())


async def test_routes_round_trip_settings_and_reveal_secrets(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    service = _service(tmp_path, generations=[])
    app = FastAPI()
    app.include_router(service.router())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://admin") as client:
        status = (await client.get("/api/backups/status")).json()
        assert status["installed"] is False and status["running"] is False
        assert status["login_user"] == "loom" and "login_password" not in status
        bad = await client.post("/api/backups/settings", json={"host": "0.0.0.0"})
        assert bad.status_code == 400
        saved = await client.post("/api/backups/settings", json={
            "enabled": True, "workspaces": [str(workspace)], "repository": str(tmp_path / "repo")})
        assert saved.status_code == 200
        body = saved.json()
        assert body["enabled"] is True and body["workspaces"] == [str(workspace.resolve())]
        row, = body["folders"]
        assert row["state"] == "backed_up" and row["sources"] == ["manual"]
        assert "repo_password" not in body
        secrets = (await client.post("/api/backups/secrets")).json()
        assert secrets["login_user"] == "loom" and secrets["login_password"] and secrets["repository_password"]
        refused = await client.post("/api/backups/start")
        assert refused.status_code == 500 and "not installed" in refused.json()["error"]
