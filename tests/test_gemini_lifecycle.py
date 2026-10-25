"""Isolated cancel/pause lifecycle tests for gemini_client (no real agy/Loom)."""
import asyncio
import os
import subprocess
import sys
import time

import pytest

from exo.providers import gemini_client

PARENT = r'''
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; print('gc', flush=True); time.sleep(120)"])
print(child.pid, flush=True)
time.sleep(120)
'''


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


async def _spawn():
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", PARENT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({"start_new_session": True} if sys.platform != "win32" else {}))
    proc._loom_process_group = sys.platform != "win32"
    return proc


async def test_cancel_kills_tree_fast_without_blocking_loop():
    proc = await _spawn()
    gc_pid = int((await proc.stdout.readline()).decode())
    gaps = []

    async def ticker():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now
    t = asyncio.create_task(ticker())
    start = time.monotonic()
    await gemini_client.cancel_gemini(proc)
    elapsed = time.monotonic() - start
    t.cancel()
    assert proc.returncode is not None
    assert elapsed < 4.0
    assert max(gaps) < 0.5, f"event loop blocked {max(gaps):.2f}s"
    await asyncio.sleep(0.3)
    assert not _alive(gc_pid)
    assert gemini_client._is_cancelled(proc)


async def test_cancelled_reader_does_not_wait_on_pipe_holder():
    async def never():
        await asyncio.sleep(60)
    task = asyncio.create_task(never())

    class P:
        returncode = 1
    p = P()
    gemini_client._mark_cancelled(p)
    start = time.monotonic()
    await gemini_client._finish_reader(task, p, timeout=5.0)
    assert time.monotonic() - start < 0.5
    assert task.cancelled()


async def test_uncancelled_reader_is_bounded_by_timeout():
    async def never():
        await asyncio.sleep(60)
    task = asyncio.create_task(never())

    class P:
        returncode = 0
    start = time.monotonic()
    await gemini_client._finish_reader(task, P(), timeout=0.2)
    assert 0.15 < time.monotonic() - start < 1.0
    assert task.cancelled()


async def test_stop_agy_process_already_exited_is_noop():
    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await proc.wait()
    await gemini_client._stop_agy_process(proc, grace=1.0)


async def test_cancel_posix_path_uses_kill(monkeypatch):
    monkeypatch.setattr(gemini_client.sys, "platform", "linux")
    calls = []

    class P:
        returncode = None
        pid = 1

        def kill(self):
            calls.append("kill")
            self.returncode = -9

        async def wait(self):
            return self.returncode
    await gemini_client.cancel_gemini(P())
    assert calls == ["kill"]


@pytest.mark.parametrize("close_stream", [False, True])
async def test_real_stream_stop_propagates_and_cleans_up(monkeypatch, tmp_path, close_stream):
    """Exercise run_gemini itself: cancellation must reach the server finalizer."""
    from unittest.mock import AsyncMock
    from exo.context import context_runtime

    spawn = asyncio.create_subprocess_exec
    launched = []

    async def fake_agy(*args, **kwargs):
        # Real disposable process, actual pipes and adapter parsing/cleanup.
        proc = await spawn(sys.executable, "-c", "import time; time.sleep(60)", **kwargs)
        launched.append(proc)
        return proc

    monkeypatch.setattr(gemini_client.asyncio, "create_subprocess_exec", fake_agy)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "fixture-agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **k: None)
    monkeypatch.setattr(gemini_client, "_get_agy_project_id", lambda *a: None)
    monkeypatch.setattr(context_runtime, "admit_rendered", AsyncMock(return_value="fixture"))
    # Keep the real tree-killer spawn separate from the fake CLI launcher.
    original_kill = gemini_client._kill_process_tree

    async def kill(proc, *a, **k):
        monkeypatch.setattr(gemini_client.asyncio, "create_subprocess_exec", spawn)
        await original_kill(proc, *a, **k)

    monkeypatch.setattr(gemini_client, "_kill_process_tree", kill)
    proc, stream = await gemini_client.run_gemini(
        "fixture", str(tmp_path), conv_id=0, resume_session_id="fixture-session", is_first_turn=False)
    try:
        first = await anext(stream)
        assert first["session_id"] == "fixture-session"
        if close_stream:
            await asyncio.wait_for(stream.aclose(), 4)
        else:
            waiting = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiting, 4)
        assert proc.returncode is not None
        assert gemini_client.active_queue(0) is None
    finally:
        if proc.returncode is None:
            await kill(proc)
        await stream.aclose()


@pytest.mark.parametrize("status,session_id,expected", [
    ("ERROR", "fixture-session", True),
    ("ERROR", "", False),
    ("CANCELLED", "fixture-session", False),
    ("CANCELED", "fixture-session", False),
])
def test_idle_timeout_resume_requires_native_terminal_session(status, session_id, expected):
    import server

    error = "API error: stream idle timeout (5m0s): context deadline exceeded"
    events = gemini_client._agy_step_events({
        "event": "result", "result": {
            "status": status, "conversation_id": session_id, "error": error,
        },
    }, {})
    result = next(event for event in events if event["type"] == "result")
    evidence = server._failed_session_attestation({}, result, session_id, "gemini", error)
    assert evidence["session_recovery"]["can_resume"] is expected
    # Neither a transport failure without a native result nor another
    # session's terminal result establishes a resumable boundary.
    for incomplete in ({"session_id": session_id}, {**result, "session_id": "other-session"}):
        evidence = server._failed_session_attestation({}, incomplete, session_id, "gemini", error)
        assert not evidence["session_recovery"]["can_resume"]


@pytest.mark.parametrize("state_session", ["requested-session", "earlier-init-session"])
def test_idless_result_cannot_confirm_seeded_session_for_resume(state_session):
    import server
    from exo.context.provider_contract import select_resume_session

    error = "API error: stream idle timeout (5m0s): context deadline exceeded"
    result = next(event for event in gemini_client._agy_step_events(
        {"event": "result", "result": {"status": "ERROR", "error": error}},
        {"session_id": state_session}) if event["type"] == "result")
    assert result["session_id"] == state_session  # diagnostic identity survives
    assert result["terminal_confirmed"] is False
    attestation = server._failed_session_attestation({}, result, state_session, "gemini", error)
    decision = select_resume_session([{
        "id": 1, "role": "assistant", "content": "partial output",
        "cc_session_id": state_session, "cc_session_mode": "gemini",
        "turn_lifecycle_state": "partial_failed", "model_attestation": attestation,
    }], "gemini")
    assert decision.session_id is None
    assert decision.reason == "assistant_failed"
