"""Reservation, disclosure, transport and scheduler negative controls."""
import asyncio
import json
from pathlib import Path

import pytest
from exo.core import database as db
from exo.runtime import agent_access as access
from exo.runtime.agent_supervisor import AgentSupervisor


def run(root, reads=(), writes=(), sensitive=False):
    return {"project_dir": str(root), "access": access.validate(root, {
        "read": list(reads), "write": list(writes), "sensitive": sensitive})}


def test_deck_conflicts_and_reader_writer_boundary(tmp_path):
    a = run(tmp_path, writes=["a.pptx"])
    b = run(tmp_path, writes=["b.pptx"])
    reader = run(tmp_path, reads=["a.pptx"])
    assert not access.conflicts(a, b)
    assert access.conflicts(a, reader)
    assert not access.conflicts(reader, reader)
    assert access.conflicts(a, run(tmp_path, writes=["."]))
    assert not access.conflicts(a, run(tmp_path / "other", writes=["a.pptx"]))
    assert access.conflicts(a, {"project_dir": str(tmp_path), "path_scope": []})


def test_nesting_and_invalid_scopes(tmp_path):
    parent = run(tmp_path, reads=["inputs"], writes=["output"], sensitive=True)
    assert access.narrows(parent, run(tmp_path, reads=["inputs/a"], writes=["output/a"], sensitive=True))
    assert not access.narrows(parent, run(tmp_path, writes=["inputs/a"], sensitive=True))
    assert not access.narrows(parent, run(tmp_path, writes=["output/a"]))
    for invalid in ({"write": ["../escape"]}, {"read": "x"}, {"sensitive": "false"}, {"typo": []}):
        with pytest.raises(ValueError):
            access.validate(tmp_path, invalid)


def test_sensitive_projection_is_allowlisted_and_release_only(tmp_path):
    private = {**run(tmp_path, sensitive=True), "run_id": "x", "status": "completed",
               "task": "secret task", "result": {"text": "secret text", "artifacts": ["secret path"]},
               "error": "secret error", "future_field": "secret"}
    assert "secret" not in json.dumps(access.public_run(private))
    human = access.public_run(private, human=True)
    assert all(human[key] == value for key, value in private.items())
    assert human["human_review_available"] and human["release_allowed"]
    private["released_result"] = "approved summary"
    assert access.public_run(private)["result"] == {"text": "approved summary"}
    assert "secret" not in json.dumps(access.public_run(private))


@pytest.mark.parametrize('status', ['verified', 'mismatch'])
async def test_sensitive_runtime_identity_is_visible_without_private_content(tmp_database, tmp_path, monkeypatch, status):
    import server
    from exo.context import child_context
    from unittest.mock import AsyncMock
    conv = await db.create_conversation('Identity', mode='local', project_dir=str(tmp_path))
    child = await db.create_agent_run('private-identity', conv['id'], 'secret task',
        project_dir=str(tmp_path), model_profile='local', requested_model='requested-model',
        access={'read': ['.'], 'write': ['scratch'], 'sensitive': True})
    # A fresh launch must not retain evidence from an earlier process.
    await db.update_agent_run(child['run_id'], model_attestation={'status': 'verified', 'effective_model': 'old-model'})
    async def launch(prompt, cwd, **kwargs):
        launching = await server.api_get_agent_run(child['run_id'])
        assert launching['effective_harness'] == 'local'
        assert launching['model_attestation']['status'] == 'configured'
        assert launching['model_attestation']['effective_model'] is None
        async def events():
            yield {'type': 'session_info', 'model': 'runtime-model', 'model_attestation': {
                'status': status, 'harness': 'Claude Code', 'launch_model': 'launch-model',
                'effective_model': 'runtime-model', 'model_provider': 'llama-server',
                'source': 'anthropic_compatible_message_start', 'verification_level': 'provider_response',
                'session_id': 'secret-session', 'cwd': 'secret-path', 'diagnostic': 'secret',
            }}
            yield {'type': 'session_info', 'model': 'launch-hint', 'model_attestation': {
                'status': 'configured', 'launch_model': 'launch-hint', 'verification_level': 'launch_config',
            }}
            yield {'type': 'result', 'model': 'launch-hint', 'text': 'secret result'}
        return None, events()
    monkeypatch.setattr(server.claude_client, 'run_claude', launch)
    monkeypatch.setattr(child_context, 'prepare', AsyncMock(side_effect=lambda row, prompt, **kw: prompt))
    await server._launch_agent_run(child, AsyncMock())
    for projected in (await server.api_get_agent_run(child['run_id']),
                      (await server.api_list_agent_runs(conv['id']))[0]):
        assert projected['effective_harness'] == 'local'
        assert projected['effective_model'] == 'runtime-model'
        assert projected['requested_model'] == 'requested-model'
        assert projected['model_attestation']['harness'] == 'Claude Code'
        assert projected['model_attestation']['status'] == status
        assert projected['model_attestation']['verification_level'] == 'provider_response'
        assert projected['result'] is None and 'secret' not in json.dumps(projected)
    stored = await db.get_agent_run(child['run_id'])
    assert isinstance(stored['model_attestation'], dict)


async def test_relaunch_clears_old_identity_before_worker_preparation(tmp_database, tmp_path):
    conv = await db.create_conversation('Relaunch identity', mode='local')
    child = await db.create_agent_run('relaunch-identity', conv['id'], 'Inspect input', project_dir=str(tmp_path),
                                    access={'read': ['.'], 'write': [], 'sensitive': True})
    await db.update_agent_run(child['run_id'], effective_harness='local', effective_model='old-model',
                              model_attestation={'status': 'verified', 'effective_model': 'old-model'})
    async def launch(row, emit):
        preparing = access.public_run(await db.get_agent_run(row['run_id']))
        assert preparing['status'] == 'running'
        assert preparing['model_attestation'] is None
        assert preparing['effective_model'] is None
        return {'text': 'done'}
    await AgentSupervisor(launcher=launch)._run_one(child)
    assert (await db.get_agent_run(child['run_id']))['status'] == 'completed'


def test_structured_tools_fail_closed(tmp_path):
    reader = run(tmp_path, reads=["input"])
    assert not access.tool_error(reader, "Read", {"file_path": "input/a"}, "read")
    assert access.tool_error(reader, "Write", {"file_path": "input/a"}, "workspace_write")
    assert access.tool_error(reader, "Bash", {"command": "anything"}, "execute")
    writer = run(tmp_path, writes=["out"])
    assert not access.tool_error(writer, "Write", {"file_path": "out/a"}, "workspace_write")
    assert access.tool_error(writer, "Write", {"file_path": "elsewhere"}, "workspace_write")
    assert access.tool_error(writer, "Write", {"file_path": "../outside"}, "workspace_write")
    private = run(tmp_path, writes=["out"], sensitive=True)
    assert not access.tool_error(private, "Bash", {}, "execute")
    assert not access.tool_error(private, "WebFetch", {}, "network")
    assert not access.tool_error(private, "ReviewedDownloader", {}, "external_mutation")
    assert not access.tool_error(private, "UnclassifiedTool", {}, "unknown")
    assert access.tool_error(private, "Write", {"file_path": "elsewhere"}, "workspace_write")


@pytest.mark.parametrize('sensitive', [False, True])
def test_glob_checks_literal_directory_prefix(tmp_path, sensitive):
    child = run(tmp_path, reads=['canvas-lms/.local/grants'], sensitive=sensitive)
    for args in (
        {'pattern': 'canvas-lms/.local/grants/*.json'},
        {'path': '.', 'pattern': 'canvas-lms/.local/grants/**/*.json'},
        {'path': 'canvas-lms/.local', 'pattern': 'grants/*.json'},
        {'path': 'canvas-lms/.local/grants', 'pattern': '*.json'},
        {'cwd': 'canvas-lms', 'pattern': '.local/grants/*.json'},
    ):
        assert not access.tool_error(child, 'Glob', args, 'read'), args
    for args in (
        {'pattern': '**/*.json'}, {'pattern': 'canvas-lms/.local/other/*.json'},
        {'pattern': '../outside/*.json'}, {'pattern': 'canvas-lms/.local/grants/*/../../other/*'},
        {'pattern': 'canvas-lms/.local/grants/{..,safe}/other/*'},
        {'path': str(tmp_path.parent), 'pattern': '*.json'},
    ):
        assert access.tool_error(child, 'Glob', args, 'read'), args
    # Grep's pattern is content, not a directory; it must never widen its path.
    assert access.tool_error(child, 'Grep', {'pattern': 'canvas-lms/.local/grants/*.json'}, 'read')
    assert not access.tool_error(child, 'Glob', {'path': 'canvas-lms/.local/grants'}, 'read')


@pytest.mark.parametrize('allow', [False, True])
@pytest.mark.parametrize('tool,args', [
    ('Bash', {'command': 'node reviewed-gateway.js download --read-grant grants/run.json'}),
    ('WebFetch', {'url': 'https://example.com/authorized-input'}),
    ('ReviewedDownloader', {'receipt': 'grants/run.json'}),
])
async def test_sensitive_tools_reach_normal_approval_bridge(tmp_database, tmp_path, monkeypatch, allow, tool, args):
    import server
    conv = await db.create_conversation('Private execution', mode='local', project_dir=str(tmp_path))
    await db.update_conversation_fields(conv['id'], permission_profile='balanced')
    await db.create_agent_run('sensitive-execution', conv['id'], 'Reviewed task', project_dir=str(tmp_path),
                             requested_harness='local', access={'read': ['grants'], 'write': ['scratch'], 'sensitive': True})
    await db.update_agent_run('sensitive-execution', status='running')
    monkeypatch.setattr(server, '_pending_hook_permissions', {})
    monkeypatch.setattr(server, '_permission_rules', {})
    monkeypatch.setattr(server, '_active_websockets', {})
    task = asyncio.create_task(server.handle_cc_permission({
        'loom_conv_id': conv['id'], 'permission_scope': 'agent:sensitive-execution',
        'source': 'claude_code', 'tool_name': tool, 'tool_input': args, 'cwd': str(tmp_path),
    }))
    try:
        async with asyncio.timeout(5):
            while not server._pending_hook_permissions and not task.done():
                await asyncio.sleep(.01)
            assert server._pending_hook_permissions, task.result() if task.done() else 'No approval request'
            request_id, pending = next(iter(server._pending_hook_permissions.items()))
            assert pending['run_id'] == 'agent:sensitive-execution'
            assert await server._answer_pending_permission(request_id, {'allow': allow}, channel='browser')
            result = await task
        assert result['allow'] is allow
        assert result['decision_source'] == 'user'
        # Approval does not change disclosure or authorize the parent to see logs.
        assert (await server.api_get_agent_run('sensitive-execution'))['sensitive']
        with pytest.raises(server.HTTPException) as refused:
            await server.api_list_agent_events('sensitive-execution')
        assert refused.value.status_code == 403
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_independent_local_decks_parallel_and_competing_writer_waits(tmp_database, tmp_path):
    conv = await db.create_conversation("Decks", mode="local")
    started = []
    release = asyncio.Event()
    async def launch(row, emit):
        started.append(row["task"])
        (tmp_path / row['access']['write'][0]).write_text(row['task'])
        await release.wait()
        return {"text": "done"}
    supervisor = AgentSupervisor(launcher=launch)
    supervisor.max_local_concurrent = 2
    await supervisor.start()
    try:
        for name, target in (("a", "a.pptx"), ("b", "b.pptx"), ("conflict", "a.pptx")):
            row = await supervisor.spawn(conv["id"], name, harness="local", project_dir=str(tmp_path),
                                         access={"write": [target]})
        for _ in range(100):
            if len(started) == 2: break
            await asyncio.sleep(.02)
        assert set(started) == {"a", "b"}
        assert (tmp_path / 'a.pptx').read_text() == 'a'
        assert (tmp_path / 'b.pptx').read_text() == 'b'
        waiting = await db.get_agent_run(row["run_id"])
        # Provider startup and the next scheduler admission pass are separate
        # events. Wait for the queued run's reason, not only two started tasks.
        async with asyncio.timeout(3):
            while waiting["queue_reason"] is None:
                await asyncio.sleep(.02)
                waiting = await db.get_agent_run(row["run_id"])
        assert waiting["status"] == "queued" and waiting["queue_reason"] == "workspace_conflict"
        events = await db.list_agent_events(row['run_id'])
        assert any(event['event_kind'] == 'agent_waiting' for event in events)
        release.set()
        for _ in range(100):
            if "conflict" in started: break
            await asyncio.sleep(.02)
        assert "conflict" in started
    finally:
        release.set()
        await supervisor.stop()


async def test_sensitive_routes_never_return_raw_record(tmp_database, tmp_path):
    import server
    conv = await db.create_conversation("Private", mode="local")
    private = await db.create_agent_run("private", conv["id"], "secret task", project_dir=str(tmp_path),
                                         access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run(private["run_id"], result={"text": "secret result"}, error="secret error")
    assert "secret" not in json.dumps(await server.api_get_agent_run("private"))
    assert "secret" not in json.dumps(await server.api_list_agent_runs(conv["id"]))
    with pytest.raises(server.HTTPException) as refused:
        await server.api_list_agent_events("private")
    assert refused.value.status_code == 403


@pytest.mark.parametrize("sensitive_flag", [None, False])
async def test_ordinary_local_child_returns_evidence_to_cloud_parent(tmp_database, tmp_path, sensitive_flag):
    import server
    conv = await db.create_conversation("Cloud parent", mode="codex")
    declaration = {"read": ["."], "write": []}
    if sensitive_flag is not None:
        declaration["sensitive"] = sensitive_flag
    supervisor = AgentSupervisor(target_resolver=server._resolve_agent_target)
    child = await supervisor.spawn(conv["id"], "inspect input", profile="local",
                                   project_dir=str(tmp_path), access=declaration)
    assert not child["access"]["sensitive"]
    assert server._resolve_agent_target(child, conv)[0] == "local"
    result = {"text": "Checked input", "artifacts": ["output/report.txt"]}
    await db.update_agent_run(child["run_id"], status="completed", result=result,
                              error="visible diagnostic")
    await db.append_agent_event(child["run_id"], "agent_completed", {"result": result})
    # No paired browser or human release: these are the parent's control routes.
    fetched = await server.api_get_agent_run(child["run_id"])
    assert fetched["result"] == result
    assert fetched["error"] == "visible diagnostic"
    listed = await server.api_list_agent_runs(conv["id"])
    assert listed[0]["result"] == result
    events = await server.api_list_agent_events(child["run_id"])
    assert events[-1]["payload"]["result"] == result


def test_lean_oracle():
    oracle = json.loads((Path(__file__).resolve().parents[1] / "formal/agent_access/cases.json").read_text())
    for section, function in (("conflicts", access.conflict_flags), ("disclosure", access.may_disclose),
                              ("admission", access.admitted), ("inheritance", access.inherits)):
        for flags, expected in oracle[section]:
            assert function(*flags) == expected


async def test_sensitive_admission_and_descendants_fail_closed(tmp_database, tmp_path):
    conv = await db.create_conversation("Private", mode="codex")
    supervisor = AgentSupervisor()
    with pytest.raises(ValueError, match="local inference"):
        await supervisor.spawn(conv["id"], "private", harness="codex", project_dir=str(tmp_path),
                               access={"read": ["."], "sensitive": True})
    parent = await supervisor.spawn(conv["id"], "private", harness="local", project_dir=str(tmp_path),
                                    access={"read": ["inputs"], "write": ["output"], "sensitive": True})
    await db.update_agent_run(parent["run_id"], status="running")
    with pytest.raises(ValueError):
        await supervisor.spawn(conv["id"], "cloud descendant", parent_run_id=parent["run_id"], harness="codex")
    with pytest.raises(ValueError):
        await supervisor.spawn(conv["id"], "broader descendant", parent_run_id=parent["run_id"],
                               access={"read": ["."], "sensitive": True})
    child = await supervisor.spawn(conv["id"], "narrow descendant", parent_run_id=parent["run_id"],
                                   access={"read": ["inputs/a"], "sensitive": True})
    assert child["access"]["sensitive"] and not child["access"]["write"]


async def test_release_requires_human_and_never_releases_raw_text(tmp_database, tmp_path, monkeypatch):
    import server
    from starlette.requests import Request
    conv = await db.create_conversation("Private", mode="local")
    await db.create_agent_run("release", conv["id"], "private task", project_dir=str(tmp_path),
                              access={"read": [], "write": [], "sensitive": True})
    await db.update_agent_run("release", status="completed", result={"text": "raw secret"})
    request = Request({"type": "http", "headers": []})
    monkeypatch.setattr(server.loom_auth, "credential", lambda scope: None)
    with pytest.raises(server.HTTPException) as refused:
        await server.api_release_agent_result("release", {"text": "approved"}, request)
    assert refused.value.status_code == 403
    monkeypatch.setattr(server.loom_auth, "credential", lambda scope: "browser")
    assert (await server.api_release_agent_result("release", {"text": "approved"}, request))["released"]
    projected = await server.api_get_agent_run("release")
    assert projected["result"] == {"text": "approved"} and "raw secret" not in json.dumps(projected)


@pytest.mark.parametrize('scheme,host', [('http', 'localhost:3000'), ('https', '100.90.80.70:3000')])
def test_browser_review_uses_existing_access_without_pairing(monkeypatch, scheme, host):
    from exo.web import loom_auth
    monkeypatch.setattr(loom_auth, 'PAIRING_ENABLED', False)
    monkeypatch.setattr(loom_auth, 'credential', lambda scope: None)
    base = {'type': 'http', 'scheme': scheme}
    for source in ('origin', 'referer'):
        scope = {**base, 'headers': [(b'host', host.encode()),
                                    (source.encode(), f'{scheme}://{host}/'.rstrip('/').encode())]}
        assert loom_auth.browser_request(scope)
    assert not loom_auth.browser_request({**base, 'headers': [(b'host', host.encode())]})
    assert not loom_auth.browser_request({**base, 'headers': [(b'host', host.encode()),
                                         (b'origin', b'https://unrelated.example')]})


@pytest.mark.parametrize('queue_parent', [False, True])
@pytest.mark.parametrize('status', ['completed', 'failed', 'paused'])
async def test_release_starts_one_user_turn_and_rejects_wrong_branch(tmp_database, tmp_path, monkeypatch, queue_parent, status):
    import server
    from starlette.requests import Request
    conv = await db.create_conversation('Release continuation', mode='codex')
    root = await db.add_message(conv['id'], 'user', 'Inspect input')
    parent = await db.add_message(conv['id'], 'assistant', 'Inspection delegated', parent_id=root['id'])
    other = await db.add_message(conv['id'], 'assistant', 'Another branch', parent_id=root['id'])
    await db.create_agent_run('continue-private', conv['id'], 'Private task',
                             project_dir=str(tmp_path), parent_message_id=parent['id'],
                             access={'read': [], 'write': [], 'sensitive': True})
    await db.update_agent_run('continue-private', status=status, result={'text': 'SECRET'})
    monkeypatch.setattr(server.loom_auth, 'browser_request', lambda scope: True)
    request = Request({'type': 'http', 'headers': []})
    cursor = await db.select_loom_cursor(conv['id'], 'release-browser', parent['loom_thread_id'], parent['id'])
    target = {'parent_id': parent['id'], 'expected_leaf_id': parent['id'],
              'loom_thread_id': cursor['thread_id'], 'cursor_id': cursor['cursor_id'],
              'cursor_revision': cursor['revision'], 'client_instance_id': 'release-browser'}
    launched = []
    async def launch(socket, cid, data, client_id, **kwargs):
        launched.append(data)
        return (cid, data['parent_id'], 999), None
    monkeypatch.setattr(server, '_launch_generation_task', launch)
    monkeypatch.setattr(server, '_active_generations', {})
    monkeypatch.setattr(server, '_generation_snapshots', {})
    if queue_parent:
        async def queue_target(*args):
            return parent['id']
        monkeypatch.setattr(server, '_resolve_queue_target', queue_target)
        monkeypatch.setattr(server, '_spawn_background_task', lambda coroutine, *args: coroutine.close())
    with pytest.raises(server.HTTPException) as wrong_branch:
        await server.api_release_agent_result('continue-private', {'text': 'Approved',
            'continuation': {**target, 'parent_id': other['id']}}, request)
    assert wrong_branch.value.status_code == 409
    assert not (await db.get_agent_run('continue-private')).get('released_result')
    payload = {'text': 'Approved', 'continuation': target}
    first = await server.api_release_agent_result('continue-private', payload, request)
    second = await server.api_release_agent_result('continue-private', payload, request)
    assert first['message']['id'] == second['message']['id']
    message = await db.get_message(first['message']['id'])
    assert message['role'] == 'user' and message['content'] == 'Approved'
    assert message['parent_id'] == parent['id'] and len(launched) == (0 if queue_parent else 1)
    assert first['message']['queued'] is queue_parent
    if queue_parent:
        queued = await db.list_queued_generations(conv['id'])
        assert len(queued) == 1 and queued[0]['user_msg_id'] == message['id']
    assert 'SECRET' not in json.dumps(first)


async def test_sensitive_events_do_not_leak_to_unpaired_socket(tmp_database, tmp_path, monkeypatch):
    import server
    from exo.runtime.event_router import SubscriptionRouter
    conv = await db.create_conversation("Private", mode="local")
    private = await db.create_agent_run("private-events", conv["id"], "secret", project_dir=str(tmp_path),
                                         access={"read": [], "write": [], "sensitive": True})
    class Socket:
        scope = {}
        def __init__(self): self.frames = []
        async def send_json(self, frame): self.frames.append(frame)
    socket = Socket()
    router = SubscriptionRouter()
    router.register(socket, conv["id"])
    router.subscribe(socket, "agent:private-events")
    monkeypatch.setattr(server, "_event_router", router)
    monkeypatch.setattr(server, "_active_websockets", {conv["id"]: {socket}})
    monkeypatch.setattr(server.loom_auth, "credential", lambda scope: None)
    event = await db.append_agent_event("private-events", "agent_completed", {"status": "completed", "result": {"text": "secret"}})
    await server._publish_agent_event(private, event)
    assert socket.frames and "secret" not in json.dumps(socket.frames)
    assert socket.frames[0]["status"] == "completed"
    event = await db.append_agent_event("private-events", "status", {"status": "secret diagnostic", "queue_reason": "secret queue"})
    await server._publish_agent_event(private, event)
    assert "secret" not in json.dumps(socket.frames)


@pytest.mark.parametrize('writable', [False, True])
async def test_sensitive_native_launcher_keeps_bridged_tools_available(tmp_database, tmp_path, monkeypatch, writable):
    import server
    from unittest.mock import AsyncMock
    from exo.context import child_context
    conv = await db.create_conversation("Private launch", mode="local", project_dir=str(tmp_path))
    private = await db.create_agent_run("private-launch", conv["id"], "inspect input", project_dir=str(tmp_path),
                                         requested_harness="local", access={"read": ["."], "write": ["scratch"] if writable else [], "sensitive": True})
    captured = {}
    async def launch(prompt, cwd, **kwargs):
        captured.update(kwargs)
        async def events():
            yield {"type": "result", "text": "private result"}
        return None, events()
    monkeypatch.setattr(server.claude_client, "run_claude", launch)
    monkeypatch.setattr(child_context, "prepare", AsyncMock(side_effect=lambda row, prompt, **kw: prompt))
    result = await server._launch_agent_run(private, AsyncMock())
    assert result["text"] == "private result" and captured["use_llama"]
    disabled = set(captured["extra_disallowed_tools"])
    assert {'Agent', 'Task'} <= disabled
    assert not {'WebFetch', 'WebSearch'} & disabled
    assert bool({'Bash', 'PowerShell'} & disabled) is not writable
