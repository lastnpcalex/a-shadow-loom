"""Child usage joins existing totals without replay, resume or parent duplication."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from exo.core import database as db
from exo.metrics.usage_activity import UsageActivity

NOW = datetime(2026, 10, 16, 12, tzinfo=ZoneInfo('America/Los_Angeles')).timestamp()
pytestmark = pytest.mark.usefixtures('isolated_request_sources')


async def event(run, kind, payload=None, at=NOW-60):
    return await db.append_agent_events(run, [{'event_kind': kind, 'payload': payload or {}, 'created_at': at}])


async def child(conv, run='child', harness='codex', parent=None):
    await db.create_agent_run(run, conv['id'], 'Fixture task', requested_harness=harness, parent_run_id=parent)
    await event(run, 'agent_started')
    return run


@pytest.mark.parametrize('harness, expected_input', [('claude', 300), ('codex', 300), ('gemini', 200), ('goose', 300)])
async def test_child_counts_merge_into_daily_weekly_report_and_chart(harness, expected_input, isolated_request_sources):
    conv = await db.create_conversation('Usage fixture')
    parent = await db.add_message(conv['id'], 'assistant', 'Parent', turn_input_tokens=10, turn_output_tokens=5)
    conn = await db.get_db()
    await conn.execute('UPDATE messages SET created_at=? WHERE id=?', (NOW-120, parent['id']))
    run = await child(conv, harness=harness)
    await event(run, 'usage', {'input_tokens': 100, 'output_tokens': 20})
    if harness != 'gemini':
        isolated_request_sources(harness, 100, 20, NOW-60)
    activity = UsageActivity(clock=lambda: NOW)
    await activity.snapshot(force=True)  # Persist midway through the attempt.
    await event(run, 'usage', {'input_tokens': 200, 'output_tokens': 30})
    if harness != 'gemini':
        isolated_request_sources(harness, 200, 30, NOW-30)
    expected = expected_input + 50 + 15
    for _ in range(2):
        snapshot = await activity.snapshot(force=True)
        assert snapshot['periods']['today']['total'] == expected
        assert snapshot['periods']['week']['total'] == expected
        assert snapshot['periods']['today']['turns'] == (2 if harness == 'gemini' else 3)
        assert (await activity.chart(period='day'))['totals']['total'] == expected
    from exo.metrics.usage_activity_store import save_report
    tz = ZoneInfo('America/Los_Angeles')
    report = await save_report(conn, datetime.fromtimestamp(NOW, tz).date(), tz, datetime.fromtimestamp(NOW, tz))
    assert report['total'] == expected
    await db.delete_conversation(conv['id'])
    assert (await activity.snapshot(force=True))['periods']['today']['total'] == expected


async def test_resumed_and_nested_children_count_each_attempt_once():
    conv = await db.create_conversation('Resumes')
    run = await child(conv, harness='gemini')
    await event(run, 'usage', {'input_tokens': 10, 'output_tokens': 2}, NOW-86400)
    # Attribution follows attempt start, not a later resume's mutable run time.
    conn = await db.get_db()
    await conn.execute("UPDATE agent_events SET created_at=? WHERE run_id=? AND event_kind='agent_started'", (NOW-86400, run))
    await event(run, 'agent_failed')
    await event(run, 'agent_started')
    await event(run, 'usage', {'input_tokens': 20, 'output_tokens': 3})
    nested = await child(conv, run='nested', parent=run, harness='gemini')
    await event(nested, 'usage', {'input_tokens': 30, 'output_tokens': 4})
    activity = UsageActivity(clock=lambda: NOW)
    for _ in range(2):
        result = await activity.snapshot(force=True)
        assert result['periods']['today']['total'] == 57
        assert result['periods']['week']['total'] == 69
        assert result['periods']['week']['turns'] == 3


async def test_missing_invalid_usage_and_attestation_preserve_coverage():
    conv = await db.create_conversation('Missing counts')
    run = await child(conv, harness='local')
    await event(run, 'model_attestation', {'model_attestation': {'harness': 'Claude Code', 'model_provider': 'llama'}})
    await event(run, 'usage', {'input_tokens': True, 'output_tokens': -2})
    activity = UsageActivity(clock=lambda: NOW)
    await activity.snapshot(force=True)
    from exo.metrics import usage_activity_store as store
    conn = await db.get_db()
    first = store.summarize(await store.rows(conn))
    assert first['total'] is None
    assert first['counted_turns'] == 0
    await event(run, 'usage', {'output_tokens': 7})
    result = await activity.snapshot(force=True)
    retained_rows = await store.rows(conn)
    retained = store.summarize(retained_rows)
    assert retained['input'] is None and retained['output'] == 7
    assert retained['coverage'] == 'partial'
    assert retained_rows[0][1] == 'llama-server'
    harness = await conn.execute_fetchall('SELECT harness FROM usage_activity_children')
    assert harness[0][0] == 'claude'
    # The native source owns Claude requests; partial child telemetry must not
    # become a second count in the machine total.
    assert result['periods']['today']['total'] == 0
    assert (await activity.chart(period='day'))['totals']['total'] == 0


async def test_deletion_before_first_snapshot_retains_child_counts():
    conv = await db.create_conversation('Deleted before dashboard opened')
    run = await child(conv, harness='gemini')
    await event(run, 'usage', {'input_tokens': 41, 'output_tokens': 9})
    await db.delete_conversation(conv['id'])
    activity = UsageActivity(clock=lambda: NOW)
    assert (await activity.snapshot(force=True))['periods']['today']['total'] == 50
    assert (await activity.chart(period='day'))['totals']['total'] == 50
