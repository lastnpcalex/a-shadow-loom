"""Verification test for composer feedback refinements:
1. Model/effort/agent/canvas controls have opaque background (var(--bg-tertiary)).
2. Attachment preview grows horizontally as files are added (fit-content).
3. Gap between message space and drafting area is modestly reduced.
4. Messages container omits the bottom blur fade mask in favor of rounded clipped cards.
"""
import os
import pytest
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_composer_feedback_refinements(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 1560, 'height': 900})

    # Ensure controls are visible
    await page.evaluate("""() => {
        const cc = document.getElementById('cc-inline-controls');
        if (cc) cc.classList.remove('hidden');
        const desc = document.getElementById('describe-context-bar');
        if (desc) desc.classList.remove('hidden');
        const preview = document.getElementById('image-preview');
        if (preview) preview.classList.remove('hidden');
        window.syncWorkspaceLayout?.();
    }""")

    # 1. Check opaque background on model controls
    styles = await page.evaluate("""() => {
        const harness = document.getElementById('cc-harness-inline');
        const model = document.getElementById('cc-model-inline');
        const effort = document.getElementById('cc-effort-inline');
        const agentBtn = document.getElementById('btn-agent-manager');
        const getBg = el => el ? getComputedStyle(el).backgroundColor : '';
        return {
            harnessBg: getBg(harness),
            modelBg: getBg(model),
            effortBg: getBg(effort),
            agentBg: getBg(agentBtn),
        };
    }""")
    assert styles['harnessBg'] not in ('', 'rgba(0, 0, 0, 0)', 'transparent')
    assert styles['modelBg'] not in ('', 'rgba(0, 0, 0, 0)', 'transparent')
    assert styles['effortBg'] not in ('', 'rgba(0, 0, 0, 0)', 'transparent')
    assert styles['agentBg'] not in ('', 'rgba(0, 0, 0, 0)', 'transparent')

    # 2. Check attachment preview dynamic horizontal growth
    # Measure with 1 thumbnail
    await page.evaluate("""() => {
        const preview = document.getElementById('image-preview');
        preview.innerHTML = `
            <div class="preview-thumb">
                <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="1">
                <button class="btn-remove-thumb">&times;</button>
            </div>
            <span class="preview-count">1/5</span>
        `;
    }""")
    box1 = await page.locator('#image-preview').bounding_box()
    assert box1 is not None

    # Measure with 3 thumbnails
    await page.evaluate("""() => {
        const preview = document.getElementById('image-preview');
        preview.innerHTML = `
            <div class="preview-thumb"><img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="1"><button class="btn-remove-thumb">&times;</button></div>
            <div class="preview-thumb"><img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="2"><button class="btn-remove-thumb">&times;</button></div>
            <div class="preview-thumb"><img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="3"><button class="btn-remove-thumb">&times;</button></div>
            <span class="preview-count">3/5</span>
        `;
    }""")
    box3 = await page.locator('#image-preview').bounding_box()
    assert box3 is not None
    assert box1['width'] < box3['width']
    assert box3['width'] < 700  # Doesn't fill the full 800px width unnecessarily

    # 3. Check boxed window on composer (not messages container), no fade mask, and flush alignment
    metrics = await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        const ia = document.getElementById('input-area');
        const desc = document.getElementById('describe-context-bar');
        const preview = document.getElementById('image-preview');
        const first = document.getElementById('cc-harness-inline');
        const mcStyle = getComputedStyle(mc);
        const iaStyle = getComputedStyle(ia);

        const dummyUser = document.createElement('div');
        dummyUser.className = 'message user';
        document.body.appendChild(dummyUser);
        const userStyle = getComputedStyle(dummyUser);
        const userBorderColor = userStyle.borderColor;
        const userBgColor = userStyle.backgroundColor;
        dummyUser.remove();

        return {
            mcPaddingBottom: parseFloat(mcStyle.paddingBottom),
            maskImage: mcStyle.maskImage || mcStyle.webkitMaskImage || '',
            mcBorderWidth: parseFloat(mcStyle.borderTopWidth) || 0,
            iaBorderWidth: parseFloat(iaStyle.borderTopWidth) || 0,
            iaBorderRadius: parseFloat(iaStyle.borderRadius) || 0,
            iaBackground: iaStyle.backgroundColor,
            iaBorderTopColor: iaStyle.borderTopColor,
            iaBorderBottomWidth: parseFloat(iaStyle.borderBottomWidth) || 0,
            iaBoxShadow: iaStyle.boxShadow,
            userBorderColor: userBorderColor,
            userBgColor: userBgColor,
            modelLeft: first ? first.getBoundingClientRect().left : 0,
            descLeft: desc ? desc.getBoundingClientRect().left : 0,
            previewLeft: preview ? preview.getBoundingClientRect().left : 0,
        };
    }""")
    assert metrics['mcPaddingBottom'] <= 28
    assert metrics['maskImage'] in ('none', '')
    assert metrics['mcBorderWidth'] == 0, "Messages container should not be boxed in a border window"
    assert metrics['iaBorderWidth'] >= 1, "Input area should be enclosed in a bordered window"
    assert metrics['iaBorderBottomWidth'] >= 1, "Input area should have lower edge border"
    assert metrics['iaBorderRadius'] == 8, "Input area window should have standard rounded corners (8px)"
    assert metrics['iaBackground'] not in ('', 'rgba(0, 0, 0, 0)', 'transparent')
    assert metrics['iaBorderTopColor'] == metrics['userBorderColor'], "Leading edge of composer should match user message border color"
    assert 'rgba' in metrics['iaBoxShadow'] or 'rgb' in metrics['iaBoxShadow'], "Input area should have glow box shadow"
    assert abs(metrics['descLeft'] - metrics['modelLeft']) < 1.0, f"Describe bar ({metrics['descLeft']}) should be flush with model picker ({metrics['modelLeft']})"
    assert abs(metrics['previewLeft'] - metrics['modelLeft']) < 1.0, f"Preview bar ({metrics['previewLeft']}) should be flush with model picker ({metrics['modelLeft']})"

    # 4. Multi-line drafting auto-pins scroll to bottom so latest message is not truncated
    await page.evaluate("scrollToBottom(true)")
    await page.wait_for_timeout(100)
    user_input = page.locator('#user-input')
    await user_input.fill("1. line one\n2. line two\n3. line three\n4. line four\n5. line five")
    await page.evaluate("window.autoResizeTextarea?.()")
    await page.wait_for_timeout(200)

    scroll_state = await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        const dist = mc.scrollHeight - mc.scrollTop - mc.clientHeight;
        const jumpBtn = document.getElementById('jump-to-latest');
        return {
            distFromBottom: dist,
            jumpHidden: jumpBtn ? jumpBtn.classList.contains('hidden') : true,
        };
    }""")
    assert scroll_state['distFromBottom'] <= 5, f"Scroll was displaced! dist={scroll_state['distFromBottom']}"
    assert scroll_state['jumpHidden'] is True, "Jump to latest button should not show while drafting at bottom"

    # Visual artifact capture (optional if screenshot dir configured)
    shot_dir = os.environ.get("LOOM_TEST_SCREENSHOT_DIR")
    if shot_dir and os.path.isdir(shot_dir):
        box = await page.locator('#input-area').bounding_box()
        if box:
            shot_path = os.path.join(shot_dir, "composer_window_flush_verification.png")
            await page.screenshot(path=shot_path, clip={
                'x': 0,
                'y': max(0, box['y'] - 120),
                'width': 1560,
                'height': min(900, box['height'] + 150)
            })


async def test_scrolled_message_rounds_bottom_edge_without_fade(activity_browser):
    from exo.core import database as db
    page, conv, user, assistant, _ = activity_browser
    u2 = await db.add_message(
        conv['id'],
        'user',
        'Earlier message block above the tall streamed reply.',
        parent_id=assistant['id'],
    )
    tall_text = "\n\n".join(
        f"### Step {i + 1}\nOutput details for tool and reasoning block {i + 1}."
        for i in range(28)
    )
    tall_msg = await db.add_message(conv['id'], 'assistant', tall_text, parent_id=u2['id'])

    await page.set_viewport_size({'width': 1280, 'height': 760})
    await open_conversation(page, conv, tall_msg)
    await page.wait_for_selector(f'.message[data-msg-id="{tall_msg["id"]}"]')
    await page.wait_for_timeout(250)

    # At bottom of scroll, the last card sits cleanly with no clip class, hidden overlay, or fade mask.
    at_bottom = await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        mc.style.scrollBehavior = 'auto';
        mc.scrollTop = mc.scrollHeight;
        window._syncMessageBottomClips?.();
        const mcStyle = getComputedStyle(mc);
        const outline = document.getElementById('workspace-clipped-card-outline');
        return {
            mask: mcStyle.maskImage || mcStyle.webkitMaskImage || 'none',
            clippedCount: document.querySelectorAll('.message.is-bottom-clipped').length,
            outlineHidden: outline ? outline.hidden : true,
        };
    }""")
    assert at_bottom['mask'] in ('none', '')
    assert at_bottom['clippedCount'] == 0
    assert at_bottom['outlineHidden'] is True

    # Scroll up inside the tall assistant card: its visible bottom above the composer stays rounded
    # and renders an unclipped thin outline matching the Loom's border settings.
    mid_clip = await page.evaluate(f"""() => {{
        const mc = document.getElementById('messages-container');
        mc.scrollTop = Math.max(0, mc.scrollHeight - mc.clientHeight - 280);
        window._syncMessageBottomClips?.();
        const card = document.querySelector('.message[data-msg-id="{tall_msg["id"]}"]');
        const outline = document.getElementById('workspace-clipped-card-outline');
        const outStyle = outline ? getComputedStyle(outline) : null;
        const cardStyle = getComputedStyle(card);
        const mcRect = mc.getBoundingClientRect();
        const rect = card.getBoundingClientRect();
        return {{
            clipped: card.classList.contains('is-bottom-clipped'),
            clipPath: cardStyle.clipPath,
            clipBottom: parseFloat(card.style.getPropertyValue('--msg-bottom-clip')),
            clipRadius: parseFloat(card.style.getPropertyValue('--msg-clip-r')),
            outlineHidden: outline ? outline.hidden : true,
            outlineBorderBottom: outStyle?.borderBottomWidth || '',
            outlineBorderColor: outStyle?.borderBottomColor || '',
            cardBorderColor: cardStyle.borderLeftColor,
            outlineRadius: parseFloat(outStyle?.borderBottomLeftRadius || '0'),
            visibleHeight: (mcRect.bottom - 2) - rect.top,
        }};
    }}""")
    assert mid_clip['clipped'] is True, mid_clip
    assert 'inset(' in mid_clip['clipPath'] and 'round' in mid_clip['clipPath'], mid_clip
    assert mid_clip['clipBottom'] > 200, mid_clip
    assert mid_clip['clipRadius'] >= 6, mid_clip
    assert mid_clip['outlineHidden'] is False, mid_clip
    assert mid_clip['outlineBorderBottom'] == '1px', mid_clip
    assert mid_clip['outlineRadius'] == mid_clip['clipRadius'], mid_clip
    assert mid_clip['outlineBorderColor'] == mid_clip['cardBorderColor'], mid_clip

    # Changing the Loom's border visual settings updates the clipped card's outline automatically.
    themed = await page.evaluate(f"""() => {{
        const base = window.EXOAppearance.snapshot();
        const readOutline = () => {{
            const card = document.querySelector('.message[data-msg-id="{tall_msg["id"]}"]');
            const outline = document.getElementById('workspace-clipped-card-outline');
            const outCs = getComputedStyle(outline);
            const cardCs = getComputedStyle(card);
            return {{
                hidden: outline.hidden,
                outColor: outCs.borderBottomColor,
                cardColor: cardCs.borderLeftColor,
                radius: parseFloat(outCs.borderBottomLeftRadius),
                topBw: outCs.borderTopWidth,
            }};
        }};
        window.EXOAppearance.preview({{...base, theme: 'exoloom', customBorders: true, borderColor: '#00ffff'}});
        const exoCustom = readOutline();
        window.EXOAppearance.preview({{...base, theme: 'studio', customBorders: true, borderColor: '#38bdf8'}});
        const studioCustom = readOutline();
        window.EXOAppearance.preview({{...base, theme: 'studio', customBorders: false, highlight: 'vivid', color: 'cyan'}});
        const studioVivid = readOutline();
        window.EXOAppearance.preview(base);
        return {{exoCustom, studioCustom, studioVivid}};
    }}""")
    assert themed['exoCustom']['hidden'] is False and themed['exoCustom']['outColor'] == 'rgb(0, 255, 255)', themed
    assert themed['exoCustom']['outColor'] == themed['exoCustom']['cardColor'], themed
    assert themed['studioCustom']['outColor'] == 'rgb(56, 189, 248)', themed
    assert themed['studioCustom']['radius'] == 6, themed
    assert themed['studioVivid']['outColor'] == themed['studioVivid']['cardColor'], themed

    # Scrolling further up shrinks the visible rounded card upward cleanly.
    higher_clip = await page.evaluate(f"""() => {{
        const mc = document.getElementById('messages-container');
        mc.scrollTop = Math.max(0, mc.scrollTop - 320);
        window._syncMessageBottomClips?.();
        const card = document.querySelector('.message[data-msg-id="{tall_msg["id"]}"]');
        const mcRect = mc.getBoundingClientRect();
        const rect = card.getBoundingClientRect();
        return {{
            clipped: card.classList.contains('is-bottom-clipped'),
            clipBottom: parseFloat(card.style.getPropertyValue('--msg-bottom-clip')),
            visibleHeight: (mcRect.bottom - 2) - rect.top,
        }};
    }}""")
    assert higher_clip['clipped'] is True, higher_clip
    assert higher_clip['clipBottom'] > mid_clip['clipBottom'] + 250, (mid_clip, higher_clip)
    assert higher_clip['visibleHeight'] < mid_clip['visibleHeight'] - 250, (mid_clip, higher_clip)

    # Scrolling to the very top clears the clip once the tall card moves completely below cutY.
    cleared = await page.evaluate(f"""() => {{
        const mc = document.getElementById('messages-container');
        mc.scrollTop = 0;
        window._syncMessageBottomClips?.();
        const card = document.querySelector('.message[data-msg-id="{tall_msg["id"]}"]');
        const outline = document.getElementById('workspace-clipped-card-outline');
        const mcRect = mc.getBoundingClientRect();
        const rect = card.getBoundingClientRect();
        return {{
            top: rect.top,
            cutY: mcRect.bottom - 2,
            clipped: card.classList.contains('is-bottom-clipped'),
            anyClipped: document.querySelectorAll('.message.is-bottom-clipped').length > 0,
            outlineHidden: outline ? outline.hidden : true,
        }};
    }}""")
    assert (cleared['top'] >= cleared['cutY'] - 2) != cleared['clipped'], cleared
    assert cleared['anyClipped'] == (not cleared['outlineHidden']), cleared


async def test_clipped_bottom_syncs_after_initial_fadein(activity_browser):
    """Initial fadeIn transform on tall cards must not leave a post-animation bottom outline gap."""
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 1280, 'height': 800})
    await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        if (mc) mc.style.scrollBehavior = 'auto';
        const messages = document.getElementById('messages');
        const first = messages?.querySelector('.message');
        if (!first) return;
        const body = first.querySelector('.message-content') || first;
        body.innerHTML = Array.from({ length: 28 }, (_, i) => `<p>Tall initial card line ${i + 1}</p>`).join('');
        // Re-trigger initial fadeIn + scrollTop = 0 without calling any manual clip helper
        const clone = first.cloneNode(true);
        messages.replaceChildren(clone);
        mc.scrollTop = 0;
    }""")
    await page.wait_for_timeout(450)
    state = await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        const msg = document.querySelector('#messages .message.is-bottom-clipped');
        const outline = document.getElementById('workspace-clipped-card-outline');
        if (!mc || !msg || !outline) return { missing: true, scrollTop: mc?.scrollTop };
        const mr = msg.getBoundingClientRect();
        const or = outline.getBoundingClientRect();
        const clip = parseFloat(msg.style.getPropertyValue('--msg-bottom-clip')) || 0;
        const visibleBottom = mr.bottom - clip;
        return {
            missing: false,
            scrollTop: mc.scrollTop,
            outlineHidden: outline.hidden,
            clip,
            visibleBottom,
            outlineBottom: or.bottom,
            gap: Math.abs(or.bottom - visibleBottom),
        };
    }""")
    assert not state['missing'], state
    assert not state['outlineHidden'], state
    assert abs(state['gap']) < 0.5, state


async def test_clipped_outline_shares_messages_scroll_layer_and_fade_opacity(activity_browser):
    from exo.core import database as db
    page, conv, user, assistant, _ = activity_browser
    parent_id = assistant['id']
    for i in range(4):
        u = await db.add_message(
            conv['id'],
            'user',
            f'Short prompt {i} before tall reply.',
            parent_id=parent_id,
        )
        tall = "\n\n".join(
            f"### Turn {i} block {j}\nDetailed content line for scroll transition coverage."
            for j in range(10)
        )
        a = await db.add_message(conv['id'], 'assistant', tall, parent_id=u['id'])
        parent_id = a['id']

    await page.set_viewport_size({'width': 1360, 'height': 820})
    await open_conversation(page, conv, assistant)
    await page.wait_for_selector('#messages .message.assistant')
    await page.wait_for_timeout(300)

    sweep = await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        mc.style.scrollBehavior = 'auto';
        const maxScroll = Math.max(0, mc.scrollHeight - mc.clientHeight);
        const failures = [];
        let clippedSeen = 0;
        const step = 45;
        for (let st = 0; st <= maxScroll; st += step) {
            mc.scrollTop = st;
            window._syncMessageBottomClips?.();
            const el = document.querySelector('#messages .message.is-bottom-clipped');
            const ol = document.getElementById('workspace-clipped-card-outline');
            if (!el) {
                if (ol && !ol.hidden) {
                    failures.push({ st, issue: 'outline visible without clipped card' });
                }
                continue;
            }
            clippedSeen += 1;
            if (!ol || ol.hidden) {
                failures.push({ st, issue: 'missing or hidden outline for clipped card' });
                continue;
            }
            if (ol.parentElement?.id !== 'messages') {
                failures.push({ st, issue: 'outline not inside #messages', parentId: ol.parentElement?.id });
            }
            const mcR = mc.getBoundingClientRect();
            const elR = el.getBoundingClientRect();
            const olR = ol.getBoundingClientRect();
            const olOpacity = parseFloat(getComputedStyle(ol).opacity);
            const elOpacity = parseFloat(getComputedStyle(el).opacity);
            if (Math.abs(olR.left - elR.left) > 0.5 || Math.abs(olR.width - elR.width) > 0.5) {
                failures.push({ st, issue: 'horizontal misalignment', olR: olR.toJSON(), elR: elR.toJSON() });
            }
            if (Math.abs(olR.bottom - (mcR.bottom - 2)) > 1.0) {
                failures.push({ st, issue: 'bottom cut misalignment', olBottom: olR.bottom, mcBottom: mcR.bottom });
            }
            if (Math.abs(olOpacity - elOpacity) > 0.05) {
                failures.push({ st, issue: 'opacity mismatch', olOpacity, elOpacity });
            }
        }
        return {
            clippedSeen,
            failures,
            overflowX: getComputedStyle(mc).overflowX,
        };
    }""")
    assert sweep['overflowX'] == 'hidden', sweep
    assert sweep['clippedSeen'] >= 3, sweep
    assert sweep['failures'] == [], sweep

    fade_sync = await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        mc.scrollTop = Math.floor((mc.scrollHeight - mc.clientHeight) * 0.4);
        window._syncMessageBottomClips?.();
        const el = document.querySelector('#messages .message.is-bottom-clipped');
        const ol = document.getElementById('workspace-clipped-card-outline');
        if (!el || !ol) return { ready: false };

        el.style.animation = 'none';
        el.style.opacity = '0.25';
        window._syncMessageBottomClips?.();
        const midOpacity = parseFloat(getComputedStyle(ol).opacity);
        const midHidden = ol.hidden;

        el.style.opacity = '0';
        window._syncMessageBottomClips?.();
        const zeroHidden = ol.hidden;

        el.style.opacity = '';
        el.style.animation = '';
        window._syncMessageBottomClips?.();
        return { ready: true, midOpacity, midHidden, zeroHidden };
    }""")
    assert fade_sync['ready'] is True, fade_sync
    assert fade_sync['midHidden'] is False, fade_sync
    assert abs(fade_sync['midOpacity'] - 0.25) < 0.02, fade_sync
    assert fade_sync['zeroHidden'] is True, fade_sync


async def test_clipped_bottom_animation_loop_single_raf_and_bounded_deadline(activity_browser):
    """A running message animation must schedule at most one clip RAF per frame and stop at deadline."""
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 1280, 'height': 800})
    await page.evaluate("""() => {
        const mc = document.getElementById('messages-container');
        if (mc) mc.style.scrollBehavior = 'auto';
        const messages = document.getElementById('messages');
        const first = messages?.querySelector('.message');
        if (!first) return;
        const body = first.querySelector('.message-content') || first;
        body.innerHTML = Array.from({ length: 28 }, (_, i) => `<p>Tall initial card line ${i + 1}</p>`).join('');
        const clone = first.cloneNode(true);
        messages.replaceChildren(clone);
        mc.scrollTop = 0;
    }""")
    await page.wait_for_timeout(450)

    result = await page.evaluate("""async () => {
        window._syncMessageBottomClips?.();
        const el = document.querySelector('#messages .message.is-bottom-clipped');
        if (!el) return { clipped: false };

        let inFlight = 0;
        let maxConcurrent = 0;
        let scheduledTotal = 0;
        let capped = false;
        let syntheticId = 1000000;
        const origRaf = window.requestAnimationFrame.bind(window);
        window.requestAnimationFrame = function(cb) {
            if (cb && cb.name === '_runClipAnimationLoop') {
                inFlight += 1;
                if (inFlight > maxConcurrent) maxConcurrent = inFlight;
                scheduledTotal += 1;
                if (inFlight > 32) {
                    capped = true;
                    return ++syntheticId;
                }
                return origRaf(ts => {
                    inFlight = Math.max(0, inFlight - 1);
                    return cb(ts);
                });
            }
            return origRaf(cb);
        };

        const anim = el.animate([{ opacity: 0.92 }, { opacity: 1 }], { duration: 3000 });
        try {
            window._syncMessageBottomClips?.();
            await new Promise(resolve => setTimeout(resolve, 700));
            return {
                clipped: true,
                animStillRunning: anim.playState === 'running',
                maxConcurrent,
                scheduledTotal,
                capped,
                inFlightAfterDeadline: inFlight,
            };
        } finally {
            anim.cancel();
            window.requestAnimationFrame = origRaf;
        }
    }""")

    assert result['clipped'] is True, result
    assert result['animStillRunning'] is True, result
    assert result['capped'] is False, result
    assert result['maxConcurrent'] == 1, result
    assert result['inFlightAfterDeadline'] == 0, result
    assert 1 <= result['scheduledTotal'] <= 50, result
