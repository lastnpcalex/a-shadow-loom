"""Native journal verification is bounded, read-only and exact-session scoped."""
import json
import asyncio
from datetime import datetime, timezone

import pytest

from exo.providers import codex_client


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    when = datetime(2026, 1, 2, tzinfo=timezone.utc)
    stamp = f"{int(when.timestamp() * 1000):012x}"
    session = f"{stamp[:8]}-{stamp[8:]}-7000-8000-000000000001"
    folder = tmp_path / "sessions" / "2026" / "01" / "02"
    folder.mkdir(parents=True)
    path = folder / f"rollout-fixture-{session}.jsonl"
    records = [
        {"type": "session_meta", "payload": {"id": session}},
        {"type": "event_msg", "timestamp": "2026-01-02T00:00:02Z",
         "payload": {"type": "task_complete", "turn_id": "fixture-turn", "last_agent_message": "Finished.",
                     "started_at": when.timestamp()}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return session, path


async def test_exact_completed_journal_needs_no_provider(journal, monkeypatch):
    session, path = journal
    def forbidden(*args, **kwargs):
        raise AssertionError("verification must not launch a provider")
    monkeypatch.setattr(codex_client, "_find_codex_exe", forbidden)
    before = path.read_bytes()
    record = await codex_client.read_codex_last_turn(session, str(path.parent))
    assert record["status"] == "completed"
    assert record["id"] == "fixture-turn"
    assert record["completedAt"] == datetime(2026, 1, 2, 0, 0, 2, tzinfo=timezone.utc).timestamp()
    assert path.read_bytes() == before
    assert "payload" not in record and "text" not in record


@pytest.mark.parametrize("suffix", [
    json.dumps({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "new-turn"}}) + "\n",
    json.dumps({"type": "event_msg", "payload": {"type": "turn_aborted"}}) + "\n",
    '{"type":"event_msg",',
])
async def test_newer_started_aborted_or_incomplete_record_blocks_recovery(journal, suffix):
    session, path = journal
    path.write_text(path.read_text(encoding="utf-8") + suffix, encoding="utf-8")
    assert await codex_client.read_codex_last_turn(session, str(path.parent)) is None


async def test_missing_duplicate_or_wrong_session_header_blocks_recovery(journal):
    session, path = journal
    assert await codex_client.read_codex_last_turn("not-a-native-uuid", str(path.parent)) is None
    path.with_name(f"rollout-duplicate-{session}.jsonl").write_bytes(path.read_bytes())
    assert await codex_client.read_codex_last_turn(session, str(path.parent)) is None
    assert codex_client._completed_rollout_tail(str(path), "different-session") is None


@pytest.mark.parametrize("update", [{"error": {"message": "usage limit"}}, {"last_agent_message": None}])
async def test_task_complete_is_not_itself_proof_of_success(journal, update):
    session, path = journal
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    records[-1]["payload"].update(update)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    assert await codex_client.read_codex_last_turn(session, str(path.parent)) is None


async def test_failed_journal_certifies_end_without_certifying_success(journal):
    session, path = journal
    records = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    records[-1]['payload'].update(error={'message': 'quota exceeded'}, last_agent_message=None)
    path.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8')
    assert await codex_client.read_codex_last_turn(session, str(path.parent)) is None
    record = await codex_client.read_codex_last_turn(session, str(path.parent), include_failed=True)
    assert record['status'] == 'failed' and record['id'] == 'fixture-turn'
    assert record['error'] == {'message': 'quota exceeded'}


@pytest.fixture
def failure_stream(tmp_path, monkeypatch):
    class Process:
        pid = 987654321
        returncode = None

        def __init__(self, events):
            self.events = events
            self.stdin = self
            self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()

        def is_closing(self): return self.returncode is not None
        def close(self): pass
        def feed(self, event): self.stdout.feed_data((json.dumps(event) + '\n').encode())
        def write(self, line):
            request = json.loads(line)
            if request.get('id') is None: return
            result = {}
            if request['method'] == 'thread/start':
                result = {'thread': {'id': 'failure-session'}, 'model': 'gpt-6.1-sol', 'modelProvider': 'openai'}
            elif request['method'] == 'turn/start': result = {'turn': {'id': 'active-turn'}}
            self.feed({'id': request['id'], 'result': result})
            if request['method'] == 'turn/start':
                for event in self.events: self.feed(event)
        async def drain(self): await asyncio.sleep(0)
        def kill(self):
            self.returncode = 0
            self.stdout.feed_eof(); self.stderr.feed_eof()
        terminate = kill
        async def wait(self): return self.returncode

    async def collect(events, witness=None):
        proc = Process(events)
        async def spawn(*a, **k): return proc
        async def verify(*a, **k): return witness
        monkeypatch.setattr(codex_client.asyncio, 'create_subprocess_exec', spawn)
        monkeypatch.setattr(codex_client, 'read_codex_last_turn', verify)
        _, stream = await codex_client.run_codex('fixture', str(tmp_path), model='gpt-6.1-sol')
        async with asyncio.timeout(2): return [event async for event in stream]

    monkeypatch.setattr(codex_client, '_find_codex_exe', lambda: 'fixture-codex')
    monkeypatch.setattr(codex_client, '_thread_mcp_servers', lambda *a, **k: {})
    monkeypatch.setattr(codex_client.sys, 'platform', 'linux')
    monkeypatch.setattr(codex_client, '_CODEX_ERROR_TERMINAL_RECHECK_SEC', .01)
    return collect


@pytest.mark.parametrize('thread,turn,confirmed', [
    ('failure-session', 'active-turn', True),
    (None, 'active-turn', False),
    ('failure-session', None, False),
])
async def test_failed_protocol_turn_preserves_exact_terminal_evidence(failure_stream, thread, turn, confirmed):
    from exo.context.provider_contract import recovery_evidence, select_resume_session
    events = await failure_stream([
        {'method': 'error', 'params': {'threadId': 'failure-session', 'turnId': 'active-turn',
            'error': {'message': 'quota exceeded', 'codexErrorInfo': 'UsageLimitExceeded'}}},
        {'method': 'turn/failed', 'params': {'threadId': thread, 'turnId': turn,
            'error': {'message': 'quota exceeded'}}},
    ])
    result = next(e for e in events if e['type'] == 'result')
    assert result['is_error'] and result['terminal_confirmed'] is confirmed
    assert result['error_code'] == 'UsageLimitExceeded'
    evidence = recovery_evidence(result['session_id'], 'codex', result['error'],
        terminal_confirmed=result['terminal_confirmed'], error_code=result['error_code'])
    message = {'id': 1, 'role': 'assistant', 'content': 'partial', 'cc_session_id': result['session_id'],
        'cc_session_mode': 'codex', 'turn_lifecycle_state': 'partial_failed',
        'model_attestation': {'session_recovery': evidence}}
    assert select_resume_session([message], 'codex').can_resume is confirmed


@pytest.mark.parametrize('transport', ['timeout', 'eof'])
@pytest.mark.parametrize('witness_id', [None, 'old-turn', 'active-turn'])
async def test_transport_failure_needs_exact_journal_terminal(failure_stream, transport, witness_id):
    events = [{'method': 'error', 'params': {'error': {'message': 'usage limit exceeded'}}}]
    if transport == 'eof': events.append({'type': 'codex_app_server_eof'})
    witness = {'id': witness_id, 'status': 'failed', 'error': {'message': 'usage limit exceeded'}} if witness_id else None
    output = await failure_stream(events, witness)
    results = [e for e in output if e['type'] == 'result']
    assert len(results) == 1
    assert results[0]['is_error']
    assert bool(results[0].get('terminal_confirmed')) is (witness_id == 'active-turn')


@pytest.mark.parametrize('witness', [None, {'id':'old-turn','status':'completed'},
    {'id':'active-turn','status':'running'}, {'id':'active-turn','status':'completed','error':'failed'},
    {'id':'active-turn','status':'completed','error':None}])
async def test_lost_terminal_recovers_only_exact_successful_native_turn(tmp_path, monkeypatch, witness):
    checks = []
    class Input:
        closed = False
        def is_closing(self): return self.closed
        def close(self): self.closed = True
        def write(self, line):
            request = json.loads(line)
            method = request.get('method')
            if request.get('id') is None: return
            result = {}
            if method == 'thread/start':
                result = {'thread':{'id':'fixture-session'},'model':'gpt-6.1-sol','modelProvider':'openai'}
            elif method == 'turn/start': result = {'turn':{'id':'active-turn'}}
            proc.feed({'id':request['id'],'result':result})
            if method == 'turn/start':
                proc.feed({'method':'item/agentMessage/delta','params':{
                    'threadId':'fixture-session','turnId':'active-turn','delta':'Finished reply.'}})
                # Long-lived thread idle is not completion authority.
                proc.feed({'method':'thread/status/changed','params':{
                    'threadId':'fixture-session','status':{'type':'idle'}}})
        async def drain(self): await asyncio.sleep(0)
    class Process:
        pid = 987654321
        returncode = None
        def __init__(self):
            self.stdin = Input()
            self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        def feed(self, event): self.stdout.feed_data((json.dumps(event)+'\n').encode())
        def terminate(self):
            self.returncode = 0
            self.stdout.feed_eof(); self.stderr.feed_eof()
        kill = terminate
        async def wait(self): return self.returncode
    proc = Process()
    async def spawn(*args, **kwargs): return proc
    async def verify(session, cwd):
        checks.append((session, cwd, proc.returncode))
        if witness is None or witness.get('id') != 'active-turn' or witness.get('status') != 'completed' or witness.get('error'):
            # Allow normal protocol completion only after the negative probe.
            proc.feed({'method':'turn/completed','params':{
                'threadId':'fixture-session','turn':{'id':'active-turn','status':'completed','items':[]}}})
        return witness
    monkeypatch.setattr(codex_client.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(codex_client, '_find_codex_exe', lambda: 'fixture-codex')
    monkeypatch.setattr(codex_client, '_thread_mcp_servers', lambda *a, **k: {})
    monkeypatch.setattr(codex_client.sys, 'platform', 'linux')
    monkeypatch.setattr(codex_client, 'read_codex_last_turn', verify)
    monkeypatch.setattr(codex_client, '_CODEX_COMPLETION_RECHECK_SEC', .01)
    _, stream = await codex_client.run_codex('fixture', str(tmp_path), model='gpt-6.1-sol')
    async with asyncio.timeout(2): events = [event async for event in stream]
    assert checks == [('fixture-session', str(tmp_path), None)]
    result = next(event for event in events if event['type']=='result')
    assert result['terminal_confirmed'] and not result['is_error']
    assert result['result_text']=='Finished reply.'
    recovered = any('recovering its missing completion' in event.get('text','') for event in events)
    assert recovered == bool(witness and witness.get('id')=='active-turn' and witness.get('status')=='completed' and not witness.get('error'))
    assert proc.returncode == 0
