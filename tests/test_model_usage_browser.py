"""Quota markers on the real model pickers. Disposable server, no providers.

The 5-hour and weekly caps are temporary, so they annotate a picker row and
never remove it: curation (Settings -> Customize...) stays the only hiding path.
"""
import asyncio

import pytest
import uvicorn

playwright = pytest.importorskip("playwright.async_api")

from tests.test_fullstack_queue_isolation import _eventually, _free_port

CATALOG = [
    {"group": "Fixture", "models": [
        # Codex first, so the default selection is a model with quota left.
        {"value": "codex-gpt-6.1-sol", "label": "GPT 6.1 Sol (Medium)",
         "harness": "codex", "backend": "openai", "mode": "codex"},
        {"value": "claude-sonnet-5-5[1m]", "label": "Claude Sonnet 5.5 (Medium)",
         "harness": "claude", "backend": "anthropic", "mode": "claude"},
        {"value": "gemini:gemini-4-argon-high", "label": "Gemini 4 Argon (High)",
         "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:gemini-3.8-flash-high", "label": "Gemini Flash 3.8 (High)",
         "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)",
         "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "goose:llama:Fixture.gguf", "label": "Fixture local",
         "harness": "goose", "backend": None, "mode": "goose"},
    ]},
]

# Claude's weekly window is spent, Argon is nearly spent, the proxied Claude
# pool behind Antigravity still has room: the split must stay per model.
USAGE = {
    "providers": [
        {"provider": "claude", "label": "Claude Code", "status": "ok", "observed_at": 1.0,
         "windows": [{"label": "Weekly", "used_percent": 100, "resets_at": None,
                      "window_minutes": 10080}]},
        {"provider": "codex", "label": "Codex", "status": "ok", "observed_at": 1.0,
         "windows": [{"label": "codex: Weekly", "used_percent": 61, "resets_at": None,
                      "window_minutes": 10080}]},
        {"provider": "antigravity", "label": "Antigravity", "status": "ok", "observed_at": 1.0,
         "windows": [
             {"label": "Gemini Models: Weekly", "pool": "google", "used_percent": 93.25,
              "resets_at": None, "window_minutes": 10080},
             {"label": "Gemini 4 Argon: Weekly", "pool": "provider:gemini-argon-wtu",
              "pool_label": "Gemini 4 Argon", "used_percent": 99.64, "resets_at": None,
              "window_minutes": 10080},
             {"label": "Claude and GPT models: Weekly", "pool": "third_party",
              "used_percent": 54.6, "resets_at": None, "window_minutes": 10080},
         ]},
    ],
    "poll_seconds": 300, "stale_seconds": 900,
    "warning_percent": 80, "critical_percent": 90,
}


async def test_dropdowns_mark_spent_quota_without_hiding_models(tmp_database, isolate_model_discovery):
    import server
    isolate_model_discovery()
    port = _free_port()
    fixture_server = uvicorn.Server(uvicorn.Config(
        server.app, host="127.0.0.1", port=port, log_level="warning",
        lifespan="off", ws="websockets-sansio"))
    task = asyncio.create_task(fixture_server.serve())
    await _eventually(lambda: fixture_server.started)
    try:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await (await browser.new_context()).new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("**/api/local/all-models", lambda r: r.fulfill(json={"models": []}))
            await page.route("**/api/health", lambda r: r.fulfill(json={"status": "mock"}))
            await page.route("**/api/model-picker", lambda r: r.fulfill(json={
                "revision": 1, "catalog": CATALOG, "groups": CATALOG,
                "preferences": {"schema_version": 1, "curated": False, "sections": [],
                                "hidden": [], "efforts": {}, "labels": {}, "notes": {}},
                "unassigned": [], "dormant": []}))
            await page.route("**/api/provider-usage", lambda r: r.fulfill(json=USAGE))
            await page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
            await page.wait_for_function("!document.body.classList.contains('app-booting')")
            await page.evaluate("() => populateCCModelDropdowns()")
            await page.wait_for_function(
                "[...document.querySelectorAll('#cc-model option')].some(o => o.dataset.usage)",
                timeout=30000)

            rows = await page.evaluate("""() => Object.fromEntries(
                [...document.getElementById('cc-model').options]
                    .map(o => [o.value, {text: o.textContent, usage: o.dataset.usage || '',
                                         disabled: o.disabled,
                                         grey: o.style.getPropertyValue('color'),
                                         priority: o.style.getPropertyPriority('color'),
                                         computed: getComputedStyle(o).color}]))""")
            # Spent weekly cap: greyed out inline, label unchanged, still in the list.
            assert rows["claude-sonnet-5-5[1m]"]["usage"] == "full"
            assert rows["claude-sonnet-5-5[1m]"]["disabled"] is True
            assert rows["claude-sonnet-5-5[1m]"]["text"] == "Claude Sonnet 5.5 (Medium)"
            assert rows["claude-sonnet-5-5[1m]"]["grey"] == "var(--text-muted)"
            assert rows["claude-sonnet-5-5[1m]"]["priority"] == "important"
            # Room left: untouched.
            assert rows["codex-gpt-6.1-sol"]["usage"] == ""
            assert rows["codex-gpt-6.1-sol"]["grey"] == ""
            assert rows["goose:llama:Fixture.gguf"]["usage"] == ""
            # A few tenths of a percent left cannot serve a turn: spent, not "nearly".
            assert rows["gemini:gemini-4-argon-high"]["usage"] == "full"
            assert rows["gemini:gemini-4-argon-high"]["disabled"] is True
            assert rows["gemini:gemini-4-argon-high"]["text"] == "Gemini 4 Argon (High)"
            assert rows["gemini:gemini-4-argon-high"]["grey"] == "var(--text-muted)"
            # Nearly spent: no label and no grey, still selectable.
            assert rows["gemini:gemini-3.8-flash-high"]["usage"] == ""
            assert rows["gemini:gemini-3.8-flash-high"]["disabled"] is False
            assert rows["gemini:gemini-3.8-flash-high"]["text"] == "Gemini Flash 3.8 (High)"
            assert rows["gemini:gemini-3.8-flash-high"]["grey"] == ""
            # The proxied Claude pool behind Antigravity is a different meter.
            assert rows["gemini:claude-opus-5-5-high"]["usage"] == ""
            # The grey must be visible: a spent row computes differently from a room-left row.
            assert rows["claude-sonnet-5-5[1m]"]["computed"] != rows["codex-gpt-6.1-sol"]["computed"]

            # A saved route that is out of quota must stay reachable.
            await page.evaluate("() => populateCCModelDropdowns('claude-sonnet-5-5[1m]')")
            await page.wait_for_function(
                "() => { const o = document.getElementById('cc-model').options[0]; return true; }")
            selected = await page.evaluate(
                "() => { const s = document.getElementById('cc-model');"
                " return {value: s.value, disabled: s.selectedOptions[0].disabled}; }")
            assert selected == {"value": "claude-sonnet-5-5[1m]", "disabled": False}
            assert not errors, errors
            await browser.close()
    finally:
        # This is only the random-port fixture object, never either Loom host.
        fixture_server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


BENCH_CATALOG = [
    {"group": "Fixture", "models": [
        # Deliberately anti-sorted: the frontier order must reorder these.
        {"value": "codex-gpt-6.1-terra", "label": "GPT-6.1 Terra", "harness": "codex",
         "backend": "openai", "mode": "codex", "effort": "max"},
        {"value": "codex-gpt-6.1-sol", "label": "GPT-6.1 Sol", "harness": "codex",
         "backend": "openai", "mode": "codex", "effort": "max"},
        {"value": "goose:llama:Local.gguf", "label": "Local (unscored)", "harness": "goose",
         "backend": None, "mode": "goose"},
    ]},
]

BENCH_ROWS = {
    "available": True, "index_version": "v5.0", "cost_basis": "openrouter_actual",
    "rows": [
        {"id": "gpt-6.1-terra-max", "name": "GPT-6.1 Terra (max)", "aa": 51, "cost": 1.343,
         "status": "frontier", "base": "gpt-6.1-terra", "effort": "max", "variant": "standard"},
        {"id": "gpt-6.1-sol-max", "name": "GPT-6.1 Sol (max)", "aa": 55, "cost": 2.864,
         "status": "frontier", "base": "gpt-6.1-sol", "effort": "max", "variant": "standard"},
        {"id": "gpt-6.1-sol-low", "name": "GPT-6.1 Sol (low)", "aa": 35, "cost": 2.864,
         "status": "dominated", "base": "gpt-6.1-sol", "effort": "low", "variant": "standard"},
    ],
}


async def test_benchmark_order_sorts_by_score_and_marks_the_frontier(tmp_database, isolate_model_discovery):
    import server
    isolate_model_discovery()
    port = _free_port()
    fixture_server = uvicorn.Server(uvicorn.Config(
        server.app, host="127.0.0.1", port=port, log_level="warning",
        lifespan="off", ws="websockets-sansio"))
    task = asyncio.create_task(fixture_server.serve())
    await _eventually(lambda: fixture_server.started)
    try:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("**/api/local/all-models", lambda r: r.fulfill(json={"models": []}))
            await page.route("**/api/health", lambda r: r.fulfill(json={"status": "mock"}))
            picker = {
                "revision": 1, "catalog": BENCH_CATALOG, "groups": BENCH_CATALOG,
                "preferences": {"schema_version": 1, "curated": False, "sections": [],
                                "hidden": [], "efforts": {}, "labels": {}, "notes": {},
                                "order": "benchmark", "benchmark_providers": True},
                "unassigned": [], "dormant": []}
            async def picker_route(route):
                if route.request.method == 'PUT':
                    picker['preferences'] = route.request.post_data_json['preferences']
                    picker['revision'] += 1
                await route.fulfill(json=picker)
            await page.route("**/api/model-picker", picker_route)
            await page.route("**/api/provider-usage", lambda r: r.fulfill(json={
                "providers": [], "poll_seconds": 300, "stale_seconds": 900,
                "warning_percent": 80, "critical_percent": 90}))
            await page.route("**/api/model-benchmarks", lambda r: r.fulfill(json=BENCH_ROWS))
            await page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
            await page.wait_for_function("!document.body.classList.contains('app-booting')")
            await page.evaluate("() => populateCCModelDropdowns()")
            await page.wait_for_function(
                "() => [...document.querySelectorAll('#cc-model option')]"
                ".some(o => (o.textContent || '').includes('\\u2605'))", timeout=30000)

            rows = await page.evaluate("""() => [...document.getElementById('cc-model').options]
                .map(o => ({value: o.value, text: o.textContent,
                            bench: o.dataset.benchmark || ''}))""")
            order = [row["value"] for row in rows]
            assert order[0] == "codex-gpt-6.1-sol", order
            assert order[1] == "codex-gpt-6.1-terra", order
            assert order[2] == "codex-gpt-6.1-sol", order
            # A dedicated benchmark harness precedes the unchanged regular fixture bucket.
            buckets = await page.evaluate(
                "() => (_cascadeBucketsBySlot.get('cc-model') || []).map(b => ({id: b.id, label: b.label, values: b.models.map(m => m.value)}))")
            assert buckets[0]['label'] == '★ Benchmark'
            assert buckets[1]['values'] == ['codex-gpt-6.1-terra', 'codex-gpt-6.1-sol', 'goose:llama:Local.gguf']
            assert rows[0]["bench"] == "frontier"
            assert rows[0]['text'].startswith('★ GPT-6.1 Sol')
            assert "max · 55" in rows[0]["text"] and "$2.86/M" in rows[0]["text"]
            assert rows[1]['text'].startswith('★ GPT-6.1 Terra')
            assert "max · 51" in rows[1]["text"] and "$1.34/M" in rows[1]["text"]
            assert "low · 35" in rows[2]['text']

            # Settings loads the saved conversation into the pickers first.
            await page.click('#btn-settings')
            await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'", timeout=15000)
            await page.locator('#cfg-cc-harness').select_option(buckets[1]['id'])
            fixture_texts = await page.evaluate(
                "() => [...document.getElementById('cfg-cc-model').options].map(o => o.textContent)")
            assert fixture_texts[-1] == "Local (unscored)", fixture_texts
            await page.locator('#cfg-cc-harness').select_option('benchmark')
            # Selecting the lower-scoring preset really changes effort.
            low = page.locator('#cc-model option[data-effort="low"]')
            await page.locator('#cc-model').select_option(element=await low.element_handle(), force=True)
            assert await page.locator('#cc-effort').input_value() == 'low'
            await page.locator('#btn-customize-cc-models').click()
            provider_toggle = page.get_by_label('Show regular model list below benchmarks')
            await provider_toggle.uncheck()
            await page.get_by_role('button', name='Save model picker').click()
            await page.wait_for_function("![...document.querySelectorAll('#cc-harness option')].some(o => o.textContent === 'Fixture')")
            assert await page.locator('#cc-model').input_value() == 'codex-gpt-6.1-sol'
            assert await page.locator('#cc-effort').input_value() == 'low'
            assert await page.locator('#cc-model').evaluate("s => s.selectedOptions[0].dataset.effort") == 'low'
            await provider_toggle.check()
            await page.get_by_role('button', name='Save model picker').click()
            await page.wait_for_function("[...document.querySelectorAll('#cc-harness option')].some(o => o.textContent === 'Fixture')")
            assert await page.locator('#cc-model').input_value() == 'codex-gpt-6.1-sol'
            assert await page.locator('#cc-model').evaluate("s => s.selectedOptions[0].dataset.effort") == 'low'
            await provider_toggle.uncheck()
            await page.get_by_role('button', name='Save model picker').click()
            await page.wait_for_function("![...document.querySelectorAll('#cc-harness option')].some(o => o.textContent === 'Fixture')")
            await page.get_by_role('button', name='Close model picker editor').click()
            await page.evaluate("closeModal('modal-settings')")
            await page.reload(wait_until='domcontentloaded')
            await page.wait_for_function("!document.body.classList.contains('app-booting')")
            await page.wait_for_function("document.querySelector('#cc-harness option[value=\"benchmark\"]')")
            assert not await page.locator('#cc-harness option', has_text='Fixture').count()

            # An effort without a measurement remains selected without borrowing a score.
            await page.evaluate("""() => {
                selectCascadeModel('cc-model', 'codex-gpt-6.1-sol', {preferredHarness: 'benchmark'});
                document.getElementById('cc-effort').value = 'medium';
                _renderCCModelDropdowns();
            }""")
            assert await page.locator('#cc-model').input_value() == 'codex-gpt-6.1-sol'
            assert await page.locator('#cc-model').evaluate("s => s.selectedOptions[0].dataset.benchmark || ''") == ''
            assert await page.locator('#cc-effort').input_value() == 'medium'

            # The toggle leaves the custom order exactly as curated.
            # Settings panel is closed here; click through the DOM directly.
            await page.evaluate("() => document.getElementById('btn-picker-order').click()")
            await page.wait_for_function(
                "() => document.getElementById('btn-picker-order')?.textContent?.trim() === 'Order: custom'"
                " && [...document.querySelectorAll('#cc-model option')][0]?.value === 'codex-gpt-6.1-terra'",
                timeout=15000)
            custom = await page.evaluate(
                "() => [...document.getElementById('cc-model').options].map(o => o.value)")
            assert custom == ["codex-gpt-6.1-terra", "codex-gpt-6.1-sol", "goose:llama:Local.gguf"]
            label = await page.eval_on_selector("#btn-picker-order", "b => b.textContent")
            assert label.strip() == "Order: custom"
            # Provider-qualified Goose/OpenRouter selectors match the same
            # benchmark model, and a missing effort never borrows Max's score.
            matching = await page.evaluate('''() => {
                const key = _benchKey('gpt-6.1-sol');
                const rows = new Map([
                    [`${key}@low`, {aa: 40, effort: 'low'}],
                    [`${key}@max`, {aa: 55, effort: 'max'}]]);
                const index = {byId: new Map(), byEffort: rows,
                    byBase: new Map([[key, {aa: 55, effort: 'max'}]])};
                const model = {value: 'goose:openrouter:openai/gpt-6.1-sol'};
                return {low: _benchmarkFor(model, index, 'low')?.aa,
                    preset: _benchmarkFor({...model, effort: 'max'}, index, 'low')?.aa,
                    missing: _benchmarkFor(model, index, 'medium')};
            }''')
            assert matching == {'low': 40, 'preset': 55, 'missing': None}

            await page.unroute('**/api/model-benchmarks')
            await page.route('**/api/model-benchmarks', lambda r: r.fulfill(json={
                'available': False, 'rows': []}))
            await page.evaluate('''() => {
                _benchmarkCache = null; _benchmarkFetchedAt = 0;
                document.getElementById('btn-picker-order').click();
            }''')
            await page.wait_for_function("document.getElementById('btn-picker-order').textContent === 'Order: benchmark unavailable'")
            unavailable = await page.evaluate("[...document.getElementById('cc-model').options].map(o => o.value)")
            assert unavailable == custom
            assert not errors, errors
            await browser.close()
    finally:
        # This is only the random-port fixture object, never either Loom host.
        fixture_server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


async def test_pareto_option2_effort_stays_enabled_and_moves_selection(tmp_database, isolate_model_discovery):
    import server
    isolate_model_discovery()
    port = _free_port()
    fixture_server = uvicorn.Server(uvicorn.Config(
        server.app, host="127.0.0.1", port=port, log_level="warning",
        lifespan="off", ws="websockets-sansio"))
    task = asyncio.create_task(fixture_server.serve())
    await _eventually(lambda: fixture_server.started)
    pareto_catalog = [
        {"group": "Pareto", "models": [
            {"value": "claude-fable-5-2", "label": "Claude Fable 5.2 (Max in CC)",
             "effort": "max", "harness": "claude", "backend": "anthropic", "mode": "claude"},
            {"value": "gemini:gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (Extra High)",
             "effort": "xhigh", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        ]},
        {"group": "Anthropic", "models": [
            {"value": "claude-fable-5-2", "label": "Claude Fable 5.2",
             "harness": "claude", "backend": "anthropic", "mode": "claude"},
        ]},
    ]
    try:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("**/api/local/all-models", lambda r: r.fulfill(json={"models": []}))
            await page.route("**/api/health", lambda r: r.fulfill(json={"status": "mock"}))
            picker = {
                "revision": 1, "catalog": pareto_catalog, "groups": pareto_catalog,
                "preferences": {"schema_version": 1, "curated": False, "sections": [],
                                "hidden": [], "efforts": {}, "labels": {}, "notes": {},
                                "order": "custom", "benchmark_providers": True},
                "unassigned": [], "dormant": []}
            await page.route("**/api/model-picker", lambda r: r.fulfill(json=picker))
            await page.route("**/api/provider-usage", lambda r: r.fulfill(json={
                "providers": [], "poll_seconds": 300, "stale_seconds": 900,
                "warning_percent": 80, "critical_percent": 90}))
            await page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
            await page.wait_for_function("!document.body.classList.contains('app-booting')")
            await page.evaluate("() => populateCCModelDropdowns()")

            # ExoHome New Chat: picking Pareto Hydrogen (Extra High) keeps effort enabled and switches to Pareto Max.
            await page.evaluate("() => startCasualChat()")
            await page.wait_for_selector("#workspace-new-harness")
            await page.locator("#workspace-new-harness").select_option("pareto")
            ws_hydrogen = page.locator('#workspace-new-model option[value="gemini:gemini-4-hydrogen-xhigh"]')
            await page.locator("#workspace-new-model").select_option(element=await ws_hydrogen.element_handle(), force=True)
            assert not await page.locator("#workspace-new-effort").is_disabled()
            assert await page.locator("#workspace-new-effort").input_value() == "xhigh"
            await page.locator("#workspace-new-effort").select_option("max")
            assert await page.locator("#workspace-new-model").input_value() == "claude-fable-5-2"
            assert not await page.locator("#workspace-new-effort").is_disabled()
            # Lowering effort on Claude Fable 5.2 (Max in CC) moves off Pareto to the Claude Code harness.
            await page.locator("#workspace-new-effort").select_option("high")
            assert await page.locator("#workspace-new-harness").input_value() == "claude"

            # New Conversation modal: Hydrogen (Extra High) does not hide #cc-effort-group and switches on Max.
            await page.evaluate("() => openNewConvModal()")
            await page.wait_for_selector("#cc-harness")
            await page.locator("#cc-harness").select_option("pareto")
            nc_hydrogen = page.locator('#cc-model option[value="gemini:gemini-4-hydrogen-xhigh"]')
            await page.locator("#cc-model").select_option(element=await nc_hydrogen.element_handle(), force=True)
            assert await page.locator("#cc-effort-group").is_visible()
            assert await page.locator("#cc-effort").input_value() == "xhigh"
            await page.locator("#cc-effort").select_option("max")
            assert await page.locator("#cc-model").input_value() == "claude-fable-5-2"
            assert await page.locator("#cc-effort-group").is_visible()

            assert not errors, errors
            await browser.close()
    finally:
        # This is only the random-port fixture object, never either Loom host.
        fixture_server.should_exit = True
        await asyncio.wait_for(task, timeout=10)
