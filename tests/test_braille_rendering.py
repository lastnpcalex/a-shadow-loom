"""Braille dot mapping, palette controls, and opt-in real WebGL acceptance."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_braille_dot_order_and_palette():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.add_script_tag(path=str(ROOT / 'static/braille-palette.js'))
        assert page.evaluate("StudioBrailleTools.gradientColor(['#000000','#ff0000','#ffffff'], .5)") == '#ff0000'
        assert page.evaluate("StudioBrailleTools.gradientColor(['#000000','#ffffff'], .5)") == '#808080'
        result = page.evaluate('''() => {
            const pixels = new Uint8Array(2 * 4 * 4);
            // Top-left is dot 1; bottom-right is dot 8. WebGL storage is inverted.
            for (const i of [6 * 4, 1 * 4]) pixels.fill(255, i, i + 4);
            return StudioBrailleTools.glyph(pixels, 2, 4, 0, 0).text.charCodeAt(0);
        }''')
        assert result == 0x2881
        browser.close()


@pytest.mark.skipif(not os.getenv('LOOM_TEST_THREE_JS'), reason='Set LOOM_TEST_THREE_JS to the deployed Three r128 file for GPU acceptance')
def test_real_schwarzschild_braille(tmp_path):
    pw = pytest.importorskip('playwright.sync_api')
    three = Path(os.environ['LOOM_TEST_THREE_JS'])
    html = '''<!doctype html><html><head><meta charset="utf-8">
        <link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/appearance.css">
        <script src="/three.js"></script><script src="/static/braille-palette.js"></script>
        <script src="/static/appearance.js"></script></head><body>
        <div id="blackhole-container"></div><canvas id="studio-braille-canvas"></canvas>
        <p id="braille-blackhole-status"></p><script src="/static/blackhole.js"></script></body></html>'''
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(args=['--enable-webgl', '--use-gl=angle', '--use-angle=swiftshader'])
        page = browser.new_page(viewport={'width': 800, 'height': 600}, reduced_motion='reduce')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        def serve(route):
            url = route.request.url
            if url.endswith('/three.js'):
                route.fulfill(path=str(three), content_type='text/javascript')
            elif '/static/' in url:
                route.fulfill(path=str(ROOT / 'static' / url.split('/static/', 1)[1]))
            else:
                route.fulfill(body=html, content_type='text/html')
        page.route('**/*', serve)
        page.add_init_script("localStorage.setItem('exo-appearance-v1', JSON.stringify({theme:'studio', ambience:'braille', brailleScene:'blackhole', bgOpacity:100, stationary:true, brailleGradient:'intensity'}))")
        page.goto('http://braille.test/')
        page.wait_for_function("document.getElementById('braille-blackhole-status').textContent.includes('up to 15 fps')", timeout=30000)
        sample = page.evaluate('''() => {
            const frame = LoomBlackhole.sampleBraille(200, 152);
            return {width: frame.width, height: frame.height, bright: [...frame.pixels].filter((v,i) => i % 4 !== 3 && v > 25).length};
        }''')
        assert sample['bright'] > 100, sample
        assert sample['width'] == 200 and sample['height'] == 152
        page.evaluate('LoomBlackhole.disable()')
        assert page.evaluate('LoomBlackhole.sampleBraille(200, 152)') is None
        page.evaluate('LoomBlackhole.enable()')
        assert page.evaluate('LoomBlackhole.sampleBraille(200, 152).pixels.length') == 200 * 152 * 4
        page.screenshot(path=str(tmp_path / 'braille-blackhole.png'))
        if os.getenv('LOOM_BRAILLE_SCREENSHOT'):
            output = Path(os.environ['LOOM_BRAILLE_SCREENSHOT'])
            assert not output.exists(), 'Choose a new screenshot path'
            page.screenshot(path=str(output))
        page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), brailleScene:'contours', brailleGradient:'vertical', bgOpacity:0})")
        assert page.evaluate("EXOAppearance.snapshot().bgOpacity") == 0
        page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), theme:'legacy'})")
        assert page.locator('#studio-braille-canvas').is_hidden()
        assert not errors, errors
        browser.close()
