"""Studio spinner gallery: live braille canvas and the palette it edits."""
from tests.test_agent_activity_browser import activity_browser


async def _open_studio(page):
    await page.locator('#btn-settings').click()
    await page.wait_for_function(
        "document.getElementById('modal-settings').dataset.loading === '0'")
    await page.locator('[data-settings-tab="display"]').click()
    await page.locator('#studio-editor-open').click()
    await page.locator('#studio-spinner-gallery').wait_for()


async def test_studio_gallery_animates_braille_and_edits_its_color(
        activity_browser, tmp_path, monkeypatch):
    from exo.web import appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'spinner-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS, 'theme': 'studio',
                              'brailleSolidColor': '#22d3ee',
                              'brailleGradient': 'solid', 'blackhole': False,
                              # This case pins the three-colour path; shades are
                              # covered separately.
                              'brailleLoaderShades': False})
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await _open_studio(page)

    assert await page.locator('#studio-spinner-gallery .studio-spinner-tile').count() == 4
    # The braille tile paints actual braille glyphs into its canvas.
    painted = """() => {
        const c = document.querySelector('.studio-braille-spinner');
        if (!c || !c.width || !c.height) return false;
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        for (let i = 3; i < d.length; i += 4) if (d[i]) return true;
        return false;
    }"""
    await page.wait_for_function(painted, timeout=15000)
    # It advances on its own; a still swatch would be identical.
    first = await page.locator('.studio-braille-spinner').evaluate('c => c.toDataURL()')
    await page.wait_for_function(
        'first => document.querySelector(".studio-braille-spinner").toDataURL() !== first',
        arg=first, timeout=8000)

    # The loading tile uses the three braille colours in intensity mode even
    # though the braille background is solid; a flat tint would lose the art.
    hues_js = """() => {
        const c = document.querySelector('.studio-braille-spinner');
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        const seen = new Set();
        for (let i = 0; i < d.length; i += 4) {
            if (d[i + 3] < 200) continue;
            const r = d[i] >> 5, g = d[i + 1] >> 5, b = d[i + 2] >> 5;
            if (Math.max(r, g, b) - Math.min(r, g, b) < 1) continue;
            seen.add(`${r},${g},${b}`);
        }
        return seen.size;
    }"""
    # Wait for the decoded GIF frames, which carry the multi-tone loader art;
    # the brief procedural fallback is not evidence.
    await page.wait_for_function(
        "() => { const count = (" + hues_js + ")(); return count >= 3; }",
        timeout=20000)
    hues = await page.evaluate(hues_js)
    assert hues >= 3, hues
    # Clicking the loading tile targets the loader palette, not the background.
    await page.locator('#studio-spinner-gallery [data-studio-part="loader"]').click()
    assert await page.locator('#studio-part').input_value() == 'loader'
    assert await page.locator('#studio-loader-colors').is_visible()
    assert await page.locator('#studio-loader-colors input[type="color"]').count() == 3
    await page.locator('#studio-color-hex').fill('#ff2d95')
    assert await page.evaluate('EXOAppearance.snapshot().brailleColor2') == '#ff2d95'
    await page.locator('#studio-loader-color1').evaluate(
        "el => { el.value = '#00ff00'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
    assert await page.evaluate('EXOAppearance.snapshot().brailleColor1') == '#00ff00'
    # The background keeps its own solid colour and mode.
    assert await page.evaluate('EXOAppearance.snapshot().brailleSolidColor') == '#22d3ee'
    assert await page.evaluate('EXOAppearance.snapshot().brailleGradient') == 'solid'


async def test_braille_tile_draws_the_loader_art(
        activity_browser, tmp_path, monkeypatch):
    """The tile paints the loader's braille GIF, fitted and centred.

    The art is 240x136; fitted into the taller tile it leaves clear side
    margins, so ink only in the middle proves the real frame is drawn instead
    of the full-width procedural ring.
    """
    from exo.web import appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'loader-art-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS, 'theme': 'studio',
                              'brailleSolidColor': '#22d3ee',
                              'brailleGradient': 'solid', 'blackhole': False})
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await _open_studio(page)
    await page.locator('.studio-braille-spinner').wait_for()
    measure = """() => {
        const c = document.querySelector('.studio-braille-spinner');
        if (!c || !c.width) return null;
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let left = 0, middle = 0, right = 0;
        for (let y = 0; y < c.height; y++) for (let x = 0; x < c.width; x++) {
            if (d[(y * c.width + x) * 4 + 3] <= 30) continue;
            if (x < c.width * .1) left++;
            else if (x > c.width * .9) right++;
            else if (x > c.width * .3 && x < c.width * .7) middle++;
        }
        return {left, middle, right, height: c.getBoundingClientRect().height};
    }"""
    # The procedural stand-in draws its photon ring edge to edge, so clear
    # edges only happen once the fitted loader frames are painted.
    await page.wait_for_function(
        "() => { const v = (" + measure + ")();"
        " return v && v.middle > 0 && v.left === 0 && v.right === 0; }",
        timeout=20000)
    measured = await page.evaluate(measure)
    assert measured['height'] == 120, measured
    assert measured['left'] == 0 and measured['right'] == 0, measured
    assert measured['middle'] > 0, measured


async def test_themed_spinners_drop_the_hardcoded_halo(activity_browser):
    page, *_ = activity_browser
    shadows = await page.evaluate("""() => {
        const host = document.createElement('div');
        host.style.cssText = 'position:fixed;left:-9999px;top:0';
        host.innerHTML = '<span class="stream-waiting-anim clotho-spinner">x</span>'
            + '<span class="looming-phase"><span class="loom-anim">x</span>Looming</span>';
        document.body.append(host);
        const root = document.documentElement;
        const read = () => ({
            clotho: getComputedStyle(host.children[0]).textShadow,
            loom: getComputedStyle(host.children[1]).textShadow,
        });
        const out = {};
        for (const theme of ['exoloom', 'studio', 'legacy']) {
            root.dataset.loomTheme = theme;
            out[theme] = read();
        }
        host.remove();
        return out;
    }""")
    for theme in ('exoloom', 'studio'):
        assert shadows[theme] == {'clotho': 'none', 'loom': 'none'}, shadows
    assert shadows['legacy']['clotho'] != 'none'


INKED = """sel => {
    const c = document.querySelector(sel);
    if (!c || !c.width) return null;
    const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    let ink = 0, green = 0;
    for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] < 180) continue;
        ink++;
        if (d[i + 1] > d[i] + 24 && d[i + 1] > d[i + 2] + 24) green++;
    }
    return {ink, green};
}"""


async def test_loading_splash_and_studio_samples_paint_the_same_palette(
        activity_browser):
    """The real loading splash and Studio's loader samples share one renderer.

    Studio promised that the three braille colours edit the loading art while
    the splash kept the GIF's baked colours, so the preview looked nothing
    like the loader it described.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    # One flat green palette makes the shared tint unmistakable in both canvases.
    await page.evaluate("""() => {
        const s = EXOAppearance.snapshot();
        EXOAppearance.preview({...s, brailleColor1: '#00ff00', brailleColor2: '#00ff00',
            brailleColor3: '#00ff00', brailleGradient: 'solid'});
    }""")

    async def paints(selector):
        await page.wait_for_function(
            "sel => { const v = (" + INKED + ")(sel); return v && v.ink > 200 && v.green > 200; }",
            arg=selector, timeout=20000)

    await page.evaluate("() => showLoading('Palette probe')")
    await page.locator('.loading-splash .loading-blackhole').wait_for()
    await paints('.loading-splash .loading-blackhole')

    await page.evaluate("() => hideLoading()")
    await _open_studio(page)
    # The splash sample sits in a collapsed preview panel; pixels, not layout,
    # are what must match the real loader.
    await page.wait_for_function("document.querySelector('.studio-blackhole') !== null")
    await paints('.studio-blackhole')
    await paints('#studio-spinner-gallery .studio-braille-spinner')


MEAN_ALPHA = """() => {
    const c = document.querySelector('.studio-braille-spinner');
    if (!c || !c.width) return null;
    const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    let sum = 0, count = 0;
    for (let i = 3; i < d.length; i += 4) { sum += d[i]; count++; }
    return count ? sum / count : null;
}"""


async def test_loader_colour_one_opacity_lets_the_gas_fall_away(activity_browser):
    """Colour 1's opacity fades the dim end of the loading art.

    A flat tint painted the dark gas with colour 1 at full strength, so the
    loader lost the depth the baked art had. The Studio slider must both reach
    the saved setting and visibly drop the dim end of the art.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await _open_studio(page)
    await page.locator('.studio-braille-spinner').wait_for()
    await page.wait_for_function(
        "() => { const v = (" + MEAN_ALPHA + ")(); return v !== null && v > 1; }",
        timeout=20000)
    full = await page.evaluate(MEAN_ALPHA)

    await page.evaluate("""() => {
        const s = EXOAppearance.snapshot();
        EXOAppearance.preview({...s, brailleLoaderOpacity: 0});
    }""")
    await page.wait_for_function(
        "prev => { const v = (" + MEAN_ALPHA + ")(); return v !== null && v < prev - 2; }",
        arg=full, timeout=8000)

    # The slider writes the same setting, so the control is not decorative.
    await page.locator('#studio-loader-alpha').evaluate(
        "el => { el.value = 55; el.dispatchEvent(new Event('input', {bubbles: true})); }")
    assert await page.evaluate('EXOAppearance.snapshot().brailleLoaderOpacity') == 55
    assert await page.locator('#studio-loader-alpha-value').text_content() == '55%'


async def test_loader_shading_reshapes_the_tone_curve(activity_browser):
    """Shading bends the art's tone curve instead of only recolouring it.

    Colour stops alone cannot deepen shadows or lift midtones, so the loader
    keeps one flat distribution. The shading slider must move the distribution
    and be stored with the appearance.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await _open_studio(page)
    await page.locator('.studio-braille-spinner').wait_for()
    await page.wait_for_function(
        "() => { const v = (" + MEAN_ALPHA + ")(); return v !== null && v > 1; }",
        timeout=20000)

    await page.evaluate("""() => {
        EXOAppearance.preview({...EXOAppearance.snapshot(), brailleLoaderShading: 0});
    }""")
    await page.wait_for_timeout(400)
    lifted = await page.evaluate(MEAN_ALPHA)

    await page.evaluate("""() => {
        EXOAppearance.preview({...EXOAppearance.snapshot(), brailleLoaderShading: 100});
    }""")
    await page.wait_for_function(
        "prev => { const v = (" + MEAN_ALPHA + ")(); return v !== null && v < prev - 2; }",
        arg=lifted, timeout=8000)
    deepened = await page.evaluate(MEAN_ALPHA)
    assert deepened < lifted, (deepened, lifted)

    await page.locator('#studio-loader-shading').evaluate(
        "el => { el.value = 80; el.dispatchEvent(new Event('input', {bubbles: true})); }")
    assert await page.evaluate('EXOAppearance.snapshot().brailleLoaderShading') == 80
    assert await page.locator('#studio-loader-shading-value').text_content() == '80'


HUE_BUCKETS = """() => {
    const c = document.querySelector('.studio-braille-spinner');
    if (!c || !c.width) return null;
    const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    const buckets = new Set();
    for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] < 120) continue;
        const r = d[i], g = d[i + 1], b = d[i + 2];
        const max = Math.max(r, g, b), min = Math.min(r, g, b);
        if (max - min < 40) continue;
        let h;
        if (max === r) h = ((g - b) / (max - min)) % 6;
        else if (max === g) h = (b - r) / (max - min) + 2;
        else h = (r - g) / (max - min) + 4;
        h *= 60;
        if (h < 0) h += 360;
        buckets.add(Math.floor(h / 45));
    }
    return buckets.size;
}"""


async def test_loader_defaults_to_shades_of_one_colour(activity_browser):
    """The loader derives one colour's shades instead of three unrelated hues.

    Three distant hues turned the dithered art into speckle; shades of colour 2
    keep the baked art's single-hue ramp while the swatches stay available.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await _open_studio(page)
    await page.locator('.studio-braille-spinner').wait_for()
    await page.wait_for_function(
        "() => { const v = (" + MEAN_ALPHA + ")(); return v !== null && v > 1; }",
        timeout=20000)

    await page.evaluate("""() => {
        EXOAppearance.preview({...EXOAppearance.snapshot(), brailleColor1: '#ff0000',
            brailleColor2: '#00ff00', brailleColor3: '#0000ff',
            brailleLoaderShades: true});
    }""")
    await page.wait_for_timeout(500)
    shades = await page.evaluate(HUE_BUCKETS)
    assert shades is not None and shades <= 2, shades

    await page.locator('#studio-loader-shades').evaluate(
        "el => { el.checked = false; el.dispatchEvent(new Event('change', {bubbles: true})); }")
    await page.wait_for_function(
        "prev => { const v = (" + HUE_BUCKETS + ")(); return v !== null && v > prev + 1; }",
        arg=shades, timeout=8000)
    assert await page.evaluate(HUE_BUCKETS) >= 3
    assert await page.evaluate('EXOAppearance.snapshot().brailleLoaderShades') is False


PURPLE_PIXELS = """() => {
    const c = document.querySelector('.studio-braille-spinner');
    if (!c || !c.width) return null;
    const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    let count = 0;
    for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] < 60) continue;
        if (d[i + 2] > 140 && d[i + 1] < 140) count++;
    }
    return count;
}"""


async def test_loader_stop_positions_move_the_flourish_colour(activity_browser):
    """Where the stops sit decides which dots take the flourish colour.

    The three stops used to be pinned at 0/50/100 %, so a mid colour landed
    across the whole disk. Moving colour 2's stop keeps the body cyan and gives
    deep purple only to the brightest dots.
    """
    page, *_ = activity_browser
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await _open_studio(page)
    await page.locator('.studio-braille-spinner').wait_for()
    await page.wait_for_function(
        "() => { const v = (" + MEAN_ALPHA + ")(); return v !== null && v > 1; }",
        timeout=20000)

    await page.evaluate("""() => {
        EXOAppearance.preview({...EXOAppearance.snapshot(), brailleLoaderShades: false,
            brailleColor1: '#00ffff', brailleColor2: '#00ffff', brailleColor3: '#7f00ff',
            brailleLoaderStop1: 0, brailleLoaderStop2: 10});
    }""")
    await page.wait_for_timeout(500)
    early = await page.evaluate(PURPLE_PIXELS)

    await page.locator('#studio-loader-stop2').evaluate(
        "el => { el.value = 90; el.dispatchEvent(new Event('input', {bubbles: true})); }")
    await page.wait_for_function(
        "prev => { const v = (" + PURPLE_PIXELS + ")(); return v !== null && v < prev / 2; }",
        arg=early, timeout=8000)
    late = await page.evaluate(PURPLE_PIXELS)
    assert late < early / 2, (early, late)
    assert await page.evaluate('EXOAppearance.snapshot().brailleLoaderStop2') == 90
    assert await page.locator('#studio-loader-stop2-value').text_content() == '90'


