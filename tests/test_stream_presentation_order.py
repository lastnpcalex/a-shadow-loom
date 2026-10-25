"""Streaming text, attached output, and activity retain their vertical order."""

from tests.frontend_source import read_frontend_source
from pathlib import Path

import pytest


def test_live_and_recovered_attachments_precede_activity():
    pw = pytest.importorskip('playwright.sync_api')
    root = Path(__file__).resolve().parents[1]
    chat = read_frontend_source(root / 'static/chat.js')
    start = chat.index('function _chatPresentationContainer(')
    helper = chat[start:chat.index('function renderContentBlocks(', start)]
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content('<article class="message assistant streaming"><div class="message-content">Ongoing stream</div>'
                         '<div class="stream-thinking-footer">Looming</div></article>')
        page.add_script_tag(content=helper)
        page.evaluate('''() => {
            const message = document.querySelector('.message');
            _chatPresentationContainer(message).innerHTML = '<section class="chat-item">Attached image</section>';
            message.querySelector('.message-content').append(' More streamed content');
        }''')
        assert page.locator('.message').evaluate("el => [...el.children].map(child => child.className)") == [
            'message-content', 'chat-presentations', 'stream-thinking-footer']
        assert page.locator('.chat-item').bounding_box()['y'] < page.locator('.stream-thinking-footer').bounding_box()['y']
        # An older recovered DOM has the container after the footer; normalize it.
        page.evaluate('''() => {
            const message = document.querySelector('.message');
            message.append(message.querySelector('.chat-presentations'));
            _chatPresentationContainer(message).innerHTML += '<section class="chat-item">Second image</section>';
        }''')
        assert page.locator('.chat-presentations').count() == 1
        assert page.locator('.message > :last-child').get_attribute('class') == 'stream-thinking-footer'
        assert page.locator('.chat-item').count() == 2
        browser.close()
