"""Compaction through real Send, handler, SQLite and SPA; synthetic providers."""
import asyncio
import json

import pytest

from exo.core import database as db
import server
from tests.test_lifecycle_handoff_browser import lifecycle_browser
from tests.test_agent_activity_browser import activity_browser, open_conversation


@pytest.mark.parametrize("harness", ["codex", "claude", "goose"])
async def test_compaction_after_streamed_text_survives_reload_and_export(lifecycle_browser, monkeypatch, harness):
    page, conv, client, workspace = lifecycle_browser
    compact = asyncio.Event()
    finish = asyncio.Event()
    calls = []

    async def launch(*args, **kwargs):
        calls.append(kwargs)
        class Proc:
            pid = 990000001
            returncode = 0
            async def wait(self):
                return 0
        async def events():
            yield {"type": "session_info", "session_id": "compaction-fixture", "model_confirmed": False}
            yield {"type": "text_delta", "text": "Text before boundary. "}
            await compact.wait()
            for _ in range(2):
                yield {"type": "compact_boundary", "session_id": "compaction-fixture"}
            await finish.wait()
            yield {"type": "text_delta", "text": "Text after boundary."}
            yield {"type": "result", "session_id": "compaction-fixture", "is_error": False,
                   "terminal_confirmed": True, "result_text": "Text before boundary. Text after boundary."}
        return Proc(), events()

    monkeypatch.setattr(server.codex_client, "run_codex", launch)
    monkeypatch.setattr(server.claude_client, "run_claude", launch)
    monkeypatch.setattr(server.goose_client, "run_goose", launch)
    from exo.generation import compaction_markers
    monkeypatch.setattr(compaction_markers, "goose_compaction_calls", lambda *a, **kw: [])
    # No native transcript exists for this synthetic session.
    from unittest.mock import AsyncMock
    monkeypatch.setattr(server, "_patch_marker_with_summary", AsyncMock())
    await db.update_conversation_fields(conv["id"], mode=harness,
        cc_model={"codex": "codex-gpt-6.1-sol", "claude": "claude-sonnet-4-6",
                  "goose": "goose:openrouter:deepseek/deepseek-v4.1-flash-1017"}[harness])
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")
    await page.locator('#user-input').fill('Show compaction boundaries')
    await page.locator('#btn-send').click()
    await page.wait_for_function("document.querySelector('.message.streaming')?.textContent.includes('Text before boundary.')")
    compact.set()
    try:
        await page.wait_for_function("document.querySelectorAll('.compact-marker').length === 2")
        assert await page.evaluate("""() => {
            const reply = State.messages.find(m => m.id === State._followingDraftMsgId);
            const markers = State.messages.filter(m => m.role === 'system');
            return markers.length === 2 && reply.parent_id === markers[1].id
                && markers[1].parent_id === markers[0].id;
        }""")
    finally:
        finish.set()
    await page.wait_for_function("!State.isStreaming && document.querySelector('#messages').textContent.includes('Text after boundary.')")
    branch = await db.get_active_branch(conv['id'])
    assert [m['role'] for m in branch] == ['user', 'system', 'system', 'assistant']
    ids = [m['id'] for m in branch]
    assert await page.evaluate("State.messages.map(m => m.id)") == ids
    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function("document.querySelectorAll('.compact-marker').length === 2")
    assert await page.evaluate("State.messages.map(m => m.id)") == ids
    assert await page.locator('.compact-marker-text').all_text_contents() == ['[context compacted]'] * 2
    exported = (await client.get(f'/api/conversations/{conv["id"]}/export')).json()
    imported = await client.post('/api/conversations/import', files={
        'file': ('conversation.json', json.dumps(exported), 'application/json')})
    assert imported.status_code == 200
    assert [m['content'] for m in await db.get_active_branch(imported.json()['id'])] == [m['content'] for m in branch]
    assert len(calls) == 1


async def test_child_boundaries_replay_in_agents_card_without_changing_parent(activity_browser):
    from exo.runtime.agent_events import ChildEventWriter
    page, conv, user, reply, runs = activity_browser
    run = runs[0]
    await open_conversation(page, conv, reply)
    writer = ChildEventWriter(run, server._publish_agent_event)
    try:
        for _ in range(2):
            await writer.emit("compact_boundary", {"text": "[context compacted]"})
        await writer.emit("text_delta", {"text": "Child reply is retained"})
    finally:
        await writer.close()
    await page.locator('#btn-agent-manager').click()
    card = page.locator(f'.agent-run-card[data-run-id="{run["run_id"]}"]')
    await card.locator(':scope > summary').click()
    from playwright.async_api import expect
    await expect(card.locator('.agent-compactions')).to_have_text('[context compacted]\n[context compacted]')
    assert await card.locator('.agent-compactions').text_content() == '[context compacted]\n[context compacted]'
    await page.reload(wait_until='domcontentloaded')
    await open_conversation(page, conv, reply)
    await page.locator('#btn-agent-manager').click()
    card = page.locator(f'.agent-run-card[data-run-id="{run["run_id"]}"]')
    await card.locator(':scope > summary').click()
    await expect(card.locator('.agent-compactions')).to_have_text('[context compacted]\n[context compacted]')
    assert await card.locator('.agent-compactions').text_content() == '[context compacted]\n[context compacted]'
    assert await card.locator('.agent-output').text_content() == 'Child reply is retained'
    assert [m['id'] for m in await db.get_active_branch(conv['id'])] == [user['id'], reply['id']]
