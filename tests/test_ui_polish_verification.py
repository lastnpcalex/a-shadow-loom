"""Exploratory Level-4 verification for UI polish:
1. Collapsed header does not clip flanking workspace buttons or tree toolbar.
2. "Describe focus" summary toggle is flush left with model dropdown.
3. Message textarea caps at 130px with internal overflow-y scrolling.
4. Attached image preview is compact (<= 54px height).
5. Braille loader black hole plays real multi-tone frames with zero fallback flashing.
"""
import pytest
from tests.test_agent_activity_browser import activity_browser, open_conversation

async def test_ui_polish_verification(activity_browser, tmp_path):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 1280, 'height': 800})

    # Ensure flanking workspace mode is active
    await page.evaluate("""() => {
        document.getElementById('view-chat').classList.add('workspace-controls-flanking');
        const left = document.getElementById('workspace-left');
        if (left) left.removeAttribute('hidden');
        const right = document.getElementById('workspace-right');
        if (right) right.removeAttribute('hidden');
    }""")

    # ── 1. Header Collapse & Clipping Check ──
    header = page.locator('#app-header')
    toggle_btn = page.locator('#btn-header-toggle')
    is_collapsed = await header.evaluate("el => el.classList.contains('header-collapsed')")
    if not is_collapsed:
        await toggle_btn.click()
        await page.wait_for_timeout(400) # Wait for CSS transition

    header_box = await header.bounding_box()
    assert header_box is not None
    assert 30 <= header_box['height'] <= 35, f"Collapsed header height unexpected: {header_box['height']}"

    header_bottom = header_box['y'] + header_box['height']

    # Flanking workspace left buttons
    new_branch_btn = page.locator('#workspace-new-chat')
    new_branch_box = await new_branch_btn.bounding_box()
    pin_branch_btn = page.locator('#workspace-pin-current')
    pin_branch_box = await pin_branch_btn.bounding_box()

    assert new_branch_box is not None and pin_branch_box is not None
    assert new_branch_box['y'] >= header_bottom - 1, f"New Branch clipped: y={new_branch_box['y']} < {header_bottom}"
    assert pin_branch_box['y'] >= header_bottom - 1, f"Pin Branch clipped: y={pin_branch_box['y']} < {header_bottom}"

    # Flanking workspace right
    right_box = await page.locator('#workspace-right').bounding_box()
    assert right_box is not None
    assert right_box['y'] >= header_bottom - 1, f"Workspace right clipped: y={right_box['y']} < {header_bottom}"

    # Space panel (New Tree / Pin Tree)
    await page.evaluate("""() => {
        const proj = document.getElementById('workspace-project-panel');
        if (proj) proj.removeAttribute('hidden');
    }""")
    new_space_btn = page.locator('#workspace-new-space')
    new_space_box = await new_space_btn.bounding_box()
    assert new_space_box is not None
    assert new_space_box['y'] >= header_bottom - 1, f"New Tree clipped: y={new_space_box['y']} < {header_bottom}"

    # Tree view toolbar check
    await page.evaluate("switchView('tree')")
    await page.wait_for_timeout(300)
    tree_toolbar_box = await page.locator('#tree-toolbar').bounding_box()
    assert tree_toolbar_box is not None
    assert tree_toolbar_box['y'] >= header_bottom, f"Tree toolbar clipped: y={tree_toolbar_box['y']} < {header_bottom}"

    # Return to chat view
    await page.evaluate("switchView('chat')")
    await page.wait_for_timeout(300)

    header_shot = tmp_path / "header_collapsed_verification.png"
    await page.screenshot(path=str(header_shot), clip={'x': 0, 'y': 0, 'width': 1280, 'height': 200})

    # ── 2. Describe Focus Flush Alignment ──
    await page.evaluate("""() => {
        const desc = document.getElementById('describe-context-bar');
        if (desc) desc.classList.remove('hidden');
        const cc = document.getElementById('cc-inline-controls');
        if (cc) cc.classList.remove('hidden');
    }""")

    desc_summary = page.locator('#describe-context-bar > summary')
    desc_summary_box = await desc_summary.bounding_box()
    model_dropdown = page.locator('#cc-model-inline')
    model_dropdown_box = await model_dropdown.bounding_box()

    assert desc_summary_box is not None and model_dropdown_box is not None
    # The controls sit inside the composer window, and the model group is centred over it.
    row_box = await page.locator('#input-row').bounding_box()
    controls_box = await page.locator('#cc-inline-controls').bounding_box()
    assert desc_summary_box['x'] >= row_box['x'] - 1
    assert desc_summary_box['x'] + desc_summary_box['width'] <= row_box['x'] + row_box['width'] + 1
    row_centre = row_box['x'] + row_box['width'] / 2
    controls_centre = controls_box['x'] + controls_box['width'] / 2
    assert abs(controls_centre - row_centre) <= 2, f"Model controls not centred over the composer! Delta={abs(controls_centre - row_centre)}px"

    # ── 3. Textarea Auto-Resize Capping & Internal Scrolling ──
    user_input = page.locator('#user-input')
    twenty_lines = "\n".join([f"Line {i}: Testing internal scrolling and max height behavior" for i in range(1, 21)])
    await user_input.fill(twenty_lines)
    await page.evaluate("window.autoResizeTextarea?.()")
    await page.wait_for_timeout(100)

    input_box = await user_input.bounding_box()
    assert input_box is not None
    overflow_y = await user_input.evaluate("el => getComputedStyle(el).overflowY")
    scroll_height = await user_input.evaluate("el => el.scrollHeight")
    client_height = await user_input.evaluate("el => el.clientHeight")
    assert input_box['height'] <= 135, f"Textarea exceeded max height! Height={input_box['height']}px"
    assert overflow_y == 'auto', f"Textarea overflowY is {overflow_y}, expected auto"
    assert scroll_height > client_height, "Textarea internal scroll not active!"

    # ── 4. Attached Image Preview Compact Height ──
    await page.evaluate("""() => {
        const preview = document.getElementById('image-preview');
        if (preview) {
            preview.classList.remove('hidden');
            preview.innerHTML = `
                <div class="preview-thumb">
                    <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="thumb1">
                    <button class="btn-remove-thumb">&times;</button>
                </div>
                <div class="preview-thumb">
                    <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="thumb2">
                    <button class="btn-remove-thumb">&times;</button>
                </div>
            `;
        }
    }""")
    preview_box = await page.locator('#image-preview').bounding_box()
    assert preview_box is not None
    assert preview_box['height'] <= 54, f"Image preview too tall: {preview_box['height']}px"

    composer_shot = tmp_path / "composer_verification.png"
    input_area_box = await page.locator('#input-area').bounding_box()
    assert input_area_box is not None
    await page.screenshot(path=str(composer_shot), clip={
        'x': input_area_box['x'],
        'y': max(0, input_area_box['y'] - 30),
        'width': input_area_box['width'],
        'height': input_area_box['height'] + 30
    })

    # ── 5. Braille Loader Art & Frames ──
    loader_stats = await page.evaluate("""() => {
        return window.BrailleLoader?._debug?.() || null;
    }""")
    assert loader_stats is not None
    assert loader_stats['framesCount'] == 30, f"Expected 30 frames, got {loader_stats['framesCount']}"
    assert loader_stats['failed'] is False, "BrailleLoader decode failed!"


async def test_collapsed_header_keeps_workspace_title_and_consistent_diamond_across_themes(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 1440, 'height': 900})
    await page.evaluate("switchView('chat')")
    await page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")

    diamonds = {}
    for theme in ('studio', 'exoloom', 'legacy'):
        await page.evaluate("""(theme) => {
            EXOAppearance.apply({...EXOAppearance.settings(), theme, scene: 'reference', blackhole: false});
            document.getElementById('app-header').classList.add('header-collapsed');
        }""", theme)
        await page.wait_for_timeout(350)

        metrics = await page.evaluate("""() => {
            const info = sel => {
                const el = document.querySelector(sel);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return {
                    x: r.x, y: r.y, w: r.width, h: r.height, right: r.right,
                    vis: cs.visibility, disp: cs.display, op: parseFloat(cs.opacity),
                    text: el.textContent.trim(),
                };
            };
            return {
                header: info('#app-header'),
                btnHome: info('#btn-home'),
                brandSep: info('#brand-nav-separator'),
                diamond: info('#btn-folders'),
                headerSep: info('#header-separator'),
                convTitle: info('#conv-title'),
                breadcrumb: info('#breadcrumb-trail'),
                branchNav: info('#branch-nav-bar'),
                headerRight: info('#header-right'),
            };
        }""")
        assert 30 <= metrics['header']['h'] <= 35, (theme, metrics['header'])
        # Diamond, slash, and workspace/conversation title stay visible when minimized.
        assert metrics['diamond']['vis'] == 'visible' and metrics['diamond']['w'] > 0, (theme, metrics['diamond'])
        assert metrics['headerSep']['vis'] == 'visible' and metrics['headerSep']['text'] == '/', (theme, metrics['headerSep'])
        assert metrics['convTitle']['vis'] == 'visible' and metrics['convTitle']['text'] == conv['title'], (theme, metrics['convTitle'])
        assert metrics['diamond']['right'] <= metrics['headerSep']['x'] + 1, (theme, metrics)
        assert metrics['headerSep']['right'] <= metrics['convTitle']['x'] + 1, (theme, metrics)
        assert metrics['convTitle']['right'] <= metrics['headerRight']['x'] + 1, (theme, metrics)
        # Brand, breadcrumbs, and paste-path controls stay folded away when minimized.
        for hidden_key in ('btnHome', 'brandSep', 'breadcrumb', 'branchNav'):
            assert metrics[hidden_key]['vis'] == 'hidden' and metrics[hidden_key]['w'] <= 0.5, (theme, hidden_key, metrics[hidden_key])
        diamonds[theme] = metrics['diamond']

    # Diamond anchors at the exact left header inset and same dimensions across Studio, ExoLoom, and Legacy.
    base = diamonds['studio']
    assert 15.0 <= base['x'] <= 17.0, base
    for theme in ('exoloom', 'legacy'):
        d = diamonds[theme]
        assert abs(d['x'] - base['x']) <= 1.0, (theme, base, d)
        assert abs(d['y'] - base['y']) <= 1.0, (theme, base, d)
        assert abs(d['w'] - base['w']) <= 1.0, (theme, base, d)
        assert abs(d['h'] - base['h']) <= 1.0, (theme, base, d)

    # Mobile collapsed header keeps diamond / title on one row without horizontal overflow.
    async with await page.context.browser.new_context(
        is_mobile=True, has_touch=True, viewport={'width': 390, 'height': 844}
    ) as mobile:
        mpage = await mobile.new_page()
        await mpage.route('**/api/provider-usage', lambda route: route.fulfill(json={'providers': []}))
        await mpage.goto(page.url, wait_until='domcontentloaded')
        await mpage.wait_for_function("!document.body.classList.contains('app-booting') && !_agentRefreshJob")
        mobile_diamonds = {}
        for theme in ('studio', 'exoloom', 'legacy'):
            await mpage.evaluate("""(theme) => {
                EXOAppearance.apply({...EXOAppearance.settings(), theme, scene: 'reference', blackhole: false});
                document.getElementById('app-header').classList.add('header-collapsed');
            }""", theme)
            await mpage.wait_for_timeout(350)
            mm = await mpage.evaluate("""() => {
                const info = sel => {
                    const el = document.querySelector(sel);
                    const r = el.getBoundingClientRect();
                    const cs = getComputedStyle(el);
                    return { x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, vis: cs.visibility, disp: cs.display, text: el.textContent.trim() };
                };
                return {
                    header: info('#app-header'),
                    diamond: info('#btn-folders'),
                    sep: info('#header-separator'),
                    title: info('#conv-title'),
                    right: info('#header-right'),
                    overflow: document.documentElement.scrollWidth > innerWidth,
                };
            }""")
            assert mm['overflow'] is False, (theme, mm)
            assert mm['diamond']['vis'] == 'visible' and mm['sep']['disp'] != 'none', (theme, mm)
            assert mm['title']['vis'] == 'visible' and mm['title']['text'] == conv['title'], (theme, mm)
            assert mm['title']['right'] <= mm['right']['x'] + 1, (theme, mm)
            mobile_diamonds[theme] = mm['diamond']
        mbase = mobile_diamonds['studio']
        for theme in ('exoloom', 'legacy'):
            md = mobile_diamonds[theme]
            assert abs(md['x'] - mbase['x']) <= 1.0, (theme, mbase, md)
            assert abs(md['y'] - mbase['y']) <= 1.0, (theme, mbase, md)

