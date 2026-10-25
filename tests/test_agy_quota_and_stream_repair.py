"""Native quota collection and replay of the duplicated AGY stream/hook events."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exo.providers import gemini_client
from exo.providers import provider_quota_sources as sources


def native_quota():
    return {'status': 'SUCCESS', 'conversation_id': '', 'num_turns': 0,
            'usage': {'total_tokens': 0}, 'response': 'PRIVATE_FIXTURE',
            'command': {'name': 'usage', 'data': {'groups': [
                {'name': 'Gemini Models', 'buckets': [
                    {'id': 'gemini-weekly', 'window': 'weekly', 'remaining_fraction': .9509,
                     'reset_time': '2026-10-23T03:55:57Z'},
                    {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': .88}]},
                {'name': 'Gemini 4 Argon', 'buckets': [
                    {'id': 'gemini-argon-wtu-weekly', 'window': 'weekly', 'remaining_fraction': 0,
                     'reset_time': '2026-10-23T00:02:09Z'}]},
            ]}}}


def native_cli(monkeypatch, data, version='1.4.0'):
    processes = []

    async def launch(*args, **kwargs):
        raw = (version.encode() if args[-1] == '--version' else json.dumps(data).encode())
        reader = SimpleNamespace(read=AsyncMock(side_effect=[raw[:10], raw[10:], b'']))
        proc = SimpleNamespace(stdout=reader, wait=AsyncMock(return_value=0))
        processes.append(proc)
        return proc

    spawn = AsyncMock(side_effect=launch)
    cleanup = AsyncMock()
    monkeypatch.setattr(sources.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(gemini_client, '_find_agy_exe', lambda: 'fixture-agy')
    monkeypatch.setattr(gemini_client, 'cancel_gemini', cleanup)
    monkeypatch.setattr(sources, 'request_json', AsyncMock(side_effect=AssertionError('No legacy HTTP fallback')))
    return spawn, cleanup, processes


async def test_native_report_includes_real_argon_identity_and_gemini_usage(monkeypatch):
    spawn, cleanup, processes = native_cli(monkeypatch, native_quota())
    rows = sources.antigravity_quota_windows(await sources.read_antigravity_quota())
    assert [row['used_percent'] for row in rows] == [12, 4.91, 100]
    assert rows[2]['pool_label'] == 'Gemini 4 Argon'
    assert rows[2]['window_minutes'] == 10080
    assert 'PRIVATE_FIXTURE' not in json.dumps(rows)
    assert [call.args for call in spawn.await_args_list] == [
        ('fixture-agy', '--version'), ('fixture-agy', '-p', '/usage', '--output-format', 'json')]
    assert cleanup.await_count == len(processes) == 2
    assert all(call.kwargs['stdin'] == asyncio.subprocess.DEVNULL for call in spawn.await_args_list)


@pytest.mark.parametrize('version', ['1.3.9', 'unrecognized', 'PRIVATE_FIXTURE'])
async def test_old_or_unknown_cli_never_receives_a_usage_prompt(monkeypatch, version):
    spawn, cleanup, _ = native_cli(monkeypatch, native_quota(), version)
    with pytest.raises(sources.QuotaReadError):
        await sources.read_antigravity_quota()
    assert spawn.await_count == cleanup.await_count == 1
    assert spawn.call_args.args == ('fixture-agy', '--version')


@pytest.mark.parametrize('field,value', [('status', 'ERROR'), ('num_turns', 1),
                                         ('conversation_id', 'model-session'), ('command', {}),
                                         ('usage', {'total_tokens': 1})])
async def test_quota_rejects_non_native_or_failed_reports_without_http_fallback(monkeypatch, field, value):
    data = native_quota()
    data[field] = value
    _, cleanup, _ = native_cli(monkeypatch, data)
    with pytest.raises(sources.QuotaReadError) as error:
        await sources.read_antigravity_quota()
    assert 'PRIVATE_FIXTURE' not in str(error.value)
    assert cleanup.await_count == 2


@pytest.mark.parametrize('error', [asyncio.CancelledError, TimeoutError])
async def test_native_probe_cancellation_and_timeout_always_reap_process(monkeypatch, error):
    _, cleanup, processes = native_cli(monkeypatch, native_quota())
    async def launch(*args, **kwargs):
        proc = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(side_effect=error)),
                               wait=AsyncMock(return_value=0))
        processes.append(proc)
        return proc
    monkeypatch.setattr(sources.asyncio, 'create_subprocess_exec', launch)
    with pytest.raises(asyncio.CancelledError if error is asyncio.CancelledError else sources.QuotaReadError):
        await sources.read_antigravity_quota()
    cleanup.assert_awaited_once_with(processes[0])


@pytest.mark.parametrize('hook_first', [False, True])
def test_stream_and_hook_snapshots_stay_one_json_and_keep_nonempty_result(hook_first):
    stream = gemini_client._agy_step_events({'event': 'step_update', 'step_update': {
        'step_index': 94, 'state': 'DONE', 'tool_info': {
            'name': 'run_command', 'parameters': {'CommandLine': 'echo fixture'}}}}, {})
    hook = [{'type': 'tool_start', 'name': 'Bash', 'tool_id': '94'},
            {'type': 'tool_input_delta', 'tool_id': '94', 'json': '{"command":"echo fixture"}'},
            {'type': 'tool_result', 'tool_id': '94', 'content': 'fixture\n'}]
    joined = gemini_client._AgyEventJoin()
    events = [event for event in (hook + stream if hook_first else stream + hook) if joined.accept(event)]
    assert sum(event['type'] == 'tool_start' for event in events) == 1
    text = ''.join(event['json'] for event in events if event['type'] == 'tool_input_delta')
    assert json.loads(text)['command'] == 'echo fixture'
    results = [event for event in events if event['type'] == 'tool_result']
    assert results[-1]['content'] == 'fixture\n'


def test_stream_preserves_content_quoting_and_read_ranges():
    write = gemini_client.normalize_tool_args('write_to_file', {'TargetFile': '"file.json"', 'CodeContent': '"value"'})
    assert write['file_path'] == 'file.json'
    assert write['content'] == '"value"'
    read = gemini_client.normalize_tool_args('view_file', {'AbsolutePath': 'file.py', 'StartLine': 50, 'EndLine': 130})
    assert read['StartLine'] == 50 and read['EndLine'] == 130


async def test_failed_draft_save_stops_gemini_before_failure_persistence(monkeypatch, tmp_path):
    from exo.core import database as db
    import server

    conv = await db.create_conversation('AGY failure', mode='gemini', project_dir=str(tmp_path))
    await db.update_conversation_fields(conv['id'], parallel_agents_enabled=1)
    conv = await db.get_conversation(conv['id'])
    user = await db.add_message(conv['id'], 'user', 'fixture task')
    proc = SimpleNamespace(pid=None, returncode=None)
    stopped = False
    original = db.update_message_content
    failure_injected = False

    async def save(*args, **kwargs):
        nonlocal failure_injected
        if kwargs.get('content_blocks') and not failure_injected:
            failure_injected = True
            raise sqlite3.OperationalError('database is locked')
        if failure_injected:
            assert stopped, 'Provider must stop before attempting failure persistence'
        return await original(*args, **kwargs)

    async def stop(owned):
        nonlocal stopped
        assert owned is proc
        stopped = True
        proc.returncode = -9

    async def launch(*args, **kwargs):
        async def events():
            yield {'type': 'text_delta', 'text': 'Working on fixture'}
            yield {'type': 'tool_start', 'name': 'Read', 'tool_id': '94'}
            yield {'type': 'tool_result', 'tool_id': '94', 'content': 'read result'}
        return proc, events()

    monkeypatch.setattr(server, '_prepare_agent_handoff', AsyncMock(return_value='fixture task'))
    monkeypatch.setattr(server.gemini_client, 'run_gemini', launch)
    monkeypatch.setattr(server.gemini_client, 'cancel_gemini', stop)
    monkeypatch.setattr(db, 'update_message_content', save)
    await server._handle_claude_generation(None, conv['id'], conv,
        {'action': 'generate', 'parent_id': user['id'], 'cc_model': 'gemini:gemini-3.8-flash-high'})
    assert failure_injected and stopped
    branch = await db.get_children(user['id'])
    assert branch[0]['turn_lifecycle_state'] == 'partial_failed'
