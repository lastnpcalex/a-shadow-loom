"""Isolated A/B measurements; no physical-device or whole-machine CPU claims."""
import asyncio

from playwright.async_api import async_playwright

from tests.lifecycle_metrics import browser_delta, browser_sample, observe
from tests.test_lifecycle_handoff_browser import lifecycle_browser


async def test_test_pages_default_to_reduced_motion():
    """The maintained browser tests must not animate the default scene.

    Headless Chromium software-renders the animated ExoLoom scene, so several
    open test pages can pin every core and starve the live Loom host. conftest
    defaults every Playwright context/page to reduced motion; an explicit
    preference still wins for a test that needs motion.
    """
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            default_page = await browser.new_page()
            assert await default_page.evaluate(
                "matchMedia('(prefers-reduced-motion: reduce)').matches") is True
            motion_page = await browser.new_page(reduced_motion='no-preference')
            assert await motion_page.evaluate(
                "matchMedia('(prefers-reduced-motion: reduce)').matches") is False
        finally:
            await browser.close()


async def test_idle_raytracer_cost_and_visibility_signal(lifecycle_browser, record_property):
    page, conv, client, workspace = lifecycle_browser
    # Named-instance defaults can select Studio's flat background. Measure the
    # requested legacy raytracer explicitly in this disposable browser profile.
    await page.evaluate("""() => {
        EXOAppearance.apply({...EXOAppearance.snapshot(), theme: 'legacy'}, false);
        LoomBlackhole.enable();
    }""")
    await page.wait_for_function("document.querySelector('#blackhole-container canvas') !== null", timeout=30_000)
    cdp = await page.context.new_cdp_session(page)
    await cdp.send("Performance.enable")
    cursor = await page.evaluate("JSON.stringify(State.loomCursor)")
    # Alternate order to reduce warmup/order bias. This uses the existing user
    # toggle in a disposable browser profile, not a change to the product default.
    for index in range(3):
        for enabled in ([True, False] if index % 2 == 0 else [False, True]):
            await page.evaluate("on => on ? LoomBlackhole.enable() : LoomBlackhole.disable()", enabled)
            await asyncio.sleep(.5)
            before = await browser_sample(cdp)
            await asyncio.sleep(3)
            metrics = browser_delta(before, await browser_sample(cdp))
            assert await page.evaluate("LoomBlackhole.isEnabled()") == enabled
            assert await page.evaluate("JSON.stringify(State.loomCursor)") == cursor
            observe(record_property, f"browser_idle_{'on' if enabled else 'off'}_{index + 1}",
                    **metrics, raytracer_canvas=1)

    await page.evaluate("""() => {
        LoomBlackhole.enable();
        Object.defineProperty(document, 'hidden', {configurable:true,get:()=>true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    await asyncio.sleep(.5)
    before = await browser_sample(cdp)
    await asyncio.sleep(3)
    observe(record_property, "browser_visibility_signal", **browser_delta(before, await browser_sample(cdp)), raytracer_canvas=1)
    # This tests application handling of the visibility signal. Chromium is
    # headless and may still render: do not label it OS background throttling.
    await page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', {configurable:true,get:()=>false});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert await page.evaluate("JSON.stringify(State.loomCursor)") == cursor
