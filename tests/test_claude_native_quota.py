"""Deterministic quota lifecycle tests. Fake CLI, clock, accounts and transport only."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from exo.providers import claude_client
from exo.providers import provider_quota_sources as sources
from exo.providers import provider_usage as usage


@pytest.fixture
def native(monkeypatch, tmp_path):
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    monkeypatch.setattr(sources.time, 'time', lambda: 1000)
    monkeypatch.setattr(sources.shutil, 'which', lambda name: 'fixture-claude')
    monkeypatch.setattr(sources, 'access_token', lambda *args: pytest.fail('Must not read tokens'))
    monkeypatch.setattr(sources, 'request_json', AsyncMock(side_effect=AssertionError('No direct HTTP')))
    processes = []
    state = {'version': '2.1.301 (Claude Code)', 'exit': 0,
             'report': {'type': 'result', 'subtype': 'success', 'is_error': False,
                        'local_command': 'usage', 'num_turns': 0, 'total_cost_usd': 0,
                        'modelUsage': {}, 'usage': {'input_tokens': 0, 'output_tokens': 0,
                        'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}},
             'update_cache': True, 'hang': False}

    def cache(observed=1000, account='fixture-account', cached_account='fixture-account', root=tmp_path):
        root.mkdir(parents=True, exist_ok=True)
        (root / '.claude.json').write_text(json.dumps({
            'oauthAccount': {'accountUuid': account, 'emailAddress': 'PRIVATE_FIXTURE'},
            'cachedUsageUtilization': {'accountUuid': cached_account, 'fetchedAtMs': observed * 1000,
                                      'utilization': {'five_hour': {'utilization': 42, 'resets_at': 5000},
                                                      'seven_day': {'utilization': 78}, 'secret': 'PRIVATE_FIXTURE'}},
            'unrelated': 'PRIVATE_FIXTURE'}), encoding='utf-8')

    async def launch(*args, **kwargs):
        is_version = args[-1] == '--version'
        if not is_version and state['update_cache']:
            cache()
        raw = state['version'].encode() if is_version else state.get('raw', json.dumps(state['report']).encode())
        stdout = asyncio.StreamReader()
        stdout.feed_data(raw)
        if not state['hang']:
            stdout.feed_eof()
        if not is_version and state.get('read_error'):
            stdout = AsyncMock()
            stdout.read.side_effect = state['read_error']
        proc = AsyncMock()
        proc.stdout = stdout
        proc.returncode = None
        proc.wait.return_value = 0 if is_version else state['exit']
        processes.append(proc)
        return proc

    spawn = AsyncMock(side_effect=launch)
    cleanup = AsyncMock()
    monkeypatch.setattr(sources.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(claude_client, 'cancel_claude', cleanup)
    return state, cache, spawn, cleanup, processes


async def test_expired_login_is_owned_by_native_cli_without_reading_credentials(native, tmp_path):
    state, cache, spawn, cleanup, processes = native
    # An expired credential exists, but Loom must never read or rotate it.
    cred = tmp_path / '.claude' / '.credentials.json'
    cred.parent.mkdir()
    original = json.dumps({'claudeAiOauth': {'expiresAt': 1, 'accessToken': 'PRIVATE_FIXTURE'}})
    cred.write_text(original)
    result = await sources.read_claude_quota()
    assert sources.claude_quota_windows(result)[0]['used_percent'] == 42
    assert result['_observed_at'] == 1000
    assert cred.read_text() == original
    assert 'PRIVATE_FIXTURE' not in json.dumps(result)
    assert cleanup.await_count == len(processes) == 2
    args = spawn.await_args_list[1].args
    assert args[1:5] == ('-p', '/usage', '--output-format', 'json')
    assert '--no-session-persistence' in args and '--strict-mcp-config' in args
    assert '{"disableAllHooks":true}' in args and '--setting-sources' in args


async def test_shared_fresh_cache_needs_no_process_and_keeps_real_timestamp(native):
    _, cache, spawn, _, _ = native
    cache(observed=750)
    result = await sources.read_claude_quota()
    assert result['_observed_at'] == 750
    spawn.assert_not_awaited()
    assert 'PRIVATE_FIXTURE' not in json.dumps(result)


@pytest.mark.parametrize('observed,account,cached_account', [
    (699, 'a', 'a'), (1001, 'a', 'a'), (1000, 'a', 'b'), (1000, '', ''),
])
async def test_old_future_or_other_account_cache_requires_native_read(native, observed, account, cached_account):
    _, cache, spawn, _, _ = native
    cache(observed, account, cached_account)
    await sources.read_claude_quota()
    assert spawn.await_count == 2


async def test_config_override_does_not_use_default_account(native, monkeypatch, tmp_path):
    _, cache, spawn, _, _ = native
    cache(observed=800)
    override = tmp_path / 'other'
    cache(observed=900, root=override)
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(override))
    result = await sources.read_claude_quota()
    assert result['_observed_at'] == 900
    spawn.assert_not_awaited()


@pytest.mark.parametrize('version', ['2.1.300 (Claude Code)', 'unrecognized', '9.0.0 (Other CLI)'])
async def test_unknown_or_old_cli_never_receives_prompt(native, version):
    state, _, spawn, cleanup, _ = native
    state['version'] = version
    with pytest.raises(sources.QuotaReadError, match='2.1.301'):
        await sources.read_claude_quota()
    assert spawn.await_count == cleanup.await_count == 1


@pytest.mark.parametrize('field,value', [
    ('num_turns', 1), ('num_turns', False), ('local_command', 'custom'), ('is_error', True),
    ('total_cost_usd', 0.01), ('modelUsage', {'model': {}}), ('usage', {'input_tokens': 1}),
    ('usage', {}), ('type', 'assistant'), ('subtype', 'error_during_execution'),
])
async def test_result_requires_native_command_and_zero_inference(native, field, value):
    state, _, _, cleanup, _ = native
    state['report'][field] = value
    with pytest.raises(sources.QuotaReadError):
        await sources.read_claude_quota()
    assert cleanup.await_count == 2


async def test_throttled_or_failed_fetch_never_relabels_old_cache_current(native):
    state, cache, _, cleanup, _ = native
    cache(observed=600)
    state['update_cache'] = False
    with pytest.raises(sources.QuotaReadError, match='no fresh') as error:
        await sources.read_claude_quota()
    assert error.value.retry_seconds == 300
    assert cleanup.await_count == 2


async def test_cancel_cleans_process_without_starting_a_turn(native):
    state, _, spawn, cleanup, _ = native
    state['hang'] = True
    task = asyncio.create_task(sources.read_claude_quota())
    while not spawn.await_count:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleanup.await_count == 1


@pytest.mark.parametrize('failure', ['malformed', 'oversized', 'timeout', 'exit'])
async def test_bounded_process_failures_are_sanitized_and_cleaned(native, failure):
    state, _, _, cleanup, _ = native
    if failure == 'malformed':
        state['raw'] = b'PRIVATE_FIXTURE'
    elif failure == 'oversized':
        state['raw'] = b'x' * (1024 * 1024 + 1)
    elif failure == 'timeout':
        state['read_error'] = TimeoutError('PRIVATE_FIXTURE')
    else:
        state['exit'] = 1
    with pytest.raises(sources.QuotaReadError) as error:
        await sources.read_claude_quota()
    assert 'PRIVATE_FIXTURE' not in str(error.value)
    assert cleanup.await_count == 2


async def test_no_cli_does_not_attempt_other_auth_paths(native, monkeypatch):
    _, _, spawn, _, _ = native
    monkeypatch.setattr(sources.shutil, 'which', lambda name: None)
    with pytest.raises(sources.QuotaReadError, match='unavailable'):
        await sources.read_claude_quota()
    spawn.assert_not_awaited()


@pytest.mark.parametrize('content', ['[]', '{bad json', '{"cachedUsageUtilization": true}'])
def test_malformed_native_cache_is_unknown(native, tmp_path, content):
    (tmp_path / '.claude.json').write_text(content)
    assert sources.claude_usage_cache() is None


async def test_monitor_coalesces_calls_preserves_age_and_recovers_automatically(native, monkeypatch):
    _, cache, spawn, _, _ = native
    clock = [1000]
    monkeypatch.setattr(sources.time, 'time', lambda: clock[0])
    monkeypatch.setattr(usage, 'read_codex_quota', AsyncMock(return_value={'rateLimits': {}}))
    monkeypatch.setattr(usage, 'read_antigravity_quota', AsyncMock(side_effect=sources.QuotaReadError('Fixture unavailable')))
    monitor = usage.UsageMonitor()
    results = await asyncio.gather(*(monitor.snapshot() for _ in range(8)))
    assert spawn.await_count == 2
    assert results[0]['providers'][1]['status'] == 'ok'
    assert monitor.next_attempt['claude'] == 1300
    clock[0] = 1300
    monkeypatch.setattr(usage, 'read_claude_quota', AsyncMock(side_effect=sources.QuotaReadError('Retry automatically', retry_seconds=300)))
    stale = (await monitor.snapshot())['providers'][1]
    assert stale['status'] == 'stale' and stale['observed_at'] == 1000
    clock[0] = 1599
    await monitor.snapshot()
    assert usage.read_claude_quota.await_count == 1
    clock[0] = 1600
    usage.read_claude_quota.side_effect = None
    usage.read_claude_quota.return_value = {'five_hour': {'utilization': 12}, '_observed_at': 1580}
    recovered = (await monitor.snapshot())['providers'][1]
    assert recovered['status'] == 'ok' and recovered['observed_at'] == 1580
    assert monitor.next_attempt['claude'] == 1880
