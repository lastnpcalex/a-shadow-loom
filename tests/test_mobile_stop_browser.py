"""Stop from a touch browser whose WebSocket is down, through real Main routes.

Only native Codex execution/cancellation is replaced by a stream that blocks
until the owned task is cancelled. The Stop travels over the page's own HTTP
fallback; no frontend state or message row is written by the test. This does
not simulate a mobile OS or an installed provider.
"""
import asyncio

import pytest

from exo.core import database as db
from tests.test_fullstack_queue_isolation import _eventually, _free_port
from tests.test_lifecycle_handoff_browser import lifecycle_browser
import server


MODEL = "codex-gpt-6.1-sol"


class BlockedStream:
    def __init__(self):
        self.calls = []
        self.cancels = 0
        self.exited = asyncio.Event()

    async def launch(self, prompt, cwd, **kwargs):
        self.calls.append(prompt)
        owner = self

        class Process:
            pid = 990_000_002  # No OS process exists; cancellation is replaced too.
            returncode = None

            async def wait(self):
                await owner.exited.wait()
                return self.returncode

        proc = Process()

        async def events():
            yield {"type": "session_info", "session_id": "mobile-stop-session",
                   "model_confirmed": False}
            yield {"type": "text_delta", "text": "Partial before the signal dropped."}
            await asyncio.Event().wait()

        return proc, events()

    async def cancel(self, proc):
        self.cancels += 1
        await asyncio.sleep(.05)
        proc.returncode = -9
        self.exited.set()


async def _open_with_dead_socket(page, conv, adapter, dead_port):
    await page.add_init_script(f"""(() => {{
        const Native = window.WebSocket;
        window.WebSocket = new Proxy(Native, {{ construct(target, args) {{
            if (sessionStorage.getItem('mobile-stop-outage') === '1') {{
                const url = new URL(args[0]); url.port = '{dead_port}';
                args = [url.toString(), ...args.slice(1)];
            }}
            return new target(...args);
        }} }});
    }})();""")
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")
    async with page.expect_response(lambda r: r.request.method == "PUT"
                                    and r.url.endswith(f"/api/conversations/{conv['id']}")
                                    and (r.request.post_data_json or {}).get("cc_model") == MODEL):
        if await page.locator("#cc-harness-inline").input_value() != "codex":
            await page.locator("#cc-harness-inline").select_option("codex")
        await page.locator("#cc-model-inline").select_option(MODEL)
    await page.locator("#user-input").fill("Start a turn I will stop from a dead socket")
    await page.locator("#btn-send").tap()
    await _eventually(lambda: len(adapter.calls) == 1)
    await page.wait_for_function(
        "State.isStreaming && State._followingDraftMsgId != null && "
        "document.querySelector('.message.streaming')?.textContent.includes('Partial before')")
    await page.evaluate("""() => {
        sessionStorage.setItem('mobile-stop-outage', '1');
        State.ws.close(1000, 'Controlled mobile transport loss');
    }""")
    await page.wait_for_function("State.ws?.readyState !== WebSocket.OPEN")


@pytest.mark.parametrize("lifecycle_browser", [{"mobile": True}], indirect=True)
@pytest.mark.parametrize("button,lifecycle", [
    (".cancel-draft-btn", "cancelled"),
    (".interrupt-draft-btn", "interrupted"),
])
async def test_disconnected_stop_reaches_owned_run_over_http(
    lifecycle_browser, monkeypatch, button, lifecycle,
):
    page, conv, client, workspace = lifecycle_browser
    adapter = BlockedStream()
    monkeypatch.setattr(server.codex_client, "run_codex", adapter.launch)
    monkeypatch.setattr(server.codex_client, "cancel_codex", adapter.cancel)
    await _open_with_dead_socket(page, conv, adapter, _free_port())
    draft_id = await page.evaluate("State._followingDraftMsgId")
    await page.locator("#user-input").fill("Unsent text survives the stop")

    async with page.expect_response(lambda r: r.url.endswith(f"/api/conversations/{conv['id']}/stop")) as stop:
        await page.locator(button).last.tap()
    response = await stop.value
    assert response.ok
    body = await response.json()
    assert body["action"] == ("interrupt" if lifecycle == "interrupted" else "cancel")
    assert body["draft_msg_id"] == draft_id and body["status"] in {"stopped", "stopping"}

    async def stopped():
        message = await db.get_message(draft_id)
        return message if message["turn_lifecycle_state"] == lifecycle else None

    saved = await _eventually(stopped)
    assert adapter.cancels == 1 and len(adapter.calls) == 1
    if lifecycle == "interrupted":
        assert "Partial before the signal dropped." in saved["content"]
    else:
        assert "Partial before the signal dropped." not in saved["content"]
    # The socket is still down: settlement comes from saved state, not an event.
    assert await page.evaluate("State.ws?.readyState !== WebSocket.OPEN")
    await page.wait_for_function("!State.isStreaming && !document.querySelector('.message.streaming')",
                                 timeout=15_000)
    assert await page.locator("#user-input").input_value() == "Unsent text survives the stop"
    assert not await db.get_live_generation_lease(conv["id"])

    # Retrying the same Stop is idempotent and reaches nothing.
    again = await client.post(f"/api/conversations/{conv['id']}/stop",
                              json={"action": "cancel", "draft_msg_id": draft_id})
    assert again.status_code == 200 and again.json()["status"] == "not_active"
    assert adapter.cancels == 1


async def test_http_stop_requires_an_exact_selector(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    path = f"/api/conversations/{conv['id']}/stop"
    # No selector must not degrade into the legacy cancel-all.
    assert (await client.post(path, json={"action": "cancel"})).status_code == 400
    assert (await client.post(path, json={"action": "pause", "gen_id": 1})).status_code == 400
    missing = await client.post("/api/conversations/99999/stop",
                                json={"action": "cancel", "gen_id": 1})
    assert missing.status_code == 404
    stale = await client.post(path, json={"action": "cancel", "gen_id": 424242})
    assert stale.status_code == 200 and stale.json()["status"] == "not_active"


async def test_http_stop_rejects_non_integer_selectors(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    path = f"/api/conversations/{conv['id']}/stop"
    for selector in ({"gen_id": "None"}, {"draft_msg_id": "abc"}, {"gen_id": True}, {"gen_id": [1]}):
        response = await client.post(path, json={"action": "cancel", **selector})
        assert response.status_code == 400, selector


async def test_second_stop_joins_teardown_without_recancelling(lifecycle_browser, monkeypatch):
    page, conv, client, workspace = lifecycle_browser
    adapter = BlockedStream()

    async def slow_cancel(proc):
        adapter.cancels += 1
        await asyncio.sleep(.6)
        proc.returncode = -9
        adapter.exited.set()

    monkeypatch.setattr(server.codex_client, "run_codex", adapter.launch)
    monkeypatch.setattr(server.codex_client, "cancel_codex", slow_cancel)
    async with page.expect_response(lambda r: r.request.method == "PUT"
                                    and r.url.endswith(f"/api/conversations/{conv['id']}")
                                    and (r.request.post_data_json or {}).get("cc_model") == MODEL):
        if await page.locator("#cc-harness-inline").input_value() != "codex":
            await page.locator("#cc-harness-inline").select_option("codex")
        await page.locator("#cc-model-inline").select_option(MODEL)
    await page.locator("#user-input").fill("Stop me twice")
    await page.locator("#btn-send").click()
    await _eventually(lambda: len(adapter.calls) == 1)
    await page.wait_for_function("State.isStreaming && State._followingDraftMsgId != null")
    draft_id = await page.evaluate("State._followingDraftMsgId")
    path = f"/api/conversations/{conv['id']}/stop"
    first = asyncio.create_task(client.post(path, json={"action": "interrupt", "draft_msg_id": draft_id}))
    await asyncio.sleep(.2)  # provider teardown is now in progress
    second = await client.post(path, json={"action": "cancel", "draft_msg_id": draft_id})
    assert second.status_code == 200
    assert (await first).status_code == 200

    async def stopped():
        message = await db.get_message(draft_id)
        return message if message["turn_lifecycle_state"] else None

    saved = await _eventually(stopped)
    # The first request owns the meaning of the stop; the retry only joined it.
    assert saved["turn_lifecycle_state"] == "interrupted"
    assert adapter.cancels == 1
