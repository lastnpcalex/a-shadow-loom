"""Reservation, disclosure, transport and scheduler negative controls."""
import asyncio
import json
from pathlib import Path
import time

import pytest
from exo.core import database as db
from exo.runtime import agent_access as access
from exo.runtime.agent_supervisor import AgentSupervisor


def run(root, reads=(), writes=(), sensitive=False, execute=False):
    declaration = {"read": list(reads), "write": list(writes), "sensitive": sensitive}
    if execute:
        declaration["execute"] = True
    return {"project_dir": str(root), "access": access.validate(root, declaration)}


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


def test_execute_is_independent_of_write(tmp_path):
    runner = run(tmp_path, reads=["input"], execute=True)
    assert not access.tool_error(runner, "Bash", {"command": "python split.py"}, "execute")
    # Running a reviewed program does not grant structured writes.
    assert access.tool_error(runner, "Write", {"file_path": "input/a"}, "workspace_write")
    reader = run(tmp_path, reads=["input"])
    assert access.tool_error(reader, "Bash", {"command": "python split.py"}, "execute")
    assert "access.execute=true" in access.tool_error(reader, "Bash", {}, "execute")
    # A child can never gain execution its parent did not have.
    writer = run(tmp_path, reads=["."], writes=["out"])
    assert access.narrows(writer, run(tmp_path, reads=["out"], execute=True))
    assert not access.narrows(run(tmp_path, reads=["."]), run(tmp_path, reads=["."], execute=True))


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


async def test_documented_execute_grant_is_accepted_for_a_sensitive_local_child(tmp_database, tmp_path):
    """The shape the MCP docstring tells a parent to send must actually spawn."""
    conv = await db.create_conversation("Execute grant", mode="codex")
    supervisor = AgentSupervisor()
    writer = await supervisor.spawn(
        conv["id"], "run the reviewed splitter", harness="local", project_dir=str(tmp_path),
        access={"read": ["in"], "write": ["out"], "execute": True, "sensitive": True})
    assert writer["access"]["execute"] is True
    assert writer["access"]["sensitive"] is True
    # Running a reviewed program without granting any workspace write.
    runner = await supervisor.spawn(
        conv["id"], "run the reviewed splitter", harness="local", project_dir=str(tmp_path),
        access={"read": ["in"], "execute": True, "sensitive": True})
    assert runner["access"]["execute"] is True and not runner["access"]["write"]
    assert access.can_execute(runner) and not access.tool_error(
        runner, "Bash", {"command": "python split.py"}, "execute")
    # Without it the same child is refused, and told what to declare.
    reader = await supervisor.spawn(
        conv["id"], "inspect only", harness="local", project_dir=str(tmp_path),
        access={"read": ["in"], "sensitive": True})
    assert not access.can_execute(reader)
    assert "access.execute=true" in access.tool_error(reader, "Bash", {}, "execute")


def test_external_paths_require_sensitive_and_are_enforced(tmp_path):
    inbox = tmp_path.parent / "in"
    outside = inbox / "exam.pdf"
    with pytest.raises(ValueError, match="sensitive"):
        access.validate(tmp_path, {"read": [str(outside)]})
    declaration = access.validate(tmp_path, {
        "read": [str(outside)], "write": [str(tmp_path.parent / "out")],
        "sensitive": True, "execute": True})
    child = {"project_dir": str(tmp_path), "access": declaration}
    assert not access.tool_error(child, "Read", {"file_path": str(outside)}, "read")
    assert not access.tool_error(child, "Write",
                                  {"file_path": str(tmp_path.parent / "out" / "a.pdf")},
                                  "workspace_write")
    assert access.tool_error(child, "Read",
                              {"file_path": str(inbox / "other.pdf")}, "read")
    # A sensitive child may still keep ordinary workspace-relative grants.
    mixed = {"project_dir": str(tmp_path), "access": access.validate(tmp_path, {
        "read": ["in"], "sensitive": True})}
    assert not access.tool_error(mixed, "Read", {"file_path": "in/a.txt"}, "read")


def test_lean_oracle():
    oracle = json.loads((Path(__file__).resolve().parents[1] / "formal/agent_access/cases.json").read_text())
    for section, function in (("conflicts", access.conflict_flags), ("disclosure", access.may_disclose),
                              ("admission", access.admitted), ("inheritance", access.inherits),
                              ("auto_release", access.auto_release_allowed)):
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
        monkeypatch.setattr(server._application_tasks, 'spawn', lambda coroutine, *args: coroutine.close())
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


@pytest.mark.parametrize('writable,execute', [(False, False), (True, False), (False, True)])
async def test_sensitive_native_launcher_keeps_bridged_tools_available(tmp_database, tmp_path, monkeypatch, writable, execute):
    import server
    from unittest.mock import AsyncMock
    from exo.context import child_context
    conv = await db.create_conversation("Private launch", mode="local", project_dir=str(tmp_path))
    declaration = {"read": ["."], "write": ["scratch"] if writable else [], "sensitive": True}
    if execute:
        declaration["execute"] = True
    private = await db.create_agent_run("private-launch", conv["id"], "inspect input",
                                         project_dir=str(tmp_path), requested_harness="local",
                                         access=declaration)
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
    assert bool({'Bash', 'PowerShell'} & disabled) is not (writable or execute)


async def test_airlock_policies_require_browser_and_control_supervisor_autorelease(tmp_database, tmp_path, monkeypatch):
    import asyncio
    import server
    from starlette.requests import Request

    conv = await db.create_conversation("Airlock Modes", mode="codex", project_dir=str(tmp_path))
    no_browser = Request({"type": "http", "headers": []})
    browser = Request({"type": "http", "headers": [(b"host", b"localhost:3000"), (b"origin", b"http://localhost:3000")]})
    monkeypatch.setattr(server.loom_auth, "PAIRING_ENABLED", False)
    monkeypatch.setattr(server.loom_auth, "credential", lambda scope: None)

    for fn in (
        lambda: server.api_get_airlock_policy(conv["id"], no_browser),
        lambda: server.api_set_airlock_policy(conv["id"], {"mode": "guarded", "blocklist": ["Nightingale"]}, no_browser),
        lambda: server.api_release_airlock_batch(conv["id"], {"run_ids": ["x"]}, no_browser),
    ):
        with pytest.raises(server.HTTPException) as exc:
            await fn()
        assert exc.value.status_code == 403

    default_pol = await server.api_get_airlock_policy(conv["id"], browser)
    assert default_pol["mode"] == "strict" and default_pol["blocklist"] == []

    updated = await server.api_set_airlock_policy(
        conv["id"], {"mode": "guarded", "blocklist": ["Nightingale", "Case-42"]}, browser,
    )
    assert updated["mode"] == "guarded"
    assert updated["blocklist"] == ["Nightingale", "Case-42"]
    # Toggling mode without passing blocklist preserves the existing blocklist.
    assert (await db.set_workspace_airlock_policy(str(tmp_path), mode="strict"))["blocklist"] == ["Nightingale", "Case-42"]

    async def make_and_run(run_id, text, *, status_res=None, harness="local", attestation="verified_local"):
        await db.create_agent_run(
            run_id, conv["id"], "Private task", project_dir=str(tmp_path),
            requested_harness=harness, model_profile="local" if harness == "local" else None,
            access={"read": ["."], "write": [], "sensitive": True},
        )
        row = await db.get_agent_run(run_id)
        async def launch(r, emit):
            if attestation == "verified_local":
                await db.update_agent_run(
                    run_id, effective_harness="local", effective_model="local-qwen",
                    model_attestation={
                        "status": "verified", "harness": "Claude Code", "model_provider": "llama-server",
                        "verification_level": "provider_response", "fallback_allowed": False,
                    },
                )
            elif attestation == "fallback_cloud":
                await db.update_agent_run(
                    run_id, effective_harness="local", effective_model="claude-sonnet",
                    model_attestation={
                        "status": "verified", "harness": "Claude Code", "model_provider": "anthropic",
                        "verification_level": "harness", "fallback_allowed": True,
                    },
                )
            return status_res if status_res is not None else {"text": text}
        await AgentSupervisor(launcher=launch)._run_one(row)
        return await db.get_agent_run(run_id)

    # strict: clean output holds for human release, raw scan hidden from non-human API.
    r_strict = await make_and_run("airlock-strict", "Clean summary without secrets.")
    assert r_strict["released_result"] is None
    assert r_strict["airlock_scan"]["clean"] is True
    assert "airlock_scan" not in access.public_run(r_strict, human=False)

    # guarded: clean completed verified-local run auto-releases; unverified/fallback/non-string/oversized/flagged/failed hold.
    await db.set_workspace_airlock_policy(str(tmp_path), mode="guarded")
    r_clean = await make_and_run("airlock-guarded-clean", "Summary: 3 modules passed.")
    assert r_clean["released_result"] == "Summary: 3 modules passed."
    assert r_clean["release_source"] == "auto_guarded"
    proj_agent = access.public_run(r_clean, human=False)
    assert proj_agent["disclosure_state"] == "released"
    assert proj_agent["release_source"] == "auto_guarded"
    assert proj_agent["result"] == {"text": "Summary: 3 modules passed."}
    assert "airlock_scan" not in proj_agent

    assert (await make_and_run("airlock-unverified", "Clean note", attestation=None))["released_result"] is None
    assert (await make_and_run("airlock-fallback", "Clean note", attestation="fallback_cloud"))["released_result"] is None
    assert (await make_and_run("airlock-int-text", "", status_res={"text": 123}))["released_result"] is None
    r_huge = await make_and_run("airlock-oversized", "", status_res={"text": "x" * 33000})
    assert r_huge["released_result"] is None and r_huge["airlock_scan"]["oversized"] is True

    # Cancellation CAS race between launcher return and terminal persistence aborts auto-release.
    await db.create_agent_run(
        "airlock-cancel-cas", conv["id"], "Race task", project_dir=str(tmp_path),
        requested_harness="local", model_profile="local",
        access={"read": ["."], "write": [], "sensitive": True},
    )
    orig_append = db.append_agent_events
    async def racing_append(rid, items, *, run_state=None, require_not_cancelled=False):
        if rid == "airlock-cancel-cas" and require_not_cancelled:
            async with db.write_transaction() as conn:
                await conn.execute("UPDATE agent_runs SET cancel_requested=1 WHERE run_id=?", (rid,))
        return await orig_append(rid, items, run_state=run_state, require_not_cancelled=require_not_cancelled)
    monkeypatch.setattr(db, "append_agent_events", racing_append)
    async def race_launch(r, emit):
        await db.update_agent_run(
            "airlock-cancel-cas", effective_harness="local", effective_model="local-qwen",
            model_attestation={
                "status": "verified", "harness": "Claude Code", "model_provider": "llama-server",
                "verification_level": "provider_response", "fallback_allowed": False,
            },
        )
        return {"text": "Clean raced"}
    await AgentSupervisor(launcher=race_launch)._run_one(
        await db.get_agent_run("airlock-cancel-cas")
    )
    raced = await db.get_agent_run("airlock-cancel-cas")
    assert raced["status"] == "cancelled" and raced["released_result"] is None and raced["release_source"] is None
    monkeypatch.setattr(db, "append_agent_events", orig_append)

    r_flagged = await make_and_run("airlock-guarded-pii", "Email alice@example.com or Case-42 details.")
    assert r_flagged["released_result"] is None
    assert r_flagged["release_source"] is None
    assert r_flagged["airlock_scan"]["clean"] is False
    assert set(r_flagged["airlock_scan"]["categories"]) == {"blocklist", "email"}
    # Non-human caller cannot learn scan categories or matches.
    proj_flagged = access.public_run(r_flagged, human=False)
    assert proj_flagged["disclosure_state"] == "awaiting_human_release"
    assert "alice@example.com" not in json.dumps(proj_flagged)
    assert "airlock_scan" not in proj_flagged

    r_failed = await make_and_run("airlock-guarded-failed", "Partial clean note", status_res={"text": "Partial", "error": "boom"})
    assert r_failed["status"] == "failed" and r_failed["released_result"] is None

    # Resume clears previous release & scan metadata cleanly.
    await db.update_agent_run(r_flagged["run_id"], status="paused")
    resumed_row = await db.request_agent_resume(r_flagged["run_id"])
    assert resumed_row["released_result"] is None and resumed_row["airlock_scan"] is None and resumed_row["release_source"] is None

    # trusted_local: releases even flagged completed verified-local runs (raw logs remain withheld; unverified still holds).
    await db.set_workspace_airlock_policy(str(tmp_path), mode="trusted_local")
    assert (await make_and_run("airlock-trusted-unverified", "alice@example.com", attestation=None))["released_result"] is None
    r_trusted = await make_and_run("airlock-trusted", "Trusted note mentioning alice@example.com.")
    assert r_trusted["released_result"] == "Trusted note mentioning alice@example.com."
    assert r_trusted["release_source"] == "auto_trusted"
    with pytest.raises(server.HTTPException) as logs_denied:
        await server.api_list_agent_events("airlock-trusted")
    assert logs_denied.value.status_code == 403


async def test_scan_batch_release_and_wait_agent_live_unblocking(tmp_database, tmp_path, monkeypatch):
    import asyncio
    import server
    from exo.mcp import mcp_loom_agents
    from starlette.requests import Request

    ws_a = tmp_path / "ws-a"
    ws_b = tmp_path / "ws-b"
    ws_a.mkdir()
    ws_b.mkdir()
    conv = await db.create_conversation("Batch & Wait", mode="codex", project_dir=str(ws_a))
    browser = Request({"type": "http", "headers": [(b"host", b"localhost:3000"), (b"origin", b"http://localhost:3000")]})
    no_browser = Request({"type": "http", "headers": []})
    monkeypatch.setattr(server.loom_auth, "PAIRING_ENABLED", False)
    monkeypatch.setattr(server.loom_auth, "credential", lambda scope: None)
    monkeypatch.setattr(server.loom_instances, "require_workspace", lambda p: str(Path(p).resolve()))

    await db.create_agent_run("b-clean", conv["id"], "Task 1", project_dir=str(ws_a),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run("b-clean", status="completed", result={"text": "All unit tests pass."})

    await db.create_agent_run("b-flag", conv["id"], "Task 2", project_dir=str(ws_a),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run("b-flag", status="completed", result={"text": "Saw user b\u200bob@example.org"})

    await db.set_workspace_airlock_policy(str(ws_b), mode="strict", blocklist=["WorkspaceBOnly"])
    await db.create_agent_run("b-other-ws", conv["id"], "Task B", project_dir=str(ws_b),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run("b-other-ws", status="completed", result={"text": "Mentions WorkspaceBOnly secret"})

    many_text = " ".join(f"u{i}@example.org" for i in range(60))
    await db.create_agent_run("b-many", conv["id"], "Many PII", project_dir=str(ws_a),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run("b-many", status="completed", result={"text": many_text})

    with pytest.raises(server.HTTPException) as exc:
        await server.api_scan_agent_run("b-flag", {}, no_browser)
    assert exc.value.status_code == 403

    with pytest.raises(server.HTTPException) as oversized_exc:
        await server.api_scan_agent_run("b-flag", {"text": "a" * 33000}, browser)
    assert oversized_exc.value.status_code == 413

    scan_res = await server.api_scan_agent_run("b-flag", {}, browser)
    assert not scan_res["scan"]["clean"]
    assert scan_res["redacted_clean"] is True
    assert scan_res["redacted_text"] == "Saw user [REDACTED:EMAIL]"

    # Explicit null boolean must fail 422 rather than disabling only_clean.
    with pytest.raises(server.HTTPException) as bool_exc:
        await server.api_release_airlock_batch(conv["id"], {"run_ids": ["b-clean"], "only_clean": None}, browser)
    assert bool_exc.value.status_code == 422

    # Batch release with only_clean=True releases clean and holds flagged + cross-workspace blocklist run.
    batch = await server.api_release_airlock_batch(
        conv["id"], {"run_ids": ["b-clean", "b-flag", "b-other-ws"], "only_clean": True}, browser,
    )
    assert batch["released_ids"] == ["b-clean"]
    assert batch["skipped"] == [{"run_id": "b-flag", "reason": "flagged"}, {"run_id": "b-other-ws", "reason": "flagged"}]
    assert (await db.get_agent_run("b-clean"))["released_result"] == "All unit tests pass."
    assert (await db.get_agent_run("b-flag"))["released_result"] is None

    # Redacting >50 findings in batch cleans all 60 occurrences cleanly.
    batch_redacted = await server.api_release_airlock_batch(
        conv["id"], {"run_ids": ["b-many"], "only_clean": False, "redact_flagged": True}, browser,
    )
    assert batch_redacted["released_ids"] == ["b-many"]
    assert "@" not in (await db.get_agent_run("b-many"))["released_result"]

    # Paged non-human listing never sees airlock_queue or awaiting_release count; compact JSON still classifies.
    async with db.write_transaction() as conn:
        await conn.execute("UPDATE agent_runs SET access = ? WHERE run_id = ?", ('{"sensitive":true}', "b-flag"))
    non_human_page = await server.api_list_agent_runs(conv["id"], paged=True, request=no_browser)
    assert "airlock_queue" not in non_human_page
    assert non_human_page["counts"]["awaiting_release"] == 0
    human_page = await server.api_list_agent_runs(conv["id"], paged=True, request=browser)
    assert [r["run_id"] for r in human_page["airlock_queue"]] == ["b-other-ws", "b-flag"]
    rel_sub_search = await db.list_agent_runs_page(conv["id"], query="ele", human=False)
    assert not any(r["run_id"] == "b-clean" for r in rel_sub_search["runs"])
    rel_exact_search = await db.list_agent_runs_page(conv["id"], query="released", human=False)
    assert any(r["run_id"] == "b-clean" for r in rel_exact_search["runs"])

    # Concurrent mode + blocklist updates preserve both; corrupt DB policy fails closed to strict.
    await asyncio.gather(
        db.set_workspace_airlock_policy(str(ws_a), mode="guarded"),
        db.set_workspace_airlock_policy(str(ws_a), blocklist=["Project-Z"]),
    )
    pol_a = await db.get_workspace_airlock_policy(str(ws_a))
    assert pol_a["mode"] == "guarded" and pol_a["blocklist"] == ["Project-Z"]
    async with db.write_transaction() as conn:
        await conn.execute("UPDATE workspace_airlock_policies SET blocklist = '{bad' WHERE workspace_path = ?", (pol_a["workspace_path"],))
    assert (await db.get_workspace_airlock_policy(str(ws_a)))["mode"] == "strict"

    # wait_agent(wait_for_release=True) returns awaiting_human_release on 0s timeout, unblocks once released, and handles bad input/shape.
    monkeypatch.setattr(mcp_loom_agents, "_config", lambda: (3000, conv["id"], str(ws_a), None, None))
    assert "Error waiting for Loom agent" in mcp_loom_agents.wait_agent("b-flag", timeout_sec="abc")
    assert "Error waiting for Loom agent" in mcp_loom_agents.wait_agent("b-flag", timeout_sec=True)
    monkeypatch.setattr(mcp_loom_agents, "_get", lambda _p, _path: ["unexpected-list"])
    assert "unexpected response" in mcp_loom_agents.wait_agent("b-flag", timeout_sec=0)

    poll_state = {"calls": 0}
    def fake_get(_port, path):
        poll_state["calls"] += 1
        assert path == "/api/agent-runs/b-flag"
        if poll_state["calls"] >= 2:
            return {"run_id": "b-flag", "status": "completed", "disclosure_state": "released",
                    "release_source": "human", "result": {"text": "Saw user [REDACTED:EMAIL]"}}
        return {"run_id": "b-flag", "status": "completed", "disclosure_state": "awaiting_human_release",
                "result": None}

    monkeypatch.setattr(mcp_loom_agents, "_get", fake_get)
    timed_out = json.loads(mcp_loom_agents.wait_agent("b-flag", timeout_sec=0, wait_for_release=True))
    assert timed_out["wait_outcome"] == "awaiting_human_release"
    poll_state["calls"] = 0
    monkeypatch.setattr(mcp_loom_agents.time, "sleep", lambda _s: None)
    released = json.loads(mcp_loom_agents.wait_agent("b-flag", timeout_sec=5, wait_for_release=True))
    assert released["wait_outcome"] == "released"
    assert released["result"] == {"text": "Saw user [REDACTED:EMAIL]"}


async def test_airlock_recency_empty_failures_dismiss_and_legacy_backfill(tmp_database, tmp_path, monkeypatch):
    import server
    from starlette.requests import Request

    conv = await db.create_conversation("Legacy & Recency", mode="codex", project_dir=str(tmp_path))
    browser = Request({"type": "http", "headers": [(b"host", b"localhost:3000"), (b"origin", b"http://localhost:3000")]})
    no_browser = Request({"type": "http", "headers": []})
    monkeypatch.setattr(server.loom_auth, "PAIRING_ENABLED", False)
    monkeypatch.setattr(server.loom_auth, "credential", lambda scope: None)
    monkeypatch.setattr(server.loom_instances, "require_workspace", lambda p: str(Path(p).resolve()))

    now = time.time()
    old_ts = now - 25 * 3600

    # 1. >24h old sensitive run & empty-text failed run must not flood active airlock queue.
    await db.create_agent_run("r-old", conv["id"], "Old run", project_dir=str(tmp_path),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run(
        "r-old", status="completed", completed_at=old_ts,
        result={"text": "Yesterday secret."},
        airlock_scan={"clean": True, "finding_count": 0, "categories": [], "findings": []},
    )
    await db.create_agent_run("r-empty-fail", conv["id"], "Empty fail", project_dir=str(tmp_path),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run("r-empty-fail", status="failed", completed_at=now, result={"error": "boom"})

    # 2. Recent clean and recent non-empty failed runs DO appear.
    for rid, st, txt in [("r-fresh-1", "completed", "Fresh one"), ("r-fresh-2", "failed", "Partial note")]:
        await db.create_agent_run(rid, conv["id"], f"Task {rid}", project_dir=str(tmp_path),
                                  access={"read": ["."], "write": [], "sensitive": True})
        await db.update_agent_run(
            rid, status=st, completed_at=now, result={"text": txt},
            airlock_scan={"clean": True, "finding_count": 0, "categories": [], "findings": []},
        )

    page = await server.api_list_agent_runs(conv["id"], paged=True, request=browser)
    assert page["counts"]["awaiting_release"] == 2
    assert {r["run_id"] for r in page["airlock_queue"]} == {"r-fresh-1", "r-fresh-2"}
    assert {r["run_id"] for r in (await db.list_agent_runs_page(conv["id"], status_filter="airlock"))["runs"]} == {"r-fresh-1", "r-fresh-2"}

    # Non-browser caller gets 403 on dismiss; invalid bool gets 422.
    with pytest.raises(server.HTTPException) as deny:
        await server.api_dismiss_airlock_runs(conv["id"], {"all": True}, no_browser)
    assert deny.value.status_code == 403
    with pytest.raises(server.HTTPException) as bad_bool:
        await server.api_dismiss_airlock_runs(conv["id"], {"all": None}, browser)
    assert bad_bool.value.status_code == 422

    # Single dismiss removes r-fresh-1 from queue without exposing dismissal to non-human callers.
    res1 = await server.api_dismiss_airlock_runs(conv["id"], {"run_ids": ["r-fresh-1"]}, browser)
    assert res1["dismissed_ids"] == ["r-fresh-1"]
    after1 = await server.api_list_agent_runs(conv["id"], paged=True, request=browser)
    assert after1["counts"]["awaiting_release"] == 1
    assert [r["run_id"] for r in after1["airlock_queue"]] == ["r-fresh-2"]
    non_human_run = await server.api_get_agent_run("r-fresh-1", request=no_browser)
    assert "airlock_dismissed_at" not in non_human_run
    assert non_human_run["disclosure_state"] == "awaiting_human_release"

    # Manual card release STILL works even for dismissed and >24h old runs!
    rel_old = await server.api_release_agent_result("r-old", {"text": "Manual old release"}, browser)
    assert rel_old["released"] is True

    # Resume clears airlock_dismissed_at on a paused dismissed run.
    await db.update_agent_run("r-fresh-2", status="paused")
    res_all = await server.api_dismiss_airlock_runs(conv["id"], {"all": True}, browser)
    assert "r-fresh-2" in res_all["dismissed_ids"]
    resumed = await db.request_agent_resume("r-fresh-2")
    assert resumed["airlock_dismissed_at"] is None

    # One-time init_db migration backfills pre-airlock unscanned & >24h old runs when upgrading existing DB.
    await db.create_agent_run("r-legacy-unscanned", conv["id"], "Pre-airlock", project_dir=str(tmp_path),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run("r-legacy-unscanned", status="completed", completed_at=now, result={"text": "Legacy"})
    await db.create_agent_run("r-fresh-keep", conv["id"], "Recent scanned", project_dir=str(tmp_path),
                              access={"read": ["."], "write": [], "sensitive": True})
    await db.update_agent_run(
        "r-fresh-keep", status="completed", completed_at=now, result={"text": "Keep me"},
        airlock_scan={"clean": True, "finding_count": 0, "categories": [], "findings": []},
    )
    await server.api_release_agent_result("r-fresh-1", {"text": "Released before upgrade"}, browser)
    conn = await db.get_db()
    assert str(db.DB_PATH) == str(tmp_database)
    await conn.execute("ALTER TABLE agent_runs DROP COLUMN airlock_dismissed_at")
    await conn.commit()
    await db.init_db()
    upgraded_page = await server.api_list_agent_runs(conv["id"], paged=True, request=browser)
    assert (await db.get_agent_run("r-legacy-unscanned"))["airlock_dismissed_at"] is not None
    assert (await db.get_agent_run("r-old"))["airlock_dismissed_at"] is None  # already released, untouched
    assert (await db.get_agent_run("r-fresh-keep"))["airlock_dismissed_at"] is None
    assert [r["run_id"] for r in upgraded_page["airlock_queue"]] == ["r-fresh-keep"]


def test_read_only_child_allows_read_only_mcp_tools_and_enforces_image_path(tmp_path):
    from exo.permissions.permission_policy import normalize_permission_request

    reader = run(tmp_path, reads=["input"])
    for tool_name, tool_input in (
        ("mcp__loom-agent-control__list_subagent_models", {}),
        ("loom-agent-control.list_subagent_models", {}),
        ("mcp__loom-agent-control__list_media_models", {}),
        ("mcp__loom-agent-control__list_media_jobs", {}),
        ("mcp__loom-image-tools__describe_image", {"image_path": "input/chart.png"}),
    ):
        action = normalize_permission_request(
            tool_name=tool_name, tool_input=tool_input, workspace_root=str(tmp_path),
        )
        assert not access.tool_error(reader, tool_name, tool_input, action.effect.value), tool_name

    # describe_image outside declared read scope must still fail closed.
    outside = {"image_path": "secret/chart.png"}
    outside_action = normalize_permission_request(
        tool_name="mcp__loom-image-tools__describe_image",
        tool_input=outside,
        workspace_root=str(tmp_path),
    )
    assert access.tool_error(reader, "mcp__loom-image-tools__describe_image", outside, outside_action.effect.value)

    # Read-only child still cannot invoke native image generation (workspace_write).
    img_action = normalize_permission_request(
        tool_name="invoke_subagent",
        tool_input={"TypeName": "image-generator", "Prompt": "moon"},
        workspace_root=str(tmp_path),
    )
    assert "no write grant" in access.tool_error(
        reader, "invoke_subagent", {"TypeName": "image-generator"}, img_action.effect.value
    )
    gen_action = normalize_permission_request(
        tool_name="generate_image",
        tool_input={"ImageName": "moon", "Prompt": "moon"},
        workspace_root=str(tmp_path),
    )
    assert "no write grant" in access.tool_error(
        reader, "generate_image", {"ImageName": "moon", "Prompt": "moon"}, gen_action.effect.value
    )

    # Scoped writer child can invoke native image generation without a structured output path,
    # while reference ImagePaths remain bounded by read+write access.
    writer = {
        "project_dir": str(tmp_path),
        "access": {"read": ["refs"], "write": ["media/out"], "execute": True, "sensitive": False},
    }
    assert access.tool_error(
        writer,
        "invoke_subagent",
        {"TypeName": "image-generator", "Role": "Artist", "Prompt": "generate nb3-v1.png"},
        img_action.effect.value,
    ) == ""
    assert access.tool_error(
        writer,
        "generate_image",
        {"ImageName": "nb3-v1", "Prompt": "moon", "ImagePaths": ["refs/pose.png"]},
        gen_action.effect.value,
    ) == ""
    assert access.tool_error(
        writer,
        "generate_image",
        {"ImageName": "nb3-v1", "Prompt": "moon", "ImagePaths": ["secret/pose.png"]},
        gen_action.effect.value,
    )
