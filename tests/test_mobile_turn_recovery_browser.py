"""Touch-browser recovery through real admission/handler/persistence.

Only native Codex execution/cancellation is replaced by a gated event stream.
No frontend streaming state, message response, or completed DB row is invented
by the test. This does not simulate a mobile OS or an installed provider.
"""
import asyncio
import json
from pathlib import Path
import time

import pytest

from exo.core import database as db
from tests.lifecycle_metrics import observe
from tests.test_fullstack_queue_isolation import _eventually, _free_port
from tests.test_lifecycle_handoff_browser import lifecycle_browser
import server


MODEL = "codex-gpt-6.1-sol"


class AdapterStream:
    def __init__(self):
        self.calls = []
        self.release = asyncio.Event()
        self.exited = asyncio.Event()
        self.proc = None

    async def launch(self, prompt, cwd, **kwargs):
        self.calls.append({"prompt": prompt, "cwd": cwd, **kwargs})
        owner = self

        class Process:
            pid = 990_000_001  # No OS process exists; cancellation is replaced too.
            returncode = None

            async def wait(self):
                await owner.exited.wait()
                return self.returncode

        self.proc = Process()

        async def events():
            try:
                # The session is simulated; no native model identity is asserted.
                yield {"type": "session_info", "session_id": "mobile-fixture-session", "model_confirmed": False}
                yield {"type": "text_delta", "text": "Partial mobile answer. "}
                await self.release.wait()
                yield {"type": "text_delta", "text": "Finished while disconnected."}
                yield {"type": "result", "is_error": False, "terminal_confirmed": True,
                       "session_id": "mobile-fixture-session",
                       "result_text": "Partial mobile answer. Finished while disconnected."}
            finally:
                self.proc.returncode = 0
                self.exited.set()

        return self.proc, events()

    async def cancel(self, proc):
        assert proc is self.proc
        self.release.set()
        proc.returncode = 0
        self.exited.set()


@pytest.mark.parametrize("lifecycle_browser", [{"mobile": True}], indirect=True)
@pytest.mark.parametrize("landing", ["http", "socket_after_reload"])
async def test_mobile_send_recovers_owned_turn_and_unsent_attachment(
    lifecycle_browser, monkeypatch, tmp_path, record_property, landing,
):
    page, conv, client, workspace = lifecycle_browser
    adapter = AdapterStream()
    monkeypatch.setattr(server.codex_client, "run_codex", adapter.launch)
    monkeypatch.setattr(server.codex_client, "cancel_codex", adapter.cancel)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    dead_port = _free_port()
    await page.add_init_script(f"""(() => {{
        const Native = window.WebSocket;
        window.mobileSocketFailures = 0;
        window.mobileSocketEvents = [];
        window.WebSocket = new Proxy(Native, {{ construct(target, args) {{
            if (sessionStorage.getItem('mobile-fixture-outage') === '1') {{
                const url = new URL(args[0]); url.port = '{dead_port}';
                args = [url.toString(), ...args.slice(1)];
            }}
            const socket = new target(...args);
            socket.addEventListener('error', () => mobileSocketFailures++);
            socket.addEventListener('message', event => {{
                const data = JSON.parse(event.data);
                mobileSocketEvents.push(data);
                if (mobileSocketEvents.length > 30) mobileSocketEvents.shift();
            }});
            return socket;
        }} }});
    }})();""")
    # Init scripts apply on navigation; establish the same wrapper on this
    # already-loaded page without changing any application-owned state.
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")
    async with page.expect_response(lambda response: response.request.method == "PUT"
                                    and response.url.endswith(f"/api/conversations/{conv['id']}")
                                    and (response.request.post_data_json or {}).get("cc_model") == MODEL):
        if await page.locator("#cc-harness-inline").input_value() != "codex":
            await page.locator("#cc-harness-inline").select_option("codex")
        await page.locator("#cc-model-inline").select_option(MODEL)
    await page.wait_for_function("model => State.currentConv.cc_model === model", arg=MODEL)
    client_id = await page.evaluate("_loomClientInstanceId")
    submitted = "An actual mobile Send through Loom admission"
    await page.locator("#user-input").fill(submitted)
    await page.locator("#btn-send").tap()
    await _eventually(lambda: len(adapter.calls) == 1)
    await page.wait_for_function("State.isStreaming && document.querySelector('.message.streaming')?.textContent.includes('Partial mobile answer.')")
    assert adapter.calls[0]["model"] == MODEL
    assert submitted in adapter.calls[0]["prompt"]
    assert adapter.calls[0]["cwd"] == str(workspace)
    lease = await db.get_live_generation_lease(conv["id"])
    assert lease and lease["draft_msg_id"]
    draft_id = lease["draft_msg_id"]
    draft = await db.get_message(draft_id)
    parent_id = draft["parent_id"]
    assert (await db.get_message(parent_id))["content"] == submitted
    thread_id = draft["loom_thread_id"]
    assert await page.evaluate("State.loomCursor.thread_id") == thread_id

    unsent = "My unsent next prompt survives a mobile outage"
    await page.locator("#user-input").fill(unsent)
    # /api/config reloads configuration during navigation. Set this after that
    # reload, immediately before uploading, so no fixture writes reach uploads/.
    monkeypatch.setattr(server.config, "upload_dir", str(uploads))
    await page.locator("#file-input").set_input_files({
        "name": "phone-notes.txt", "mimeType": "text/plain", "buffer": b"Pending phone attachment",
    })
    await page.wait_for_function("State.pendingImages.length === 1 && pendingAttachmentUploads() === 0")
    attachment = await page.evaluate("State.pendingImages[0]")
    assert Path(attachment["path"]).resolve().is_relative_to(uploads.resolve())
    assert Path(attachment["path"]).read_bytes() == b"Pending phone attachment"
    await page.evaluate("""() => {
        sessionStorage.setItem('mobile-fixture-outage', '1');
        State.ws.close(1000, 'Controlled mobile transport loss');
    }""")
    await page.wait_for_function("mobileSocketFailures > 0")
    assert "Partial mobile answer." in await page.locator(".message.streaming").inner_text()
    assert len(adapter.calls) == 1

    if landing == "socket_after_reload":
        await page.reload(wait_until="domcontentloaded")
        await page.wait_for_function("typeof State !== 'undefined' && !State._restoringView && mobileSocketFailures > 0")
        assert await page.locator("#user-input").input_value() == unsent
        assert await page.evaluate("State.pendingImages") == [attachment]
        # Establish the failing ordering: the persisted empty card has already
        # rendered, and no live snapshot can arrive through the broken socket.
        saved_card = page.locator(f'.message[data-msg-id="{draft_id}"]')
        assert await saved_card.count() == 1
        assert await saved_card.locator('.generating-placeholder').count() == 1
        assert not await page.evaluate("mobileSocketEvents.some(event => event.type === 'generation_active')")
        await page.evaluate("""() => {
            sessionStorage.removeItem('mobile-fixture-outage');
            window.dispatchEvent(new Event('focus'));
        }""")
        await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._reconstructing && !State.ws._needsSync")
        await page.wait_for_function("""id => State.isStreaming && State._streamIsOurBranch === true &&
            State._followingDraftMsgId === id""", arg=draft_id)
        assert await page.locator(".message.streaming").count() == 1
        assert await page.locator(f'.message[data-msg-id="{draft_id}"]').count() == 1

    started = time.monotonic()
    adapter.release.set()
    await asyncio.wait_for(adapter.exited.wait(), 10)

    async def persisted_terminal():
        row = await db.get_message(draft_id)
        finished = await db.get_generation_lease(lease["lease_id"])
        # Ordinary successful turns retain a nullable legacy lifecycle field.
        # The message duration plus the released, completed lease establish
        # persistence and teardown without manufacturing a terminal DB update.
        return row if (row["generation_ms"] is not None and finished["released_at"]
                       and finished["terminal_state"] == "completed") else None

    landed = await _eventually(persisted_terminal)
    assert landed["content"] == "Partial mobile answer. Finished while disconnected."
    try:
        await page.wait_for_function("""id => !State.isStreaming && !State._reconstructing &&
            !document.querySelector('.message.streaming') &&
            document.querySelector(`.message[data-msg-id="${id}"]`)?.textContent.includes('Finished while disconnected.')""",
            arg=draft_id, timeout=15000)
    except Exception:
        ui = await page.evaluate("""() => ({streaming: State.isStreaming,
            reconstructing: State._reconstructing, following: State._followingGenId,
            draft: State._followingDraftMsgId, ours: State._streamIsOurBranch,
            queued: _queuedStreamEventsDuringReconstruct.length,
            settling: !!State._terminalSettlementPromise, cursor: State.loomCursor,
            messages: State.messages, rows: document.querySelector('#messages').innerText,
            events: mobileSocketEvents})""")
        pytest.fail(f"Saved turn did not land: {json.dumps(ui)}")
    assert await page.locator(f'.message[data-msg-id="{draft_id}"]').count() == 1
    assert await page.locator('.generating-placeholder').count() == 0
    if landing == "http":
        assert await page.evaluate("State.ws.readyState !== WebSocket.OPEN")
        assert not await page.evaluate("mobileSocketEvents.some(event => event.type === 'stream_end')")
    assert await page.locator("#user-input").input_value() == unsent
    assert await page.evaluate("State.pendingImages") == [attachment]
    assert await page.locator("#cc-model-inline").input_value() == MODEL
    assert await page.evaluate("State.loomCursor.leaf_message_id") == draft_id
    assert await page.evaluate("State.loomCursor.thread_id") == thread_id
    assert len(adapter.calls) == 1, "Recovery must not launch another provider"

    if landing == "http":
        await page.evaluate("""() => {
            sessionStorage.removeItem('mobile-fixture-outage');
            window.dispatchEvent(new Event('focus'));
        }""")
        await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State.ws._needsSync")
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("""id => State.ws?.readyState === WebSocket.OPEN && !State._restoringView &&
        !State.isStreaming && document.querySelector(`.message[data-msg-id="${id}"]`)?.textContent.includes('Finished while disconnected.')""",
        arg=draft_id)
    assert await page.locator("#user-input").input_value() == unsent
    assert await page.evaluate("State.pendingImages") == [attachment]
    # A reload creates a new page identity; the durable thread/leaf are retained.
    reloaded_client_id = await page.evaluate("_loomClientInstanceId")
    assert reloaded_client_id != client_id
    assert await page.evaluate("State.loomCursor.thread_id") == thread_id
    assert await page.evaluate("State.loomCursor.leaf_message_id") == draft_id
    assert await page.locator("#cc-model-inline").input_value() == MODEL
    assert await page.locator(f'.message[data-msg-id="{draft_id}"]').count() == 1
    assert not await db.get_live_generation_lease(conv["id"])
    cursor = await db.get_client_loom_cursor(conv["id"], reloaded_client_id)
    assert cursor["thread_id"] == thread_id and cursor["leaf_message_id"] == draft_id
    rows = await db.get_conversation_tree(conv["id"])
    assert [row["id"] for row in rows] == [parent_id, draft_id]
    assert len(adapter.calls) == 1
    observe(record_property, f"mobile_{landing}_owned_turn_recovery",
            wall_ms=(time.monotonic() - started) * 1000, launches=len(adapter.calls))
