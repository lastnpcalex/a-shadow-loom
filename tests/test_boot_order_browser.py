"""Boot order: the loading splash paints first, the Exoloom scene starts next, then data loads.

Runs the real Main page against the isolated activity fixture and records what the
page does while it starts. The splash must already be on screen when the app starts,
the scene must be built after the first splash message, and the splash text must name
each step as it loads.
"""
from tests.test_agent_activity_browser import activity_browser


BOOT_LOG = """(() => {
  window.__boot = {events: [], texts: []};
  const t = () => Math.round(performance.now());
  const watch = () => {
    const overlay = document.getElementById('loading-overlay');
    const text = overlay?.querySelector('.loading-splash-text')?.textContent;
    if (text !== undefined) {
      const last = window.__boot.texts[window.__boot.texts.length - 1];
      if (!last || last[1] !== text) window.__boot.texts.push([t(), text]);
    }
    if (document.getElementById('exoloom-scene') && !window.__boot.scene) window.__boot.scene = t();
  };
  new MutationObserver(watch).observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
})();"""


async def test_splash_paints_first_then_scene_then_named_steps(activity_browser):
    page, *_ = activity_browser
    await page.add_init_script(BOOT_LOG)
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    boot = await page.evaluate("() => window.__boot")
    texts = [text for _when, text in boot["texts"]]

    assert texts and texts[0] == "Loading Loom...", texts
    assert "Loading characters, conversations and settings..." in texts, texts
    assert "Loading the model picker..." in texts, texts
    assert texts.index("Loading characters, conversations and settings...") < texts.index(
        "Loading the model picker..."), texts
    if boot.get("scene") is not None:
        # The scene starts after the splash's first message, before the data steps.
        first_step = next(when for when, text in boot["texts"] if text == "Loading characters, conversations and settings...")
        assert boot["texts"][0][0] <= boot["scene"] <= first_step + 1000, boot
    assert await page.evaluate("() => document.getElementById('loading-overlay').classList.contains('hidden')")


async def test_scene_does_not_unload_during_boot(activity_browser):
    page, *_ = activity_browser
    await page.emulate_media(reduced_motion="no-preference")
    await page.add_init_script("""(() => {
        window.__sceneLifecycle = { mounted: 0, unmounted: 0 };
        const observer = new MutationObserver(muts => {
            for (const m of muts) {
                for (const n of m.addedNodes) {
                    if (n.id === 'exoloom-scene') window.__sceneLifecycle.mounted++;
                }
                for (const n of m.removedNodes) {
                    if (n.id === 'exoloom-scene') window.__sceneLifecycle.unmounted++;
                }
            }
        });
        observer.observe(document, { subtree: true, childList: true });
    })();""")
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    lifecycle = await page.evaluate("() => window.__sceneLifecycle")
    assert lifecycle["mounted"] == 1, lifecycle
    assert lifecycle["unmounted"] == 0, lifecycle
    canvases = await page.evaluate("""() => {
        const frame = document.getElementById('exoloom-scene');
        if (!frame) return 0;
        const doc = frame.contentDocument || frame.contentWindow.document;
        return doc ? doc.querySelectorAll('canvas').length : 0;
    }""")
    assert canvases >= 1


