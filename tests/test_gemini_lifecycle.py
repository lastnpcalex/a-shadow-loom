"""Isolated cancel/pause lifecycle tests for gemini_client (no real agy/Loom)."""
import asyncio
import os
import signal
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
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:  # ERROR_INVALID_PARAMETER: no process for this PID
                return False
            raise ctypes.WinError(error)
        try:
            status = kernel.WaitForSingleObject(handle, 0)
            if status == 0xFFFFFFFF:  # WAIT_FAILED
                raise ctypes.WinError(ctypes.get_last_error())
            return status == 258  # WAIT_TIMEOUT: process has not exited
        finally:
            kernel.CloseHandle(handle)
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


PIPE_HOLDER = r'''
import json, os, sys, time
print(json.dumps({
    "jsonrpc": "2.0",
    "method": "session/update",
    "params": {
        "sessionId": sys.argv[1],
        "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": str(os.getpid())},
        },
    },
}), flush=True)
time.sleep(120)
'''

# The leader exits without a prompt response as soon as it has spawned the grandchild.
LEADER_THEN_EXIT = r'''
import json, subprocess, sys
for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "session/prompt":
        subprocess.Popen(
            [sys.executable, "-c", sys.argv[1], request["params"]["sessionId"]],
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        break
    print(json.dumps({
        "jsonrpc": "2.0", "id": request["id"], "result": {"sessionId": "fixture-agy"},
    }), flush=True)
'''


def _force_kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
    except ProcessLookupError:
        pass


def _grandchild_alive(pid: int) -> bool:
    if sys.platform == "win32":
        return _alive(pid)
    # After reparenting, a killed grandchild may be a zombie until PID 1 reaps it.
    import subprocess

    status = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                            capture_output=True, text=True).stdout.strip()
    return bool(status and not status.startswith("Z"))


@pytest.mark.parametrize("teardown", [
    pytest.param(gemini_client._kill_process_tree, id="kill_process_tree"),
    pytest.param(gemini_client._stop_agy_process, id="stop_agy_process"),
    pytest.param(gemini_client.cancel_gemini, id="cancel_gemini"),
])
async def test_teardown_after_leader_exit_kills_pipe_holding_grandchild(teardown, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from exo.context import context_runtime

    spawn = asyncio.create_subprocess_exec

    async def fake_agy(executable, *args, **kwargs):
        if executable == "fixture-agy":
            # Preserve the provider's real subprocess flags and Windows job setup.
            return await spawn(sys.executable, "-c", LEADER_THEN_EXIT, PIPE_HOLDER, **kwargs)
        return await spawn(executable, *args, **kwargs)

    monkeypatch.setattr(gemini_client.asyncio, "create_subprocess_exec", fake_agy)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "fixture-agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **k: None)
    monkeypatch.setattr(gemini_client, "_get_agy_project_id", lambda *a: None)
    monkeypatch.setattr(gemini_client, "_agy_home", lambda: tmp_path)
    monkeypatch.setattr(context_runtime, "admit_rendered", AsyncMock(return_value="fixture"))
    proc, stream = await gemini_client.run_gemini("fixture", str(tmp_path))
    gc_pid = None
    try:
        async with asyncio.timeout(15):
            async for event in stream:
                if event["type"] == "text_delta":
                    gc_pid = int(event["text"])
                    break
            while proc.returncode is None:
                await asyncio.sleep(0.01)
        assert gc_pid is not None, "fixture did not report the grandchild PID"
        assert proc.returncode == 0
        assert _grandchild_alive(gc_pid), "fixture grandchild must outlive its leader"
        assert not proc.stdout.at_eof() and not proc.stderr.at_eof()
        await asyncio.wait_for(teardown(proc), 20)
        deadline = time.monotonic() + 3.0
        while _grandchild_alive(gc_pid) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert not _grandchild_alive(gc_pid), (
            "pipe-holding grandchild survived teardown after its leader exited")
    finally:
        if gc_pid is not None and _grandchild_alive(gc_pid):
            _force_kill(gc_pid)
            async with asyncio.timeout(5):
                while not (proc.stdout.at_eof() and proc.stderr.at_eof()):
                    await asyncio.sleep(0.01)
        await stream.aclose()


_ACP_BOUNDARY_LEADER = r'''
import json, subprocess, sys

mode = sys.argv[1]
mcp_script = sys.argv[2]

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    rid = req.get("id")
    method = req.get("method")
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method in ("session/new", "session/resume"):
        result = {
            "sessionId": "acp-job-boundary",
            "configOptions": [
                {"id": "model", "currentValue": "gemini-3.8-flash-high", "options": [{"value": "gemini-3.8-flash-high"}]},
            ],
        }
    elif method == "session/prompt":
        sid = req["params"]["sessionId"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if mode == "clean":
            child = subprocess.Popen(
                [sys.executable, "-c", "pass"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            child.wait(timeout=5)
        elif mode == "leaked":
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(120)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            print(json.dumps({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"PID:{child.pid}"}},
                },
            }), flush=True)
        elif mode == "mcp":
            child = subprocess.Popen(
                [sys.executable, mcp_script],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            print(json.dumps({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"PID:{child.pid}"}},
                },
            }), flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}}), flush=True)
        continue
    else:
        result = {}
    if rid is not None:
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
'''


@pytest.mark.parametrize("mode", ["clean", "leaked", "mcp"])
async def test_real_acp_process_tree_turn_boundary_detection(mode, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from exo.context import context_runtime

    spawn = asyncio.create_subprocess_exec
    fake_mcp_script = tmp_path / "custom_acp_mcp.py"
    fake_mcp_script.write_text("import time\ntime.sleep(120)\n", encoding="utf-8")

    async def fake_agy(executable, *args, **kwargs):
        if executable == "fixture-agy":
            return await spawn(
                sys.executable, "-c", _ACP_BOUNDARY_LEADER, mode, str(fake_mcp_script), **kwargs
            )
        return await spawn(executable, *args, **kwargs)

    monkeypatch.setattr(gemini_client.asyncio, "create_subprocess_exec", fake_agy)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "fixture-agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **k: None)
    monkeypatch.setattr(gemini_client, "_get_agy_project_id", lambda *a: None)
    monkeypatch.setattr(gemini_client, "_agy_home", lambda: tmp_path)
    monkeypatch.setattr(context_runtime, "admit_rendered", AsyncMock(return_value="fixture"))
    monkeypatch.setattr(
        gemini_client,
        "_agy_acp_mcp_servers",
        lambda *a, **k: [{"name": "test-mcp", "command": sys.executable, "args": [str(fake_mcp_script)], "env": []}],
    )
    (tmp_path / ".git").mkdir(exist_ok=True)

    proc, stream = await gemini_client.run_gemini("fixture", str(tmp_path), conv_id=4410)
    child_pid = None
    events = []
    try:
        async with asyncio.timeout(15):
            async for event in stream:
                events.append(event)
                if event.get("type") == "text_delta" and event["text"].startswith("PID:"):
                    child_pid = int(event["text"].split(":", 1)[1])
    finally:
        await stream.aclose()
        if child_pid is not None:
            deadline = time.monotonic() + 3.0
            while _grandchild_alive(child_pid) and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if _grandchild_alive(child_pid):
                _force_kill(child_pid)

    result = next(e for e in events if e.get("type") == "result")
    assert result["is_error"] is False
    report = getattr(proc, "_loom_turn_boundary", None)
    assert isinstance(report, dict)
    assert report["verified"] is True, report
    if mode == "leaked":
        assert child_pid is not None
        assert report["interrupted_background_work"] is True
        assert any(item.get("kind") == "process" and item.get("pid") == child_pid for item in report["killed_tasks"])
        assert not _grandchild_alive(child_pid)
    else:
        assert report["interrupted_background_work"] is False
        assert report["killed_tasks"] == []
        if child_pid is not None:
            assert not _grandchild_alive(child_pid)
