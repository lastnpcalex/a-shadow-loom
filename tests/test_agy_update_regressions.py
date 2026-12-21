
from tests.frontend_source import read_frontend_source
import asyncio
import base64
import json
from pathlib import Path

import pytest

from exo.providers import gemini_client


@pytest.mark.parametrize("index", [0, 1, 2])
def test_agy_step_id_matches_hook_even_with_provider_tool_id(index):
    events = gemini_client._agy_step_events({"event": "step_update", "step_update": {
        "step_index": index, "state": "DONE",
        "tool_info": {"id": "view_file", "name": "view_file", "arguments": {"AbsolutePath": "C:/project/file.py"}},
    }}, {})
    tools = [event for event in events if event["type"] in {"tool_start", "tool_input_delta", "tool_result"}]
    assert [event["type"] for event in tools] == ["tool_start", "tool_input_delta", "tool_result"]
    assert all(event["tool_id"] == str(index) for event in tools)
    assert json.loads(tools[1]["json"]) == {"AbsolutePath": "C:/project/file.py", "file_path": "C:/project/file.py"}


def test_agy_reasoning_uses_shared_text_contract():
    events = gemini_client._agy_step_events({"event": "step_update", "step_update": {"thought": "Reasoning summary"}}, {})
    assert {"type": "thinking_delta", "text": "Reasoning summary"} in events


@pytest.mark.parametrize("path", ["C:/Project/plan.md", "C:/Project/implementation_plan.md", "C:/Project/floorplan.md"])
def test_file_write_is_not_a_plan_approval_request(path):
    events = gemini_client._agy_step_events({"event": "step_update", "step_update": {
        "step_index": 0, "state": "DONE",
        "tool_info": {"name": "write_to_file", "arguments": {"TargetFile": path, "CodeContent": "Plan text"}},
    }}, {})
    assert not any(event["type"] == "plan_ready" for event in events)


def test_plan_notification_does_not_send_a_competing_turn():
    source = read_frontend_source(Path(__file__).parents[1] / 'static/chat.js')
    handler = source.split("case 'plan_ready':", 1)[1].split("case 'permission_request':", 1)[0]
    assert "renderPlanReady(" not in handler
    assert "sendMessage(" not in handler


@pytest.mark.parametrize("slug", ["claude-sonnet-4-6", "claude-opus-4-6-thinking",
                                  "claude-sonnet-4-7", "gpt-oss-120b-high"])
def test_exact_discovered_selector_is_not_rewritten(slug):
    assert gemini_client._loom_model_to_agy("gemini:" + slug, "low") == slug


def test_discovery_validates_rows_and_preserves_cache_on_failure(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    import server

    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path))
    output = "Fetching available models...\nslug name\ngemini-3.8-flash-high\tGemini 3.8 Flash (High)\n"
    output += "gemini-3.8-flash-high\tDuplicate\nclaude-sonnet-4-6 (Claude Sonnet 4.6 (Thinking))\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=output))
    models = gemini_client.discover_agy_models()
    assert len(models) == 2
    assert server.model_discovery.load_local_gemini_models() == models
    cache = gemini_client.agy_models_cache_path()
    assert cache.is_relative_to(tmp_path)
    before = cache.read_bytes()
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout=""))
    assert gemini_client.discover_agy_models() == []
    assert cache.read_bytes() == before


async def test_agy_refresh_needs_no_anthropic_login_and_runs_off_event_loop(client, monkeypatch):
    import threading
    import server

    loop_thread = threading.get_ident()
    models = [{"value": "gemini:gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (High)"}]
    def discover():
        assert threading.get_ident() != loop_thread
        return models
    monkeypatch.setattr(server.model_discovery, "read_oauth_token", lambda: pytest.fail("Unexpected Claude login read"))
    monkeypatch.setattr(server._model_catalog, "groups", [{"group": "Antigravity", "models": []}])
    monkeypatch.setattr(gemini_client, "discover_agy_models", discover)
    response = await client.post('/api/cc-models/refresh?provider=gemini')
    assert response.status_code == 200
    assert server._model_catalog.groups[0]["models"] == models
    monkeypatch.setattr(gemini_client, "discover_agy_models", lambda: [])
    assert (await client.post('/api/cc-models/refresh?provider=gemini')).status_code == 502
    assert server._model_catalog.groups[0]["models"] == models


@pytest.mark.parametrize("tool,key", [("find_by_name", "SearchDirectory"), ("list_dir", "DirectoryPath")])
def test_agy_directory_reads_preserve_permission_boundaries(tmp_path, tool, key):
    from exo.permissions.permission_policy import normalize_permission_request, ActionBoundary, ActionEffect
    import cc_permission_hook

    for path, boundary in [(tmp_path / "inside", ActionBoundary.WORKSPACE),
                           (tmp_path.parent / "outside", ActionBoundary.OUTSIDE_WORKSPACE)]:
        action = normalize_permission_request(
            tool_name=cc_permission_hook.normalize_tool_name(tool),
            tool_input=cc_permission_hook.normalize_tool_args(tool, {key: str(path)}),
            workspace_root=str(tmp_path),
        )
        assert action.effect is ActionEffect.READ
        assert action.boundary is boundary


def test_agy_edit_file_and_modern_capitalized_keys():
    import cc_permission_hook
    from exo.providers import gemini_client

    assert cc_permission_hook.normalize_tool_name("edit_file") == "Edit"
    assert gemini_client.normalize_tool_name("edit_file") == "Edit"

    read_args = cc_permission_hook.normalize_tool_args("read_file", {"Path": '"C:/repo/a.txt"'})
    assert read_args["file_path"] == "C:/repo/a.txt"
    assert read_args["path"] == "C:/repo/a.txt"

    write_args = cc_permission_hook.normalize_tool_args(
        "write_file", {"Path": "C:/repo/b.txt", "Content": '"quoted"'}
    )
    assert write_args["file_path"] == "C:/repo/b.txt"
    assert write_args["content"] == '"quoted"'

    edit_args = cc_permission_hook.normalize_tool_args(
        "edit_file",
        {"Path": "C:/repo/c.py", "Target": '"old"', "Replacement": '"new"'},
    )
    assert edit_args["file_path"] == "C:/repo/c.py"
    # Quotes in Target/Replacement content must never be stripped like legacy paths.
    assert edit_args["old_string"] == '"old"'
    assert edit_args["new_string"] == '"new"'


def test_agy_call_mcp_tool_unwraps_in_hook_and_stream(monkeypatch):
    import io
    import json
    import sys
    import cc_permission_hook
    from exo.providers import gemini_client
    from tests.test_plan_approval_hook import _FakeResponse

    monkeypatch.setenv("LOOM_CONV_ID", "1")
    monkeypatch.setenv("LOOM_PERMISSION_SCOPE", "gen:9")
    for name in ("LOOM_BACKSTAGE_PARENT_ID", "LOOM_NROL_OPERATOR", "LOOM_OPERATOR_MODE", "LOOM_PREPARATION"):
        monkeypatch.delenv(name, raising=False)

    posted = []

    def fake_urlopen(request, **kwargs):
        posted.append((request.full_url, json.loads(request.data.decode("utf-8"))))
        if request.full_url.endswith("/api/cc-permission"):
            return _FakeResponse(json.dumps({"allow": True, "message": "ok"}).encode("utf-8"))
        return _FakeResponse()

    monkeypatch.setattr(cc_permission_hook.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(sys, "argv", ["hook.py", "--event", "PreToolUse"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "toolCall": {
            "id": "call-7",
            "name": "call_mcp_tool",
            "arguments": {
                "ServerName": "loom-agent-control",
                "ToolName": "spawn_agent",
                "Arguments": {"role": "helper"},
            },
        },
    })))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as exc:
        cc_permission_hook.main()
    assert exc.value.code == 0
    assert json.loads(out.getvalue())["decision"] == "allow"

    start_url, start_body = posted[0]
    perm_url, perm_body = posted[1]
    assert start_url.endswith("/api/cc-tool-start")
    assert start_body["tool_name"] == "mcp__loom-agent-control__spawn_agent"
    assert start_body["tool_id"] == "call-7"
    assert start_body["tool_input"] == {"role": "helper"}
    assert perm_url.endswith("/api/cc-permission")
    assert perm_body["source"] == "antigravity"
    assert perm_body["tool_name"] == "mcp__loom-agent-control__spawn_agent"
    assert perm_body["tool_input"] == {"role": "helper"}

    posted.clear()
    monkeypatch.setattr(sys, "argv", ["hook.py", "--event", "PostToolUse"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "tool_name": "call_mcp_tool",
        "stepIndex": 0,
        "arguments": {
            "ServerName": "loom-agent-control",
            "ToolName": "spawn_agent",
            "Arguments": {"role": "helper"},
        },
        "output": "spawned",
    })))
    post_out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", post_out)
    with pytest.raises(SystemExit):
        cc_permission_hook.main()
    res_url, res_body = posted[0]
    assert res_url.endswith("/api/cc-tool-result")
    assert res_body["tool_name"] == "mcp__loom-agent-control__spawn_agent"
    assert res_body["tool_id"] == "0"
    assert res_body["content"] == "spawned"
    assert post_out.getvalue() == "{}"

    events = gemini_client._agy_step_events(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 3,
                "status": "running",
                "toolCall": {
                    "name": "call_mcp_tool",
                    "arguments": {
                        "ServerName": "loom-agent-control",
                        "ToolName": "spawn_agent",
                        "Arguments": {"role": "helper"},
                    },
                },
            },
        },
        {},
    )
    assert events[0]["type"] == "tool_start"
    assert events[0]["name"] == "mcp__loom-agent-control__spawn_agent"
    assert json.loads(events[1]["json"]) == {"role": "helper"}


def test_cc_permission_hook_import_leaves_stdio_untouched():
    import importlib
    import sys

    orig_stdout = sys.stdout
    orig_stderr = sys.stderr
    calls = []

    class _Stream:
        def reconfigure(self, **kwargs):
            calls.append(kwargs)

    sys.stdout = _Stream()
    sys.stderr = _Stream()
    try:
        import cc_permission_hook
        importlib.reload(cc_permission_hook)
        assert calls == []
    finally:
        sys.stdout = orig_stdout
        sys.stderr = orig_stderr


@pytest.mark.asyncio
async def test_cc_hook_active_permission_count_tracks_and_cleans_up(tmp_path, monkeypatch):
    import asyncio
    from dataclasses import replace
    from exo.core import database as db
    from exo.permissions import cc_hook
    import server

    conv = await db.create_conversation("AGY perm tracking", mode="gemini", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    root = await db.add_message(conv["id"], "user", "run bash")
    draft = await db.add_message(conv["id"], "assistant", "running", parent_id=root["id"])
    monkeypatch.setattr(server, "_generation_snapshots", {
        (conv["id"], root["id"], 9901): {"parent_id": root["id"], "draft_msg_id": draft["id"]},
    })
    monkeypatch.setattr(server, "_pending_hook_permissions", {})

    assert not cc_hook.has_active_permission(conv["id"], "gen:9901")
    task = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"],
        "permission_scope": "gen:9901",
        "tool_name": "Bash",
        "tool_input": {"command": "echo hi"},
        "source": "antigravity",
    }))
    try:
        async with asyncio.timeout(2):
            while not server._pending_hook_permissions:
                await asyncio.sleep(0.01)
            assert cc_hook.has_active_permission(conv["id"], "gen:9901") is True
            assert cc_hook.has_active_permission(conv["id"], "gen:9902") is False
            req_id = next(iter(server._pending_hook_permissions))
            assert await server._answer_pending_permission(req_id, {"allow": True}) is True
            res = await task
            assert res.get("allow") is True
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert not cc_hook.has_active_permission(conv["id"], "gen:9901")

    async def broadcast_boom(*_a, **_kw):
        raise RuntimeError("ws failure")

    deps = replace(server._cc_hook_turn_deps(), ws_broadcast_all=broadcast_boom)
    with pytest.raises(RuntimeError, match="ws failure"):
        await cc_hook.run_cc_permission_hook(
            {
                "loom_conv_id": conv["id"],
                "permission_scope": "gen:9901",
                "tool_name": "Bash",
                "tool_input": {"command": "echo boom"},
                "source": "antigravity",
            },
            deps=deps,
        )
    assert not cc_hook.has_active_permission(conv["id"], "gen:9901")
    assert not cc_hook.has_active_permission(conv["id"])


@pytest.mark.asyncio
async def test_hook_item_routes_record_hook_activity(client):
    import asyncio
    from exo.providers import gemini_client

    q = asyncio.Queue()
    key = "888:gen:42"
    gemini_client._active_queues[key] = q
    try:
        resp_start = await client.post(
            "/api/cc-tool-start",
            json={
                "loom_conv_id": 888,
                "permission_scope": "gen:42",
                "tool_name": "Read",
                "tool_id": "t1",
                "tool_input": {"file_path": "a.py"},
            },
        )
        assert resp_start.status_code == 200
        ts1 = gemini_client._last_hook_activity_ts(key, 888, "gen:42")
        assert ts1 > 0.0

        resp_res = await client.post(
            "/api/cc-tool-result",
            json={
                "loom_conv_id": 888,
                "permission_scope": "gen:42",
                "tool_name": "Read",
                "tool_id": "t1",
                "content": "ok",
                "is_error": False,
            },
        )
        assert resp_res.status_code == 200
        ts2 = gemini_client._last_hook_activity_ts(key, 888, "gen:42")
        assert ts2 >= ts1
    finally:
        gemini_client._active_queues.pop(key, None)
        gemini_client._hook_activity_ts.pop(key, None)


@pytest.mark.asyncio
async def test_cc_permission_route_records_hook_activity(client, tmp_path):
    """Auto-allowed /api/cc-permission calls still refresh _hook_activity_ts in ACP mode."""
    import asyncio
    from exo.core import database as db
    from exo.providers import gemini_client

    conv = await db.create_conversation("AGY perm hook activity", mode="gemini", project_dir=str(tmp_path))
    q = asyncio.Queue()
    key = f"{conv['id']}:agent:run-77"
    gemini_client._active_queues[key] = q
    try:
        resp = await client.post(
            "/api/cc-permission",
            json={
                "loom_conv_id": conv["id"],
                "agent_run_id": "run-77",
                "tool_name": "Read",
                "tool_input": {"file_path": str(tmp_path / "readme.md")},
                "source": "antigravity",
            },
        )
        assert resp.status_code == 200
        assert gemini_client._last_hook_activity_ts(key, conv["id"], "agent:run-77") > 0.0
    finally:
        gemini_client._active_queues.pop(key, None)
        gemini_client._hook_activity_ts.pop(key, None)


# --- ACP transport fixtures for AGY-02/05/06/07/08/10 -----------------------
#
# A pipe-level double of `agy acp --stdio`: stdin parses JSON-RPC lines and can
# be made to stall in drain(); stdout/stderr are real StreamReaders with the same
# 16 MiB limit run_gemini passes to create_subprocess_exec. kill()/wait() record
# teardown so tests can assert the owned process was stopped.

_AGY_FAKE_PID = 2_000_000_011  # beyond any live pid/pgid; taskkill and killpg are stubbed or harmless
_AGY_MODEL = "gemini:gemini-3.8-flash-high"
_AGY_HANG_BOUND_S = 8.0   # unit-level stalls
_AGY_TURN_BOUND_S = 12.0  # full run_gemini turns (teardown waits included)
_AGY_TEST_PNG = b"\x89PNG\r\n\x1a\nagy-test-image"


def _agy_result(rid, value):
    return {"jsonrpc": "2.0", "id": rid, "result": value}


class _FakeAgyStdin:
    def __init__(self, proc, *, stall_methods=(), stall_reply_ids=(), stall_all=False):
        self._proc = proc
        self._stall_methods = set(stall_methods)
        self._stall_reply_ids = set(stall_reply_ids)
        self._stall_all = stall_all
        self._buf = bytearray()
        self._closed = False
        self._last_method = None
        self._last_reply_id = None

    def _stalled(self) -> bool:
        return (
            self._stall_all
            or self._last_method in self._stall_methods
            or (self._last_method is None and self._last_reply_id in self._stall_reply_ids)
        )

    def is_closing(self) -> bool:
        return self._closed

    def write(self, data: bytes):
        if self._closed:
            return
        self._buf.extend(data)
        while b"\n" in self._buf:
            idx = self._buf.index(b"\n")
            line = bytes(self._buf[:idx]).strip()
            del self._buf[: idx + 1]
            if not line:
                continue
            msg = json.loads(line.decode("utf-8"))
            self._last_method = msg.get("method")
            self._last_reply_id = msg.get("id") if "method" not in msg else None
            if self._stalled():
                continue  # the pipe accepted the bytes but the peer never reads them
            self._proc._dispatch(msg)

    async def drain(self):
        if self._stalled():
            await asyncio.Event().wait()  # blocked pipe: never released
        await asyncio.sleep(0)

    def close(self):
        if not self._closed:
            self._closed = True
            self._proc._on_stdin_closed()


class _FakeAgyProc:
    def __init__(self, *, stall_methods=(), stall_reply_ids=(), stall_all=False, exit_on_close=True,
                 config_options=None, set_model_result=None, overrides=None,
                 on_response=None, stderr_chunks=()):
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader(limit=16 * 1024 * 1024)
        self.pid = _AGY_FAKE_PID
        self.returncode = None
        self.killed = False
        self.written: list[dict] = []
        self.session_id = "agy-test-session"
        self._config_options = config_options if config_options is not None else [
            {"id": "model", "currentValue": "gemini-3.8-flash-high",
             "options": [{"value": "gemini-3.8-flash-high"}]},
        ]
        self._set_model_result = set_model_result if set_model_result is not None else {}
        self._overrides = overrides or {}
        self._on_response = on_response
        self._exit_on_close = exit_on_close
        self._exited = asyncio.Event()
        self.stdin = _FakeAgyStdin(self, stall_methods=stall_methods,
                                   stall_reply_ids=stall_reply_ids, stall_all=stall_all)
        for chunk in stderr_chunks:
            self.stderr.feed_data(chunk)

    def _emit(self, envelopes):
        for env in envelopes or []:
            self.stdout.feed_data((json.dumps(env) + "\n").encode("utf-8"))

    def _dispatch(self, msg):
        self.written.append(msg)
        if "method" not in msg:
            if self._on_response is not None:
                self._emit(self._on_response(msg))
            return
        handler = self._overrides.get(msg["method"])
        if handler is not None:
            self._emit(handler(msg))
        elif msg.get("id") is not None:
            self._emit([_agy_result(msg["id"], self._default_result(msg["method"]))])

    def _default_result(self, method):
        if method == "initialize":
            return {"protocolVersion": 1, "agentCapabilities": {}}
        if method in ("session/new", "session/resume"):
            return {"sessionId": self.session_id, "configOptions": self._config_options}
        if method == "session/set_model":
            return self._set_model_result
        if method == "session/set_config_option":
            return {"configOptions": self._config_options}
        if method == "session/prompt":
            return {"stopReason": "end_turn"}
        return {}

    def _exit(self, code):
        if self.returncode is None:
            self.returncode = code
        self._exited.set()

    def _on_stdin_closed(self):
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        if self._exit_on_close:
            self._exit(0)

    def kill(self):
        self.killed = True
        self._exit(-9)
        self.stdout.feed_eof()
        self.stderr.feed_eof()

    async def wait(self):
        await self._exited.wait()
        return self.returncode


class _FakeAgyKiller:
    returncode = 0

    async def wait(self):
        return 0


def _patch_agy_turn(monkeypatch, tmp_path, proc):
    from exo.providers import gemini_client

    async def fake_exec(*args, **kwargs):
        if args and args[0] == "taskkill":
            return _FakeAgyKiller()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **kw: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".git").mkdir(exist_ok=True)


async def _start_agy_turn(tmp_path, monkeypatch, proc, **kwargs):
    from exo.providers import gemini_client

    _patch_agy_turn(monkeypatch, tmp_path, proc)
    kwargs.setdefault("prompt", "hello")
    kwargs.setdefault("model", _AGY_MODEL)
    _, stream = await gemini_client.run_gemini(cwd=str(tmp_path), conv_id=4401, **kwargs)
    return stream


async def _collect_turn(stream):
    return [evt async for evt in stream]


async def _settle(awaitable, *, label, timeout):
    """Run awaitable as a task; fail (not hang) if it is still pending after timeout."""
    task = asyncio.ensure_future(awaitable)
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if task not in done:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail(f"{label} still pending after {timeout:g}s: provider hung")
    return task


def _final_result(events):
    results = [evt for evt in events if evt.get("type") == "result"]
    assert results, f"no terminal result event in {[e.get('type') for e in events]}"
    return results[-1]


def _pending_rpc(rid):
    from exo.providers import gemini_client

    rpc = gemini_client._AgyRpcConn(None)
    fut = asyncio.get_running_loop().create_future()
    rpc._pending[rid] = fut
    return rpc, fut


# --- AGY-02: stalled stdin drain must be bounded and tear down ---------------


async def test_agy_rpc_respond_stalled_stdin_drain_fails_within_bound(monkeypatch):
    """Inline permission replies (audit #19) must share the bounded write path."""
    from exo.providers import gemini_client

    monkeypatch.setattr(gemini_client, "_AGY_WRITE_TIMEOUT_S", 0.2, raising=False)
    rpc = gemini_client._AgyRpcConn(_FakeAgyProc(stall_all=True))
    task = await _settle(rpc.respond(7, result={}), label="rpc respond with stalled drain",
                         timeout=_AGY_HANG_BOUND_S)
    assert task.exception() is not None, "stalled reply must raise, not report success"


@pytest.mark.parametrize("stalled_method", ["initialize", "session/prompt"])
async def test_agy_stalled_stdin_write_tears_down_agy_process(tmp_path, monkeypatch, stalled_method):
    from exo.providers import gemini_client

    monkeypatch.setattr(gemini_client, "_AGY_WRITE_TIMEOUT_S", 0.2, raising=False)
    proc = _FakeAgyProc(stall_methods={stalled_method}, exit_on_close=False)
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label=f"write of {stalled_method}",
                         timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert result["is_error"] is True
    assert result.get("terminal_confirmed") is not True
    assert proc.killed is True, "owned agy process must be killed after a stalled write"


# --- AGY-05: response envelopes and stop reasons must be validated -----------


async def test_agy_resolve_response_rejects_envelope_without_result():
    from exo.providers import gemini_client

    rpc, fut = _pending_rpc(1)
    assert rpc.resolve_response({"jsonrpc": "2.0", "id": 1}) is True
    assert fut.done(), "response with no result must settle the pending request"
    assert fut.exception() is not None, "response with no result must not resolve as success"


@pytest.mark.parametrize("payload", ["ok", ["ok"]], ids=["string-result", "list-result"])
async def test_agy_resolve_response_rejects_non_object_result(payload):
    rpc, fut = _pending_rpc(1)
    rpc.resolve_response({"jsonrpc": "2.0", "id": 1, "result": payload})
    assert fut.done()
    assert fut.exception() is not None, "non-object result must not resolve as success"


@pytest.mark.parametrize("bad_id", [True, 1.0, "1", [1], {"id": 1}],
                         ids=["bool", "float", "str", "list", "dict"])
async def test_agy_resolve_response_ignores_non_integer_ids_and_resolves_real_one(bad_id):
    rpc, fut = _pending_rpc(1)
    rpc.resolve_response({"jsonrpc": "2.0", "id": bad_id, "result": {"wrong": True}})
    assert not fut.done(), f"non-integer id {bad_id!r} must not resolve integer request 1"
    rpc.resolve_response({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
    assert fut.done() and fut.result() == {"ok": True}


@pytest.mark.parametrize("prompt_reply,label", [
    (lambda rid: {"jsonrpc": "2.0", "id": rid}, "no-result-key"),
    (lambda rid: _agy_result(rid, {}), "empty-result"),
    (lambda rid: _agy_result(rid, {"stopReason": "bogus"}), "unrecognized-stop-reason"),
], ids=["no-result-key", "empty-result", "unrecognized-stop-reason"])
async def test_agy_prompt_without_valid_stop_reason_is_not_clean_success(tmp_path, monkeypatch,
                                                                        prompt_reply, label):
    proc = _FakeAgyProc(overrides={"session/prompt": lambda msg: [prompt_reply(msg["id"])]})
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label=f"prompt reply {label}",
                         timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert not (result.get("is_error") is False and result.get("terminal_confirmed") is True), (
        f"{label} reached clean success: {result}")


async def test_agy_prompt_with_end_turn_is_confirmed_success(tmp_path, monkeypatch):
    """Positive control: a valid end_turn response still completes cleanly."""
    proc = _FakeAgyProc()
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="end_turn prompt", timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert result["is_error"] is False
    assert result["terminal_confirmed"] is True


# --- AGY-06: post-switch model identity must replace pre-switch config --------


async def test_agy_set_model_identity_replaces_pre_switch_config_model(tmp_path, monkeypatch):
    proc = _FakeAgyProc(
        config_options=[{"id": "model", "currentValue": "gemini-old-model",
                         "options": [{"value": "gemini-old-model"}]}],
        set_model_result={"models": {"currentModelId": "gemini-new-model"}},
    )
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="set_model identity", timeout=_AGY_TURN_BOUND_S)
    events = task.result()
    final_info = [evt for evt in events if evt.get("type") == "session_info"][-1]
    assert final_info["model"] == "gemini-new-model"
    assert final_info["model_confirmed"] is True
    assert final_info["model_attestation"]["effective_model"] == "gemini-new-model"
    assert "gemini-old-model" not in json.dumps(final_info)


# --- AGY-07: malformed permission params must get an RPC reply ----------------


class _RecordingRpc:
    def __init__(self):
        self.responses: list[dict] = []

    async def respond(self, req_id, result=None, error=None):
        self.responses.append({"id": req_id, "result": result, "error": error})


@pytest.mark.parametrize("params", [["bad"], "bad"], ids=["list", "string"])
async def test_agy_permission_with_non_object_params_gets_rpc_reply(tmp_path, params):
    from exo.providers import gemini_client

    rpc = _RecordingRpc()
    task = await _settle(gemini_client._bridge_acp_permission(
        rpc, 7, params, conv_id=4401, server_port=1, cwd=str(tmp_path)),
        label="permission bridge with malformed params", timeout=_AGY_HANG_BOUND_S)
    task.result()  # must not raise out of the bridge
    assert len(rpc.responses) == 1, rpc.responses
    reply = rpc.responses[0]
    assert reply["id"] == 7
    cancelled = ((reply["result"] or {}).get("outcome") or {}).get("outcome") == "cancelled"
    rejected = (reply["error"] or {}).get("code") == -32602
    assert cancelled or rejected, reply


async def test_agy_malformed_permission_request_does_not_hang_prompt(tmp_path, monkeypatch):
    prompt_ids: dict[str, int] = {}

    def on_prompt(msg):
        prompt_ids["prompt"] = msg["id"]
        return [{"jsonrpc": "2.0", "id": 900, "method": "session/request_permission", "params": "bad"}]

    def on_response(msg):
        if msg.get("id") == 900:
            return [_agy_result(prompt_ids["prompt"], {"stopReason": "end_turn"})]
        return []

    proc = _FakeAgyProc(overrides={"session/prompt": on_prompt}, on_response=on_response)
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="turn with malformed permission request",
                         timeout=_AGY_TURN_BOUND_S)
    replies = [m for m in proc.written if m.get("id") == 900 and "method" not in m]
    assert len(replies) == 1, "malformed permission request must be answered on RPC"
    reply = replies[0]
    cancelled = ((reply.get("result") or {}).get("outcome") or {}).get("outcome") == "cancelled"
    rejected = (reply.get("error") or {}).get("code") == -32602
    assert cancelled or rejected, reply
    assert _final_result(task.result())


async def test_agy_stalled_malformed_permission_reply_tears_down_process(tmp_path, monkeypatch):
    """Audit #25: stalling stdin.drain on a malformed permission reply triggers bounded teardown."""
    from exo.providers import gemini_client

    monkeypatch.setattr(gemini_client, "_AGY_WRITE_TIMEOUT_S", 0.2, raising=False)
    proc = _FakeAgyProc(
        stall_reply_ids={900},
        exit_on_close=False,
        overrides={
            "session/prompt": lambda _msg: [
                {"jsonrpc": "2.0", "id": 900, "method": "session/request_permission", "params": "bad"},
            ],
        },
    )
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="stalled malformed permission reply",
                         timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert result["is_error"] is True
    assert result.get("terminal_confirmed") is not True
    assert proc.killed is True


# --- AGY-08: an oversized stderr line must not end stderr draining -----------


_AGY_OVERSIZED_STDERR = [b"x" * (17 * 1024 * 1024), b"\n", b"agy-diagnostic-after-oversize\n"]


async def test_agy_oversized_stderr_line_does_not_block_stdout_completion(tmp_path, monkeypatch):
    proc = _FakeAgyProc(stderr_chunks=_AGY_OVERSIZED_STDERR)
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="turn with oversized stderr line",
                         timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert result["is_error"] is False
    assert result["terminal_confirmed"] is True


async def test_agy_oversized_stderr_line_keeps_later_diagnostics(tmp_path, monkeypatch):
    """Stderr after an oversized line must still reach the user-visible failure text."""
    def stdout_closes_after_handshake(msg):
        proc.stdout.feed_eof()  # agy dies mid-turn: stdout ends with no prompt result
        proc._exit(1)
        return []

    proc = _FakeAgyProc(stderr_chunks=_AGY_OVERSIZED_STDERR,
                        overrides={"session/prompt": stdout_closes_after_handshake})
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="turn whose agy exits after oversized stderr",
                         timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert result["is_error"] is True
    assert "agy-diagnostic-after-oversize" in (result.get("error") or ""), result.get("error")


# --- AGY-10: each image is read and encoded once; bad images warn -------------


def test_agy_prompt_blocks_skip_missing_and_unreadable_images(tmp_path, monkeypatch):
    from exo.providers import gemini_client

    assert gemini_client._agy_prompt_blocks("hi", [tmp_path / "none.png"]) == [{"type": "text", "text": "hi"}]

    unreadable = tmp_path / "locked.png"
    unreadable.write_bytes(_AGY_TEST_PNG)

    def deny(self):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", deny)
    assert gemini_client._agy_prompt_blocks("hi", [unreadable]) == [{"type": "text", "text": "hi"}]


async def test_agy_image_attachment_is_read_once_and_missing_image_warns(tmp_path, monkeypatch):
    image = tmp_path / "shot.png"
    image.write_bytes(_AGY_TEST_PNG)
    missing = tmp_path / "gone.png"
    reads: list[str] = []
    original_read_bytes = Path.read_bytes

    def counting_read_bytes(self):
        if self.name == image.name:
            reads.append(self.name)
        return original_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    proc = _FakeAgyProc()
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc, image_paths=[image, missing])
    task = await _settle(_collect_turn(stream), label="turn with image attachments",
                         timeout=_AGY_TURN_BOUND_S)
    events = task.result()

    assert len(reads) == 1, f"valid image was read {len(reads)} times"
    prompt_req = [m for m in proc.written if m.get("method") == "session/prompt"][-1]
    images = [block for block in prompt_req["params"]["prompt"] if block.get("type") == "image"]
    assert len(images) == 1
    assert base64.b64decode(images[0]["data"]) == _AGY_TEST_PNG
    warnings = [evt.get("text", "") for evt in events
                if evt.get("type") == "status" and "Skipped" in evt.get("text", "")]
    assert any("gone.png" in text for text in warnings), warnings
    assert _final_result(events)["is_error"] is False


async def test_agy_stdout_eof_waits_for_late_stderr_and_exit_code(tmp_path, monkeypatch):
    """Stdout EOF before late stderr/exit must surface both exit code and stderr detail."""
    def close_stdout_before_stderr(msg):
        proc.stdout.feed_eof()
        loop = asyncio.get_running_loop()
        def _finish():
            proc.stderr.feed_data(b"late agy crash detail\n")
            proc.stderr.feed_eof()
            proc._exit(2)
        loop.call_later(0.05, _finish)
        return []

    proc = _FakeAgyProc(exit_on_close=False, overrides={"session/prompt": close_stdout_before_stderr})
    # Closing stdin must not immediately EOF stderr before the delayed crash write fires.
    proc._on_stdin_closed = lambda: proc.stdout.feed_eof()
    stream = await _start_agy_turn(tmp_path, monkeypatch, proc)
    task = await _settle(_collect_turn(stream), label="stdout EOF before late stderr",
                         timeout=_AGY_TURN_BOUND_S)
    result = _final_result(task.result())
    assert result["is_error"] is True
    assert "exited with code 2" in (result.get("error") or "")
    assert "late agy crash detail" in (result.get("error") or "")


async def test_cancel_gemini_kills_process_tree_when_cancelled_mid_write():
    """Cancelling cancel_gemini during session/cancel RPC write must still kill proc."""
    from exo.providers import gemini_client

    class _BlockingRpc:
        async def _write(self, _msg):
            await asyncio.sleep(5.0)

    proc = _FakeAgyProc()
    proc._loom_acp_session_id = "sid-cancel-race"
    proc._loom_acp_rpc = _BlockingRpc()

    cancel_task = asyncio.create_task(gemini_client.cancel_gemini(proc))
    await asyncio.sleep(0.02)
    cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task
    assert proc.killed is True
    assert proc.returncode == -9


@pytest.mark.parametrize(
    "manage_status, expect_interrupted",
    [
        (None, True),
        ("RUNNING", True),
        ("DONE", False),
        ("KILLED", False),
    ],
    ids=["unchecked", "still-running", "done", "killed"],
)
async def test_agy_turn_boundary_tracks_unresolved_background_tasks_vs_manage_task(
    tmp_path, monkeypatch, manage_status, expect_interrupted
):
    from exo.providers import gemini_client

    prompt_ids: dict[str, int] = {}

    def on_prompt(msg):
        prompt_ids["prompt"] = msg["id"]
        session_sid = msg["params"]["sessionId"]
        envelopes = [
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_sid,
                    "update": {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "cmd-bg-1",
                        "name": "run_command",
                        "rawInput": {"CommandLine": "pytest -q tests/slow.py", "WaitMsBeforeAsync": 10000},
                        "status": "in_progress",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_sid,
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "cmd-bg-1",
                        "status": "completed",
                        "content": [{
                            "type": "content",
                            "content": {
                                "type": "text",
                                "text": "Tool is running as a background task with task id: conv/task-7",
                            },
                        }],
                    },
                },
            },
        ]
        if manage_status is not None:
            action = "kill" if manage_status == "KILLED" else "status"
            envelopes.extend([
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": session_sid,
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "mgr-1",
                            "name": "manage_task",
                            "rawInput": {"Action": action, "TaskId": "conv/task-7"},
                            "status": "in_progress",
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": session_sid,
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "mgr-1",
                            "status": "completed",
                            "content": [{
                                "type": "content",
                                "content": {
                                    "type": "text",
                                    "text": f"Task: conv/task-7\nStatus: {manage_status}\n",
                                },
                            }],
                        },
                    },
                },
            ])
        envelopes.append(_agy_result(msg["id"], {"stopReason": "end_turn"}))
        return envelopes

    proc = _FakeAgyProc(overrides={"session/prompt": on_prompt})
    _patch_agy_turn(monkeypatch, tmp_path, proc)
    real_proc, stream = await gemini_client.run_gemini(
        prompt="run slow check", cwd=str(tmp_path), conv_id=4409, model=_AGY_MODEL,
    )
    task = await _settle(_collect_turn(stream), label="background task boundary", timeout=_AGY_TURN_BOUND_S)
    events = task.result()
    assert _final_result(events)["is_error"] is False
    report = getattr(real_proc, "_loom_turn_boundary", None)
    assert isinstance(report, dict)
    assert report["interrupted_background_work"] is expect_interrupted
    if expect_interrupted:
        assert report["verified"] is True
        assert report["killed_tasks"] == [{
            "kind": "background_task",
            "id": "conv/task-7",
            "command": "pytest -q tests/slow.py",
        }]
    else:
        assert report["killed_tasks"] == []
