"""Isolated Claude OAuth router checks; never run Claude or contact a host."""

import asyncio
from contextlib import asynccontextmanager
import queue
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
import httpx
import pytest

from exo.web import admin_claude_auth as auth
from tests.test_usage_activity_integration import admin_client


class Output:
    def __init__(self, lines):
        self.lines = queue.Queue()
        self.closed = False
        for line in lines:
            self.lines.put(line)

    def __iter__(self):
        while (line := self.lines.get()) is not None:
            yield line

    def close(self):
        self.closed = True


class Input:
    def __init__(self):
        self.writes = []
        self.flushed = False
        self.closed = False
        self.error = None

    def write(self, value):
        if self.error:
            raise self.error
        self.writes.append(value)

    def flush(self):
        self.flushed = True

    def close(self):
        self.closed = True


class Process:
    def __init__(self, lines=('Open browser\n', 'https://claude.com/oauth/fixture\n')):
        self.stdout = Output(lines)
        self.stdin = Input()
        self.returncode = None
        self.kills = 0
        self.waits = 0
        self.finished = threading.Event()

    def poll(self):
        return self.returncode

    def finish(self, rc):
        self.returncode = rc
        self.finished.set()
        self.stdout.lines.put(None)

    def kill(self):
        self.kills += 1
        self.finish(-9)

    def wait(self, timeout=None):
        self.waits += 1
        assert self.finished.wait(2), 'fake process was not stopped before reaping'
        return self.returncode


@pytest.fixture
async def auth_api(monkeypatch, tmp_path):
    runner = Mock(return_value=subprocess.CompletedProcess([], 1, '', 'unauthorized'))
    processes = []

    def launch(*args, **kwargs):
        proc = Process()
        processes.append(proc)
        return proc

    popen = Mock(side_effect=launch)
    monkeypatch.setattr(auth.subprocess, 'Popen', popen)
    monkeypatch.setattr(auth, '_URL_POLL_SECONDS', .001)
    service = auth.ClaudeAuthService(run_subprocess=runner, root=tmp_path)

    @asynccontextmanager
    async def lifespan(app):
        yield
        await service.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(service.router())

    @app.get('/ping')
    async def ping():
        return {'alive': True}

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://auth.fixture') as client:
            yield service, client, runner, popen, processes, tmp_path


@pytest.mark.parametrize('rc,stdout,stderr,expected', [
    (0, ' auth ok \n', '', {'status': 'ok', 'output': 'auth ok', 'exit_code': 0}),
    (7, 'out\n', 'err\n', {'status': 'error', 'output': 'out\nerr', 'exit_code': 7}),
    (1, None, None, {'status': 'error', 'output': '(no output)', 'exit_code': 1}),
])
async def test_auth_status_shapes_and_runner_contract(auth_api, rc, stdout, stderr, expected):
    service, client, runner, popen, processes, root = auth_api
    runner.return_value = subprocess.CompletedProcess([], rc, stdout, stderr)
    response = await client.post('/tools/auth-status')
    assert response.status_code == 200
    assert response.json() == expected
    runner.assert_called_once_with(['claude', '-p', 'respond with only: auth ok'],
                                   capture_output=True, text=True, timeout=15, cwd=str(root))
    popen.assert_not_called()


@pytest.mark.parametrize('error,output', [
    (subprocess.TimeoutExpired('claude', 15), 'Timed out after 15s'),
    (OSError('fixture unavailable'), 'fixture unavailable'),
])
async def test_auth_status_exceptions(auth_api, error, output):
    _, client, runner, *_ = auth_api
    runner.side_effect = error
    response = await client.post('/tools/auth-status')
    assert response.status_code == 200
    assert response.json() == {'status': 'error', 'output': output}


async def test_admin_mount_resolves_live_runner(monkeypatch, admin_client):
    import admin_server
    from exo.paths import ROOT
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, 'mounted fixture', '')
    monkeypatch.setattr(admin_server, '_run_subprocess', run)
    monkeypatch.setattr(admin_server._claude_auth_service, '_closed', False)
    response = await admin_client.post('/tools/auth-status')
    assert response.status_code == 200
    assert response.json() == {'status': 'ok', 'output': 'mounted fixture', 'exit_code': 0}
    assert calls[0][1]['cwd'] == str(ROOT)


@pytest.mark.parametrize('path', ['/tools/auth-status', '/tools/auth-refresh'])
async def test_blocked_probe_keeps_admin_responsive(auth_api, path):
    """A blocked runner can finish only after the event loop serves another route."""
    _, client, runner, *_ = auth_api
    entered, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(2), 'Admin event loop blocked in status subprocess'
        return subprocess.CompletedProcess([], 0, 'ok', '')

    runner.side_effect = blocked
    pending = asyncio.create_task(client.post(path))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert (await client.get('/ping')).json() == {'alive': True}
        assert not pending.done()
        release.set()
        response = await pending
        assert response.status_code == 200
        assert response.json()['status'] == 'ok'
    finally:
        release.set()
        await pending


async def test_already_authorized_short_circuits(auth_api):
    _, client, runner, popen, _, root = auth_api
    runner.return_value = subprocess.CompletedProcess([], 0, '  ' + 'x' * 120 + '\n', '')
    response = await client.post('/tools/auth-refresh')
    assert response.json() == {
        'status': 'ok',
        'output': 'Auth is already working. Claude responded: ' + 'x' * 100 + '\n\nNo refresh needed.',
    }
    runner.assert_called_once_with(['claude', '-p', 'respond with only: ok'],
                                   capture_output=True, text=True, timeout=15, cwd=str(root))
    popen.assert_not_called()
    assert (await client.get('/tools/auth-login-status')).json() == {
        'status': 'idle', 'output': 'No login in progress.',
    }


async def test_login_url_launch_and_code_submission(auth_api):
    _, client, _, popen, processes, _ = auth_api
    response = await client.post('/tools/auth-refresh')
    assert response.status_code == 200
    assert response.json() == {
        'status': 'login_started',
        'output': 'Login flow started. Tap the link below to authenticate:\n\n'
                  '(The process is waiting — once you complete login in the browser, it will finish automatically.)',
        'url': 'https://claude.com/oauth/fixture',
    }
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE, text=True)
    if sys.platform == 'win32':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
    popen.assert_called_once_with(['claude', 'auth', 'login'], **kwargs)
    assert (await client.get('/tools/auth-login-status')).json() == {
        'status': 'waiting', 'output': 'Still waiting for you to authenticate...',
    }
    response = await client.post('/tools/auth-submit-code', json={'code': '  fixture-code  '})
    assert response.json() == {'status': 'ok', 'output': 'Code submitted — waiting for tokens…'}
    assert processes[0].stdin.writes == ['fixture-code\n']
    assert processes[0].stdin.flushed


@pytest.mark.parametrize('code', [None, '', '  '])
async def test_empty_code_and_stdin_failure(auth_api, code):
    _, client, _, _, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    response = await client.post('/tools/auth-submit-code', json={'code': code})
    assert response.json() == {'status': 'error', 'output': 'No code provided.'}
    assert not processes[0].stdin.writes
    processes[0].stdin.error = BrokenPipeError('fixture pipe')
    response = await client.post('/tools/auth-submit-code', json={'code': 'fixture'})
    assert response.json() == {'status': 'error', 'output': 'Stdin write failed: fixture pipe'}


async def test_no_login_code_and_wrong_route_methods(auth_api):
    _, client, *_ = auth_api
    assert (await client.post('/tools/auth-submit-code', json={'code': 'fixture'})).json() == {
        'status': 'error', 'output': 'No login in progress.',
    }
    for method, path in [('GET', '/tools/auth-status'), ('GET', '/tools/auth-refresh'),
                         ('POST', '/tools/auth-login-status'), ('GET', '/tools/auth-submit-code')]:
        assert (await client.request(method, path)).status_code == 405


@pytest.mark.parametrize('rc', [0, 3])
async def test_login_completion_reaps_and_returns_idle_next(auth_api, rc):
    service, client, _, _, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    reader = service._login.reader
    proc = processes[0]
    proc.finish(rc)
    response = await client.get('/tools/auth-login-status')
    assert response.json() == {
        'status': 'ok' if rc == 0 else 'error',
        'output': 'Login successful!' if rc == 0 else 'Login failed (exit code 3).',
    }
    assert proc.waits == 1 and proc.kills == 0
    assert not reader.is_alive() and proc.stdin.closed and proc.stdout.closed
    assert (await client.get('/tools/auth-login-status')).json()['status'] == 'idle'


async def test_submit_after_completion_reaps(auth_api):
    _, client, _, _, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    processes[0].finish(0)
    assert (await client.post('/tools/auth-submit-code', json={'code': 'fixture'})).json() == {
        'status': 'error', 'output': 'Login process already exited.',
    }
    assert processes[0].waits == 1


async def test_replacement_reaps_previous_reader(auth_api):
    service, client, _, _, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    old_reader = service._login.reader
    await client.post('/tools/auth-refresh')
    assert len(processes) == 2
    assert processes[0].kills == processes[0].waits == 1
    assert not old_reader.is_alive()
    assert processes[1].kills == processes[1].waits == 0


async def test_refresh_short_circuit_reaps_existing_attempt(auth_api):
    service, client, runner, popen, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    reader = service._login.reader
    runner.return_value = subprocess.CompletedProcess([], 0, 'ok', '')
    assert (await client.post('/tools/auth-refresh')).json()['status'] == 'ok'
    assert popen.call_count == 1
    assert processes[0].kills == processes[0].waits == 1
    assert not reader.is_alive()
    assert (await client.get('/tools/auth-login-status')).json()['status'] == 'idle'


async def test_cancelled_url_request_retains_login_for_shutdown(auth_api, monkeypatch):
    service, client, _, popen, processes, _ = auth_api
    launched = asyncio.Event()
    launch = popen.side_effect

    def notify_launch(*args, **kwargs):
        proc = launch(*args, **kwargs)
        launched.set()
        return proc

    popen.side_effect = notify_launch
    monkeypatch.setattr(auth, '_URL_POLL_SECONDS', 3600)
    pending = asyncio.create_task(client.post('/tools/auth-refresh'))
    try:
        await asyncio.wait_for(launched.wait(), 2)
        reader = service._login.reader
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await service.close()
        assert processes[0].kills == processes[0].waits == 1
        assert not reader.is_alive()
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize('failure', ['empty', 'wrong-url', 'launch'])
async def test_no_url_or_launch_failure(auth_api, failure):
    service, client, runner, popen, processes, _ = auth_api
    runner.side_effect = subprocess.TimeoutExpired('claude', 15)
    if failure == 'launch':
        popen.side_effect = OSError('fixture launch failed')
        output = 'fixture launch failed'
    else:
        lines = [] if failure == 'empty' else ['https://example.org/wrong\n', 'not Claude\n']
        proc = Process(lines)
        processes.append(proc)
        popen.side_effect = None
        popen.return_value = proc
        output = 'Could not get login URL.\n\nOutput:\n' + '\n'.join(line.strip() for line in lines)
    response = await client.post('/tools/auth-refresh')
    assert response.status_code == 200
    assert response.json() == {'status': 'error', 'output': output}
    assert service._login is None
    if failure != 'launch':
        assert proc.kills == proc.waits == 1
        assert proc.stdout.closed and proc.stdin.closed


async def test_close_settles_only_service_owned_login_and_is_idempotent(auth_api):
    service, client, runner, _, processes, root = auth_api
    other = auth.ClaudeAuthService(run_subprocess=runner, root=root)
    try:
        await client.post('/tools/auth-refresh')
        await other.tool_auth_refresh()
        owned, unrelated = processes
        reader = service._login.reader
        await service.close()
        await service.close()
        assert owned.kills == owned.waits == 1
        assert owned.stdout.closed and owned.stdin.closed and not reader.is_alive()
        assert unrelated.kills == unrelated.waits == 0
        assert (await client.get('/tools/auth-login-status')).json()['status'] == 'idle'
        assert (await client.post('/tools/auth-refresh')).json() == {
            'status': 'error', 'output': 'Auth service is closed.',
        }
    finally:
        await other.close()


async def test_app_shutdown_reaps_owned_login(auth_api):
    service, client, _, _, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    reader = service._login.reader
    # The fixture composes this same close hook into its FastAPI lifespan.
    async with FastAPI(lifespan=_closing_lifespan(service)).router.lifespan_context(None):
        assert processes[0].kills == 0
    assert processes[0].kills == processes[0].waits == 1
    assert not reader.is_alive()


def _closing_lifespan(service):
    @asynccontextmanager
    async def lifespan(app):
        yield
        await service.close()
    return lifespan


@pytest.mark.parametrize('action', ['close', 'status', 'refresh', 'submit'])
async def test_inherited_pipe_does_not_hang_cleanup_or_allow_replacement(auth_api, monkeypatch, action):
    service, client, _, popen, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    proc = processes[0]
    # The login parent has exited, but a hypothetical descendant retains stdout.
    # Do not send the fake EOF until the finally block.
    proc.returncode = 0
    proc.finished.set()
    monkeypatch.setattr(auth, '_READER_JOIN_SECONDS', .01)
    try:
        async with asyncio.timeout(.5):
            if action == 'close':
                with pytest.raises(RuntimeError, match='cleanup is incomplete'):
                    await service.close()
            else:
                method, path, kwargs = {
                    'status': ('GET', '/tools/auth-login-status', {}),
                    'refresh': ('POST', '/tools/auth-refresh', {}),
                    'submit': ('POST', '/tools/auth-submit-code', {'json': {'code': 'fixture'}}),
                }[action]
                response = (await client.request(method, path, **kwargs)).json()
                assert response['status'] == 'error'
                assert 'cleanup is incomplete' in response['output']
        assert service._login.process is proc
        assert service._login.reader.is_alive() and service._login.reader.daemon
        assert not proc.stdout.closed
        assert (await client.post('/tools/auth-refresh')).json()['status'] == 'error'
        assert popen.call_count == 1
    finally:
        proc.stdout.lines.put(None)
        await service.close()
    assert service._login is None


async def test_repeated_cleanup_cancellation_retains_actual_reader(auth_api, monkeypatch):
    service, client, _, _, processes, _ = auth_api
    await client.post('/tools/auth-refresh')
    proc = processes[0]
    proc.returncode = 0
    proc.finished.set()
    reader = service._login.reader
    entered = threading.Event()
    original_join = reader.join
    def join(seconds):
        entered.set()
        return original_join(seconds)
    monkeypatch.setattr(reader, 'join', join)
    monkeypatch.setattr(auth, '_READER_JOIN_SECONDS', .2)
    try:
        for _ in range(2):
            entered.clear()
            closing = asyncio.create_task(service.close())
            assert await asyncio.to_thread(entered.wait, 1)
            closing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert service._login.reader is reader and reader.is_alive()
            assert not proc.stdout.closed
            assert (await client.get('/ping')).json() == {'alive': True}
    finally:
        proc.stdout.lines.put(None)
        await service.close()
    assert not reader.is_alive() and proc.stdout.closed


@pytest.mark.parametrize('path', ['/tools/auth-status', '/tools/auth-refresh'])
async def test_cancelled_probe_is_joined_by_shutdown(auth_api, path):
    service, client, runner, _, _, _ = auth_api
    entered, release = threading.Event(), threading.Event()
    def probe(*args, **kwargs):
        entered.set()
        assert release.wait(2), 'fixture probe was not released'
        return subprocess.CompletedProcess([], 0, 'ok', '')
    runner.side_effect = probe
    request = asyncio.create_task(client.post(path))
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        for _ in range(3):
            queued = asyncio.create_task(client.post(path))
            await asyncio.sleep(0)
            queued.cancel()
            await asyncio.gather(queued, return_exceptions=True)
        assert runner.call_count == 1
        closing = asyncio.create_task(service.close())
        await asyncio.sleep(0)
        assert not closing.done()
        assert len(service._probes) == 1
    finally:
        release.set()
        if closing is not None:
            await closing
        await asyncio.gather(request, return_exceptions=True)
    assert not service._probes


async def test_cancelled_executor_queued_probe_never_invokes_runner(auth_api, monkeypatch):
    service, client, runner, _, _, _ = auth_api
    loop = asyncio.get_running_loop()
    release = threading.Event()
    queued = asyncio.Event()
    executor = ThreadPoolExecutor(max_workers=1)
    blocker = executor.submit(release.wait, 2)
    async def to_thread(function, *args, **kwargs):
        queued.set()
        return await loop.run_in_executor(executor, partial(function, *args, **kwargs))
    facade = SimpleNamespace(**{name: getattr(asyncio, name) for name in
        ['Lock', 'create_task', 'shield', 'gather', 'sleep', 'CancelledError']}, to_thread=to_thread)
    monkeypatch.setattr(auth, 'asyncio', facade)
    pending = asyncio.create_task(client.post('/tools/auth-status'))
    try:
        await asyncio.wait_for(queued.wait(), 1)
        runner.assert_not_called()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await service.close()
    finally:
        release.set()
        await asyncio.to_thread(executor.shutdown, wait=True)
        await asyncio.gather(pending, return_exceptions=True)
    assert blocker.done()
    runner.assert_not_called()
