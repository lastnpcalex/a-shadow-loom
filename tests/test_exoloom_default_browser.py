"""Picking the Exoloom theme applies the Studio output saved as ExoLoom-Default."""
import json

import pytest

from tests.test_agent_activity_browser import activity_browser, open_conversation  # noqa: F401

STATES_KEY = 'exo-studio-states-v1'


async def pick_theme(page, theme):
    await page.evaluate("""(value) => {
        const select = document.getElementById('appearance-theme');
        select.value = value;
        select.dispatchEvent(new Event('change', {bubbles: true}));
    }""", theme)
    await page.wait_for_function(
        "(value) => EXOAppearance.snapshot().theme === value", arg=theme)


@pytest.mark.asyncio
async def test_exoloom_pick_applies_saved_exoloom_default(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    await page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), theme: 'studio'})")
    saved = [{
        'id': 'state-exoloom-default',
        'name': 'ExoLoom-Default',
        'updatedAt': 1,
        'settings': {'theme': 'studio', 'textColor': '#123456', 'customColor': '#abcdef'},
    }]
    await page.evaluate("([key, value]) => localStorage.setItem(key, value)",
                        [STATES_KEY, json.dumps(saved)])
    await pick_theme(page, 'exoloom')
    settings = await page.evaluate("EXOAppearance.snapshot()")
    assert settings['theme'] == 'exoloom'
    assert settings['textColor'] == '#123456'


@pytest.mark.asyncio
async def test_exoloom_pick_without_saved_default_uses_preset(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    await page.evaluate("localStorage.removeItem('exo-studio-states-v1')")
    await page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), theme: 'studio'})")
    await pick_theme(page, 'exoloom')
    settings = await page.evaluate("EXOAppearance.snapshot()")
    assert settings['theme'] == 'exoloom'
    assert settings['textColor'] == '#f2edff'


@pytest.mark.asyncio
async def test_reset_appearance_saves_exoloom_defaults_and_repaints_loader(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    await page.evaluate("""() => EXOAppearance.apply({...EXOAppearance.snapshot(), theme: 'exoloom',
        brailleColor1: '#ff0000', brailleColor2: '#ff0000', brailleColor3: '#ff0000', brailleLoaderShades: false})""")
    await page.evaluate("document.getElementById('modal-settings')?.classList.remove('hidden')")
    await page.evaluate("document.getElementById('appearance-reset').click()")
    await page.wait_for_function("EXOAppearance.committed().brailleColor1 === '#75fbfd'")
    # Closing Settings reverts previews, so the reset must already be saved to be kept.
    await page.evaluate("EXOAppearance.revert()")
    assert await page.evaluate("EXOAppearance.snapshot().brailleColor1") == '#75fbfd'
    assert await page.evaluate("EXOAppearance.committed().brailleColor3") == '#a600ff'


@pytest.mark.asyncio
async def test_restore_original_preset_matches_exported_exoloom_default(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    await page.evaluate("""() => EXOAppearance.apply({...EXOAppearance.snapshot(),
        ...EXOAppearance.presets.exoloomPublished})""")
    applied = await page.evaluate("EXOAppearance.snapshot()")
    # The braille loader values from the exported ExoLoom-Default look.
    expected = {'brailleColor1': '#75fbfd', 'brailleColor2': '#75fbfd', 'brailleColor3': '#a600ff',
                'brailleLoaderOpacity': 10, 'brailleLoaderShading': 75, 'brailleLoaderShades': False,
                'brailleLoaderStop1': 63, 'brailleLoaderStop2': 98, 'textColor': '#f2edff'}
    assert {key: applied.get(key) for key in expected} == expected
