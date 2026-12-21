"""Real Chromium regression for angle-bracket placeholders like <Title> in chat messages."""
import asyncio

from playwright.async_api import expect

from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


PASTE_SAMPLE = """Formats You Need (and How ES-DE Handles Each)

1. Decrypted JB / Disc Folder (easiest — rename folder to .ps3dir ):
   - A folder containing PS3_GAME/USRDIR/EBOOT.BIN and PS3_DISC.SFB .
2. Decrypted .iso :
   - Drop <Title> (USA).iso straight into /mnt/media/games/roms/ps3/ .
   - Watch out for encrypted Redump ISOs: Raw Redump .iso dumps are disc-encrypted.
3. PSN Digital .pkg + .rap :
   - dev_hdd0/game/<TITLE_ID>/ (with its .rap license file placed in exdata/ ).
   - Once installed, create a 1-line text file <Title> (USA).ps3 in /mnt/media/games/roms/ps3/ containing the Title ID.
"""


async def test_user_send_preserves_text_after_title_and_html_like_tags(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, _ = activity_browser

    class Proc:
        pid = 99999
        returncode = 0

        async def wait(self):
            return 0

    async def fake_run_codex(prompt, *args, **kwargs):
        async def events():
            yield {"type": "session_info", "session_id": "angle-test-session", "model": "gpt-6.1-sol"}
            reply = (
                "| Step | Note |\n"
                "| --- | --- |\n"
                "| 1 | Line A<br>Line B |\n\n"
                "Drop <Title> (USA).iso and dev_hdd0/game/<TITLE_ID>/ here.\n\n"
                "<details><summary>Extra</summary>Visible after <Title> inside details.</details>"
            )
            yield {"type": "text_delta", "text": reply}
            await asyncio.sleep(0.05)
            yield {
                "type": "result",
                "session_id": "angle-test-session",
                "is_error": False,
                "terminal_confirmed": True,
                "result_text": reply,
            }

        return Proc(), events()

    monkeypatch.setattr(server.codex_client, "run_codex", fake_run_codex)
    await open_conversation(page, conv, assistant)

    await page.evaluate("""() => {
        State.currentConv.cc_model = 'codex-gpt-6.1-sol';
        State.currentConv.mode = 'codex';
        const picker = document.getElementById('cc-model-inline');
        picker.add(new Option('Fixture Codex', 'codex-gpt-6.1-sol'));
        picker.value = 'codex-gpt-6.1-sol';
    }""")

    # 1. Paste/fill the sample containing `<Title> ` and `<TITLE_ID>` and send it.
    await page.locator("#user-input").fill(PASTE_SAMPLE)
    await page.locator("#btn-send").click()
    await page.wait_for_function("!State.isStreaming && State.messages.some(m => m.role === 'assistant' && m.content.includes('Line B'))")

    user_msgs = page.locator("#messages .message.user")
    sent_user = user_msgs.last
    sent_content = sent_user.locator(".message-content")
    await expect(sent_content).to_contain_text("Drop <Title> (USA).iso straight into /mnt/media/games/roms/ps3/ .")
    await expect(sent_content).to_contain_text("Watch out for encrypted Redump ISOs")
    await expect(sent_content).to_contain_text("dev_hdd0/game/<TITLE_ID>/")
    await expect(sent_content).to_contain_text("Once installed, create a 1-line text file <Title> (USA).ps3")
    assert await sent_content.locator("title").count() == 0

    # 2. Canceling inline edit on that user message must also preserve everything after `<Title> `.
    await sent_user.locator('button[title="Edit"]').click()
    await expect(sent_user.locator(".edit-message-input")).to_be_visible()
    await sent_user.locator(".edit-cancel").click()
    await expect(sent_user.locator(".message-content")).to_contain_text("Once installed, create a 1-line text file <Title> (USA).ps3")
    assert await sent_user.locator(".message-content title").count() == 0

    # 3. Assistant reply preserves unbackticked `<Title>` while still rendering safe HTML (`<br>`, `<details>`).
    reply_content = page.locator("#messages .message.assistant").last.locator(".message-content")
    await expect(reply_content).to_contain_text("Drop <Title> (USA).iso and dev_hdd0/game/<TITLE_ID>/ here.")
    assert await reply_content.locator("table br").count() == 1
    await expect(reply_content.locator("details summary")).to_have_text("Extra")
    await reply_content.locator("details summary").click()
    await expect(reply_content.locator("details")).to_contain_text("Visible after <Title> inside details.")
    assert await reply_content.locator("title").count() == 0

    # 4. Highlight-to-Reply across `<Title> (USA).iso` in the assistant reply preserves quoted text after `<Title> `.
    await page.evaluate("""() => {
        const p = [...document.querySelectorAll('#messages .message.assistant')].pop()
            .querySelectorAll('.message-content p');
        const target = [...p].find(el => el.textContent.includes('Drop <Title>'));
        const range = document.createRange();
        range.selectNodeContents(target);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
    }""")
    reply_btn = page.locator("#reply-float-btn")
    await expect(reply_btn).to_be_visible()
    await reply_btn.dispatch_event("mousedown")
    await expect(page.locator("#reply-quote-bar")).to_be_visible()
    await expect(page.locator("#reply-quote-bar .reply-quote-text")).to_contain_text("Drop <Title> (USA).iso")
    await page.locator("#user-input").fill("Does this keep everything after <Title> ?")
    await page.locator("#btn-send").click()
    await page.wait_for_function("() => !State.isStreaming && State.messages.some(m => m.role === 'user' && m.content.includes('Does this keep everything'))")
    reply_user_content = page.locator("#messages .message.user").last.locator(".message-content")
    await expect(reply_user_content.locator("blockquote")).to_contain_text("Drop <Title> (USA).iso and dev_hdd0/game/<TITLE_ID>/ here.")
    await expect(reply_user_content).to_contain_text("Does this keep everything after <Title> ?")
    assert await reply_user_content.locator("title").count() == 0

    # 5. Reload persists and renders the full user messages intact.
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("typeof loadConversation === 'function' && !document.body.classList.contains('app-booting')")
    await open_conversation(page, conv, assistant)
    await expect(page.locator("#messages .message.user").nth(1).locator(".message-content")).to_contain_text(
        "Once installed, create a 1-line text file <Title> (USA).ps3"
    )

    # 6. User messages escape block-level tags (<Title>, <script>, <input>) while keeping markdown & code spans un-double-escaped.
    edge_msg = (
        "<Title>\n"
        "**still bold**\n\n"
        "<script>\n"
        "Try <input type=\"text\"> and `<Title>`.\n\n"
        "```html\n"
        "<Title>InsideFence</Title>\n"
        "```"
    )
    await page.locator("#user-input").fill(edge_msg)
    await page.locator("#btn-send").click()
    await page.wait_for_function("() => !State.isStreaming && State.messages.some(m => m.role === 'user' && m.content.includes('InsideFence'))")

    edge_content = page.locator("#messages .message.user").last.locator(".message-content")
    assert await edge_content.locator("title, script, input").count() == 0
    await expect(edge_content).to_contain_text("<Title>")
    await expect(edge_content.locator("strong")).to_have_text("still bold")
    await expect(edge_content).to_contain_text("<script>")
    await expect(edge_content).to_contain_text('Try <input type="text"> and <Title>.')
    await expect(edge_content.locator("pre code")).to_contain_text("<Title>InsideFence</Title>")
    text = await edge_content.inner_text()
    assert "&lt;" not in text
