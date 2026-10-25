"""Attribute sessionless counters using exact per-turn harness evidence."""
import json

import pytest

from exo.core import database as db
from exo.metrics import usage_activity_store as store


@pytest.mark.parametrize('harness, expected', [
    ('Codex app-server', 'codex'), ('Antigravity (agy)', 'gemini'),
    ('Claude Code', 'claude'), ('Goose ACP', 'goose'),
])
@pytest.mark.parametrize('encoded', [True, False])
def test_actual_harness_names_classify_without_native_session(harness, expected, encoded):
    evidence = {'harness': harness}
    if encoded:
        evidence = json.dumps(evidence)
    assert store.footer_harness(None, evidence) == expected
    assert store.footer_provider(None, None, evidence) == expected


async def test_next_mirror_reclassifies_existing_counters_without_changing_totals():
    conv = await db.create_conversation('Attribution fixture', mode='goose')
    message = await db.add_message(conv['id'], 'assistant', 'Fixture',
                                   turn_input_tokens=326794, turn_output_tokens=12428)
    conn = await db.get_db()
    await store.retain_footer_usage(conn)
    await db.update_message_content(message['id'], model_attestation=json.dumps({
        'harness': 'Codex app-server', 'model_provider': 'openai'}))
    await store.retain_footer_usage(conn)
    await store.retain_footer_usage(conn)
    async with conn.execute('SELECT provider,harness,input_tokens,output_tokens FROM usage_activity_footer WHERE message_id=?',
                            (message['id'],)) as cursor:
        assert tuple(await cursor.fetchone()) == ('codex', 'codex', 326794, 12428)


def test_unknown_model_or_current_conversation_cannot_invent_harness():
    evidence = {'model_provider': 'openai', 'harness': 'unknown harness'}
    assert store.footer_harness(None, evidence) == 'unlabeled'
    assert store.footer_provider(None, 'gpt-test', evidence) == 'unlabeled'
