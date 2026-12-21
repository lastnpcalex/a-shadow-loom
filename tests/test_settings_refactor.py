import json
from unittest.mock import AsyncMock

import httpx
import pytest

from exo.core import database as db
from exo.runtime.event_router import content_free_notification
from exo.core.machine_settings import FIELDS, TUNING_FIELDS, validate


@pytest.mark.parametrize('saved,status', [({}, 409), ({'default_permission_profile': 'trusted'}, 409), ({'default_permission_profile': 'strict'}, 200)])
async def test_default_save_verifies_main_persistence(monkeypatch, saved, status):
    import admin_server as admin
    monkeypatch.setattr(admin, 'INSTANCES', {'main': {'port': 61011}})
    monkeypatch.setattr(admin, '_put_instance', AsyncMock(return_value=httpx.Response(200, json={'ok': True})))
    monkeypatch.setattr(admin, '_get_instance', AsyncMock(return_value=httpx.Response(200, json=saved)))
    result = await admin.api_save_machine_settings({'settings': {'default_permission_profile': 'strict'}})
    assert (result.status_code if hasattr(result, 'status_code') else 200) == status


@pytest.mark.parametrize('profile', ['strict', 'balanced', 'trusted', 'trust_review'])
async def test_configured_default_only_affects_new_conversations(monkeypatch, tmp_path, profile):
    from exo.core.config import config
    existing = await db.create_conversation('Existing', mode='codex')
    monkeypatch.setattr(config, 'default_permission_profile', profile)
    assert validate({'default_permission_profile': profile}, FIELDS) == {'default_permission_profile': profile}
    new = await db.create_conversation('New', mode='codex')
    casual = await db.create_casual_conversation('default-fixture', 'Home', 'codex', str(tmp_path), 'codex', 'high')
    assert new['permission_profile'] == casual['permission_profile'] == profile
    assert (await db.get_conversation(existing['id']))['permission_profile'] == existing['permission_profile']
    message = await db.add_message(existing['id'], 'user', 'Fork')
    assert (await db.fork_conversation(existing['id'], message['id']))['permission_profile'] == existing['permission_profile']
    monkeypatch.setattr(config, 'default_permission_profile', 'balanced')
    assert (await db.create_casual_conversation('default-fixture', 'Home', 'codex', str(tmp_path), 'codex', 'high'))['permission_profile'] == profile


def test_default_profile_config_persistence_and_validation(monkeypatch):
    from exo.core.config import Config
    config = Config()
    saved = []
    monkeypatch.setattr(config, 'save', lambda: saved.append(config.to_dict()))
    config.update_from_dict({'default_permission_profile': 'strict'})
    assert saved[0]['default_permission_profile'] == 'strict'
    with pytest.raises(ValueError):
        config.update_from_dict({'default_permission_profile': 'invalid'})
    with pytest.raises(ValueError):
        validate({'default_permission_profile': 'invalid'}, FIELDS)


async def test_new_profiles_and_forks_preserve_user_choice(tmp_path):
    conv = await db.create_conversation('New', mode='codex')
    assert conv['permission_profile'] == 'trusted'
    casual = await db.create_casual_conversation('fixture', 'Home', 'codex', str(tmp_path), 'codex', 'high')
    assert casual['permission_profile'] == 'trusted'
    await db.update_conversation_fields(conv['id'], permission_profile='strict')
    message = await db.add_message(conv['id'], 'user', 'Preserve strict')
    fork = await db.fork_conversation(conv['id'], message['id'])
    assert fork['permission_profile'] == 'strict'
    assert (await db.get_conversation(conv['id']))['permission_profile'] == 'strict'


async def test_global_notice_projection_and_durable_replay_have_no_tool_payload():
    conv = await db.create_conversation('Notice', mode='codex')
    await db.save_pending_permission('notice', conv['id'], 'Write', {'content': 'PRIVATE'}, 'PRIVATE', draft_msg_id=None)
    notices = await db.get_permission_notices()
    assert notices == [{'request_id': 'notice', 'conv_id': conv['id'], 'message_id': None}]
    public = content_free_notification({'type': 'permission_notice', 'request_id': 'notice',
        'conv_id': conv['id'], 'status': 'pending', 'tool_input': 'PRIVATE', 'feedback': 'PRIVATE', 'content': 'PRIVATE'})
    assert 'PRIVATE' not in json.dumps(public)
    assert public['request_id'] == 'notice'


async def test_admin_settings_project_only_machine_fields_and_patch_selected_model(monkeypatch):
    import admin_server as admin
    monkeypatch.setattr(admin, 'INSTANCES', {'main': {'port': 61011}})
    models = {'one.gguf': {'ctx_size': 8192, 'server_model_id': 'keep'}, 'two.gguf': {'ngl': 0}}
    async def get(port, path):
        assert port == 61011
        data = {'/api/config': {'temperature': .8, 'openrouter_api_key': 'PRIVATE'},
                '/api/models-config': {'models': models}, '/api/disk-models': {'models': list(models)}}[path]
        return httpx.Response(200, json=data)
    monkeypatch.setattr(admin, '_get_instance', get)
    put = AsyncMock(return_value=httpx.Response(200, json={'ok': True}))
    monkeypatch.setattr(admin, '_put_instance', put)
    response = await admin.api_machine_settings()
    assert b'PRIVATE' not in response.body
    assert json.loads(response.body)['settings']['temperature'] == .8
    assert await admin.api_save_machine_settings({'settings': {'temperature': .6}}) == {'ok': True}
    put.assert_awaited_with(61011, '/api/config', {'temperature': .6})
    assert await admin.api_save_machine_settings({'model': 'one.gguf', 'tuning': {'ngl': 0}}) == {'ok': True}
    saved = put.await_args.args[2]['models']
    assert saved['one.gguf'] == {'ctx_size': 8192, 'server_model_id': 'keep', 'ngl': 0}
    assert saved['two.gguf'] == {'ngl': 0}
    before = put.await_count
    rejected = await admin.api_save_machine_settings({'settings': {'openrouter_api_key': 'PRIVATE'}})
    assert rejected.status_code == 400 and put.await_count == before


@pytest.mark.parametrize('values,fields', [({'temperature': float('nan')}, FIELDS),
    ({'max_tokens': 1}, FIELDS), ({'enable_umans_models': 'false'}, FIELDS), ({'ngl': -1}, TUNING_FIELDS)])
def test_invalid_settings_never_reach_main(values, fields):
    with pytest.raises(ValueError):
        validate(values, fields)


async def test_openrouter_settings_apply_to_every_loom(monkeypatch, tmp_path):
    import admin_server as admin
    work_root = tmp_path / 'work'
    work_root.mkdir()
    (work_root / 'config.json').write_text(json.dumps({
        'temperature': .7, 'openrouter_weekly_limit_usd': 12.5,
    }), encoding='utf-8')
    stopped_root = tmp_path / 'stopped'
    stopped_root.mkdir()
    (stopped_root / 'config.json').write_text(json.dumps({'temperature': .3}), encoding='utf-8')
    monkeypatch.setattr(admin, 'INSTANCES', {
        'main': {'port': 61011},
        'loom-work': {'label': 'Work Loom', 'port': 61012, 'data_root': str(work_root)},
        'loom-old': {'label': 'Retired Loom', 'port': 61013, 'data_root': str(stopped_root)},
    })
    saved = []
    async def put(port, path, payload):
        assert path == '/api/config'
        saved.append((port, payload))
        if port == 61013:
            raise ConnectionError('not running')
        return httpx.Response(200, json=payload)
    monkeypatch.setattr(admin, '_put_instance', put)
    response = await admin.api_post_openrouter_settings({'openrouter_weekly_limit_usd': 40})
    body = json.loads(response.body)
    assert response.status_code == 200 and body['ok'] and body['main_missing'] == []
    by_name = {item['name']: item for item in body['instances']}
    assert (by_name['loom-work']['status'], by_name['loom-work']['via']) == ('applied', 'instance')
    assert (by_name['loom-old']['status'], by_name['loom-old']['via']) == ('applied', 'config-file')
    # A running Loom applies through its API; Admin leaves its file to that instance.
    assert json.loads((work_root / 'config.json').read_text())['openrouter_weekly_limit_usd'] == 12.5
    # A stopped Loom gets the value in its own config and keeps unrelated keys.
    assert json.loads((stopped_root / 'config.json').read_text()) == {
        'temperature': .3, 'openrouter_weekly_limit_usd': 40.0,
    }


async def test_openrouter_settings_report_an_instance_that_rejects_the_write(monkeypatch, tmp_path):
    import admin_server as admin
    root = tmp_path / 'work'
    root.mkdir()
    monkeypatch.setattr(admin, 'INSTANCES', {
        'main': {'port': 61011},
        'loom-work': {'label': 'Work Loom', 'port': 61012, 'data_root': str(root)},
    })
    async def put(port, path, payload):
        if port == 61011:
            return httpx.Response(200, json=payload)
        return httpx.Response(403, json={'detail': 'denied'})
    monkeypatch.setattr(admin, '_put_instance', put)
    body = json.loads((await admin.api_post_openrouter_settings({'openrouter_monthly_limit_usd': 25})).body)
    assert body['instances'][0]['status'] == 'failed'
    assert 'HTTP 403' in body['instances'][0]['error']
    # The refusal is reported, but the Loom's own config still carries the value
    # so its next guardrail read and its next start are correct.
    assert json.loads((root / 'config.json').read_text())['openrouter_monthly_limit_usd'] == 25.0


def test_running_loom_enforces_the_budget_admin_wrote_to_its_config_file(monkeypatch, tmp_path):
    """A saved budget reaches a running Loom's guardrail without a restart.

    Admin writes another Loom's config.json when that instance's settings API
    does not answer. The running instance must then read the changed file, or it
    keeps refusing requests under the old weekly limit until it restarts.
    """
    from exo.core import config as config_module
    from exo.providers import openrouter_client

    config_file = tmp_path / 'config.json'
    monkeypatch.setattr(config_module, 'config_path', lambda: str(config_file))
    loom_config = config_module.Config()
    loom_config.openrouter_weekly_limit_usd = 12.5
    loom_config.openrouter_monthly_limit_usd = 50.0
    loom_config.save()
    monkeypatch.setattr(openrouter_client, 'config', loom_config)

    assert openrouter_client.budget_limits()['weekly_limit_usd'] == 12.5

    saved = json.loads(config_file.read_text(encoding='utf-8'))
    saved['openrouter_weekly_limit_usd'] = 40.0
    saved['openrouter_monthly_limit_usd'] = 40.0
    config_file.write_text(json.dumps(saved), encoding='utf-8')

    limits = openrouter_client.budget_limits()
    assert limits['weekly_limit_usd'] == 40.0
    assert limits['monthly_limit_usd'] == 40.0


def test_refresh_picks_up_admin_file_fallback_and_keeps_other_keys(monkeypatch, tmp_path):
    from exo.core import config as config_module
    from exo.core import instance_config

    config_file = tmp_path / 'config.json'
    monkeypatch.setattr(config_module, 'config_path', lambda: str(config_file))
    loom_config = config_module.Config()
    loom_config.openrouter_weekly_limit_usd = 12.5
    loom_config.save()

    written = instance_config.write_settings(tmp_path, {'openrouter_weekly_limit_usd': 40})

    assert written == {'openrouter_weekly_limit_usd': 40.0}
    assert loom_config.refresh() is True
    assert loom_config.openrouter_weekly_limit_usd == 40.0
    saved = json.loads(config_file.read_text(encoding='utf-8'))
    assert saved['openrouter_weekly_limit_usd'] == 40.0


def test_refresh_leaves_an_unchanged_file_and_in_memory_edits_alone(monkeypatch, tmp_path):
    from exo.core import config as config_module

    config_file = tmp_path / 'config.json'
    monkeypatch.setattr(config_module, 'config_path', lambda: str(config_file))
    loom_config = config_module.Config()
    loom_config.openrouter_weekly_limit_usd = 12.5
    loom_config.save()

    # An in-memory change that was never saved is not overwritten by a refresh
    # while the file still matches what was loaded.
    loom_config.openrouter_weekly_limit_usd = 7.0
    assert loom_config.refresh() is False
    assert loom_config.openrouter_weekly_limit_usd == 7.0


async def test_openrouter_settings_name_the_loom_that_drifted(monkeypatch, tmp_path):
    import admin_server as admin
    work_root = tmp_path / 'work'
    work_root.mkdir()
    (work_root / 'config.json').write_text(json.dumps({'openrouter_weekly_limit_usd': 12.5}), encoding='utf-8')
    monkeypatch.setattr(admin, 'INSTANCES', {
        'main': {'port': 61011},
        'loom-work': {'label': 'Work Loom', 'port': 61012, 'data_root': str(work_root)},
    })
    async def get(port, path):
        if path == '/api/openrouter/secrets':
            return httpx.Response(200, json={'status': {}})
        if port == 61012:
            raise ConnectionError('not running')
        return httpx.Response(200, json={'openrouter_weekly_limit_usd': 40.0,
                                         'openrouter_monthly_limit_usd': 40.0})
    monkeypatch.setattr(admin, '_get_instance', get)
    body = json.loads((await admin.api_openrouter_settings()).body)
    assert body['settings']['openrouter_weekly_limit_usd'] == 40.0
    instance = body['instances'][0]
    assert (instance['label'], instance['reachable'], instance['in_sync']) == ('Work Loom', False, False)
    # A value the Loom never saved is drift too, not an assumption that it matches.
    assert instance['drift'] == {'openrouter_weekly_limit_usd': 12.5,
                                 'openrouter_monthly_limit_usd': None}


def test_starting_a_loom_copies_main_openrouter_values(tmp_path):
    from unittest.mock import AsyncMock
    from exo.web.admin_processes import AdminProcessService
    main_root = tmp_path / 'main'
    main_root.mkdir()
    (main_root / 'config.json').write_text(json.dumps({
        'openrouter_weekly_limit_usd': 40.0, 'openrouter_monthly_limit_usd': 40.0, 'temperature': .3,
    }), encoding='utf-8')
    work_root = tmp_path / 'work'
    work_root.mkdir()
    (work_root / 'config.json').write_text(json.dumps({
        'temperature': .8, 'openrouter_weekly_limit_usd': 12.5,
    }), encoding='utf-8')
    service = AdminProcessService(
        instances=lambda: {}, child_procs=lambda: {}, server_ref=lambda: [],
        admin_port=lambda: 61010, extension_registry=lambda: None,
        get_instance=AsyncMock(), post_instance=AsyncMock(), root=main_root,
    )
    service._sync_machine_settings('loom-work', {'data_root': str(work_root)})
    saved = json.loads((work_root / 'config.json').read_text())
    assert saved['openrouter_weekly_limit_usd'] == 40.0
    assert saved['openrouter_monthly_limit_usd'] == 40.0
    assert saved['temperature'] == .8
    assert 'openrouter_max_prompt_price_per_mtok' not in saved


async def test_new_loom_is_created_with_main_openrouter_values(monkeypatch, tmp_path):
    import types
    import admin_server as admin
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    (checkout / 'config.json').write_text(json.dumps({'openrouter_weekly_limit_usd': 40.0}), encoding='utf-8')
    storage = tmp_path / 'newloom'
    def create(data, occupied_ports=None):
        storage.mkdir()
        (storage / 'config.json').write_text('{}\n', encoding='utf-8')
        return 'loom-new', {'label': 'New Loom', 'port': 61020, 'data_root': str(storage)}
    monkeypatch.setattr(admin, '__file__', str(checkout / 'admin_server.py'))
    monkeypatch.setattr(admin.loom_instances, 'create_instance', create)
    monkeypatch.setattr(admin, '_reserved_instance_ports', lambda: set())
    monkeypatch.setattr(admin, '_extension_registry', types.SimpleNamespace(
        inspect_ports=lambda ports=None: {'available_ports': list(ports or []), 'registry_errors': []}))
    monkeypatch.setattr(admin, 'INSTANCES', {'main': {'port': 61011}})
    response = await admin.api_add_instance({'port': 61020, 'data_root': str(storage),
                                            'workspace_root': str(tmp_path / 'workspace')})
    body = json.loads(response.body)
    assert (response.status_code, body['openrouter_settings']) == (201, 'copied')
    assert json.loads((storage / 'config.json').read_text()) == {'openrouter_weekly_limit_usd': 40.0}


STALE_DEFAULT = 'Qwen3.6-27B-NVFP4.gguf'
LOADED_MODEL = 'Qwen3.8-27B-NVFP4-MTP-Q8attn.gguf'


def test_starting_a_loom_replaces_a_persisted_stale_local_model(tmp_path):
    """Regression: a named Loom saved the code-default model on its first
    settings save, and local children then requested a model llama-server
    never had. Main owns the machine's llama-server settings."""
    from unittest.mock import AsyncMock
    from exo.web.admin_processes import AdminProcessService
    main_root = tmp_path / 'main'
    main_root.mkdir()
    (main_root / 'config.json').write_text(json.dumps({
        'llama_model': LOADED_MODEL, 'llama_host': 'http://127.0.0.1:8000', 'temperature': .3,
    }), encoding='utf-8')
    work_root = tmp_path / 'work'
    work_root.mkdir()
    (work_root / 'config.json').write_text(json.dumps({
        'llama_model': STALE_DEFAULT, 'llama_host': 'http://127.0.0.1:8000',
        'default_permission_profile': 'trusted', 'temperature': .8,
    }), encoding='utf-8')
    service = AdminProcessService(
        instances=lambda: {}, child_procs=lambda: {}, server_ref=lambda: [],
        admin_port=lambda: 61010, extension_registry=lambda: None,
        get_instance=AsyncMock(), post_instance=AsyncMock(), root=main_root,
    )
    service._sync_machine_settings('loom-work', {'data_root': str(work_root)})
    saved = json.loads((work_root / 'config.json').read_text())
    assert saved['llama_model'] == LOADED_MODEL
    # Per-Loom choices are not machine-wide and stay as the Loom saved them.
    assert (saved['default_permission_profile'], saved['temperature']) == ('trusted', .8)


def test_new_loom_config_resolves_main_local_model_for_children(monkeypatch, tmp_path):
    from exo.core import config as config_module
    from exo.core import instance_config
    from exo.runtime.child_launch import _resolve_agent_target
    main_root = tmp_path / 'main'
    main_root.mkdir()
    (main_root / 'config.json').write_text(json.dumps({'llama_model': LOADED_MODEL}), encoding='utf-8')
    new_root = tmp_path / 'new'
    new_root.mkdir()
    (new_root / 'config.json').write_text('{}\n', encoding='utf-8')
    assert instance_config.sync_machine_settings(main_root, new_root) == {'llama_model': LOADED_MODEL}
    monkeypatch.setattr(config_module, 'config_path', lambda: str(new_root / 'config.json'))
    loom_config = config_module.Config()
    loom_config.load(quiet=True)
    # A Codex parent spawning profile="local" without a model gets the default.
    harness, model = _resolve_agent_target(
        {'model_profile': 'local'}, {'mode': 'codex'}, config=loom_config)
    assert (harness, model) == ('local', LOADED_MODEL)


async def test_admin_default_local_model_reaches_every_loom(monkeypatch, tmp_path):
    import admin_server as admin
    stopped_root = tmp_path / 'stopped'
    stopped_root.mkdir()
    (stopped_root / 'config.json').write_text(json.dumps({
        'llama_model': STALE_DEFAULT, 'temperature': .8}), encoding='utf-8')
    monkeypatch.setattr(admin, 'INSTANCES', {
        'main': {'port': 61011},
        'loom-live': {'label': 'Live', 'port': 61012, 'data_root': str(tmp_path / 'live')},
        'loom-stopped': {'label': 'Stopped', 'port': 61013, 'data_root': str(stopped_root)},
    })
    calls = []
    async def put(port, path, payload):
        calls.append((port, path, payload))
        if port == 61013:
            raise ConnectionError('not running')
        return httpx.Response(200, json=payload)
    monkeypatch.setattr(admin, '_put_instance', put)
    result = await admin.api_save_machine_settings({'settings': {'llama_model': LOADED_MODEL}})
    assert result['ok'] is True
    assert {(c[0], c[2]['llama_model']) for c in calls} == {
        (61011, LOADED_MODEL), (61012, LOADED_MODEL), (61013, LOADED_MODEL)}
    by_name = {item['name']: item for item in result['instances']}
    assert by_name['loom-live'] == {'name': 'loom-live', 'label': 'Live', 'port': 61012,
                                    'status': 'applied', 'via': 'instance'}
    assert by_name['loom-stopped']['via'] == 'config-file'
    saved = json.loads((stopped_root / 'config.json').read_text())
    assert (saved['llama_model'], saved['temperature']) == (LOADED_MODEL, .8)


def test_media_budget_limits_are_separate_and_refresh_from_disk(monkeypatch, tmp_path):
    from exo.core import config as config_module
    from exo.providers import openrouter_client

    config_file = tmp_path / 'config.json'
    monkeypatch.setattr(config_module, 'config_path', lambda: str(config_file))
    loom_config = config_module.Config()
    loom_config.openrouter_weekly_limit_usd = 12.5
    loom_config.openrouter_monthly_limit_usd = 50.0
    loom_config.openrouter_media_weekly_limit_usd = 5.0
    loom_config.openrouter_media_monthly_limit_usd = 20.0
    loom_config.save()
    monkeypatch.setattr(openrouter_client, 'config', loom_config)

    assert openrouter_client.budget_limits()['weekly_limit_usd'] == 12.5
    assert openrouter_client.media_budget_limits() == {'weekly_limit_usd': 5.0, 'monthly_limit_usd': 20.0}

    saved = json.loads(config_file.read_text(encoding='utf-8'))
    saved['openrouter_media_weekly_limit_usd'] = 9.0
    saved['openrouter_media_monthly_limit_usd'] = 30.0
    config_file.write_text(json.dumps(saved), encoding='utf-8')

    assert openrouter_client.media_budget_limits() == {'weekly_limit_usd': 9.0, 'monthly_limit_usd': 30.0}
    assert openrouter_client.budget_limits()['weekly_limit_usd'] == 12.5


@pytest.mark.parametrize('bad', [-1, float('nan'), float('inf'), True, False, None, 'not-a-number'])
def test_config_rejects_invalid_openrouter_numeric_values(monkeypatch, tmp_path, bad):
    from exo.core import config as config_module

    config_file = tmp_path / 'config.json'
    monkeypatch.setattr(config_module, 'config_path', lambda: str(config_file))
    loom_config = config_module.Config()
    with pytest.raises(ValueError):
        loom_config.update_from_dict({'openrouter_media_weekly_limit_usd': bad})
    with pytest.raises(ValueError):
        loom_config.update_from_dict({'openrouter_weekly_limit_usd': bad})

    config_file.write_text(json.dumps({'openrouter_media_weekly_limit_usd': bad, 'openrouter_media_monthly_limit_usd': 25.0}), encoding='utf-8')
    loaded = config_module.Config()
    assert loaded.load(quiet=True) is True
    assert loaded.openrouter_media_weekly_limit_usd == 12.5
    assert loaded.openrouter_media_monthly_limit_usd == 25.0
