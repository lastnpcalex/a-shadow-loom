"""Browser acceptance for the full-page editor without a live Loom process."""

from tests.frontend_source import read_frontend_source
from pathlib import Path
import re

import pytest


def test_editor_preview_persistence_undo_and_return(tmp_path):
    pw = pytest.importorskip('playwright.sync_api')
    root = Path(__file__).resolve().parents[1]
    index = (root / 'static/index.html').read_text(encoding='utf-8')
    controls = re.search(r'<fieldset id="appearance-controls">.*?</fieldset>', index, re.S).group()
    html = '''<!doctype html><html><head><meta charset="utf-8">
        <link rel="stylesheet" href="/static/style.css">
        <link rel="stylesheet" href="/static/appearance.css">
        <link rel="stylesheet" href="/static/studio-editor.css">
        <script src="/static/braille-palette.js"></script>
        <script src="/static/appearance.js"></script>
        <script src="/static/studio-editor.js" defer></script>
        </head><body><div id="app"><textarea id="draft">Unsent draft</textarea></div>
        <div id="studio-backdrop"></div><canvas id="studio-braille-canvas"></canvas>
        <div id="modal-settings" class="modal"><div class="modal-content">''' + controls + '</div></div></body></html>'
    errors = []
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={'width': 1440, 'height': 1000})
        page = context.new_page()

        def serve(route):
            url = route.request.url
            if '/static/' in url:
                path = root / 'static' / url.split('/static/', 1)[1].split('?', 1)[0]
                if path.is_file() and path.suffix in ('.js', '.css'):
                    route.fulfill(path=str(path))
                    return
                route.abort()
            else:
                route.fulfill(body=html, content_type='text/html')

        page.route('**/*', serve)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://studio.test/?conversation=42')
        page.select_option('#appearance-theme', 'studio')
        assert page.locator('#studio-editor').evaluate('el => el.open')
        assert page.locator('#draft').input_value() == 'Unsent draft'
        page.locator('.studio-mini-chat [data-studio-part="text"]').click()
        page.locator('#studio-color-hex').fill('#ffcc88')
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#ffcc88'
        app = read_frontend_source(root / 'static/app.js')
        page.add_script_tag(content=app[app.index('function applyInstanceSettings('):app.index('async function init()')])
        saved = page.evaluate('EXOAppearance.snapshot()')
        exported = page.evaluate('EXOAppearance.exportTheme()')
        assert exported['format'] == 'exo-studio-theme'
        with page.expect_download() as download:
            page.locator('#studio-export').click()
        assert download.value.suggested_filename == 'studio-theme.json'
        imported = {**exported, 'settings': {**exported['settings'], 'textColor': '#123456'}}
        import json
        def upload(value):
            page.locator('#studio-theme-file').set_input_files({
                'name': 'shared-theme.json', 'mimeType': 'application/json',
                'buffer': json.dumps(value).encode()})
        upload(imported)
        page.wait_for_function("EXOAppearance.snapshot().textColor === '#123456'")
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-appearance-v1')).textColor") == '#ffcc88'
        page.locator('#studio-import-cancel').click()
        assert page.evaluate('EXOAppearance.snapshot()') == saved
        upload(imported)
        page.locator('#studio-import-apply').click()
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-appearance-v1')).textColor") == '#123456'
        page.locator('#studio-undo').click()
        assert page.evaluate('EXOAppearance.snapshot()') == saved
        upload({'format': 'wrong'})
        page.wait_for_function("document.getElementById('studio-save-status').textContent.includes('Choose an EXO')")
        assert page.evaluate('EXOAppearance.snapshot()') == saved
        page.evaluate("applyInstanceSettings({label:'Renamed in Admin', theme:'exoloom'})")
        assert page.evaluate('EXOAppearance.snapshot()') == saved
        assert page.locator('.studio-mini-chat p').nth(1).evaluate('el => getComputedStyle(el).color') == 'rgb(255, 204, 136)'
        page.locator('#studio-undo').click()
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#f0f3f6'
        page.select_option('#studio-part', 'surface')
        page.locator('#studio-color-hex').fill('#302020')
        page.locator('[data-studio-part="controls"]').click()
        page.locator('#studio-color-hex').fill('#182c38')
        for selector in ('#studio-part', '#studio-part option', '.studio-controls-sample'):
            assert page.locator(selector).first.evaluate('el => getComputedStyle(el).backgroundColor') == 'rgb(24, 44, 56)'
        assert page.locator('#studio-part').evaluate('el => getComputedStyle(el).colorScheme') == 'dark'
        page.select_option('#studio-part', 'warning')
        page.locator('#studio-color-hex').fill('#f0aa55')
        for part, color in [('request', '#aabbcc'), ('verified', '#cc99aa'), ('configured', '#7799bb'),
                            ('telemetry', '#bbaa99'), ('spinner', '#ff55aa'), ('braille', '#ff8800')]:
            page.select_option('#studio-part', part)
            page.locator('#studio-color-hex').fill(color)
        assert page.locator('#studio-spinner-style').count() == 0
        chat = read_frontend_source(root / 'static/chat.js')
        page.evaluate('''() => {
            document.head.insertAdjacentHTML('beforeend', '<link id="loom-favicon" rel="icon" href="/default.svg">');
            window.State = {config: {}};
            window._tabFaviconCache = new Map();
            window._browserTabState = 'looming';
            window._browserTabFrame = 0;
            window._TAB_ACTIVITY_FRAMES = ['⠋'];
            window._browserTabBaseTitle = () => 'Loom';
        }''')
        page.add_script_tag(content=chat[chat.index('function _browserTabFavicon('):chat.index('function setBrowserTabState(')])
        page.locator('[data-studio-part="favicon"]').click()
        page.locator('#studio-color-hex').fill('#aa55ee')
        assert page.evaluate('EXOAppearance.snapshot().spinnerColor') == '#ff55aa'
        assert page.evaluate("decodeURIComponent(document.getElementById('loom-favicon').href).includes('fill=\"#aa55ee\"')")
        # An already-open working tab receives edits made in another tab.
        other = page.context.new_page()
        other.route('**/*', serve)
        other.goto('http://studio.test/?conversation=43')
        other.evaluate('''() => {
            document.head.insertAdjacentHTML('beforeend', '<link id="loom-favicon" rel="icon" href="/default.svg">');
            window.State = {config: {}};
            window._tabFaviconCache = new Map();
            window._browserTabState = 'looming';
            window._browserTabFrame = 0;
            window._TAB_ACTIVITY_FRAMES = ['⠋'];
            window._browserTabBaseTitle = () => 'Loom';
        }''')
        other.add_script_tag(content=chat[chat.index('function _browserTabFavicon('):chat.index('function setBrowserTabState(')])
        other.evaluate('_renderBrowserTabState()')
        page.locator('#studio-color-hex').fill('#cc77ff')
        other.wait_for_function("decodeURIComponent(document.getElementById('loom-favicon').href).includes('fill=\"#cc77ff\"')")
        assert other.evaluate('EXOAppearance.snapshot().faviconSpinnerColor') == '#cc77ff'
        page.locator('#studio-color-hex').fill('#aa55ee')
        other.close()
        page.select_option('#studio-part', 'accent')
        page.locator('#studio-color-hex').fill('#ee4444')
        assert page.evaluate('EXOAppearance.snapshot().brailleSolidColor') == '#ff8800'
        assert page.evaluate('EXOAppearance.snapshot().spinnerColor') == '#ff55aa'
        assert page.locator('.studio-mini-chat .model-attestation-requested').evaluate('el => getComputedStyle(el).color') == 'rgb(170, 187, 204)'
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div id=accent-probe class=\"branch-pin-item current\"></div>')")
        assert page.locator('#accent-probe').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgba(238, 68, 68, 0.06)'
        page.locator('.studio-more-controls > summary').click()
        page.select_option('#appearance-brailleGradient', 'vertical')
        page.locator('#appearance-brailleColor2').evaluate("el => { el.value = '#ffcc00'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
        page.select_option('#appearance-surface', 'ghost')
        page.locator('#studio-close').click()
        assert not page.locator('#studio-editor').evaluate('el => el.open')
        assert page.url.endswith('?conversation=42')
        assert page.locator('#draft').input_value() == 'Unsent draft'
        assert page.locator('#studio-editor-open').is_visible()
        assert not page.locator('#appearance-surface').is_visible()
        page.reload()
        assert page.evaluate('EXOAppearance.snapshot().customSurfaceColor') == '#302020'
        assert page.evaluate('EXOAppearance.snapshot().controlColor') == '#182c38'
        assert page.evaluate('EXOAppearance.snapshot().warningColor') == '#f0aa55'
        assert page.evaluate('EXOAppearance.snapshot().surface') == 'ghost'
        assert page.evaluate('EXOAppearance.snapshot().brailleGradient') == 'vertical'
        assert page.evaluate('EXOAppearance.snapshot().brailleColor2') == '#ffcc00'
        assert page.evaluate('EXOAppearance.snapshot().requestColor') == '#aabbcc'
        assert page.evaluate("'spinnerStyle' in EXOAppearance.snapshot()") is False
        assert page.evaluate('EXOAppearance.snapshot().faviconSpinnerColor') == '#aa55ee'
        assert page.evaluate('EXOAppearance.snapshot().brailleSolidColor') == '#ff8800'
        page.locator('#studio-editor-open').click()
        page.locator('#studio-reset').click()
        assert page.evaluate('EXOAppearance.snapshot().warningColor') == '#fbbf24'
        page.locator('#studio-undo').click()
        assert page.evaluate('EXOAppearance.snapshot().warningColor') == '#f0aa55'
        page.screenshot(path=str(tmp_path / 'studio-desktop.png'), animations='disabled')
        page.keyboard.press('Escape')
        assert not page.locator('#studio-editor').evaluate('el => el.open')
        # Exoloom and Legacy still expose their original controls.
        page.select_option('#appearance-theme', 'exoloom')
        assert page.locator('#appearance-scene').is_visible()
        assert not page.locator('#studio-editor-open').is_visible()
        page.select_option('#appearance-theme', 'legacy')
        assert page.locator('#appearance-font').is_visible()
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div id=accent-probe class=\"branch-pin-item current\"></div>')")
        assert page.locator('#accent-probe').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgba(0, 255, 255, 0.06)'
        # Small screens keep controls reachable with no horizontal overflow.
        page.set_viewport_size({'width': 390, 'height': 844})
        page.select_option('#appearance-theme', 'studio')
        assert page.evaluate('EXOAppearance.snapshot().warningColor') == '#f0aa55'
        assert page.locator('#studio-close').is_visible()
        assert page.locator('#studio-editor').evaluate('el => el.scrollWidth <= el.clientWidth')
        page.screenshot(path=str(tmp_path / 'studio-mobile.png'), animations='disabled')
        assert not errors, errors
        browser.close()
