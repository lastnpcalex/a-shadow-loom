"""Application lifetime and existing interval jobs using isolated state/processes."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psutil
import pytest

import server
from exo.core import database as db
from exo.runtime.background_tasks import BackgroundTasks
from exo.runtime.cron import CronRepository, CronService, validate_script


async def eventually(predicate):
    async with asyncio.timeout(8):
        while not predicate():
            await asyncio.sleep(0.01)


def service_fixture(tmp_path, script="print('completed')\n"):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "job.py").write_text(script, encoding="utf-8")
    repository = CronRepository(tmp_path / "cron.db")
    repository.initialize()
    job = repository.create_job(1, str(workspace), "job.py", "fixture", 60, True)
    return CronService(repository, BackgroundTasks()), job, workspace


async def test_main_cron_routes_preserve_persistence_and_errors(client, monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "job.py").write_text("print('existing job')\n", encoding="utf-8")
    repository = CronRepository(tmp_path / "routes.db")
    repository.initialize()
    monkeypatch.setattr(server._cron_service, "repository", repository)
    conv = await db.create_conversation("Cron HTTP fixture", project_dir=str(workspace))
    endpoint = f"/api/conversations/{conv['id']}/cronjobs"
    response = await client.post(endpoint, json={"script":"job.py", "every_minutes":2, "description":" Existing job "})
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["every_seconds"] == 120 and job["description"] == "Existing job"
    assert job["workspace"] == str(workspace.resolve())
    assert (await client.get(endpoint)).json() == [job]
    assert (await client.put(f"/api/cron/jobs/{job['id']}", json={"enabled":False})).json()["enabled"] == 0
    assert (await client.delete(f"/api/cron/jobs/{job['id']}")).status_code == 200
    assert (await client.get(endpoint)).json() == []
    assert (await client.get(endpoint+"?include_archived=true")).json()[0]["archived"] == 1
    assert (await client.put(f"/api/cron/jobs/{job['id']}", json={"enabled":True})).status_code == 404
    for payload in ({"script":"../job.py","every_seconds":60}, {"script":"job.py","every_seconds":1},
                    {"script":"job.py","every_minutes":"bad"}, {"script":".","every_seconds":60}):
        assert (await client.post(endpoint, json=payload)).status_code == 400
    assert (await client.post("/api/conversations/999999/cronjobs", json={})).status_code == 404
    assert (await client.get("/api/cron/help")).json()["create_endpoint"] == "POST /api/conversations/{conv_id}/cronjobs"


def test_existing_cron_database_stays_in_launch_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = CronRepository(Path("loom_cron.db"), clock=lambda:1000)
    original.initialize()
    job = original.create_job(7, str(tmp_path), "job.py", "persisted", 60, True)
    reopened = CronRepository(Path("loom_cron.db"))
    reopened.initialize()
    assert reopened.list_jobs(conv_id=7)[0] == job
    assert reopened.due_jobs(1059) == []
    assert reopened.due_jobs(1060)[0]["id"] == job["id"]


async def test_real_cron_execution_keeps_cwd_output_and_exit_status(tmp_path):
    service, job, workspace = service_fixture(tmp_path, "from pathlib import Path\nimport sys\nprint(Path.cwd())\nprint('failure detail', file=sys.stderr)\nsys.exit(3)\n")
    await service.run_job(job)
    saved = service.repository.list_jobs()[0]
    assert saved["last_exit_code"] == 3 and saved["last_status"] == "error"
    assert str(workspace) in saved["last_output"] and "failure detail" in saved["last_error"]
    assert saved["run_count"] == 1 and saved["next_run_at"] > saved["last_finished_at"]
    assert not service.running
    (workspace / "job.py").write_text("print('successful')\n", encoding="utf-8")
    await service.run_job(job)
    saved = service.repository.list_jobs()[0]
    assert saved["last_status"] == "ok" and saved["last_exit_code"] == 0 and saved["run_count"] == 2


@pytest.mark.parametrize("stop", ["cancel", "timeout", "late_spawn"])
async def test_cron_keeps_overlap_claim_until_real_child_tree_exits(tmp_path, monkeypatch, stop):
    script = ("import subprocess, sys, time\nfrom pathlib import Path\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
              "creationflags=0x08000000 if sys.platform == 'win32' else 0)\n"
              "Path('child.pid').write_text(str(child.pid))\n"
              "Path('parent.pid').write_text(str(__import__('os').getpid()))\n"
              "time.sleep(120)\n")
    service, job, workspace = service_fixture(tmp_path, script)
    entered_cleanup, allow_cleanup = asyncio.Event(), asyncio.Event()
    original_kill, original_spawn = service._kill_tree, service._spawn
    spawn_ready, allow_spawn_return = asyncio.Event(), asyncio.Event()
    owned = []

    async def delayed_kill(proc):
        entered_cleanup.set()
        await allow_cleanup.wait()
        await original_kill(proc)

    async def spawn(*args):
        proc = await original_spawn(*args)
        owned.append(proc)
        spawn_ready.set()
        if stop == "late_spawn":
            await allow_spawn_return.wait()
        return proc

    monkeypatch.setattr(service, "_kill_tree", delayed_kill)
    monkeypatch.setattr(service, "_spawn", spawn)
    if stop == "timeout":
        monkeypatch.setattr(service, "timeout", lambda _:0.15)
    task = asyncio.create_task(service.run_job(job))
    try:
        await spawn_ready.wait()
        await eventually(lambda:(workspace / "child.pid").exists() and (workspace / "parent.pid").exists())
        child_pid = int((workspace / "child.pid").read_text())
        parent_pid = int((workspace / "parent.pid").read_text())
        if stop != "timeout":
            task.cancel()
        allow_spawn_return.set()
        await entered_cleanup.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        assert not task.done() and job["id"] in service.running
        assert psutil.pid_exists(parent_pid) and psutil.pid_exists(child_pid)
        await service.run_job(job)
        saved = service.repository.list_jobs()[0]
        assert saved["skip_count"] == 1 and saved["run_count"] == 0
        allow_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await eventually(lambda:not psutil.pid_exists(parent_pid) and not psutil.pid_exists(child_pid))
        saved = service.repository.list_jobs()[0]
        assert saved["run_count"] == 1 and saved["last_status"] == "error"
        assert saved["last_error"] == ("cron job timed out" if stop == "timeout" else "cron job cancelled")
        assert not service.running
    finally:
        allow_spawn_return.set()
        allow_cleanup.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        # Only test-owned subprocess objects; never discover/target host PIDs.
        for proc in owned:
            if proc.returncode is None:
                await original_kill(proc)
                await proc.wait()


async def test_cron_revalidates_script_before_execution(tmp_path):
    service, job, workspace = service_fixture(tmp_path)
    (workspace / "job.py").write_text("# rm -rf is rejected by the existing scanner\n", encoding="utf-8")
    await service.run_job(job)
    assert "rejected command pattern" in service.repository.list_jobs()[0]["last_error"]
    assert not service.running
    with pytest.raises(ValueError):
        validate_script("../outside.py", str(workspace))


async def test_timeout_without_external_cancellation_persists_and_releases(tmp_path, monkeypatch):
    service, job, _ = service_fixture(tmp_path, "import time\ntime.sleep(30)\n")
    monkeypatch.setattr(service, "timeout", lambda _:0.1)
    await service.run_job(job)
    saved = service.repository.list_jobs()[0]
    assert saved["last_error"] == "cron job timed out" and saved["run_count"] == 1
    assert not service.running


async def test_failed_cleanup_remains_visible_and_excludes_later_runs(tmp_path, monkeypatch):
    service, job, _ = service_fixture(tmp_path, "import time\ntime.sleep(30)\n")
    original_spawn, original_kill = service._spawn, service._kill_tree
    spawned, owned = asyncio.Event(), []
    async def spawn(*args):
        proc = await original_spawn(*args)
        owned.append(proc)
        spawned.set()
        return proc
    async def fail_kill(proc):
        raise RuntimeError("fixture termination failure")
    monkeypatch.setattr(service, "_spawn", spawn)
    monkeypatch.setattr(service, "_kill_tree", fail_kill)
    task = asyncio.create_task(service.run_job(job))
    try:
        await spawned.wait()
        task.cancel()
        with pytest.raises(RuntimeError, match="fixture termination failure"):
            await task
        saved = service.repository.list_jobs()[0]
        assert saved["last_status"] == "cleanup_failed" and saved["run_count"] == 1
        assert "fixture termination failure" in saved["last_error"]
        assert job["id"] in service.running
        await service.run_job(job)
        saved = service.repository.list_jobs()[0]
        assert saved["last_status"] == "cleanup_failed" and saved["skip_count"] == 1
        assert saved["run_count"] == 1
    finally:
        for proc in owned:
            await original_kill(proc)
            await proc.wait()
        await asyncio.sleep(0)


async def test_reaped_leader_cannot_authorize_a_posix_group_kill(tmp_path, monkeypatch):
    import exo.runtime.cron as cron
    service, _, _ = service_fixture(tmp_path)
    calls = []
    monkeypatch.setattr(cron.sys, "platform", "linux")
    monkeypatch.setattr(cron.os, "killpg", lambda *args:calls.append(args), raising=False)
    await service._kill_tree(SimpleNamespace(pid=1234, returncode=0))
    assert calls == []


async def test_background_drain_includes_finalizer_work_and_rejects_new_admission():
    tasks = BackgroundTasks()
    entered, finished = asyncio.Event(), asyncio.Event()
    async def final_wave():
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()
    async def work():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            tasks.spawn(final_wave(), "final wave", allow_during_shutdown=True)
            await asyncio.sleep(0)
    tasks.spawn(work(), "work")
    await entered.wait()
    tasks.stopping = True
    rejected = work()
    assert tasks.spawn(rejected, "rejected") is None and rejected.cr_frame is None
    await tasks.drain()
    assert finished.is_set() and not any(not task.done() for task in tasks.tasks)


async def test_database_fixture_drains_late_callbacks_before_switching_paths(tmp_path, monkeypatch):
    from tests.conftest import tmp_database
    tasks = BackgroundTasks()
    monkeypatch.setattr(server, "_application_tasks", tasks)
    first_path, second_path = tmp_path / "first", tmp_path / "second"
    first_path.mkdir()
    second_path.mkdir()
    entered, cancelled = asyncio.Event(), asyncio.Event()
    async def late_callback():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            # A finalizer can access SQLite too: the old path must still be
            # selected and initialized while this callback is being drained.
            await db.create_conversation("callback finalizer")
            cancelled.set()
    first = tmp_database.__wrapped__(first_path)
    second = tmp_database.__wrapped__(second_path)
    try:
        await anext(first)
        task = tasks.spawn(late_callback(), "late fixture callback")
        await entered.wait()
        await first.aclose()
        assert task.done() and cancelled.is_set()
        await anext(second)
        conv = await db.create_conversation("next independent fixture")
        assert conv["id"] == 1
    finally:
        await tasks.drain()
        await first.aclose()
        await second.aclose()
        await db.init_db()


@pytest.mark.parametrize("failure", ["reap", "supervisor", None])
async def test_startup_defers_usage_activity_until_recovery_finishes(tmp_path, monkeypatch, failure):
    from exo.metrics.usage_activity import activity
    real_close = db.close_db
    tasks, order = BackgroundTasks(), []
    entered, finalized = asyncio.Event(), asyncio.Event()
    async def activity_run():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            finalized.set()
            order.append("activity stopped")
    async def reap():
        await asyncio.sleep(0)
        assert not entered.is_set()
        if failure == "reap":
            raise RuntimeError("startup fixture failure")
    async def supervisor_start():
        await asyncio.sleep(0)
        assert not entered.is_set()
        if failure == "supervisor":
            raise RuntimeError("startup fixture failure")
    async def close():
        assert finalized.is_set() == (failure is None)
        assert not any(not t.done() for t in tasks.tasks)
        order.append("database closed")
    supervisor = SimpleNamespace(start=supervisor_start, stop=AsyncMock())
    monkeypatch.setattr(server, "_application_tasks", tasks)
    monkeypatch.setattr(server, "_cron_service", CronService(CronRepository(tmp_path/"cron.db"), tasks))
    monkeypatch.setattr(server, "_agent_supervisor", None)
    monkeypatch.setattr(server, "AgentSupervisor", lambda **kw:supervisor)
    monkeypatch.setattr(activity, "run", activity_run)
    monkeypatch.setattr(server, "_reap_orphan_generations", reap)
    for name in (
        "_cleanup_stale_drafts",
        "_reload_pending_permissions",
        "_ensure_llama",
        "_warm_model_caches",
        "_update_model_ids_on_startup",
        "_refresh_remote_models_on_startup",
    ):
        monkeypatch.setattr(server, name, AsyncMock())
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "release_stale_generation_leases", AsyncMock())
    monkeypatch.setattr(db, "reset_launching_queued_generations", AsyncMock())
    monkeypatch.setattr(db, "begin_shutdown", lambda:None)
    monkeypatch.setattr(db, "close_db", close)
    try:
        if failure is None:
            async with server.lifespan(server.app):
                await asyncio.wait_for(entered.wait(), timeout=2)
        else:
            with pytest.raises(RuntimeError, match="startup fixture failure"):
                async with server.lifespan(server.app):
                    pytest.fail("startup must fail before serving")
        expected = ["activity stopped", "database closed"] if failure is None else ["database closed"]
        assert order == expected and tasks.stopping
        if failure != "reap":
            supervisor.stop.assert_awaited_once()
        assert server._agent_supervisor is None
    finally:
        # The global fixture opened a real SQLite worker before our mocks.
        # Restore its close boundary before that fixture tears down.
        monkeypatch.setattr(db, "close_db", real_close)
        await real_close()


async def test_partial_startup_drains_services_before_database_close(tmp_path, monkeypatch):
    from exo.metrics.usage_activity import activity
    real_close = db.close_db
    tasks, order = BackgroundTasks(), []
    entered, finalized = asyncio.Event(), asyncio.Event()

    async def warm_model_caches():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            finalized.set()
            order.append("warm_caches stopped")

    async def supervisor_start():
        await entered.wait()
        raise RuntimeError("startup fixture failure")

    async def close():
        assert finalized.is_set()
        assert not any(not t.done() for t in tasks.tasks)
        order.append("database closed")

    supervisor = SimpleNamespace(start=supervisor_start, stop=AsyncMock())
    monkeypatch.setattr(server, "_application_tasks", tasks)
    monkeypatch.setattr(server, "_cron_service", CronService(CronRepository(tmp_path/"cron.db"), tasks))
    monkeypatch.setattr(server, "_agent_supervisor", None)
    monkeypatch.setattr(server, "AgentSupervisor", lambda **kw: supervisor)
    monkeypatch.setattr(activity, "run", AsyncMock())
    monkeypatch.setattr(server, "_warm_model_caches", warm_model_caches)
    for name in (
        "_reap_orphan_generations",
        "_cleanup_stale_drafts",
        "_reload_pending_permissions",
        "_ensure_llama",
        "_update_model_ids_on_startup",
        "_refresh_remote_models_on_startup",
    ):
        monkeypatch.setattr(server, name, AsyncMock())
    monkeypatch.setattr(db, "init_db", AsyncMock())
    monkeypatch.setattr(db, "release_stale_generation_leases", AsyncMock())
    monkeypatch.setattr(db, "reset_launching_queued_generations", AsyncMock())
    monkeypatch.setattr(db, "begin_shutdown", lambda: None)
    monkeypatch.setattr(db, "close_db", close)
    try:
        with pytest.raises(RuntimeError, match="startup fixture failure"):
            async with server.lifespan(server.app):
                pytest.fail("startup must fail before serving")
        assert order == ["warm_caches stopped", "database closed"] and tasks.stopping
        supervisor.stop.assert_awaited_once()
        assert server._agent_supervisor is None
    finally:
        monkeypatch.setattr(db, "close_db", real_close)
        await real_close()


async def test_export_conversation_preserves_shared_database_connection():
    conv = await db.create_conversation("Export shared connection fixture")
    await db.add_message(conv["id"], "user", "Keep shared connection open")
    before = await db.get_db()
    response = await server.api_export_conversation(conv["id"])
    assert response.status_code == 200
    assert await db.get_db() is before
    row = await (await before.execute("SELECT 1")).fetchone()
    assert tuple(row) == (1,)
