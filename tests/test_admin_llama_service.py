"""Llama planning and mounted controls over synthetic models/processes only."""
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from exo.web import admin_llama, admin_sidecar_process
from exo.web.admin_llama import LlamaService


@pytest.fixture
def fixture_service(tmp_path, monkeypatch):
    models = tmp_path / 'models'
    models.mkdir()
    (tmp_path / 'bin').mkdir()
    exe = tmp_path / 'bin/llama-server.exe'
    exe.touch()
    cfg = SimpleNamespace(llama_model='fixture-8b.gguf', llama_models_dir=str(models),
        llama_server_exe='bin/llama-server.exe', llama_host='http://127.0.0.1:61131',
        llama_chat_template_file='template.jinja', load=Mock())
    cfg.llama_host_url = lambda: cfg.llama_host
    state = {'config': cfg, 'processes': {}}
    spawn = Mock(return_value=SimpleNamespace(pid=831, poll=lambda: None, terminate=Mock()))
    run = Mock(return_value=SimpleNamespace(stdout='fixture stopped', stderr='', returncode=0))
    service = LlamaService(config=lambda: state['config'], child_procs=lambda: state['processes'],
        run_subprocess=run, spawn=spawn, root=tmp_path)
    app = FastAPI()
    app.include_router(service.router())
    for name in ['LLAMA_LAUNCH_CMD', 'LLAMA_MODEL']:
        monkeypatch.delenv(name, raising=False)
    return service, app, state, spawn, run


def test_command_keeps_paths_options_and_repeated_config_resolution(fixture_service):
    service, _, state, _, _ = fixture_service
    cfg = state['config']
    (service.root / 'template.jinja').write_text('fixture', encoding='utf-8')
    settings = {'ctx_size': 8192, 'ngl': 12, 'flash_attn': True, 'kv_quant': 'q8_0',
        'threads': 8, 'batch': 512, 'ubatch': 128, 'mlock': True,
        'mmproj': 'fixture-projector.gguf', 'extra_args': '--fixture-option'}
    service.model_config_path.write_text(json.dumps({cfg.llama_model: settings}), encoding='utf-8')
    command = service.build_command()
    expected = (f'"{service.root / "bin/llama-server.exe"}" -m "{Path(cfg.llama_models_dir) / cfg.llama_model}"'
        ' --port 61131 --ctx-size 8192 --parallel 1 -ngl 12 --flash-attn on'
        ' --cache-type-k q8_0 --cache-type-v q8_0 --threads 8 --batch 512 --ubatch 128 --mlock'
        f' --mmproj "{Path(cfg.llama_models_dir) / "fixture-projector.gguf"}"'
        f' --jinja --chat-template-file "{service.root / "template.jinja"}" --fixture-option')
    assert command == expected
    cfg.llama_host = 'http://127.0.0.1:61132'
    assert ' --port 61132 ' in service.build_command()
    assert service.port() == 61132
    assert service.models_dir() == Path(cfg.llama_models_dir)
    cfg.load.assert_called()


def test_template_override_and_missing_executable(fixture_service):
    service, _, state, _, _ = fixture_service
    cfg = state['config']
    (service.root / 'template.jinja').touch()
    settings = service._get_model_config(cfg.llama_model)
    settings['extra_args'] = '--chat-template fixture'
    service.model_config_path.write_text(json.dumps({cfg.llama_model: settings}), encoding='utf-8')
    assert '--chat-template fixture' in service.build_command()
    assert '--chat-template-file' not in service.build_command()
    cfg.llama_server_exe = str(service.root / 'missing.exe')
    with pytest.raises(FileNotFoundError, match='llama_server_exe'):
        service.build_command()


def test_env_launch_override_and_adjacent_binary_fallback(monkeypatch, fixture_service):
    service, _, state, _, _ = fixture_service
    monkeypatch.setenv('LLAMA_LAUNCH_CMD', 'fixture-only-launch')
    assert service.build_command() == 'fixture-only-launch'
    state['config'].load.assert_not_called()
    monkeypatch.delenv('LLAMA_LAUNCH_CMD')
    monkeypatch.setattr(admin_llama.shutil, 'which', lambda exe: None)
    state['config'].llama_server_exe = 'llama-server'
    assert str(service.root / 'bin/llama-server.exe') in service.build_command()


async def test_model_listing_follows_config_and_registry_rebind(monkeypatch, fixture_service):
    service, app, state, _, _ = fixture_service
    directory = service.models_dir()
    (directory / 'b.gguf').touch()
    (directory / 'a.gguf').touch()
    (directory / 'mmproj-fixture.gguf').touch()
    original = httpx.AsyncClient
    requests = []
    def upstream(request):
        requests.append(request.url.port)
        return httpx.Response(200, json={'data': [{'id': 'loaded-fixture'}]})
    async with original(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
        monkeypatch.setattr(admin_llama.httpx, 'AsyncClient', lambda **kw: original(
            transport=httpx.MockTransport(upstream), **kw))
        response = (await client.get('/api/llama-models')).json()
        assert response == {'models': ['a.gguf', 'b.gguf'], 'configured': 'fixture-8b.gguf', 'loaded': ['loaded-fixture']}
        assert 'mmproj-fixture.gguf' in (await client.post('/tools/llama-models')).json()['output']
        new_models = service.root / 'other-models'
        new_models.mkdir()
        (new_models / 'new.gguf').touch()
        cfg = SimpleNamespace(llama_model='new.gguf', llama_models_dir=str(new_models),
            llama_host='http://127.0.0.1:61133', llama_host_url=lambda: 'http://127.0.0.1:61133', load=Mock())
        state['config'] = cfg
        response = (await client.get('/api/llama-models')).json()
        assert response['models'] == ['new.gguf'] and response['configured'] == 'new.gguf'
        assert requests == [61131, 61133]


async def test_second_start_during_warmup_does_not_replace_process(monkeypatch, fixture_service):
    service, app, state, spawn, _ = fixture_service
    entered, release = asyncio.Event(), asyncio.Event()
    async def sleep(seconds):
        entered.set()
        await release.wait()
    original = httpx.AsyncClient
    healthy = False
    def upstream(request):
        return httpx.Response(200 if healthy else 503)
    async with original(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
        monkeypatch.setattr(admin_llama.httpx, 'AsyncClient', lambda **kw: original(
            transport=httpx.MockTransport(upstream), **kw))
        monkeypatch.setattr(admin_llama, 'asyncio', SimpleNamespace(sleep=sleep))
        first = asyncio.create_task(client.post('/tools/llama-start'))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            process = state['processes']['llama']
            second = (await client.post('/tools/llama-start')).json()
            assert 'already in progress' in second['output']
            assert spawn.call_count == 1
            assert state['processes']['llama'] is process
            healthy = True
        finally:
            release.set()
            response = await first
        assert 'ready after 1s' in response.json()['output']


async def test_restart_unload_and_clear_vram_use_current_process_registry(monkeypatch, fixture_service):
    service, app, state, spawn, run = fixture_service
    old = SimpleNamespace(pid=830, poll=lambda: None, terminate=Mock())
    state['processes'] = {'llama': old}
    original = httpx.AsyncClient
    # Restart checks the stopped port, then Start sees down, then ready.
    replies = iter([503, 503, 200, 200])
    async with original(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
        monkeypatch.setattr(admin_llama.httpx, 'AsyncClient', lambda **kw: original(
            transport=httpx.MockTransport(lambda r: httpx.Response(next(replies))), **kw))
        monkeypatch.setattr(admin_llama, 'asyncio', SimpleNamespace(sleep=AsyncMock()))
        assert (await client.post('/tools/llama-restart', params={'model': 'replacement-8b.gguf'})).json()['status'] == 'ok'
        old.terminate.assert_called_once()
        assert 'replacement-8b.gguf' in spawn.call_args.args[0]
        replacement = state['processes']['llama']
        assert (await client.post('/tools/llama-unload')).json()['status'] == 'ok'
        replacement.terminate.assert_called_once()
        assert 'llama' not in state['processes']
        state['processes'] = {'llama': SimpleNamespace(pid=999)}
        assert (await client.post('/tools/clear-vram')).json()['status'] == 'ok'
        assert 'llama' not in state['processes']
        assert run.call_args.args[0] == ['taskkill', '/F', '/IM', 'llama-server.exe', '/T']


@pytest.mark.parametrize('failed', [False, True])
def test_sidecar_spawn_closes_parent_log_on_success_and_failure(monkeypatch, tmp_path, failed):
    calls = []
    def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        if failed:
            raise OSError('fixture launch failed')
        return 'fixture-process'
    monkeypatch.setattr(admin_sidecar_process.subprocess, 'Popen', spawn)
    reload = Mock()
    launcher = admin_sidecar_process.SidecarLauncher(reload_config=reload, root=tmp_path)
    if failed:
        with pytest.raises(OSError, match='fixture launch failed'):
            launcher.spawn('llama-server --fixture', cwd=str(tmp_path))
    else:
        assert launcher.spawn('llama-server --fixture', cwd=str(tmp_path)) == 'fixture-process'
    reload.assert_called_once()
    kwargs = calls[0][1]
    assert kwargs['shell'] and kwargs['cwd'] == str(tmp_path)
    assert kwargs['stdout'].name == str(tmp_path / 'llama_admin.log')
    assert kwargs['stdout'].closed
    if hasattr(subprocess, 'CREATE_NO_WINDOW'):
        assert kwargs['creationflags'] & subprocess.CREATE_NO_WINDOW
        assert not kwargs['creationflags'] & subprocess.CREATE_NEW_CONSOLE
