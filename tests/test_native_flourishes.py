"""Studio recolors the same native frame sequences used by the other themes."""

from tests.frontend_source import read_frontend_source
from pathlib import Path
import pytest


def test_native_animation_sequences_match_in_all_themes():
    pw = pytest.importorskip('playwright.sync_api')
    root = Path(__file__).resolve().parents[1]
    chat = read_frontend_source(root / 'static/chat.js')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content('<div id="stream"><span class="loom-anim"></span><span class="stream-waiting-anim"></span><span class="stream-waiting-text"></span></div>')
        page.evaluate('''() => {
            window.streamingDiv = document.getElementById('stream');
            window._streamStartTime = 0; window._streamTokenCount = 0;
            window._genTimerInterval = null; window._loomAnimInterval = null;
            window._streamWaitingTicker = null; window._streamWaitingFrame = 0;
            window.callbacks = [];
            window.setInterval = (callback, delay) => { callbacks.push({callback, delay}); return callbacks.length - 1; };
            window.clearInterval = () => {};
        }''')
        page.add_script_tag(content=chat[chat.index('const _loomFrames ='):chat.index('function _fmtTok(')])
        page.add_script_tag(content=chat[chat.index('const _CLOTHO_SPINNER_INTERVAL_MS ='):chat.index('function _startStreamWaitingTicker(')])
        page.add_script_tag(content=chat[chat.index('function _startGenTimer('):chat.index('function appendStreamingMessage(')])
        page.add_script_tag(content=chat[chat.index('function _startStreamWaitingTicker('):chat.index('function _stopStreamWaitingTicker(')])
        sequences = []
        for theme in ('legacy', 'exoloom', 'studio'):
            sequences.append(page.evaluate('''theme => {
                document.documentElement.dataset.loomTheme = theme;
                _startGenTimer(); _startStreamWaitingTicker();
                const frames = [];
                for (let i = 0; i < 12; i++) {
                    callbacks[_loomAnimInterval].callback();
                    callbacks[_streamWaitingTicker].callback();
                    frames.push([document.querySelector('.loom-anim').textContent,
                        document.querySelector('.stream-waiting-anim').textContent]);
                }
                return {frames, delay: callbacks[_loomAnimInterval].delay};
            }''', theme))
        assert sequences[0] == sequences[1] == sequences[2]
        assert sequences[2]['delay'] == 120
        assert len({pair[0] for pair in sequences[2]['frames']}) > 1
        assert len({pair[1] for pair in sequences[2]['frames']}) > 1
        assert len(sequences[2]['frames'][0][0]) > 10
        browser.close()
