"""Raster checks for chrome headings without a running Loom instance."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('dpr', [1, 1.25, 1.5, 2])
@pytest.mark.parametrize('viewport_width', [412, 1440])
async def test_chrome_heading_keeps_ink_inside_canvas(dpr, viewport_width, tmp_path):
    playwright = pytest.importorskip('playwright.async_api')
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        context = await browser.new_context(device_scale_factor=dpr,
                                           viewport={'width': viewport_width, 'height': 900})
        page = await context.new_page()

        async def serve(route):
            path = route.request.url.split('http://exo.test/', 1)[-1]
            if path.startswith('static/'):
                await route.fulfill(path=ROOT / path)
            else:
                await route.fulfill(content_type='text/html', body='''
                    <html data-loom-theme="exoloom"><head>
                    <link rel="stylesheet" href="/static/style.css">
                    <link rel="stylesheet" href="/static/chat-workspace.css">
                    <link rel="stylesheet" href="/static/appearance.css">
                    </head><body><header id="app-header"><div id="header-left">
                    <button id="btn-home">EX umbra Omnia</button></div></header>
                    <script src="/static/exoloom/lettering.js"></script>
                    <script src="/static/exoloom/branding.js"></script></body></html>''')

        await page.route('http://exo.test/**', serve)
        await page.goto('http://exo.test/')
        await page.evaluate('document.fonts.ready')
        await page.wait_for_selector('.exo-lettering-rendered canvas', state='attached')
        await page.evaluate('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
        # Opaque bevel/face pixels must have breathing room on every side.
        bounds = await page.locator('#btn-home canvas').evaluate('''canvas => {
            const {width:w,height:h} = canvas;
            const p = canvas.getContext('2d').getImageData(0,0,w,h).data;
            let left=w,right=0,top=h,bottom=0;
            for(let y=0;y<h;y++) for(let x=0;x<w;x++) if(p[(y*w+x)*4+3]>180) {
                left=Math.min(left,x);right=Math.max(right,x);
                top=Math.min(top,y);bottom=Math.max(bottom,y);
            }
            return {left,right,top,bottom,w,h};
        }''')
        await page.locator('#app-header').screenshot(path=str(tmp_path / 'chrome-header.png'))
        await browser.close()
        assert bounds['right'] > bounds['left']
        assert bounds['top'] > 1, bounds
        assert bounds['bottom'] < bounds['h'] - 2, bounds
        assert bounds['left'] > 1, bounds
        assert bounds['right'] < bounds['w'] - 2, bounds
