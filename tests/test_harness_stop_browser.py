"""Shared user stop behavior through real SPA/WS handlers and provider doubles.

Actual Antigravity stream/process cleanup is covered by test_gemini_lifecycle;
these tests verify the browser and persistence contracts across all four routes.
"""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from exo.core import database as db
import server
from tests.test_lifecycle_handoff_browser import lifecycle_browser
from tests.test_fullstack_queue_isolation import _eventually


@pytest.mark.parametrize("harness,model", [
    ("claude", "claude-sonnet-5-5[1m]"),
    ("codex", "codex-gpt-6.1-sol"),
    ("gemini", "gemini:gemini-3.8-flash-high"),
    ("goose", "goose:openrouter:z-ai/glm-5.3-flash"),
])
@pytest.mark.parametrize("action,lifecycle", [("cancelGeneration", "cancelled"),
                                             ("interruptGeneration", "interrupted")])
async def test_stop_and_next_send_need_no_refresh(lifecycle_browser, monkeypatch, harness, model, action, lifecycle):
    page, conv, client, workspace = lifecycle_browser
    launches = []

    class Process:
        pid = None
        returncode = None

        def __init__(self):
            self.exited = asyncio.Event()

        async def wait(self):
            await self.exited.wait()
            return self.returncode

    async def launch(*args, **kwargs):
        proc = Process()
        index = len(launches)
        launches.append(proc)

        async def events():
            yield {"type": "session_info", "session_id": f"stop-fixture-{index}",
                   "model": model, "model_confirmed": True}
            yield {"type": "text_delta", "text": "Preserved fixture partial" if index == 0 else "Next send completed"}
            if index == 0:
                await asyncio.Event().wait()
            proc.returncode = 0
            proc.exited.set()
            yield {"type": "result", "session_id": f"stop-fixture-{index}",
                   "result_text": "Next send completed", "is_error": False,
                   "terminal_confirmed": True}

        return proc, events()

    async def cancel(proc):
        await asyncio.sleep(.1)
        proc.returncode = -9
        proc.exited.set()

    for adapter, run_name, cancel_name in (
        (server.claude_client, "run_claude", "cancel_claude"),
        (server.codex_client, "run_codex", "cancel_codex"),
        (server.gemini_client, "run_gemini", "cancel_gemini"),
        (server.goose_client, "run_goose", "cancel_goose"),
    ):
        monkeypatch.setattr(adapter, run_name, launch)
        monkeypatch.setattr(adapter, cancel_name, cancel)
    monkeypatch.setattr(server, "_prepare_agent_handoff", AsyncMock(return_value="fixture task"))
    await page.evaluate("""async args => {
        await API.put(`/api/conversations/${args.id}`, {mode: args.harness, cc_model: args.model});
        await loadConversation(args.id);
    }""", {"id": conv["id"], "harness": harness, "model": model})
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")
    document_id = await page.evaluate("window.stopFixtureDocument = crypto.randomUUID()")
    await page.locator("#user-input").fill("Start stoppable fixture")
    await page.evaluate("sendMessage()")
    await _eventually(lambda: len(launches) == 1)
    await page.wait_for_function("State.isStreaming && State._followingDraftMsgId != null && document.querySelector('#messages')?.textContent.includes('Preserved fixture partial')")
    draft_id = await page.evaluate("State._followingDraftMsgId")
    started = time.monotonic()
    await page.evaluate(f"{action}()")
    await page.wait_for_function("!State.isStreaming", timeout=5_000)
    assert time.monotonic() - started < 4

    async def stopped():
        message = await db.get_message(draft_id)
        return message if message["turn_lifecycle_state"] == lifecycle else None

    saved = await _eventually(stopped)
    assert await page.evaluate("stopFixtureDocument") == document_id
    if lifecycle == "interrupted":
        assert "Preserved fixture partial" in saved["content"]
        assert saved["cc_session_id"] == "stop-fixture-0"
    else:
        assert "Preserved fixture partial" not in saved["content"]
        assert not saved["cc_session_id"]
    await page.locator("#user-input").fill("Continue without refreshing")
    await page.locator("#btn-send").click()
    await _eventually(lambda: len(launches) == 2)
    await page.wait_for_function("!State.isStreaming && State.messages.some(m => m.content.includes('Next send completed'))")
    assert await page.evaluate("stopFixtureDocument") == document_id
