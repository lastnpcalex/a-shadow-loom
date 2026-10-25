"""Agent run status transitions and process identity (LOOM_INVARIANTS_SPEC Part E)."""

import asyncio
import time

import pytest

from exo.runtime import agent_supervisor
from exo.core import database as db
from exo.runtime.agent_supervisor import AgentSupervisor


async def _run(run_id="r1", **fields):
    conv = await db.create_conversation("Transitions", mode="local")
    run = await db.create_agent_run(run_id, conv["id"], "task", requested_harness="local")
    if fields:
        run = await db.update_agent_run(run_id, **fields)
    return run


async def test_claim_succeeds_once_and_only_from_queued(tmp_database):
    await _run()
    assert await db.claim_agent_run_for_launch("r1") is True
    assert (await db.get_agent_run("r1"))["status"] == "launching"
    assert await db.claim_agent_run_for_launch("r1") is False
    assert await db.claim_agent_run_for_launch("missing") is False


@pytest.mark.parametrize("status", ["running", "paused", "completed", "failed", "cancelled"])
async def test_claim_refuses_non_queued(tmp_database, status):
    await _run(status=status)
    assert await db.claim_agent_run_for_launch("r1") is False
    assert (await db.get_agent_run("r1"))["status"] == status


async def test_cancelled_run_cannot_be_claimed_or_started(tmp_database):
    await _run()
    await db.request_agent_cancel("r1")
    await db.update_agent_run("r1", status="cancelled", completed_at=time.time())
    assert await db.claim_agent_run_for_launch("r1") is False
    # Even a still-queued row with the cancel flag set is not launchable.
    conv = await db.create_conversation("Flag", mode="local")
    await db.create_agent_run("r2", conv["id"], "task")
    await db.update_agent_run("r2", cancel_requested=1)
    assert await db.claim_agent_run_for_launch("r2") is False
    assert await db.mark_agent_run_running("r1", time.time()) is False


async def test_running_transition_requires_launching(tmp_database):
    await _run()
    assert await db.mark_agent_run_running("r1", time.time()) is False  # still queued
    assert await db.claim_agent_run_for_launch("r1")
    assert await db.mark_agent_run_running("r1", 123.0) is True
    run = await db.get_agent_run("r1")
    assert run["status"] == "running" and run["started_at"] == 123.0


@pytest.mark.parametrize("terminal", ["cancelled", "completed", "failed"])
@pytest.mark.parametrize("target", ["queued", "launching", "running", "cancel_requested"])
async def test_terminal_to_active_is_refused(tmp_database, terminal, target):
    await _run(status=terminal, completed_at=1.0)
    run = await db.update_agent_run("r1", status=target, cancel_requested=1)
    assert run["status"] == terminal
    assert run["cancel_requested"] == 0
    assert (await db.request_agent_cancel("r1"))["status"] == terminal


async def test_terminal_to_terminal_and_non_status_updates_still_work(tmp_database):
    await _run(status="failed")
    assert (await db.update_agent_run("r1", error="late detail"))["error"] == "late detail"
    assert (await db.update_agent_run("r1", status="cancelled"))["status"] == "cancelled"


async def test_active_transitions_keep_working(tmp_database):
    await _run()
    for status in ("launching", "running", "cancel_requested", "cancelled"):
        assert (await db.update_agent_run("r1", status=status))["status"] == status


@pytest.mark.parametrize("status", ["paused", "failed"])
async def test_resume_moves_stopped_run_to_queued(tmp_database, status):
    await _run(status=status)
    assert (await db.request_agent_resume("r1"))["status"] == "queued"
    assert await db.claim_agent_run_for_launch("r1") is True


async def test_resume_refuses_cancelled_run(tmp_database):
    await _run(status="cancelled", cancel_requested=1)
    with pytest.raises(ValueError):
        await db.request_agent_resume("r1")


async def test_cancel_during_dispatch_is_not_overwritten(tmp_database):
    """cancel() lands after the dispatcher read the queued row but before the claim."""
    conv = await db.create_conversation("Race", mode="local")
    launched = []

    async def launcher(run, emit):
        launched.append(run["run_id"])
        return {"text": "should not run"}

    supervisor = AgentSupervisor(launcher=launcher)
    original = db.claim_agent_run_for_launch

    async def cancel_then_claim(run_id):
        await supervisor.cancel(run_id)
        return await original(run_id)

    db.claim_agent_run_for_launch, saved = cancel_then_claim, original
    try:
        await supervisor.start()
        run = await supervisor.spawn(conv["id"], "doomed", harness="local", project_dir="C:/fixture")
        for _ in range(100):
            current = await db.get_agent_run(run["run_id"])
            if current["status"] == "cancelled":
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)
    finally:
        db.claim_agent_run_for_launch = saved
        await supervisor.stop()
    current = await db.get_agent_run(run["run_id"])
    assert current["status"] == "cancelled"
    assert launched == []


async def test_record_process_stores_create_time(tmp_database, monkeypatch):
    import psutil

    class FakeProcess:
        def __init__(self, pid):
            assert pid == 4242

        def create_time(self):
            return 1700000000.5

    monkeypatch.setattr(psutil, "Process", FakeProcess)
    await _run(status="running")
    run = await db.record_agent_run_process("r1", 4242)
    assert run["pid"] == 4242 and run["pid_create_time"] == 1700000000.5
    assert (await db.update_agent_run("r1", pid=None))["pid_create_time"] is None


def _fake_psutil(monkeypatch, *, create_time, name="python.exe", cmdline=("python",), alive=True):
    class FakeProcess:
        def __init__(self, pid):
            pass

        def create_time(self):
            return create_time

        def name(self):
            return name

        def cmdline(self):
            return list(cmdline)

    monkeypatch.setattr(agent_supervisor.psutil, "pid_exists", lambda pid: alive)
    monkeypatch.setattr(agent_supervisor.psutil, "Process", FakeProcess)


async def _start_with_stored_process(monkeypatch, *, stored, **fake):
    await _run(status="running", pid=4242, pid_create_time=stored)
    _fake_psutil(monkeypatch, **fake)
    supervisor = AgentSupervisor()
    await supervisor.start()
    await supervisor.stop()
    return await db.get_agent_run("r1")


async def test_start_releases_run_when_pid_was_reused(tmp_database, monkeypatch):
    run = await _start_with_stored_process(monkeypatch, stored=1000.0, create_time=5000.0)
    assert run["status"] == "paused"
    assert run["pid"] is None and run["pid_create_time"] is None


async def test_start_retains_scope_when_create_time_matches(tmp_database, monkeypatch):
    run = await _start_with_stored_process(monkeypatch, stored=1000.0, create_time=1000.5)
    assert run["status"] == "cancel_requested"
    assert run["pid"] == 4242


async def test_start_cancels_reused_pid_when_cancel_was_requested(tmp_database, monkeypatch):
    await _run(status="cancel_requested", cancel_requested=1, pid=4242, pid_create_time=1000.0)
    _fake_psutil(monkeypatch, create_time=9999.0)
    supervisor = AgentSupervisor()
    await supervisor.start()
    await supervisor.stop()
    assert (await db.get_agent_run("r1"))["status"] == "cancelled"


async def test_start_legacy_row_requires_provider_executable(tmp_database, monkeypatch):
    run = await _start_with_stored_process(
        monkeypatch, stored=None, create_time=1.0, name="notepad.exe", cmdline=("notepad.exe", "a.txt"))
    assert run["status"] == "paused" and run["pid"] is None


@pytest.mark.parametrize("name,cmdline", [
    ("claude.exe", ("claude.exe", "-p")),
    ("node.exe", ("node.exe", "cli.js")),
    ("python.exe", ("python.exe", "C:\\tools\\codex.cmd")),
])
async def test_start_legacy_row_with_provider_executable_stays_reserved(tmp_database, monkeypatch, name, cmdline):
    run = await _start_with_stored_process(
        monkeypatch, stored=None, create_time=1.0, name=name, cmdline=cmdline)
    assert run["status"] == "cancel_requested" and run["pid"] == 4242


async def test_start_dead_pid_is_released(tmp_database, monkeypatch):
    run = await _start_with_stored_process(monkeypatch, stored=1000.0, create_time=1000.0, alive=False)
    assert run["status"] == "paused" and run["pid"] is None
