"""Verification test for Bounded Card Stream:
1. Message cards are bounded and matched to composer width (882px, overhang 0).
2. Message cards have standard corner radius (8px) matching the composer window.
3. Message cards have soft shadows (box-shadow) for visual separation without heavy borders.
4. Studio theme preserves flat styling (box-shadow: none).
5. Screenshots captured for sidebars open and sidebars closed (wide).
"""
import os
import pytest
from tests.test_agent_activity_browser import activity_browser, open_conversation

ARTIFACT_DIR = os.environ.get("LOOM_TEST_ARTIFACT_DIR", "C:/Users/USER/.gemini/antigravity-cli/brain/9baa2fca-696d-4406-9c30-a986eff69119")


async def test_bounded_card_stream_proportions_and_styling(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 1560, 'height': 900})

    # Ensure controls are visible and layout synced
    await page.evaluate("""() => {
        const cc = document.getElementById('cc-inline-controls');
        if (cc) cc.classList.remove('hidden');
        window.syncWorkspaceLayout?.();
    }""")

    # Populate realistic user & assistant cards
    await page.evaluate("""() => {
        const msgs = document.getElementById('messages');
        msgs.innerHTML = `
            <div class="message user" data-msg-id="1">
                <div class="message-header">
                    <div class="message-header-left">
                        <span class="message-role">User</span>
                    </div>
                </div>
                <div class="message-body">
                    <p>Can you show how the bounded card stream pattern should look with rounded corners and soft shadows?</p>
                </div>
            </div>
            <div class="message assistant" data-msg-id="2">
                <div class="message-header">
                    <div class="message-header-left">
                        <span class="message-role">Assistant</span>
                    </div>
                </div>
                <div class="message-body">
                    <p>The bounded card stream pattern defines each turn as a discrete card with rounded corners and soft elevation shadows. Defined cards improve visual separation between messages without requiring heavy borders or extraneous chrome.</p>
                    <p>By matching the card width to the composer window (or keeping it 5–10% wider), the layout feels grounded and unified rather than overhanging awkwardly into the gutters.</p>
                </div>
            </div>
            <div class="message user" data-msg-id="3">
                <div class="message-header">
                    <div class="message-header-left">
                        <span class="message-role">User</span>
                    </div>
                </div>
                <div class="message-body">
                    <p>This creates a cohesive column where the input area and message history feel designed together.</p>
                </div>
            </div>
        `;
    }""")
    await page.wait_for_timeout(150)

    # 1. Test with sidebars open
    data_open = await page.evaluate("""() => {
        const ia = document.getElementById('input-area').getBoundingClientRect();
        const msg = document.querySelector('.message.assistant');
        const mr = msg.getBoundingClientRect();
        const style = getComputedStyle(msg);
        return {
            composerWidth: ia.width,
            cardWidth: mr.width,
            overhangPerSide: (mr.width - ia.width) / 2,
            ratio: mr.width / ia.width,
            borderRadius: parseFloat(style.borderRadius),
            composerBorderRadius: parseFloat(getComputedStyle(document.getElementById('input-area')).borderRadius),
            boxShadow: style.boxShadow
        };
    }""")

    # Card is matched to composer width (~856px with sidebars open, overhang 0)
    assert 840 <= data_open['composerWidth'] <= 890, f"Composer width should be ~856px, got {data_open['composerWidth']}"
    assert 840 <= data_open['cardWidth'] <= 890, f"Card width should be ~856px, got {data_open['cardWidth']}"
    assert abs(data_open['overhangPerSide']) <= 2, f"Overhang per side should be ~0px, got {data_open['overhangPerSide']}"
    assert data_open['borderRadius'] == 8, f"Card should have standard corner radius (8px), got {data_open['borderRadius']}"
    assert data_open['composerBorderRadius'] == 8, f"Composer should have standard corner radius (8px), got {data_open['composerBorderRadius']}"
    assert 'rgba' in data_open['boxShadow'] or 'rgb' in data_open['boxShadow'], "Card should have soft box-shadow"

    await page.screenshot(path=os.path.join(ARTIFACT_DIR, "bounded_card_stream_sidebars_open.png"))

    # 2. Test with sidebars closed (wide mode)
    await page.evaluate("""() => {
        document.getElementById('workspace-left').hidden = true;
        document.getElementById('workspace-right').hidden = true;
        window.syncWorkspaceLayout?.();
    }""")
    await page.wait_for_timeout(150)

    data_wide = await page.evaluate("""() => {
        const ia = document.getElementById('input-area').getBoundingClientRect();
        const msg = document.querySelector('.message.assistant');
        const mr = msg.getBoundingClientRect();
        return {
            composerWidth: ia.width,
            cardWidth: mr.width,
            overhangPerSide: (mr.width - ia.width) / 2,
            ratio: mr.width / ia.width
        };
    }""")

    assert 870 <= data_wide['composerWidth'] <= 890, f"Composer width should be ~882px in wide mode, got {data_wide['composerWidth']}"
    assert 870 <= data_wide['cardWidth'] <= 890, f"Card width should be ~882px in wide mode, got {data_wide['cardWidth']}"
    # Cards match composer width directly: ratio 1.0, overhang 0
    assert 0.98 <= data_wide['ratio'] <= 1.02, f"Card should match composer width directly, got {data_wide['ratio']:.3f}"
    assert abs(data_wide['overhangPerSide']) <= 2, f"Overhang should be ~0px in wide mode, got {data_wide['overhangPerSide']}"

    await page.screenshot(path=os.path.join(ARTIFACT_DIR, "bounded_card_stream_sidebars_closed.png"))

    # 3. Test Studio theme
    await page.evaluate("""() => {
        document.documentElement.setAttribute('data-loom-theme', 'studio');
    }""")
    await page.wait_for_timeout(100)

    studio_shadow = await page.evaluate("""() => {
        const msg = document.querySelector('.message.assistant');
        return getComputedStyle(msg).boxShadow;
    }""")
    assert studio_shadow in ('none', '', 'rgba(0, 0, 0, 0)'), f"Studio theme should have no box-shadow, got {studio_shadow}"

    await page.screenshot(path=os.path.join(ARTIFACT_DIR, "bounded_card_stream_studio_theme.png"))
