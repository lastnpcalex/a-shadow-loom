"""Mounted Admin service behavior with synthetic files, transports and processes."""
import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

import admin_server as admin
from exo.paths import ROOT
from exo.web import admin_classroom, admin_dream, admin_terminal
from tests.test_usage_activity_integration import admin_client


@pytest.fixture
def dream_fixture(monkeypatch):
    service = admin._dream_service
    config = SimpleNamespace(dream_host='http://127.0.0.1:61122',
                             dream_context_size=32768, dream_idle_timeout_min=7)
    monkeypatch.setattr(admin, '_loom_config', config)
    monkeypatch.setattr(admin, '_child_procs', {})
    monkeypatch.setattr(service, '_dream_last_activity', 0)
    monkeypatch.setattr(service, '_dream_starting', False)
    monkeypatch.setattr(service, '_dream_resolve_pid', lambda: 909)
    monkeypatch.setattr(service, '_dream_proc_mem', lambda pid: (123, 456))
    monkeypatch.setattr(service, '_gpu_vram_for_pid', lambda pid: 100)
    return service, config


@pytest.mark.parametrize('method', ['GET', 'POST'])
@pytest.mark.parametrize('health', [None, {'status': 'ok'},
                                   {'loaded_model': 'fixture.gguf', 'maxtok': 8192}])
async def test_dream_models_through_mounted_routes(monkeypatch, admin_client, dream_fixture, method, health):
    service, config = dream_fixture
    seen = []
    def upstream(request):
        seen.append((request.url.port, request.url.path))
        if request.url.path == '/health':
            return httpx.Response(503 if health is None else 200, json=health)
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': 'fixture.gguf'}]})
        assert request.url.path == '/memory'
        return httpx.Response(200, json={
            'rows': [{'self_mb': 60, 'model_mb': 40, 'context_mb': 15, 'compute_mb': 5},
                     {'host': True, 'self_mb': 12}], 'devices': [{'used_mb': 90}]})
    original = httpx.AsyncClient
    monkeypatch.setattr(admin_dream.httpx, 'AsyncClient', lambda **kw: original(
        transport=httpx.MockTransport(upstream), **kw))
    result = (await admin_client.request(method, '/api/dream-models')).json()
    assert result['running'] == (health is not None)
    assert result['ram_working_set_mb'] == 123
    assert result['ram_cached_mb'] == 456
    assert result['loaded_model'] == ('fixture.gguf' if health is not None else None)
    assert result['maxtok'] == (8192 if health and 'maxtok' in health else 32768)
    assert result['vram_used_mb'] == (90 if health is not None else 100)
    assert result['vram_self_mb'] == (60 if health is not None else 0)
    # A config rebind after router mounting must change the actual probe target.
    monkeypatch.setattr(admin, '_loom_config', SimpleNamespace(**{**vars(config), 'dream_host': 'http://127.0.0.1:61123'}))
    assert (await admin_client.request(method, '/api/dream-models')).json()['host'].endswith(':61123')
    assert {port for port, _ in seen} == {61122, 61123}


async def test_dream_concurrent_start_spawns_once(monkeypatch, tmp_path, admin_client, dream_fixture):
    service, config = dream_fixture
    config.dream_cwd = str(tmp_path)
    monkeypatch.setattr(service, '_dream_cmd', lambda: 'fixture-only-command')
    probe = AsyncMock(side_effect=[None, None, {'status': 'ok'}])
    monkeypatch.setattr(service, '_dream_probe', probe)
    proc = SimpleNamespace(pid=912, poll=lambda: None)
    spawn = Mock(return_value=proc)
    monkeypatch.setattr(admin, '_spawn_detached', spawn)
    monkeypatch.setattr(service, '_ensure_dream_idle_watcher', Mock())
    entered, release = asyncio.Event(), asyncio.Event()
    async def sleep(_):
        entered.set()
        await release.wait()
    monkeypatch.setattr(admin_dream, 'asyncio', SimpleNamespace(sleep=sleep))
    first = asyncio.create_task(admin_client.post('/tools/dream-start'))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = await admin_client.post('/tools/dream-start')
        assert 'already in progress' in second.json()['output']
        assert spawn.call_count == 1
        assert admin._child_procs['dream'] is proc
    finally:
        release.set()
        response = await first
    assert 'ready' in response.json()['output']
    assert service._dream_starting is False


async def test_dream_unload_stops_before_purge(monkeypatch, admin_client, dream_fixture):
    service, _ = dream_fixture
    actions = []
    proc = SimpleNamespace(pid=912, poll=lambda: None,
                           terminate=lambda: actions.append('terminate'))
    admin._child_procs['dream'] = proc
    def run(argv, **kwargs):
        actions.append(argv[3])
        return SimpleNamespace(stdout='stopped', stderr='')
    monkeypatch.setattr(admin, '_run_subprocess', run)
    monkeypatch.setattr(service, '_purge_standby_ram', lambda: actions.append('purge') or 'purged')
    result = (await admin_client.post('/tools/dream-unload')).json()
    assert actions == ['terminate', 'llama-diffusion-gemma-server.exe',
                       'llama-diffusion-gemma-visual-server.exe', 'purge']
    assert result['status'] == 'ok' and 'purged' in result['output']
    assert 'dream' not in admin._child_procs


def test_watcher_before_event_loop_does_not_disable_later_start():
    service = admin_dream.DreamService(config=lambda: None, child_procs=lambda: {},
        run_subprocess=Mock(), spawn=Mock(), llama_port=lambda: 61111)
    service._ensure_dream_idle_watcher()
    assert service._idle_task is None
    async def run():
        service._ensure_dream_idle_watcher()
        task = service._idle_task
        assert task is not None
        service._ensure_dream_idle_watcher()
        assert service._idle_task is task
        await service.close()
        assert task.done() and task.cancelled()
        service._ensure_dream_idle_watcher()
        assert service._idle_task is not task
        await service.close()
    asyncio.run(run())


async def test_admin_lifespan_drains_only_its_watcher(monkeypatch):
    proc = SimpleNamespace(terminate=Mock(), kill=Mock())
    monkeypatch.setattr(admin, '_child_procs', {'dream': proc})
    service = admin._dream_service
    assert service._idle_task is None
    async with admin.app.router.lifespan_context(admin.app):
        service._ensure_dream_idle_watcher()
        task = service._idle_task
        await asyncio.sleep(0)
    assert task.done() and task.cancelled()
    assert service._idle_task is None
    proc.terminate.assert_not_called()
    proc.kill.assert_not_called()


@pytest.fixture
def classroom_root(monkeypatch, tmp_path):
    controller = tmp_path / 'services/classroomctl.py'
    controller.parent.mkdir()
    controller.write_text('# synthetic controller', encoding='utf-8')
    monkeypatch.setenv('FACULTYOPS_ROOT', str(tmp_path))
    return controller


@pytest.mark.parametrize('path,payload,argv_tail', [
    ('/tools/classroom-services', None, ['--json']),
    ('/tools/classroom-services/LABS/SERVICE-START', {}, ['labs', 'service-start', '--json']),
    ('/tools/classroom-tunnel-provision', {'feature': ' RADIS '}, ['radis', 'provision', '--json']),
])
async def test_classroom_registered_routes(monkeypatch, admin_client, classroom_root, path, payload, argv_tail):
    proc = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b'{"fixture":true}', b'')))
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(admin_classroom, 'asyncio', SimpleNamespace(
        create_subprocess_exec=spawn, subprocess=asyncio.subprocess, wait_for=asyncio.wait_for, TimeoutError=TimeoutError))
    response = await admin_client.request('GET' if payload is None else 'POST', path, json=payload)
    assert response.status_code == 200 and response.json() == {'fixture': True}
    assert spawn.call_args.args == (sys.executable, str(classroom_root), *argv_tail)
    assert spawn.call_args.kwargs['cwd'] == str(classroom_root.parent.parent)
    assert spawn.call_args.kwargs['creationflags'] == getattr(subprocess, 'CREATE_NO_WINDOW', 0)


async def test_classroom_serializes_actions_and_releases_lock(monkeypatch, admin_client, classroom_root):
    entered, release = asyncio.Event(), asyncio.Event()
    async def communicate():
        entered.set()
        await release.wait()
        return b'{"ok":true}', b''
    proc = SimpleNamespace(returncode=0, communicate=communicate)
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(admin_classroom, 'asyncio', SimpleNamespace(
        create_subprocess_exec=spawn, subprocess=asyncio.subprocess, wait_for=asyncio.wait_for, TimeoutError=TimeoutError))
    first = asyncio.create_task(admin_client.post('/tools/classroom-services/labs/launch'))
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(admin_client.post('/tools/classroom-services/radis/launch'))
        await asyncio.sleep(0)
        assert spawn.await_count == 1
    finally:
        release.set()
        responses = await asyncio.gather(first, *([second] if second else []))
    assert all(r.status_code == 200 for r in responses)
    assert spawn.await_count == 2


@pytest.mark.parametrize('failure,status', [('timeout', 504), ('invalid', 502), ('exit', 409)])
async def test_classroom_failure_responses(monkeypatch, admin_client, classroom_root, failure, status):
    proc = SimpleNamespace(returncode=1 if failure == 'exit' else 0,
        communicate=AsyncMock(side_effect=asyncio.TimeoutError()) if failure == 'timeout'
                    else AsyncMock(return_value=(b'not-json' if failure == 'invalid' else b'{"ok":false}', b'')),
        kill=Mock(), wait=AsyncMock())
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(admin_classroom, 'asyncio', SimpleNamespace(
        create_subprocess_exec=spawn, subprocess=asyncio.subprocess, wait_for=asyncio.wait_for, TimeoutError=TimeoutError))
    response = await admin_client.post('/tools/classroom-services/labs/launch')
    assert response.status_code == status
    if failure == 'timeout':
        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()
    invalid = await admin_client.post('/tools/classroom-services/not-a-service/launch')
    assert invalid.status_code == 404
    assert spawn.await_count == 1


async def test_disk_and_system_specs_keep_resource_root(monkeypatch, tmp_path, admin_client):
    service = admin._diagnostics_service
    assert service.root == ROOT
    tmp_path = tmp_path / 'diagnostics'
    tmp_path.mkdir()
    monkeypatch.setattr(service, 'root', tmp_path)
    (tmp_path / 'fixture.db').write_bytes(b'x' * 1048576)
    (tmp_path / 'fixture.db-wal').write_bytes(b'x' * 524288)
    response = await admin_client.post('/tools/disk-usage')
    assert response.json() == {'status': 'ok', 'output': 'fixture.db: 1.0 MB\nfixture.db-wal: 0.5 MB'}
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        command = argv[-1]
        if argv[0] == 'nvidia-smi':
            output = 'Fixture GPU, 8192, 2048, 6144, 555'
        elif 'MaxClockSpeed' in command:
            output = json.dumps({'Name': 'Fixture CPU', 'NumberOfCores': 8,
                                 'NumberOfLogicalProcessors': 16, 'MaxClockSpeed': 4000})
        elif 'LoadPercentage' in command:
            output = '25'
        else:
            assert 'Win32_OperatingSystem' in command
            output = json.dumps({'TotalVisibleMemorySize': 16777216, 'FreePhysicalMemory': 8388608})
        return SimpleNamespace(stdout=output, returncode=0)
    monkeypatch.setattr(admin, '_run_subprocess', run)
    report = (await admin_client.post('/tools/system-specs')).json()
    assert report['status'] == 'ok_html'
    assert all(text in report['output'] for text in ['Fixture CPU', 'Fixture GPU', '4.00 GHz', '8 Cores / 16 Threads', '16.00 GB'])
    assert len(calls) == 4
    assert all(kwargs['cwd'] == str(tmp_path) for _, kwargs in calls)


async def test_ttyd_command_paths_status_and_stop(monkeypatch, tmp_path, admin_client):
    service = admin._terminal_service
    assert service.root == ROOT
    (tmp_path / 'bin').mkdir()
    executable = tmp_path / 'bin/ttyd.exe'
    executable.touch()
    (tmp_path / 'certs').mkdir()
    cert, key = tmp_path / 'certs/cert.pem', tmp_path / 'certs/key.pem'
    cert.touch()
    key.touch()
    monkeypatch.setenv('TTYD_EXE', '')
    monkeypatch.delenv('LOOM_SSL_CERT', raising=False)
    monkeypatch.delenv('LOOM_SSL_KEY', raising=False)
    monkeypatch.setattr(service, 'root', tmp_path)
    monkeypatch.setattr(service, 'port', 61125)
    monkeypatch.setattr(service, 'host', '127.0.0.1')
    monkeypatch.setattr(service, 'credential', 'fixture:only')
    monkeypatch.setattr(service, '_port_in_use', lambda port: False)
    monkeypatch.setattr(admin, '_child_procs', {})
    proc = SimpleNamespace(pid=913, poll=lambda: None, kill=Mock())
    spawn = Mock(return_value=proc)
    monkeypatch.setattr(admin_terminal, 'subprocess', SimpleNamespace(Popen=spawn))
    monkeypatch.setattr(admin_terminal, 'asyncio', SimpleNamespace(sleep=AsyncMock()))
    response = (await admin_client.post('/tools/ttyd-start', json={'shell': 'cmd'})).json()
    assert response['status'] == 'ok'
    assert spawn.call_args.args == ([str(executable), '-p', '61125', '-i', '127.0.0.1', '-W',
        '-c', 'fixture:only', '-S', '-C', str(cert), '-K', str(key), 'cmd.exe'],)
    assert spawn.call_args.kwargs['cwd'] == str(tmp_path)
    assert spawn.call_args.kwargs['creationflags'] & 0x08000000
    # The parent's log handle must be closed even though the child owns its copy.
    assert spawn.call_args.kwargs['stdout'].closed
    assert admin._child_procs['ttyd'] is proc
    monkeypatch.setattr(service, '_port_in_use', lambda port: True)
    status = (await admin_client.get('/api/ttyd-status')).json()
    assert status['running'] and status['ssl'] and status['auth']
    assert status['pid'] == 913 and status['port'] == 61125
    run = Mock(return_value=SimpleNamespace(stdout='fixture stopped', stderr=''))
    monkeypatch.setattr(admin, '_run_subprocess', run)
    assert (await admin_client.post('/tools/ttyd-stop')).json()['status'] == 'ok'
    proc.kill.assert_called_once()
    assert 'ttyd' not in admin._child_procs
    assert run.call_args.args[0] == ['taskkill', '/F', '/IM', 'ttyd.exe', '/T']


async def test_socket_terminal_routes_output_and_cleans_up(monkeypatch, tmp_path):
    service = admin._terminal_service
    monkeypatch.setattr(service, 'root', tmp_path)
    monkeypatch.setattr(admin, '_child_procs', {})
    proc = SimpleNamespace(stdout=SimpleNamespace(read=lambda count: b'fixture output'),
        stdin=SimpleNamespace(write=Mock(), flush=Mock()), poll=lambda: None,
        terminate=Mock(), wait=Mock())
    spawn = Mock(return_value=proc)
    monkeypatch.setattr(admin_terminal, 'subprocess', SimpleNamespace(Popen=spawn, PIPE=-1, STDOUT=-2, CREATE_NO_WINDOW=0x08000000))
    socket = SimpleNamespace(accept=AsyncMock(), send_text=AsyncMock(),
                             receive_text=AsyncMock(side_effect=RuntimeError('fixture disconnect')))
    endpoint = next(r.endpoint for r in admin.app.routes if getattr(r, 'path', '') == '/ws/terminal')
    await endpoint(socket)
    socket.accept.assert_awaited_once()
    socket.send_text.assert_awaited_once_with('fixture output')
    assert spawn.call_args.kwargs['cwd'] == str(tmp_path)
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once()
    assert not admin._child_procs


@pytest.mark.parametrize('running', [False, True])
async def test_database_selection_persists_before_optional_restart(monkeypatch, tmp_path, admin_client, running):
    service = admin._database_service
    monkeypatch.setattr(service, 'root', tmp_path)
    (tmp_path / 'selected.db').touch()
    config_file = tmp_path / 'config.json'
    config_file.write_text(json.dumps({'db_path': 'previous.db', 'fixture_setting': 42}), encoding='utf-8')
    monkeypatch.setattr(admin, 'INSTANCES', {'main': {'db': 'previous.db'}})
    proc = SimpleNamespace(returncode=None if running else 0, poll=Mock())
    monkeypatch.setattr(admin, '_child_procs', {'main': proc})
    async def restart(name):
        assert name == 'main'
        assert json.loads(config_file.read_text(encoding='utf-8')) == {'db_path': 'selected.db', 'fixture_setting': 42}
        assert admin.INSTANCES['main']['db'] == 'selected.db'
    restart_mock = AsyncMock(side_effect=restart)
    monkeypatch.setattr(admin._process_service, 'action_restart', restart_mock)
    response = await admin_client.post('/api/change-db', json={'db_name': 'selected.db'})
    assert response.status_code == 200
    assert response.json() == {'status': 'success', 'db': 'selected.db', 'restarted': running}
    assert restart_mock.await_count == int(running)
    assert json.loads(config_file.read_text(encoding='utf-8'))['db_path'] == 'selected.db'


async def test_database_selection_rejects_missing_and_write_failure(monkeypatch, tmp_path, admin_client):
    from exo.web import admin_database
    service = admin._database_service
    monkeypatch.setattr(service, 'root', tmp_path)
    monkeypatch.setattr(admin, 'INSTANCES', {'main': {'db': 'previous.db'}})
    monkeypatch.setattr(admin, '_child_procs', {})
    restart = AsyncMock()
    monkeypatch.setattr(admin._process_service, 'action_restart', restart)
    assert (await admin_client.post('/api/change-db', json={'db_name': 'missing.db'})).status_code == 400
    (tmp_path / 'selected.db').touch()
    def fail(*args, **kwargs):
        raise OSError('fixture config write denied')
    monkeypatch.setattr(admin_database, 'open', fail, raising=False)
    response = await admin_client.post('/api/change-db', json={'db_name': 'selected.db'})
    assert response.status_code == 500 and 'fixture config write denied' in response.json()['error']
    assert admin.INSTANCES['main']['db'] == 'previous.db'
    restart.assert_not_awaited()
