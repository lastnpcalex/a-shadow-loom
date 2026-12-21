"""Curated model picker through the real Settings UI, routes and Send path.

Main serves the actual catalog and preference routes on a disposable listener
with an isolated database. Only native Codex execution is replaced, so the
test can check the exact model admitted for a hidden-but-selected route. It
does not establish native model attestation.
"""
import asyncio

import pytest

from tests.test_fullstack_queue_isolation import _eventually
from tests.test_lifecycle_handoff_browser import lifecycle_browser
import server

MODEL = "codex-gpt-6.1-sol"


async def test_legacy_browser_order_migrates_once(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    context = await page.context.browser.new_context()
    try:
        await context.add_init_script("localStorage.setItem('exo-picker-order', 'benchmark'); localStorage.setItem('exo-picker-benchmark-providers', 'false')")
        other = await context.new_page()
        await other.goto(page.url, wait_until='domcontentloaded')
        await other.wait_for_function("_pickerPreferences()?.order === 'benchmark'")
        stored = (await client.get('/api/model-picker')).json()
        assert stored['preferences']['benchmark_providers'] is False
        assert stored['legacy_order'] is False
    finally:
        await context.close()


async def test_picker_settings_follow_loom_across_browser_profiles(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    page.set_default_timeout(10000)
    await page.click('#btn-settings')
    await page.locator('#btn-customize-cc-models').click()
    dialog = page.locator('#model-picker-editor')
    await dialog.wait_for(state='visible')
    await dialog.get_by_label('Model order').select_option('benchmark')
    await dialog.get_by_label('Show regular model list below benchmarks').uncheck()
    await dialog.get_by_role('button', name='Save model picker').click()
    await dialog.locator('.model-picker-status').filter(has_text='All changes saved').wait_for()
    context = await page.context.browser.new_context()
    try:
        other = await context.new_page()
        other.set_default_timeout(10000)
        await other.goto(page.url, wait_until='domcontentloaded')
        await other.click('#btn-settings')
        await other.locator('#btn-customize-cc-models').click()
        other_dialog = other.locator('#model-picker-editor')
        await other_dialog.wait_for(state='visible')
        assert await other_dialog.get_by_label('Model order').input_value() == 'benchmark'
        assert not await other_dialog.get_by_label('Show regular model list below benchmarks').is_checked()
    finally:
        await context.close()


async def test_picker_search_and_visibility_preserve_draft_and_fit_mobile(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await page.click('#btn-settings')
    await page.locator('#btn-customize-cc-models').click()
    dialog = page.locator('#model-picker-editor')
    await dialog.wait_for(state='visible')
    assert await dialog.locator('#model-picker-search').count() == 1
    await dialog.locator('#model-picker-search').fill(MODEL)
    visible = dialog.locator('.model-picker-entry:visible')
    assert await visible.count() > 0
    assert all(MODEL in v for v in await visible.locator('.model-picker-row').evaluate_all(
        'rows => rows.map(row => row.dataset.value)'))
    await visible.first.locator('input[type=checkbox]').uncheck()
    await dialog.locator('#model-picker-visibility').select_option('hidden')
    assert await visible.count() > 0
    await dialog.locator('#model-picker-search').fill('no-such-model-fixture')
    assert await visible.count() == 0
    assert await dialog.locator('#model-picker-filter-count').inner_text() == 'No matching models'
    await dialog.locator('#model-picker-search').fill(MODEL)
    assert not await visible.first.locator('input[type=checkbox]').is_checked()
    for width in [390, 320]:
        await page.set_viewport_size({'width': width, 'height': 844})
        box = await dialog.bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
        assert await dialog.evaluate('el => el.scrollWidth <= el.clientWidth')
        assert await dialog.locator('#model-picker-save').is_visible()
    await dialog.locator('#model-picker-save').click()
    await page.wait_for_function('!_modelPickerEditor.dirty')
    stored = (await client.get('/api/model-picker')).json()
    assert MODEL in stored['preferences']['hidden']


class Adapter:
    def __init__(self):
        self.calls = []

    async def launch(self, prompt, cwd, **kwargs):
        self.calls.append(kwargs)

        class Process:
            pid = None
            returncode = 0

            async def wait(self):
                return 0

        async def events():
            yield {"type": "session_info", "session_id": "picker-fixture", "model_confirmed": False}
            yield {"type": "text_delta", "text": "Picker fixture reply"}
            yield {"type": "result", "is_error": False, "terminal_confirmed": True,
                   "session_id": "picker-fixture", "result_text": "Picker fixture reply"}

        return Process(), events()

    async def cancel(self, proc):
        return None


async def _option_groups(page, select_id):
    return await page.evaluate("""id => [...document.getElementById(id).querySelectorAll('optgroup')]
        .map(g => ({label: g.label, values: [...g.querySelectorAll('option')].map(o => o.value)}))""", select_id)


async def test_settings_curation_hides_orders_and_preserves_selected_route(lifecycle_browser, monkeypatch):
    page, conv, client, workspace = lifecycle_browser
    adapter = Adapter()
    monkeypatch.setattr(server.codex_client, "run_codex", adapter.launch)
    monkeypatch.setattr(server.codex_client, "cancel_codex", adapter.cancel)
    async with page.expect_response(lambda r: r.request.method == "PUT"
                                    and r.url.endswith(f"/api/conversations/{conv['id']}")
                                    and (r.request.post_data_json or {}).get("cc_model") == MODEL):
        if await page.locator("#cc-harness-inline").input_value() != "codex":
            await page.locator("#cc-harness-inline").select_option("codex")
        await page.locator("#cc-model-inline").select_option(MODEL)

    await page.click("#btn-settings")
    await page.locator("#btn-customize-cc-models").click()
    dialog = page.locator("#model-picker-editor")
    await dialog.wait_for(state="visible")
    await dialog.get_by_label("My sections").check()
    await dialog.get_by_role("button", name="Replace sections with the provider groups").click()
    # Pareto repeats provider models; starting from provider groups must leave
    # the Codex copy with Codex, not with the cross-provider showcase.
    codex_section = await page.evaluate("""value => {
        const row = document.querySelector(`.model-picker-row[data-value="${value}"]`);
        const section = row?.closest('.model-picker-section');
        return section?.querySelector('.model-picker-section-head input')?.value || '';
    }""", MODEL)
    assert "Codex" in codex_section
    codex_id = await page.evaluate("""value => document.querySelector(
        `.model-picker-row[data-value="${value}"]`).closest('.model-picker-section').dataset.sectionId""", MODEL)
    await dialog.locator(f'.model-picker-section[data-section-id="{codex_id}"] '
                         '.model-picker-section-head input').fill("My daily models")
    await dialog.locator(f'.model-picker-row[data-value="{MODEL}"] input[type=checkbox]').uncheck()
    assert "model-picker-pruned" in (await dialog.locator(
        f'.model-picker-row[data-value="{MODEL}"]').get_attribute("class"))
    async with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/api/model-picker")) as saved:
        await dialog.get_by_role("button", name="Save model picker").click()
    assert (await saved.value).status == 200
    await dialog.locator(".model-picker-status").filter(has_text="All changes saved").wait_for()

    stored = (await client.get("/api/model-picker")).json()
    assert stored["revision"] == 1 and stored["preferences"]["curated"] is True
    assert MODEL in stored["preferences"]["hidden"]
    assert any(s["title"] == "My daily models" for s in stored["preferences"]["sections"])

    # Every picker shows the curated view; the hidden current route stays
    # selected exactly instead of being mapped to a visible sibling.
    for select_id, harness_id in (("cc-model-inline", "cc-harness-inline"), ("cfg-cc-model", "cfg-cc-harness")):
        await page.wait_for_function(
            "id => [...document.getElementById(id).options].some(o => o.textContent === 'My daily models')",
            arg=harness_id)
        buckets = await page.evaluate("id => _cascadeBucketsBySlot.get(id) || []", select_id)
        visible = [b for b in buckets if not b["id"].startswith("fallback:")]
        assert all(MODEL not in [e["value"] for e in b["models"]] for b in visible)
        hidden_bucket = next(b for b in buckets if b["id"] == "fallback:hidden")
        assert hidden_bucket["label"] == "Current selection (hidden)"
        assert [e["value"] for e in hidden_bucket["models"]] == [MODEL]
        assert await page.eval_on_selector(f"#{harness_id}", "s => s.selectedOptions[0].textContent") == "Current selection (hidden)"
        assert await page.eval_on_selector(f"#{select_id}", "s => s.value") == MODEL

    await dialog.get_by_role("button", name="Close model picker editor").click()
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")
    await page.wait_for_function("[...document.querySelectorAll('#cc-harness-inline option')]"
                                 ".some(o => o.textContent === 'My daily models')")
    assert await page.eval_on_selector("#cc-model-inline", "s => s.value") == MODEL

    await page.locator("#user-input").fill("Use the model I picked even though it is hidden")
    await page.locator("#btn-send").click()
    await _eventually(lambda: len(adapter.calls) == 1)
    assert adapter.calls[0]["model"] == MODEL
    await page.wait_for_function("!State.isStreaming && State.messages.some(m => m.content.includes('Picker fixture reply'))")


async def test_custom_picker_hides_and_restores_a_whole_section(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await page.click("#btn-settings")
    await page.locator("#btn-customize-cc-models").click()
    dialog = page.locator("#model-picker-editor")
    await dialog.wait_for(state="visible")
    await dialog.get_by_label("My sections").check()
    await dialog.get_by_role("button", name="Replace sections with the provider groups").click()

    section_id = await page.evaluate("() => _modelPickerEditor.draft.sections[0].id")
    values = await page.evaluate(
        "id => _modelPickerEditor.draft.sections.find(s => s.id === id).models", section_id)
    section = dialog.locator(f'.model-picker-section[data-section-id="{section_id}"]')
    rows = section.locator(".model-picker-row")
    hide = section.locator('button[data-picker-action="hide-section"]')
    assert await hide.inner_text() == "Hide all"

    await hide.click()
    hidden = set(await page.evaluate("() => _modelPickerEditor.draft.hidden"))
    assert set(values) <= hidden
    assert await rows.count() == await section.locator(".model-picker-row.model-picker-pruned").count()
    assert await hide.inner_text() == "Show all"

    await hide.click()
    hidden = set(await page.evaluate("() => _modelPickerEditor.draft.hidden"))
    assert not (set(values) & hidden)
    assert await hide.inner_text() == "Hide all"

    async with page.expect_response(lambda r: r.request.method == "PUT"
                                    and r.url.endswith("/api/model-picker")) as saved:
        await dialog.get_by_role("button", name="Save model picker").click()
    assert (await saved.value).status == 200
    assert (await client.get("/api/model-picker")).json()["preferences"]["hidden"] == []


async def test_custom_picker_default_effort_rides_with_the_entry(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await page.click("#btn-settings")
    await page.locator("#btn-customize-cc-models").click()
    dialog = page.locator("#model-picker-editor")
    await dialog.wait_for(state="visible")
    await dialog.get_by_label("My sections").check()
    await dialog.get_by_role("button", name="Replace sections with the provider groups").click()
    row = dialog.locator(f'.model-picker-row[data-value="{MODEL}"]').first
    await row.locator("select.model-picker-effort").select_option("high")

    async with page.expect_response(lambda r: r.request.method == "PUT"
                                    and r.url.endswith("/api/model-picker")) as saved:
        await dialog.get_by_role("button", name="Save model picker").click()
    assert (await saved.value).status == 200
    await dialog.locator(".model-picker-status").filter(has_text="All changes saved").wait_for()

    stored = (await client.get("/api/model-picker")).json()
    assert stored["preferences"]["efforts"] == {MODEL: "high"}
    assert any(m["value"] == MODEL and m.get("effort") == "high"
               for group in stored["groups"] for m in group["models"])
    # Every picker option carries the default, so choosing it preselects high.
    await page.wait_for_function(
        """model => (_cascadeBucketsBySlot.get('cc-model-inline') || [])
            .some(b => !b.isShowcase && b.models.some(e => e.value === model && e.model?.effort === 'high'))""",
        arg=MODEL)
    assert await page.evaluate("""model => {
        selectCascadeModel('cc-model-inline', model);
        return document.querySelector('#cc-model-inline').selectedOptions[0]?.dataset.effort || '';
    }""", MODEL) == 'high'


async def test_custom_picker_label_and_note_rename_the_entry(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await page.click("#btn-settings")
    await page.locator("#btn-customize-cc-models").click()
    dialog = page.locator("#model-picker-editor")
    await dialog.wait_for(state="visible")
    await dialog.get_by_label("My sections").check()
    await dialog.get_by_role("button", name="Replace sections with the provider groups").click()
    entry = dialog.locator(f'.model-picker-entry:has(.model-picker-row[data-value="{MODEL}"])')
    assert await entry.count() == 1
    row = entry.locator(".model-picker-row")
    catalog_label = await row.locator(".model-picker-name").text_content()
    await row.get_by_role("button", name=f"Display name and note for {catalog_label}").click()
    label_input = entry.locator("input.model-picker-label")
    await label_input.wait_for(state="visible")
    await label_input.fill("AA 62 · Sol")
    await entry.locator("input.model-picker-note").fill("ties Haiku 5.5")
    # Typing edits the draft in place: the focused input is never detached.
    assert await label_input.evaluate("el => el.isConnected")
    assert await page.evaluate("_modelPickerEditor.draft.labels") == {MODEL: "AA 62 · Sol"}
    assert await page.evaluate("_modelPickerEditor.draft.notes") == {MODEL: "ties Haiku 5.5"}
    assert await row.locator(".model-picker-name").text_content() == "AA 62 · Sol"

    async with page.expect_response(lambda r: r.request.method == "PUT"
                                    and r.url.endswith("/api/model-picker")) as saved:
        await dialog.get_by_role("button", name="Save model picker").click()
    assert (await saved.value).status == 200
    await dialog.locator(".model-picker-status").filter(has_text="All changes saved").wait_for()

    stored = (await client.get("/api/model-picker")).json()
    assert stored["preferences"]["labels"] == {MODEL: "AA 62 · Sol"}
    assert stored["preferences"]["notes"] == {MODEL: "ties Haiku 5.5"}
    projected = next(m for g in stored["groups"] for m in g["models"] if m["value"] == MODEL)
    assert projected["label"] == "AA 62 · Sol" and projected["catalog_label"] == catalog_label
    # Every picker shows the custom name, with the note after it.
    await page.wait_for_function(
        """model => (_cascadeBucketsBySlot.get('cc-model-inline') || [])
            .some(b => !b.isShowcase && b.models.some(e => e.value === model && e.model?.label === 'AA 62 · Sol'))""",
        arg=MODEL)
    assert await page.evaluate("""model => {
        selectCascadeModel('cc-model-inline', model);
        return document.querySelector('#cc-model-inline').selectedOptions[0]?.textContent || '';
    }""", MODEL) == 'AA 62 · Sol — ties Haiku 5.5'


async def test_stale_editor_keeps_its_draft_on_conflict(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await page.click("#btn-settings")
    await page.locator("#btn-customize-cc-models").click()
    dialog = page.locator("#model-picker-editor")
    await dialog.wait_for(state="visible")
    first = await page.evaluate("_modelPickerEditor.view.catalog[0].models[0].value")
    # A selector can appear in two provider groups (e.g. Pareto); hiding is per
    # selector, so every row for it toggles together.
    await dialog.locator(f'.model-picker-row[data-value="{first}"] input[type=checkbox]').first.uncheck()
    assert not await dialog.locator(f'.model-picker-row[data-value="{first}"] input:checked').count()

    # Another tab or device saves first.
    other = await client.put("/api/model-picker", json={"revision": 0, "preferences": {"hidden": ["elsewhere"]}})
    assert other.status_code == 200

    await dialog.get_by_role("button", name="Save model picker").click()
    await dialog.locator(".model-picker-status").filter(has_text="Changed in another editor").wait_for()
    assert await page.evaluate("_modelPickerEditor.draft.hidden") == [first]
    assert (await client.get("/api/model-picker")).json()["preferences"]["hidden"] == ["elsewhere"]

    await dialog.get_by_role("button", name="Save model picker").click()  # "Save mine anyway"
    await dialog.locator(".model-picker-status").filter(has_text="All changes saved").wait_for()
    assert (await client.get("/api/model-picker")).json()["preferences"]["hidden"] == [first]


async def test_reordering_skips_dormant_references(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    catalog = (await client.get("/api/model-picker")).json()["catalog"]
    values = list(dict.fromkeys(m["value"] for g in catalog for m in g["models"]))
    a, b = values[0], values[1]
    saved = await client.put("/api/model-picker", json={"revision": 0, "preferences": {
        "curated": True, "sections": [{"id": "mine", "title": "Mine", "models": [a, "retired-model", b]}]}})
    assert saved.status_code == 200
    await page.click("#btn-settings")
    await page.locator("#btn-customize-cc-models").click()
    dialog = page.locator("#model-picker-editor")
    await dialog.wait_for(state="visible")
    rows = dialog.locator(".model-picker-section").first.locator(".model-picker-row")
    assert await rows.evaluate_all("rows => rows.map(r => r.dataset.value)") == [a, b]
    await rows.first.locator("button[aria-label^='Move'][aria-label$='down']").click()
    assert await rows.evaluate_all("rows => rows.map(r => r.dataset.value)") == [b, a]
    # The dormant reference stays in the record, untouched and still dormant.
    assert await page.evaluate("_modelPickerEditor.draft.sections[0].models") == [b, "retired-model", a]
    await dialog.get_by_role("button", name="Save model picker").dblclick()
    await dialog.locator(".model-picker-status").filter(has_text="All changes saved").wait_for()
    stored = (await client.get("/api/model-picker")).json()
    # A double click saves once; it does not race itself into a conflict.
    assert stored["revision"] == 2
    assert stored["preferences"]["sections"][0]["models"] == [b, "retired-model", a]
    assert await dialog.locator(".model-picker-dormant").count() == 1


@pytest.mark.parametrize("refresh_from", ["settings", "editor"])
async def test_settings_refresh_reports_saved_list_and_keeps_curation(lifecycle_browser, monkeypatch, refresh_from):
    page, conv, client, workspace = lifecycle_browser
    from exo.runtime import model_discovery

    monkeypatch.setattr(server, "_model_catalog", model_discovery.ModelCatalog([
        {"group": "ChatGPT Codex (codex)", "models": [{"value": MODEL, "label": "Selected"}]}]))
    monkeypatch.setattr(model_discovery, "read_oauth_token", lambda: None)
    monkeypatch.setattr(server.gemini_client, "discover_agy_models", lambda: [])
    monkeypatch.setattr(model_discovery, "load_local_gemini_models", lambda: [])

    async def unavailable(force=False):
        return []

    monkeypatch.setattr(server.codex_client, "discover_codex_models", unavailable)
    monkeypatch.setattr(model_discovery, "load_local_codex_models", lambda: [
        {"value": MODEL, "label": "Saved model"}, {"value": "codex-saved-extra", "label": "Saved extra"}])
    preference = {"hidden": ["codex-saved-extra"]}
    assert (await client.put("/api/model-picker", json={"revision": 0, "preferences": preference})).status_code == 200
    before = (await client.get("/api/model-picker")).json()
    await page.click("#btn-settings")
    if refresh_from == "editor":
        await page.locator("#btn-customize-cc-models").click()
        await page.locator("#model-picker-editor").wait_for(state="visible")
    async with page.expect_response(lambda r: "/api/cc-models/refresh" in r.url) as refreshed:
        if refresh_from == "editor":
            await page.get_by_role("button", name="Rediscover provider models, then reload this list").click()
        else:
            await page.locator("#btn-refresh-cc-models").click()
    assert (await refreshed.value).status == 200
    await page.wait_for_function("document.getElementById('btn-refresh-cc-models').disabled === false")
    if refresh_from == "editor":
        await page.get_by_role("button", name="Close model picker editor").click()
    await page.evaluate("closeModal('modal-settings')")
    await page.locator("#notif-bell").click()
    await page.get_by_text("Used saved list for Codex (live check failed)", exact=False).wait_for(state="visible")
    after = (await client.get("/api/model-picker")).json()
    assert after["preferences"] == before["preferences"] and after["revision"] == before["revision"]
    assert all(m["value"] != "codex-saved-extra" for g in after["groups"] for m in g["models"])
    assert any(m["value"] == "codex-saved-extra" for g in after["catalog"] for m in g["models"])
