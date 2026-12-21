import json
import subprocess
import sys

import pytest

from exo.providers import gemini_client


def test_named_hooks_preserve_other_customizations_and_use_seconds(tmp_path, monkeypatch):
    from exo.providers import codex_client
    (tmp_path / '.git').mkdir()
    agents = tmp_path / '.agents'
    agents.mkdir()
    hook = agents / 'hooks.json'
    original = {'user-linter': {'PostToolUse': [{'matcher': '*', 'hooks': [{'command': 'echo lint'}]}]}}
    hook.write_text(json.dumps(original), encoding='utf-8')
    monkeypatch.setattr(gemini_client, '_ensure_hook_trusted', lambda *a: None)
    monkeypatch.setattr(codex_client, '_agent_control_mcp_config', lambda *a, **k: None)
    gemini_client._configure_permission_hook(str(tmp_path))
    configured = json.loads(hook.read_text(encoding='utf-8'))
    assert configured['user-linter'] == original['user-linter']
    loom = configured['loom-permissions']
    assert loom['PreToolUse'][0]['hooks'][0]['timeout'] == 86400
    assert loom['PostToolUse'][0]['hooks'][0]['timeout'] == 90
    gemini_client._configure_permission_hook(str(tmp_path))
    assert json.loads(hook.read_text(encoding='utf-8')) == configured


def test_malformed_existing_hook_file_is_not_overwritten(tmp_path, monkeypatch):
    hook = tmp_path / '.agents' / 'hooks.json'
    hook.parent.mkdir()
    hook.write_text('[]', encoding='utf-8')
    monkeypatch.setattr(gemini_client, '_ensure_hook_trusted', lambda *a: None)
    with pytest.raises(ValueError):
        gemini_client._configure_permission_hook(str(tmp_path))
    assert hook.read_text(encoding='utf-8') == '[]'


def test_agy_supplied_cwd_and_paths_survive_normalization(tmp_path):
    from cc_permission_hook import normalize_tool_args
    from exo.permissions.permission_policy import normalize_permission_request
    payload = normalize_tool_args('run_command', {'CommandLine': 'echo fixture', 'Cwd': str(tmp_path.parent)})
    action = normalize_permission_request(tool_name='Bash', tool_input=payload, workspace_root=str(tmp_path))
    assert action.boundary.value == 'outside_workspace'
    payload = normalize_tool_args('list_dir', {'DirectoryPath': str(tmp_path.parent)})
    action = normalize_permission_request(tool_name='Glob', tool_input=payload, workspace_root=str(tmp_path))
    assert action.boundary.value == 'outside_workspace'


def test_only_exact_legacy_loom_hooks_are_migrated(tmp_path, monkeypatch):
    from exo.providers import codex_client
    import sys
    (tmp_path / '.git').mkdir()
    hook = tmp_path / '.agents' / 'hooks.json'
    hook.parent.mkdir()
    old = {'PreToolUse': {'matcher': '*', 'hooks': [{'type': 'command',
        'command': f'& "{sys.executable}" "{gemini_client._HOOK_SCRIPT}" --event PreToolUse', 'timeout': 86400000}]},
        'PostToolUse': {'matcher': '*', 'hooks': [{'command': 'echo user-hook'}]}}
    hook.write_text(json.dumps(old), encoding='utf-8')
    monkeypatch.setattr(gemini_client, '_ensure_hook_trusted', lambda *a: None)
    monkeypatch.setattr(codex_client, '_agent_control_mcp_config', lambda *a, **k: None)
    gemini_client._configure_permission_hook(str(tmp_path))
    result = json.loads(hook.read_text(encoding='utf-8'))
    assert 'PreToolUse' not in result
    assert result['PostToolUse'] == old['PostToolUse']
    assert 'loom-permissions' in result


def test_windows_hook_command_quotes_only_the_fixed_entry_point(monkeypatch):
    import base64
    monkeypatch.setattr(gemini_client.sys, 'platform', 'win32')
    monkeypatch.setattr(gemini_client.sys, 'executable', "C:/Fixture's Python/python.exe")
    monkeypatch.setattr(gemini_client, '_HOOK_SCRIPT', 'C:/Fixture Workspace/hook.py')
    command = gemini_client._agy_hook_command('PreToolUse')
    assert '"' not in command and "'" not in command
    decoded = base64.b64decode(command.split()[-1]).decode('utf-16-le')
    assert "'C:/Fixture''s Python/python.exe'" in decoded
    assert "'C:/Fixture Workspace/hook.py' --event PreToolUse" in decoded
    with pytest.raises(ValueError):
        gemini_client._agy_hook_command('anything; else')


@pytest.mark.parametrize('role', ['LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR'])
def test_native_powershell_still_respects_existing_role_lockdowns(monkeypatch, role):
    import io
    import sys
    import cc_permission_hook
    from tests.test_plan_approval_hook import _FakeResponse
    monkeypatch.setenv('LOOM_CONV_ID', '1')
    for name in ('LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(role, '1')
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--event', 'PreToolUse'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({
        'tool_name': 'PowerShell', 'tool_input': {'command': 'echo fixture'}})))
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', output)
    def response(request, **kwargs):
        assert request.full_url.endswith('/api/cc-tool-start')
        return _FakeResponse()
    monkeypatch.setattr(cc_permission_hook.urllib.request, 'urlopen', response)
    with pytest.raises(SystemExit):
        cc_permission_hook.main()
    assert json.loads(output.getvalue())['hookSpecificOutput']['permissionDecision'] == 'deny'


@pytest.mark.parametrize('role', ['LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR'])
@pytest.mark.parametrize(
    'tool_name',
    ['invoke_subagent', 'define_subagent', 'manage_subagents', 'run_workflow', 'swarm', 'schedule'],
)
def test_native_subagents_and_workflows_blocked_in_role_lockdowns(monkeypatch, role, tool_name):
    import io
    import sys
    import cc_permission_hook
    from tests.test_plan_approval_hook import _FakeResponse

    monkeypatch.setenv('LOOM_CONV_ID', '1')
    for name in ('LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR', 'LOOM_OPERATOR_MODE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(role, '1')
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--event', 'PreToolUse'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({
        'toolCall': {'id': 'sub-1', 'name': tool_name, 'arguments': {'Prompt': 'hi'}},
    })))
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', output)
    monkeypatch.setattr(cc_permission_hook.urllib.request, 'urlopen', lambda *_a, **_kw: _FakeResponse())
    with pytest.raises(SystemExit):
        cc_permission_hook.main()
    assert json.loads(output.getvalue())['decision'] == 'deny'


@pytest.mark.parametrize('role', ['LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR'])
@pytest.mark.parametrize('tool_name', ['apply_patch', 'MultiEdit'])
def test_apply_patch_and_multiedit_blocked_in_role_lockdowns(monkeypatch, role, tool_name):
    import io
    import sys
    import cc_permission_hook
    from tests.test_plan_approval_hook import _FakeResponse

    monkeypatch.setenv('LOOM_CONV_ID', '1')
    for name in ('LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR', 'LOOM_OPERATOR_MODE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(role, '1')
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--event', 'PreToolUse'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({
        'tool_name': tool_name, 'tool_input': {'patch': '*** Begin Patch\n'},
    })))
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', output)
    monkeypatch.setattr(cc_permission_hook.urllib.request, 'urlopen', lambda *_a, **_kw: _FakeResponse())
    with pytest.raises(SystemExit):
        cc_permission_hook.main()
    out = json.loads(output.getvalue())
    decision = out.get('decision') or out['hookSpecificOutput']['permissionDecision']
    assert decision == 'deny'


def test_loom_agy_acp_env_marks_source_antigravity_for_non_agy_tools(monkeypatch):
    import io
    import sys
    import cc_permission_hook
    from tests.test_plan_approval_hook import _FakeResponse

    monkeypatch.setenv('LOOM_CONV_ID', '1')
    monkeypatch.setenv('LOOM_AGY_ACP', '1')
    for name in ('LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR', 'LOOM_OPERATOR_MODE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--event', 'PreToolUse'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({
        'tool_name': 'mcp__custom__ping', 'tool_input': {'x': 1},
    })))
    monkeypatch.setattr(sys, 'stdout', io.StringIO())
    posted = []

    def fake_urlopen(request, **_kw):
        body = json.loads(request.data.decode('utf-8'))
        posted.append((request.full_url, body))
        if request.full_url.endswith('/api/cc-permission'):
            return _FakeResponse({'allow': True, 'decision_source': 'policy'})
        return _FakeResponse()

    monkeypatch.setattr(cc_permission_hook.urllib.request, 'urlopen', fake_urlopen)
    with pytest.raises(SystemExit):
        cc_permission_hook.main()
    perm_bodies = [body for url, body in posted if url.endswith('/api/cc-permission')]
    assert perm_bodies and perm_bodies[-1]['source'] == 'antigravity'



@pytest.fixture
def run_permission_hook(monkeypatch):
    for name in (
        'LOOM_CONV_ID', 'LOOM_AGY_ACP', 'LOOM_PREPARATION', 'LOOM_OPERATOR_MODE',
        'LOOM_NROL_OPERATOR', 'LOOM_BACKSTAGE_PARENT_ID',
    ):
        monkeypatch.delenv(name, raising=False)
    # A regression must not send hook requests to a live Loom instance.
    monkeypatch.setenv('LOOM_PORT', 'invalid')
    monkeypatch.setenv('PYTHONIOENCODING', 'utf-8:strict')

    def run(event, payload):
        return subprocess.run(
            [sys.executable, gemini_client._HOOK_SCRIPT, '--event', event],
            input=payload,
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

    return run


@pytest.mark.parametrize(
    'event, agy_acp, expected_event',
    [
        pytest.param('PreToolUse', False, 'PreToolUse', id='claude'),
        pytest.param('BeforeTool', False, 'BeforeTool', id='before-tool'),
        pytest.param('PreToolUse', True, 'BeforeTool', id='agy-acp'),
    ],
)
@pytest.mark.parametrize(
    'role',
    [
        pytest.param(None, id='ordinary'),
        pytest.param('LOOM_PREPARATION', id='preparation'),
        pytest.param('LOOM_OPERATOR_MODE', id='operator'),
    ],
)
@pytest.mark.parametrize(
    'payload',
    [b'{', b'[]', b'"str"', b'123', b'null', b'', b' \t\r\n', b'\xff'],
    ids=['malformed', 'array', 'string', 'number', 'null', 'eof', 'whitespace', 'bad-encoding'],
)
def test_managed_pre_tool_hook_denies_invalid_input(
    run_permission_hook, monkeypatch, event, agy_acp, expected_event, role, payload,
):
    monkeypatch.setenv('LOOM_CONV_ID', '1')
    if agy_acp:
        monkeypatch.setenv('LOOM_AGY_ACP', '1')
    if role:
        monkeypatch.setenv(role, '1')

    result = run_permission_hook(event, payload)

    assert result.returncode == 0, result.stderr
    assert result.stdout, result.stderr
    output = json.loads(result.stdout)
    if expected_event == 'BeforeTool':
        assert output['decision'] == 'deny'
        reason = output['reason']
    else:
        hook_output = output['hookSpecificOutput']
        assert hook_output['hookEventName'] == expected_event
        assert hook_output['permissionDecision'] == 'deny'
        reason = hook_output['permissionDecisionReason']
    assert 'invalid tool hook input' in reason.lower()


@pytest.mark.parametrize('event', ['PreToolUse', 'BeforeTool'])
def test_non_loom_hook_passes_through_invalid_input(run_permission_hook, event):
    result = run_permission_hook(event, b'{')

    assert result.returncode == 0, result.stderr
    assert result.stdout == b''


def test_managed_post_tool_hook_ignores_malformed_input(run_permission_hook, monkeypatch):
    monkeypatch.setenv('LOOM_CONV_ID', '1')

    result = run_permission_hook('PostToolUse', b'{')

    assert result.returncode == 0, result.stderr
    assert result.stdout == b''


def test_managed_hook_denies_stdin_read_error(monkeypatch, capsys):
    import cc_permission_hook

    class UnreadableStdin:
        def read(self):
            raise OSError('stdin unavailable')

    monkeypatch.setenv('LOOM_CONV_ID', '1')
    monkeypatch.setattr(sys, 'argv', ['hook.py', 'BeforeTool'])
    monkeypatch.setattr(sys, 'stdin', UnreadableStdin())

    with pytest.raises(SystemExit) as exit_info:
        cc_permission_hook.main()

    assert exit_info.value.code == 0
    assert json.loads(capsys.readouterr().out)['decision'] == 'deny'


@pytest.mark.parametrize(
    'event, agy_acp, expected_format',
    [
        pytest.param('PreToolUse', False, 'PreToolUse', id='claude-pre'),
        pytest.param('PreToolUse', True, 'BeforeTool', id='agy-pre'),
        pytest.param('BeforeTool', False, 'BeforeTool', id='before-tool'),
        pytest.param('PermissionRequest', False, 'PermissionRequest', id='codex-perm'),
    ],
)
def test_explicit_hook_event_rejects_conflicting_payload_event_name(
    run_permission_hook, monkeypatch, event, agy_acp, expected_format,
):
    monkeypatch.setenv('LOOM_CONV_ID', '1')
    if agy_acp:
        monkeypatch.setenv('LOOM_AGY_ACP', '1')
    payload = json.dumps({'hook_event_name': 'PostToolUse', 'tool_name': 'Bash'}).encode('utf-8')

    result = run_permission_hook(event, payload)

    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    if expected_format == 'BeforeTool':
        assert output['decision'] == 'deny'
        reason = output['reason']
    elif expected_format == 'PermissionRequest':
        hook_output = output['hookSpecificOutput']
        assert hook_output['hookEventName'] == 'PermissionRequest'
        assert hook_output['decision']['behavior'] == 'deny'
        reason = hook_output['decision']['message']
    else:
        hook_output = output['hookSpecificOutput']
        assert hook_output['hookEventName'] == 'PreToolUse'
        assert hook_output['permissionDecision'] == 'deny'
        reason = hook_output['permissionDecisionReason']
    assert 'conflicting hook_event_name' in reason.lower()


def _invoke_pretool_hook(monkeypatch, payload, *, agy_acp=True, urlopen=None, env_overrides=None):
    import io
    import sys
    import cc_permission_hook

    monkeypatch.setenv('LOOM_CONV_ID', '1')
    if agy_acp:
        monkeypatch.setenv('LOOM_AGY_ACP', '1')
    else:
        monkeypatch.delenv('LOOM_AGY_ACP', raising=False)
    for name in ('LOOM_BACKSTAGE_PARENT_ID', 'LOOM_NROL_OPERATOR', 'LOOM_OPERATOR_MODE', 'LOOM_PREPARATION'):
        monkeypatch.delenv(name, raising=False)
    for name, value in (env_overrides or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--event', 'PreToolUse'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(payload)))
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', output)
    if urlopen is not None:
        monkeypatch.setattr(cc_permission_hook.urllib.request, 'urlopen', urlopen)
    with pytest.raises(SystemExit):
        cc_permission_hook.main()
    return json.loads(output.getvalue())


@pytest.mark.parametrize(
    'tool_name, tool_args, expected_fragment',
    [
        ('run_command', {'CommandLine': 'npm run dev', 'IsDaemon': True}, 'IsDaemon=true'),
        ('run_command', {'CommandLine': 'npm run dev', 'is_daemon': 'true'}, 'IsDaemon=true'),
        ('schedule', {'DurationSeconds': 30, 'Prompt': 'check'}, 'schedule'),
        ('invoke_subagent', {'TypeName': 'research', 'Prompt': 'hi'}, 'invoke_subagent'),
        ('define_subagent', {'Name': 'custom', 'Description': 'd', 'SystemPrompt': 's'}, 'define_subagent'),
        ('manage_subagents', {'Action': 'list'}, 'manage_subagents'),
        ('send_message', {'Recipient': 'abc', 'Message': 'hi'}, 'send_message'),
        ('run_workflow', {'Description': 'w', 'Script': 'pass'}, 'run_workflow'),
        ('swarm', {'action': 'add', 'name': 'w'}, 'mcp__loom-agent-control__swarm'),
    ],
)
def test_agy_acp_hook_blocks_native_async_tools_and_daemons(
    monkeypatch, tool_name, tool_args, expected_fragment,
):
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {'toolCall': {'id': 'async-1', 'name': tool_name, 'arguments': tool_args}},
        agy_acp=True,
        urlopen=lambda *_a, **_kw: pytest.fail('Unsupported AGY async tool should deny before /api/cc-permission'),
    )
    assert parsed['decision'] == 'deny'
    assert expected_fragment in parsed['reason']


@pytest.mark.parametrize(
    'tool_name, tool_args',
    [
        ('run_command', {'CommandLine': 'pytest', 'WaitMsBeforeAsync': 10000, 'IsDaemon': False}),
        ('manage_task', {'Action': 'status', 'TaskId': 'task-1'}),
        ('mcp__loom-agent-control__swarm', {'action': 'status'}),
        ('mcp__loom-agent-control__send_message', {'Recipient': 'sub-1', 'Message': 'ping'}),
        ('call_mcp_tool', {
            'ServerName': 'loom-agent-control',
            'ToolName': 'swarm',
            'Arguments': {'action': 'status'},
        }),
    ],
)
def test_agy_acp_hook_allows_bounded_commands_manage_task_and_loom_mcp(
    monkeypatch, tool_name, tool_args,
):
    from tests.test_plan_approval_hook import _FakeResponse

    body = json.dumps({'allow': True, 'decision_source': 'policy'}).encode('utf-8')
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {'toolCall': {'id': 'ok-1', 'name': tool_name, 'arguments': tool_args}},
        agy_acp=True,
        urlopen=lambda *_a, **_kw: _FakeResponse(body),
    )
    assert parsed['decision'] == 'allow'


def test_non_agy_session_does_not_apply_agy_async_tool_block(monkeypatch):
    from tests.test_plan_approval_hook import _FakeResponse

    body = json.dumps({'allow': True, 'decision_source': 'policy'}).encode('utf-8')
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {'tool_name': 'Bash', 'tool_input': {'command': 'echo ok', 'IsDaemon': True}},
        agy_acp=False,
        urlopen=lambda *_a, **_kw: _FakeResponse(body),
    )
    assert parsed['hookSpecificOutput']['permissionDecision'] == 'allow'


async def test_agy_acp_permission_bridge_also_blocks_native_async_tools():
    import cc_permission_hook

    responses = []

    class _FakeRpc:
        async def respond(self, req_id, result=None, error=None):
            responses.append((req_id, result, error))

    await gemini_client._bridge_acp_permission(
        _FakeRpc(),
        7,
        {
            'toolCall': {
                'toolCallId': 'c1',
                'name': 'run_command',
                'rawInput': {'CommandLine': 'npm run dev', 'IsDaemon': True},
            },
            'options': [{'optionId': 'allow_once', 'kind': 'allow_once'}],
        },
        conv_id=1,
        server_port=3000,
    )
    await gemini_client._bridge_acp_permission(
        _FakeRpc(),
        8,
        {
            'toolCall': {
                'toolCallId': 'c2',
                'name': 'schedule',
                'rawInput': {'DurationSeconds': 10, 'Prompt': 'wake'},
            },
            'options': [{'optionId': 'allow_once', 'kind': 'allow_once'}],
        },
        conv_id=1,
        server_port=3000,
    )
    assert responses == [
        (7, {'outcome': {'outcome': 'cancelled'}}, None),
        (8, {'outcome': {'outcome': 'cancelled'}}, None),
    ]
    assert cc_permission_hook.agy_async_tool_reason(
        'mcp__loom-agent-control__swarm', {'action': 'status'}, agy_acp=True,
    ) is None


def test_agy_acp_hook_allows_image_generator_subagent_and_child_reply(monkeypatch):
    from tests.test_plan_approval_hook import _FakeResponse

    posted = []

    def fake_urlopen(req, **_kw):
        if req.full_url.endswith('/api/cc-permission'):
            posted.append(json.loads(req.data.decode('utf-8')))
        return _FakeResponse(json.dumps({'allow': True, 'decision_source': 'loom_policy'}).encode('utf-8'))

    # 1. Parent invoking built-in image-generator passes hook policy.
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {
            'conversationId': 'root-1',
            'rootConversationId': 'root-1',
            'toolCall': {
                'id': 'img-sub-1',
                'name': 'invoke_subagent',
                'args': {'TypeName': 'image-generator', 'Role': 'Icon', 'Prompt': 'moon'},
            },
        },
        agy_acp=True,
        urlopen=fake_urlopen,
    )
    assert parsed['decision'] == 'allow'
    assert posted[-1]['tool_name'] == 'invoke_subagent'

    # 2. Internal generate_image called by the image-generator child passes hook policy.
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {
            'conversationId': 'child-1',
            'rootConversationId': 'root-1',
            'toolCall': {
                'id': 'img-gen-1',
                'name': 'generate_image',
                'args': {'ImageName': 'moon', 'Prompt': 'moon'},
            },
        },
        agy_acp=True,
        urlopen=fake_urlopen,
    )
    assert parsed['decision'] == 'allow'
    assert posted[-1]['tool_name'] == 'generate_image'

    # 3. Verified child-to-root send_message reply passes and normalizes to AgySubagentReply.
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {
            'conversationId': 'child-1',
            'rootConversationId': 'root-1',
            'toolCall': {
                'id': 'img-reply-1',
                'name': 'send_message',
                'args': {'Recipient': 'root-1', 'Message': 'C:/brain/moon.jpg'},
            },
        },
        agy_acp=True,
        urlopen=fake_urlopen,
    )
    assert parsed['decision'] == 'allow'
    assert posted[-1]['tool_name'] == 'AgySubagentReply'


@pytest.mark.parametrize(
    'payload',
    [
        {
            'conversationId': 'root-1',
            'rootConversationId': 'root-1',
            'toolCall': {'id': 'd1', 'name': 'invoke_subagent', 'args': {'TypeName': 'self', 'Prompt': 'hi'}},
        },
        {
            'conversationId': 'root-1',
            'rootConversationId': 'root-1',
            'toolCall': {'id': 'd2', 'name': 'invoke_subagent', 'args': {'TypeName': 'research', 'Prompt': 'hi'}},
        },
        {
            'conversationId': 'root-1',
            'rootConversationId': 'root-1',
            'toolCall': {'id': 'd3', 'name': 'send_message', 'args': {'Recipient': 'root-1', 'Message': 'spoof'}},
        },
        {
            'conversationId': 'child-1',
            'rootConversationId': 'root-1',
            'toolCall': {'id': 'd4', 'name': 'send_message', 'args': {'Recipient': 'other-2', 'Message': 'peer'}},
        },
    ],
)
def test_agy_acp_hook_still_blocks_general_subagents_and_non_root_messages(monkeypatch, payload):
    parsed = _invoke_pretool_hook(
        monkeypatch,
        payload,
        agy_acp=True,
        urlopen=lambda *_a, **_kw: pytest.fail('Disallowed AGY subagent tool must deny before /api/cc-permission'),
    )
    assert parsed['decision'] == 'deny'
    assert '[Loom policy]' in parsed['reason']


@pytest.mark.parametrize('role', ['LOOM_BACKSTAGE_PARENT_ID', 'LOOM_OPERATOR_MODE'])
@pytest.mark.parametrize(
    'tool_name, args',
    [
        ('invoke_subagent', {'TypeName': 'image-generator', 'Prompt': 'moon'}),
        ('generate_image', {'ImageName': 'moon', 'Prompt': 'moon'}),
        ('send_message', {'Recipient': 'root-1', 'Message': 'hi'}),
    ],
)
def test_role_lockdowns_still_block_image_generator_and_replies(monkeypatch, role, tool_name, args):
    parsed = _invoke_pretool_hook(
        monkeypatch,
        {
            'conversationId': 'child-1',
            'rootConversationId': 'root-1',
            'toolCall': {'id': 'lock-1', 'name': tool_name, 'args': args},
        },
        agy_acp=True,
        env_overrides={role: '1'},
        urlopen=lambda *_a, **_kw: pytest.fail('Lockdown must deny before /api/cc-permission'),
    )
    assert parsed['decision'] == 'deny'
