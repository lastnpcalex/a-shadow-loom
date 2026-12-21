"""Installed Claude CLI -> local API: real handoff, zero inference charges.

Opt in: LOOM_RUN_NATIVE_CLAUDE_LOOPBACK=1, tools/check.py test --suite native --native
-- -k loopback_handoff. No API credentials, provider subprocess mocks, admission
mocks, tokenizer mocks or real model responses. Capacity is a documented wire
BYTE contract; it tests overflow recovery, not Anthropic tokenizer fidelity.
"""
import asyncio
import json
import os
import shutil
import uuid
from unittest.mock import AsyncMock

import pytest

from exo.core import database as db
from exo.providers import claude_client
from exo.context import context_checkpoints
from tests.handoff_wire_receiver import wire_receiver
from tests.test_context_retrieval_transport import retrieval_listener


pytestmark = pytest.mark.skipif(os.getenv('LOOM_RUN_NATIVE_CLAUDE_LOOPBACK') != '1',
                              reason='Opt-in installed CLI against local API; no model inference')


@pytest.mark.parametrize('reject_recovery', [False, True], ids=['recover-and-resume', 'stop-after-second-rejection'])
async def test_claude_loopback_handoff_recovers_actual_wire_overflow(
        retrieval_listener, tmp_path, monkeypatch, record_property, reject_recovery, capsys):
    import server
    assert shutil.which('claude'), 'Install Claude Code for this explicit CLI test'
    home = tmp_path / 'isolated-home'
    home.mkdir()
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    for name in ('HOME', 'USERPROFILE', 'CLAUDE_CONFIG_DIR'):
        monkeypatch.setenv(name, str(home))
    for name in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'):
        monkeypatch.setenv(name, 'loopback-test-not-a-credential')
    for name in ('CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('DISABLE_NONESSENTIAL_TRAFFIC', '1')
    monkeypatch.setenv('CLAUDE_CODE_DISABLE_AUTO_MEMORY', '1')
    monkeypatch.setenv('API_TIMEOUT_MS', '15000')
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.setattr(server, '_ws_send', AsyncMock())  # UI sink only
    monkeypatch.setattr(server.config, 'context_preparation_max_calls', 1)
    model = 'claude-sonnet-5-5[1m]'
    nonce = uuid.uuid4().hex
    launches = []
    real_launch = claude_client.run_claude

    async def observe_launch(*args, **kwargs):
        # Passive spy: execute the complete production adapter and installed CLI.
        launches.append({'resume': kwargs.get('resume_session_id'),
                         'preparation': kwargs.get('preparation', False)})
        return await real_launch(*args, **kwargs)

    monkeypatch.setattr(claude_client, 'run_claude', observe_launch)

    with wire_receiver() as destination:
        monkeypatch.setenv('ANTHROPIC_BASE_URL', destination.url)
        # Measure the installed CLI's actual system/tool envelope with an empty
        # synthetic task. No assumption that Loom's tool reserve describes it.
        proc, stream = await claude_client.run_claude('WIRE_TASK:' + nonce,
            str(workspace), model=model, server_port=retrieval_listener)
        try:
            baseline_events = [event async for event in stream]
        finally:
            await claude_client.cancel_claude(proc)
        assert destination.requests, 'Installed CLI never reached the local API'
        assert any(e.get('type') == 'result' and not e.get('is_error') for e in baseline_events), baseline_events
        baseline = next(r for r in destination.requests if r['accepted'])
        assert baseline['payload'].get('system') and baseline['payload'].get('tools')
        destination.limit = baseline['bytes'] + 20_000
        destination.drop_limit_after_rejection = reject_recovery
        destination.requests.clear()
        launches.clear()

        # This fits Loom's nominal 1M budget but exceeds the receiver's FULL
        # envelope limit. The selected source session belongs to another harness.
        conv = await db.create_conversation('Actual CLI wire overflow', mode='claude',
                                             project_dir=str(workspace))
        await db.update_conversation_fields(conv['id'], cc_model=model, parallel_agents_enabled=1)
        first = await db.add_message(conv['id'], 'user', 'Historical detail ' * 6000)
        prior = await db.add_message(conv['id'], 'assistant', 'Unfinished source work',
                                     parent_id=first['id'], cc_session_id='different-harness-source')
        await db.update_message_content(prior['id'], cc_session_mode='codex',
            cc_model_used='codex-fixture', turn_lifecycle_state='completed')
        current = await db.add_message(conv['id'], 'user', 'WIRE_TASK:' + nonce, parent_id=prior['id'])
        try:
            await asyncio.wait_for(server._handle_claude_generation(None, conv['id'],
                await db.get_conversation(conv['id']), {'action': 'generate',
                    'parent_id': current['id'], 'cc_model': model}), 150)
            result = await db.get_active_leaf(conv['id'])
            attempts = [r for r in destination.requests if not r['preparation']]
            assert attempts and attempts[0]['bytes'] > attempts[0]['limit']
            assert not attempts[0]['accepted'], 'Oversized negative control was not rejected'
            assert len(attempts) == 2, 'Exactly one fresh recovery; no identical retry loop'
            if reject_recovery:
                assert not attempts[1]['accepted']
                assert result['turn_lifecycle_state'] in {'failed', 'partial_failed'}
                assert 'Prompt is too long' in result['content']
                capsys.readouterr()
                print('WIRE_CONTRACT: second rejection stopped after exactly two working requests')
                return
            assert result['content'].strip() == 'WIRE_ACCEPTED:' + nonce, result['content']
            assert attempts[1]['accepted'] and attempts[1]['bytes'] < attempts[0]['bytes']
            assert result['parent_id'] == current['id'] and result['cc_session_id']
            prompt = json.dumps(attempts[1]['payload']['messages'])
            assert 'retrieve_context' in prompt
            import re
            token = re.search(r'context_scope: ([A-Za-z0-9_-]+)', prompt).group(1)
            original = await context_checkpoints.retrieve(token, conv['id'], message_id=first['id'])
            assert 'Historical detail' in json.dumps(original)
            assert (await db.get_message(first['id']))['content'] == first['content']
            record_property('wire_initial_bytes', attempts[0]['bytes'])
            record_property('wire_recovery_bytes', attempts[1]['bytes'])
            record_property('wire_limit_bytes', destination.limit)
            record_property('real_cli', True)
            record_property('cloud_inference_requests', 0)
            completed_session = result['cc_session_id']
            follow = await db.add_message(conv['id'], 'user',
                'Acknowledge the same WIRE_TASK from your retained session.', parent_id=result['id'])
            await asyncio.wait_for(server._handle_claude_generation(None, conv['id'],
                await db.get_conversation(conv['id']), {'action': 'generate',
                    'parent_id': follow['id'], 'cc_model': model}), 60)
            final = await db.get_active_leaf(conv['id'])
            assert launches[-1]['resume'] == completed_session
            assert final['content'].strip() == 'WIRE_ACCEPTED:' + nonce
            assert final['parent_id'] == follow['id']
            assert len([r for r in destination.requests if not r['preparation']]) == 3
            capsys.readouterr()
            print(json.dumps({'initial_request_bytes': attempts[0]['bytes'],
                              'recovery_request_bytes': attempts[1]['bytes'],
                              'limit_bytes': destination.limit, 'native_resume': True,
                              'cloud_inference_requests': 0}))
        finally:
            # Drop execution-only state; scopes expire with this test task.
            task = asyncio.current_task()
            task._context_preparation = None
