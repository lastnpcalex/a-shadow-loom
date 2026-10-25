"""Computed browser styles for Studio chat surfaces and instance identity."""

from tests.frontend_source import read_frontend_source
from pathlib import Path

import pytest


def test_workspace_favicon_persists_per_instance(tmp_path, monkeypatch):
    from exo.core import config
    monkeypatch.setattr(config, 'config_path', lambda: str(tmp_path / 'config.json'))
    first = config.Config()
    first.update_from_dict({'workspace_favicon': 'data:image/png;base64,aGVsbG8='})
    second = config.Config()
    second.load()
    assert second.workspace_favicon == first.workspace_favicon
    first.update_from_dict({'workspace_favicon': ''})
    second.load()
    assert second.workspace_favicon == ''


def test_studio_chat_surfaces_follow_selected_colors():
    playwright = pytest.importorskip('playwright.sync_api')
    root = Path(__file__).resolve().parents[1]
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content('<html data-loom-theme="studio"><body>'
                         '<div class="message user">User</div>'
                         '<div class="message assistant">Assistant</div>'
                         '<div class="model-attestation-verified">Verified</div>'
                         '</body></html>')
        page.add_style_tag(content=(root / 'static/style.css').read_text(encoding='utf-8'))
        page.add_style_tag(content=(root / 'static/appearance.css').read_text(encoding='utf-8'))
        for surface in ('opaque', 'subtle', 'glass', 'ghost'):
            page.evaluate('''surface => {
                const root = document.documentElement;
                root.dataset.loomSurface = surface;
                root.style.setProperty('--studio-surface', '#302020');
                root.style.setProperty('--scene-color', '#ee4444');
                root.style.setProperty('--studio-verified', '#ee4444');
            }''', surface)
            colors = page.evaluate('''() => ['.message.user', '.message.assistant'].map(s => {
                const element = document.querySelector(s);
                const actual = getComputedStyle(element).backgroundColor;
                const expected = document.createElement('div');
                expected.style.background = s.includes('user') ? 'var(--user-bg)' : 'var(--assistant-bg)';
                document.body.append(expected);
                const value = getComputedStyle(expected).backgroundColor;
                expected.remove();
                return [actual, value];
            })''')
            assert all(actual == expected for actual, expected in colors), (surface, colors)
        assert page.locator('.model-attestation-verified').evaluate(
            'el => getComputedStyle(el).color') == 'rgb(238, 68, 68)'
        # Exercise the real tab renderer: activity must restore instance identity.
        chat = read_frontend_source(root / 'static/chat.js')
        renderer = chat[chat.index('function _renderBrowserTabState()'):chat.index('function setBrowserTabState(')]
        page.evaluate('''() => {
            document.head.insertAdjacentHTML('beforeend', '<link id="loom-favicon" rel="icon" href="/default.svg">');
            window.State = {config: {workspace_favicon: 'data:image/png;base64,aGVsbG8='}};
            window._browserTabState = 'idle';
            window._browserTabBaseTitle = () => 'Loom';
            window._browserTabFavicon = (glyph, color) => { window.lastFaviconColor = color; return 'data:image/svg+xml,activity'; };
            window._TAB_ACTIVITY_FRAMES = ['⠋'];
            window._browserTabFrame = 0;
            window.EXOAppearance = {snapshot: () => ({faviconSpinnerColor: '#123456'})};
        }''')
        page.add_script_tag(content=renderer)
        page.evaluate('_renderBrowserTabState()')
        assert page.locator('#loom-favicon').get_attribute('href') == 'data:image/png;base64,aGVsbG8='
        page.evaluate("_browserTabState = 'looming'; document.dispatchEvent(new CustomEvent('loom-appearance-change'))")
        assert page.evaluate('lastFaviconColor') == '#123456'
        page.evaluate("document.documentElement.dataset.loomTheme = 'legacy'; _renderBrowserTabState()")
        assert page.evaluate('lastFaviconColor') == '#00ffff'
        page.evaluate("_browserTabState = 'permission'; _renderBrowserTabState()")
        assert page.locator('#loom-favicon').get_attribute('href') == 'data:image/svg+xml,activity'
        page.evaluate("_browserTabState = 'idle'; _renderBrowserTabState()")
        assert page.locator('#loom-favicon').get_attribute('href') == 'data:image/png;base64,aGVsbG8='
        browser.close()
