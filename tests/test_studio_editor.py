"""Browser acceptance for the full-page editor without a live Loom process."""

from tests.frontend_source import read_frontend_source
from pathlib import Path
import json
import re

import pytest
from tests.test_agent_activity_browser import activity_browser


async def test_studio_edits_the_actual_chat_without_relayout(activity_browser, tmp_path, monkeypatch):
    from exo.web import appearance_settings
    page, conv, _, assistant, _ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'live-preview-state'))
    saved = appearance_settings.save({**appearance_settings.DEFAULTS, 'blackhole': False})
    await page.emulate_media(reduced_motion='reduce')
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.evaluate('id => loadConversation(id)', conv['id'])
    message = page.locator(f'#app .message[data-msg-id="{assistant["id"]}"]')
    await message.wait_for()
    await page.locator('#user-input').fill('Keep my unsent draft')
    await page.evaluate("window.studioOriginalMessage = document.querySelector('#app .message.assistant')")
    url = page.url
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    # The settings modal itself may shift chat content slightly; this test's
    # no-relayout claim starts at the Studio transition.
    app_box = await page.locator('#app').bounding_box()
    message_box = await message.bounding_box()
    await page.locator('#studio-editor-open').click()
    assert await page.locator('#app').is_visible()
    assert await page.locator('#app').bounding_box() == app_box
    assert await message.bounding_box() == message_box
    assert await page.evaluate("studioOriginalMessage === document.querySelector('#app .message.assistant')")
    assert not await page.locator('#studio-simulation').is_visible()
    assert not await page.evaluate("document.querySelector('#app').inert")
    await page.select_option('#studio-part', 'text')
    await page.locator('#studio-color-hex').fill('#ddaa77')
    preview_color = await message.locator('.message-content').first.evaluate('el => getComputedStyle(el).color')
    assert preview_color == 'rgb(221, 170, 119)'
    assert appearance_settings.load() == saved
    await page.locator('#studio-controls-toggle').click()
    assert not await page.locator('#studio-editor').is_visible()
    assert await page.locator('#app').bounding_box() == app_box
    await page.screenshot(path=str(tmp_path / 'actual-chat-preview.png'))
    await page.locator('#studio-controls-toggle').click()
    await page.locator('#studio-show-messages').uncheck()
    assert not await page.locator('#app').is_visible()
    await page.locator('#studio-show-messages').check()
    assert await page.locator('#app').is_visible()
    await page.locator('#studio-apply').click()
    await page.wait_for_function('!EXOAppearance.isDirty()')
    await page.locator('#studio-close').click()
    await page.locator('#modal-settings [data-close-modal]').click()
    assert await message.locator('.message-content').first.evaluate('el => getComputedStyle(el).color') == preview_color
    assert await page.locator('#app').bounding_box() == app_box
    assert page.url == url
    assert await page.locator('#user-input').input_value() == 'Keep my unsent draft'


async def test_exoloom_palette_preview_and_theme_transfer(activity_browser, tmp_path, monkeypatch):
    from exo.web import appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'palette-state'))
    saved = appearance_settings.save({**appearance_settings.DEFAULTS, 'theme': 'studio',
        'spinnerColor': '#94a3b8', 'faviconSpinnerColor': '#94a3b8',
        'textColor': '#ff1122', 'verifiedColor': '#94a3b8', 'blackhole': False})
    await page.emulate_media(reduced_motion='reduce')
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()
    await page.select_option('#studio-preset', 'exoloom')
    await page.wait_for_function("EXOAppearance.snapshot().sceneProfile['look.disk_tilt'] === 17")
    draft = await page.evaluate('EXOAppearance.snapshot()')
    assert draft['spinnerColor'] == '#00ffff'
    assert draft['faviconSpinnerColor'] == '#00ffff'
    assert draft['clothoSpinnerColor'] == '#00ffff'
    assert draft['textColor'] == '#f2edff'
    assert draft['verifiedColor'] == '#4ade80'
    assert appearance_settings.load() == saved
    # Production animation classes and Studio previews must use the same color.
    await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<span id=actual-loom class=loom-anim>Loom</span><span id=actual-clotho class=clotho-spinner>Clotho</span><span id=actual-loading class=loading-blackhole></span><span id=preview-loading class=studio-blackhole></span>')")
    color = "el => getComputedStyle(el).color"
    for selector in ('#actual-loom', '#actual-clotho', '#studio-editor .studio-working'):
        assert await page.locator(selector).first.evaluate(color) == 'rgb(0, 255, 255)'
    assert await page.locator('#actual-loading').evaluate('el => getComputedStyle(el).filter') == await page.locator('#preview-loading').evaluate('el => getComputedStyle(el).filter')
    # The loader paints the braille palette itself (BrailleLoader), so no theme
    # filter may recolour the splash differently from Studio's sample.
    assert await page.locator('#actual-loading').evaluate('el => getComputedStyle(el).filter') == 'none'
    exported = await page.evaluate('EXOAppearance.exportTheme()')
    assert exported['settings'] == draft
    assert await page.evaluate('(theme) => EXOAppearance.readTheme(theme)', exported) == draft
    # Importing an Exoloom theme into a different starting style preserves its identity.
    await page.select_option('#studio-preset', 'custom')
    await page.locator('#studio-theme-file').set_input_files({
        'name': 'main-loom-theme.json', 'mimeType': 'application/json',
        'buffer': json.dumps(exported).encode(),
    })
    await page.wait_for_function("EXOAppearance.snapshot().theme === 'exoloom'")
    assert await page.evaluate('EXOAppearance.snapshot()') == draft
    assert appearance_settings.load() == saved
    await page.locator('#studio-import-apply').click()
    await page.locator('#studio-apply').click()
    await page.wait_for_function('!EXOAppearance.isDirty()')
    assert appearance_settings.load() == draft
    await page.locator('#studio-close').click()
    await page.locator('#modal-settings [data-close-modal]').click()
    assert await page.locator('#actual-loom').evaluate(color) == 'rgb(0, 255, 255)'
    await page.screenshot(path=str(tmp_path / 'exoloom-palette-applied.png'))


async def test_loom_and_clotho_colors_are_independent(activity_browser, tmp_path, monkeypatch):
    from exo.web import appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'spinner-split-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS, 'theme': 'studio',
                              'spinnerColor': '#ff55aa', 'clothoSpinnerColor': '#22d3ee',
                              'faviconSpinnerColor': '#94a3b8', 'blackhole': False})
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.evaluate(
        "document.body.insertAdjacentHTML('beforeend', "
        "'<span id=actual-loom class=loom-anim>Loom</span>"
        "<span id=actual-clotho class=clotho-spinner>Clotho</span>"
        "<span id=actual-waiting class=stream-waiting-anim>waiting</span>')")
    color = "el => getComputedStyle(el).color"
    assert await page.locator('#actual-loom').evaluate(color) == 'rgb(255, 85, 170)'
    assert await page.locator('#actual-clotho').evaluate(color) == 'rgb(34, 211, 238)'
    assert await page.locator('#actual-waiting').evaluate(color) == 'rgb(34, 211, 238)'

    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()
    tile = page.locator('.studio-spinner-tile[data-studio-part="clotho"]')
    await tile.wait_for()
    await tile.click()
    await page.locator('#studio-color-hex').fill('#ffcc00')
    assert await page.evaluate('EXOAppearance.snapshot().clothoSpinnerColor') == '#ffcc00'
    assert await page.evaluate('EXOAppearance.snapshot().spinnerColor') == '#ff55aa'
    assert await page.locator('#actual-clotho').evaluate(color) == 'rgb(255, 204, 0)'
    assert await page.locator('#actual-loom').evaluate(color) == 'rgb(255, 85, 170)'
    assert await page.locator(
        '.studio-spinner-tile[data-studio-part="clotho"] .studio-spinner-art'
    ).evaluate(color) == 'rgb(255, 204, 0)'
    assert await page.locator(
        '.studio-spinner-tile[data-studio-part="spinner"] .studio-spinner-art'
    ).evaluate(color) == 'rgb(255, 85, 170)'
    await page.locator('#studio-apply').click()
    await page.wait_for_function(
        "document.getElementById('studio-save-status').textContent.includes('Applied')")
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    assert await page.evaluate('EXOAppearance.snapshot().clothoSpinnerColor') == '#ffcc00'
    assert await page.evaluate('EXOAppearance.snapshot().spinnerColor') == '#ff55aa'


async def test_studio_background_controls_preview_original_without_saving(activity_browser, tmp_path, monkeypatch):
    from exo.web import visual_settings, appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'scene-state'))
    original = json.loads(Path('static/exoloom/original-scene.json').read_text())
    # Existing machine overrides must survive viewing and resetting a draft.
    shared = visual_settings.save({**original, 'observer.azimuth': 90, 'look.disk_tilt': 0})
    saved = appearance_settings.save({**appearance_settings.DEFAULTS, 'theme': 'exoloom', 'blackhole': True, 'brailleColor1': '#ff0000'})
    await page.emulate_media(reduced_motion='reduce')
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()
    await page.locator('[name="look.disk_speed"]').wait_for(state='visible')
    assert await page.locator('#studio-blackhole-controls').evaluate('el => el.open')
    writes = []
    page.on('request', lambda request: writes.append(request.url) if request.method == 'PUT' else None)
    await page.locator('#studio-show-messages').uncheck()
    assert not await page.locator('#app').is_visible()
    assert await page.locator('#studio-scene-mode').is_visible()
    assert not await page.evaluate('EXOAppearance.isDirty()')
    await page.locator('#studio-show-messages').check()
    assert await page.locator('#app').is_visible()
    await page.locator('[name="look.disk_speed"]').fill('2')
    await page.locator('[name="look.disk_tilt"]').fill('24')
    assert await page.evaluate("EXOAppearance.snapshot().sceneProfile['look.disk_tilt']") == 24
    await page.select_option('#studio-scene-mode', 'video')
    assert await page.evaluate('EXOAppearance.snapshot().scene') == 'video'
    assert await page.locator('[name="look.disk_tilt"]').is_disabled()
    assert await page.locator('#exoloom-video').count() == 0  # Reduced-motion poster, no autoplay.
    await page.select_option('#studio-scene-mode', 'reference')
    assert 'reference.png' in await page.locator('#blackhole-container').evaluate('el => getComputedStyle(el).backgroundImage')
    await page.locator('#studio-original-scene').click()
    await page.wait_for_function("EXOAppearance.snapshot().sceneProfile['look.disk_tilt'] === 17")
    assert await page.evaluate('EXOAppearance.snapshot().sceneProfile') == original
    assert await page.locator('[name="look.disk_tilt"]').input_value() == '17'
    assert await page.locator('[name="observer.azimuth"]').input_value() == '0'
    assert not await page.locator('[name="look.disk_speed"]').is_disabled()
    assert writes == []
    assert visual_settings.load() == shared
    assert appearance_settings.load() == saved
    await page.locator('#studio-show-messages').uncheck()
    await page.screenshot(path=str(tmp_path / 'studio-background-only.png'))
    await page.locator('#studio-close').click()
    await page.locator('#modal-settings [data-close-modal]').click()
    assert not await page.evaluate('EXOAppearance.isDirty()')
    assert appearance_settings.load() == saved
    # Applying is scoped to this Loom; the shared machine profile stays intact.
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()
    await page.select_option('#studio-preset', 'exoloom')
    # Choosing Exoloom writes the Exoloom default, which carries the published scene.
    await page.wait_for_function("EXOAppearance.snapshot().sceneProfile['look.disk_tilt'] === 17")
    await page.locator('#studio-apply').click()
    await page.wait_for_function("!EXOAppearance.isDirty()")
    assert appearance_settings.load()['sceneProfile'] == original
    assert visual_settings.load() == shared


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

        appearance_saves = []
        schema = {
            'values': {'look.disk_tilt': 0, 'camera.pitch': 6.4, 'neon_floor': True},
            'fields': [
                {'path': 'look.disk_tilt', 'label': 'Disk tilt', 'default': 0, 'min': -90, 'max': 90},
                {'path': 'camera.pitch', 'label': 'Camera pitch', 'default': 6.4, 'min': -60, 'max': 60},
                {'path': 'neon_floor', 'label': 'Floor grid', 'default': True},
            ],
        }
        def serve(route):
            url = route.request.url
            if url.endswith('/api/visual-settings/schema'):
                route.fulfill(json=schema)
                return
            if url.endswith('/api/appearance'):
                if route.request.method == 'PUT':
                    appearance_saves.append(route.request.post_data_json)
                    route.fulfill(json={'settings': route.request.post_data_json})
                else:
                    route.fulfill(json={'settings': None})
                return
            if '/static/' in url:
                path = root / 'static' / url.split('/static/', 1)[1].split('?', 1)[0]
                if path.is_file() and path.suffix in ('.js', '.css', '.json'):
                    route.fulfill(path=str(path))
                    return
                route.abort()
            else:
                route.fulfill(body=html, content_type='text/html')

        page.route('**/*', serve)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://studio.test/?conversation=42')
        # Exoloom is the signature default on every Loom, not only the portal.
        assert page.evaluate('EXOAppearance.snapshot().theme') == 'exoloom'
        assert page.evaluate('EXOAppearance.snapshot().color') == 'reference'
        assert page.evaluate('EXOAppearance.snapshot().floor') is True
        page.select_option('#appearance-theme', 'studio')
        assert page.locator('#studio-editor').evaluate('el => el.open')
        assert page.locator('#studio-preset option').count() == 7
        assert page.locator('.studio-loading-preview .studio-blackhole').count() == 1
        assert page.locator('.studio-blackhole').count() == 1
        page.locator('#studio-help').click()
        assert page.locator('#studio-help-panel').is_visible()
        page.locator('#studio-help-close').click()
        assert not page.locator('#studio-help-panel').is_visible()
        page.wait_for_selector('#studio-scene-fields .studio-scene-field', state='attached')
        assert page.locator('#studio-scene-fields .studio-scene-field').count() == 3
        page.select_option('#studio-preset', 'custom')
        assert page.evaluate('EXOAppearance.snapshot().theme') == 'studio'
        assert page.evaluate('EXOAppearance.snapshot().ambience') == 'braille'
        assert page.evaluate('EXOAppearance.snapshot().blackhole') is False
        assert page.locator('#draft').input_value() == 'Unsent draft'
        page.locator('.studio-mini-chat [data-studio-part="text"]').click()
        page.locator('#studio-color-hex').fill('#ffcc88')
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#ffcc88'
        # Draft edits do not touch the browser or Loom copy.
        assert page.evaluate("localStorage.getItem('exo-appearance-v1')") is None
        page.locator('#studio-apply').click()
        page.wait_for_function("document.getElementById('studio-save-status').textContent.includes('Applied')")
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-appearance-v1')).textColor") == '#ffcc88'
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
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#123456'
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-appearance-v1')).textColor") == '#ffcc88'
        page.locator('#studio-apply').click()
        page.wait_for_function("document.getElementById('studio-save-status').textContent.includes('Applied')")
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-appearance-v1')).textColor") == '#123456'
        page.locator('#studio-color-hex').fill('#ffcc88')
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#ffcc88'
        page.locator('#studio-undo').click()
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#123456'
        upload({'format': 'wrong'})
        page.wait_for_function("document.getElementById('studio-save-status').textContent.includes('Choose an EXO')")
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#123456'
        page.evaluate("applyInstanceSettings({label:'Renamed in Admin', theme:'exoloom'})")
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#123456'
        assert page.locator('.studio-mini-chat p').nth(1).evaluate('el => getComputedStyle(el).color') == 'rgb(18, 52, 86)'
        # A named state is a local library entry; it does not touch the Loom copy.
        page.locator('#studio-state-name').fill('Test state')
        page.locator('#studio-state-save').click()
        assert page.locator('#studio-state-list option').count() == 2
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-studio-states-v1')).length") == 1
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#123456'
        state_id = page.evaluate("document.getElementById('studio-state-list').options[1].value")
        page.locator('#studio-color-hex').fill('#abcdef')
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#abcdef'
        page.select_option('#studio-state-list', state_id)
        assert page.evaluate('EXOAppearance.snapshot().textColor') == '#123456'
        assert page.evaluate("JSON.parse(localStorage.getItem('exo-appearance-v1')).textColor") == '#123456'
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
                            ('telemetry', '#bbaa99'), ('spinner', '#ff55aa'),
                            ('clotho', '#22d3ee'), ('braille', '#ff8800'),
                            ('loader', '#ddaa77')]:
            page.select_option('#studio-part', part)
            page.locator('#studio-color-hex').fill(color)
        assert page.evaluate('EXOAppearance.snapshot().brailleColor2') == '#ddaa77'
        assert page.evaluate('EXOAppearance.snapshot().spinnerColor') == '#ff55aa'
        assert page.evaluate('EXOAppearance.snapshot().clothoSpinnerColor') == '#22d3ee'
        assert page.locator('.studio-working[data-studio-animation="clotho"]').first.evaluate(
            'el => getComputedStyle(el).color') == 'rgb(34, 211, 238)'
        assert page.locator('.studio-working[data-studio-animation="loom"]').first.evaluate(
            'el => getComputedStyle(el).color') == 'rgb(255, 85, 170)'
        page.select_option('#studio-part', 'subagent')
        page.locator('#studio-color-hex').fill('#123456')
        assert page.evaluate('EXOAppearance.snapshot().subagentColor') == '#123456'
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
        page.locator('#studio-apply').click()
        page.wait_for_function("document.getElementById('studio-save-status').textContent.includes('Applied')")
        other.wait_for_function("decodeURIComponent(document.getElementById('loom-favicon').href).includes('fill=\"#cc77ff\"')")
        assert other.evaluate('EXOAppearance.snapshot().faviconSpinnerColor') == '#cc77ff'
        page.locator('#studio-color-hex').fill('#aa55ee')
        other.close()
        page.select_option('#studio-part', 'accent')
        page.locator('#studio-color-hex').fill('#ee4444')
        assert page.evaluate('EXOAppearance.snapshot().brailleSolidColor') == '#ff8800'
        assert page.evaluate('EXOAppearance.snapshot().spinnerColor') == '#ff55aa'
        assert page.evaluate('EXOAppearance.snapshot().clothoSpinnerColor') == '#22d3ee'
        assert page.locator('.studio-mini-chat .model-attestation-requested').evaluate('el => getComputedStyle(el).color') == 'rgb(170, 187, 204)'
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div id=accent-probe class=\"branch-pin-item current\"></div>')")
        assert page.locator('#accent-probe').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgba(238, 68, 68, 0.06)'
        page.locator('#studio-palette-controls > summary').click()
        page.select_option('#appearance-brailleGradient', 'vertical')
        page.locator('#appearance-brailleColor2').evaluate("el => { el.value = '#ffcc00'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
        page.select_option('#appearance-surface', 'ghost')
        page.locator('#studio-blackhole-controls').evaluate('el => el.open = true')
        page.select_option('#studio-scene-mode', 'animated')
        page.locator('#studio-scene-fields input[name="look.disk_tilt"]').fill('8')
        assert 'Previewing black-hole' in page.locator('#studio-scene-status').inner_text()
        page.locator('#studio-apply').click()
        page.wait_for_function("document.getElementById('studio-save-status').textContent.includes('Applied')")
        page.wait_for_function("JSON.parse(localStorage.getItem('exo-appearance-v1')).sceneProfile['look.disk_tilt'] === 8")
        page.wait_for_timeout(500)
        assert appearance_saves[-1]['sceneProfile']['look.disk_tilt'] == 8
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
        assert page.locator('#studio-state-list option').count() == 2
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
        assert page.locator('#studio-editor-open').is_visible()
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


async def test_exoloom_style_restores_the_exoloom_default(activity_browser):
    """Choosing the Exoloom style writes the Exoloom default look.

    The default is the owner's look: the published scene, the Exoloom colours,
    the braille loader and the motion settings. A drifted per-Loom scene from an
    earlier edit must not survive picking Exoloom.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.evaluate("""() => {
        const s = EXOAppearance.snapshot();
        EXOAppearance.preview({...s, theme: 'studio',
            sceneProfile: {...(s.sceneProfile || {}), 'look.disk_tilt': 0,
                'look.disk_yaw': 0, 'observer.azimuth': 90,
                'observer.orbit': 'circular'}});
    }""")
    await page.locator('#btn-settings').click()
    await page.wait_for_function(
        "document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.select_option('#appearance-theme', 'exoloom')
    await page.wait_for_function(
        "EXOAppearance.snapshot().sceneProfile['look.disk_tilt'] === 17")
    settings = await page.evaluate('EXOAppearance.snapshot()')
    assert settings['color'] == 'reference', settings
    assert settings['grid'] is False, settings
    assert settings['stationary'] is True, settings
    assert settings['fps'] == 20, settings
    assert settings['brailleLoaderOpacity'] == 10, settings
    assert settings['textColor'] == '#f2edff', settings


async def test_background_only_button_hides_the_chat(activity_browser):
    """Seeing the background alone must not depend on finding a checkbox.

    The control lived in the scrolling Studio header as an inverted "Show
    messages" tick, so the way to look at the scene alone was easy to miss.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.locator('#btn-settings').click()
    await page.wait_for_function(
        "document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()
    await page.locator('#studio-background-toggle').wait_for()

    toggle = page.locator('#studio-background-toggle')
    assert await toggle.is_visible()
    box = await toggle.bounding_box()
    viewport = page.viewport_size
    assert box['y'] >= 0 and box['y'] + box['height'] <= viewport['height'], box
    assert await toggle.get_attribute('aria-pressed') == 'false'

    await toggle.click()
    await page.wait_for_function("document.body.classList.contains('studio-background-only')")
    assert await page.evaluate(
        "getComputedStyle(document.getElementById('app')).visibility") == 'hidden'
    assert await toggle.get_attribute('aria-pressed') == 'true'
    # The header tick stays in step with the floating control.
    assert await page.locator('#studio-show-messages').is_checked() is False

    await toggle.click()
    await page.wait_for_function(
        "!document.body.classList.contains('studio-background-only')")
    assert await page.evaluate(
        "getComputedStyle(document.getElementById('app')).visibility") == 'visible'
    assert await page.locator('#studio-show-messages').is_checked() is True


async def test_studio_braille_backgrounds_animate_after_switching_from_exoloom(activity_browser, tmp_path, monkeypatch):
    """Switching from Exoloom (stationary=true) to Studio braille must preview as animated."""
    from exo.web import appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'braille-anim-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS, 'blackhole': False})
    await page.emulate_media(reduced_motion='no-preference')
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.select_option('#appearance-theme', 'studio')
    await page.locator('#studio-palette-controls').wait_for()
    assert await page.evaluate("EXOAppearance.snapshot().stationary") is False

    # Even if stationary was explicitly saved true before, 2D braille scenes still animate.
    await page.evaluate("EXOAppearance.preview({...EXOAppearance.snapshot(), stationary: true, bgOpacity: 80})")
    palette = page.locator('#studio-palette-controls summary')
    if not await page.locator('#studio-palette-controls').evaluate('el => el.open'):
        await palette.click()
    for scene in ('contours', 'swell', 'aurora', 'peaks'):
        await page.select_option('#appearance-brailleScene', scene)
        frame1 = await page.evaluate("document.getElementById('studio-braille-canvas').toDataURL()")
        await page.wait_for_timeout(180)
        frame2 = await page.evaluate("document.getElementById('studio-braille-canvas').toDataURL()")
        assert frame1 != frame2, f"Braille scene {scene} stayed static during preview"


async def test_acid_burn_dark_and_light_presets_and_polarity(activity_browser, tmp_path, monkeypatch):
    """Acid Burn Dark & Light presets configure Studio Braille BH, polarity, and readable surfaces."""
    from exo.web import appearance_settings
    page, conv, _, assistant, _ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'acid-burn-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS, 'blackhole': False})
    await page.emulate_media(reduced_motion='no-preference')
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.evaluate('id => loadConversation(id)', conv['id'])
    message = page.locator(f'#app .message[data-msg-id="{assistant["id"]}"]')
    await message.wait_for()
    await page.evaluate(f'''() => {{
        const msg = document.querySelector('#app .message[data-msg-id="{assistant["id"]}"] .message-content');
        msg.innerHTML = '<div class="cc-thinking"><div class="cc-thinking-toggle">Thinking</div><div class="cc-thinking-content">Reasoning trace</div></div>'
            + '<div class="tool-block expanded"><div class="tool-block-header"><span class="tool-name">read_file</span></div><div class="tool-block-body"><pre class="tool-output">ok</pre></div></div>'
            + '<div class="code-block-wrapper"><div class="code-toolbar"><span class="code-lang-label">js</span></div><pre><code>const x = 1;</code></pre></div>';
    }}''')

    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()

    await page.select_option('#studio-preset', 'acidburnDark')
    await page.wait_for_function("EXOAppearance.snapshot().customBaseColor === '#07060d'")
    dark = await page.evaluate('''() => ({
        snap: EXOAppearance.snapshot(),
        polarity: document.documentElement.dataset.loomPolarity,
        scheme: getComputedStyle(document.documentElement).colorScheme
    })''')
    assert dark['snap']['theme'] == 'studio'
    assert dark['snap']['ambience'] == 'braille'
    assert dark['snap']['brailleScene'] == 'blackhole'
    assert dark['snap']['brailleGradient'] == 'vertical'
    assert dark['snap']['blackhole'] is False
    assert dark['snap']['customColor'] == '#75fbfd'
    assert dark['snap']['bgOpacity'] == 90
    assert dark['polarity'] == 'dark'
    assert dark['scheme'] == 'dark'

    await page.select_option('#studio-preset', 'acidburnLight')
    await page.wait_for_function("document.documentElement.dataset.loomPolarity === 'light'")
    light = await page.evaluate('''() => ({
        snap: EXOAppearance.snapshot(),
        polarity: document.documentElement.dataset.loomPolarity,
        rootScheme: getComputedStyle(document.documentElement).colorScheme,
        selectScheme: getComputedStyle(document.getElementById('studio-part')).colorScheme,
        preBg: getComputedStyle(document.querySelector('.message-content pre')).backgroundColor,
        toolBg: getComputedStyle(document.querySelector('.tool-block-header')).backgroundColor,
        inputRowBg: getComputedStyle(document.getElementById('input-row')).backgroundColor,
        bodyBg: getComputedStyle(document.body).backgroundColor
    })''')
    assert light['snap']['customBaseColor'] == '#eef4fb'
    assert light['snap']['customSurfaceColor'] == '#f8fbff'
    assert light['snap']['textColor'] == '#16233d'
    assert light['snap']['customColor'] == '#0369a1'
    assert light['polarity'] == 'light'
    assert light['rootScheme'] == 'light'
    assert light['selectScheme'] == 'light'
    assert light['bodyBg'] == 'rgb(238, 244, 251)'
    assert light['preBg'] != 'rgba(0, 0, 0, 0.4)'
    assert light['toolBg'] != 'rgba(255, 255, 255, 0.03)'
    assert light['inputRowBg'] != 'rgba(10, 10, 25, 0.8)'

    await page.locator('#studio-apply').click()
    await page.wait_for_function('!EXOAppearance.isDirty()')
    persisted = appearance_settings.load()
    assert persisted['customBaseColor'] == '#eef4fb'
    assert persisted['brailleScene'] == 'blackhole'

    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    assert await page.evaluate("document.documentElement.dataset.loomPolarity") == 'light'
    assert await page.evaluate("EXOAppearance.snapshot().customBaseColor") == '#eef4fb'




