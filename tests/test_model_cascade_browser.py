"""Browser verification for the cascading [Harness] -> [Model] + [1M]/[Smart] picker."""
from __future__ import annotations

import pytest

from tests.test_lifecycle_handoff_browser import lifecycle_browser


CASCADE_CATALOG = [
    {"group": "Pareto", "models": [
        {"value": "claude-fable-5-2", "label": "Claude Fable 5.2 (Max in CC)",
         "effort": "max", "harness": "claude", "backend": "anthropic", "mode": "claude"},
        {"value": "gemini:gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (Extra High)",
         "effort": "xhigh", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
    ]},
    {"group": "Anthropic — Auto", "models": [
        {"value": "sonnet", "label": "Sonnet", "harness": "claude", "backend": "anthropic", "mode": "claude"},
        {"value": "sonnet[1m]", "label": "Sonnet 1M", "harness": "claude", "backend": "anthropic", "mode": "claude"},
        {"value": "opus", "label": "Opus", "harness": "claude", "backend": "anthropic", "mode": "claude"},
        {"value": "opus[1m]", "label": "Opus 1M", "harness": "claude", "backend": "anthropic", "mode": "claude"},
        {"value": "haiku", "label": "Haiku", "harness": "claude", "backend": "anthropic", "mode": "claude"},
    ]},
    {"group": "Anthropic — Pinned", "models": [
        {"value": "claude-fable-5-2", "label": "Claude Fable 5.2", "harness": "claude", "backend": "anthropic", "mode": "claude"},
    ]},
    {"group": "Antigravity (agy)", "models": [
        {"value": "gemini:gemini-4-hydrogen-low", "label": "Gemini 4 Hydrogen (Low)", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (XHigh)", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:claude-opus-5-5-high", "label": "ExoGoo · Claude Opus 5.5", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
        {"value": "gemini:orchestrator-fixed", "label": "Orchestrator (Fixed)", "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
    ]},
    {"group": "ChatGPT Codex (codex)", "models": [
        {"value": "codex-gpt-6.1-sol", "label": "Codex (GPT-6.1 Sol)", "harness": "codex", "backend": "openai", "mode": "codex"},
        {"value": "codex-gpt-6.1-terra", "label": "Codex (GPT-6.1 Terra)", "harness": "codex", "backend": "openai", "mode": "codex"},
    ]},
    {"group": "Goose ACP (goose)", "models": [
        {"value": "goose:openrouter:google/gemini-4-hydrogen", "label": "Goose OpenRouter Gemini 4 Hydrogen", "harness": "goose", "backend": "openrouter", "mode": "goose"},
    ]},
    {"group": "Goose ACP - Smart/Subagents (goose)", "models": [
        {"value": "goose:auto:openrouter:google/gemini-4-hydrogen", "label": "Goose Smart Gemini 4 Hydrogen", "harness": "goose", "backend": "openrouter", "mode": "goose"},
    ]},
    {"group": "OpenRouter", "models": [
        {"value": "openrouter:google/gemini-4-hydrogen", "label": "OpenRouter Gemini 4 Hydrogen", "harness": "openrouter", "backend": "openrouter", "mode": "openrouter"},
    ]},
]


async def _setup_cascade_routes(page, catalog=CASCADE_CATALOG, *, benchmarks=None, usage=None, order="custom"):
    picker = {
        "revision": 1,
        "catalog": catalog,
        "groups": catalog,
        "preferences": {
            "schema_version": 2,
            "curated": False,
            "sections": [],
            "hidden": [],
            "efforts": {},
            "labels": {},
            "notes": {},
            "order": order,
            "benchmark_providers": True,
        },
        "unassigned": [],
        "dormant": [],
    }
    async def picker_route(route):
        if route.request.method == "PUT":
            picker["preferences"] = route.request.post_data_json["preferences"]
            picker["revision"] += 1
        await route.fulfill(json=picker)
    await page.route("**/api/model-picker", picker_route)
    await page.route("**/api/local/all-models", lambda r: r.fulfill(json={"models": []}))
    await page.route("**/api/model-benchmarks", lambda r: r.fulfill(
        json=benchmarks or {"available": False, "disabled": True, "rows": []}))
    await page.route("**/api/provider-usage", lambda r: r.fulfill(
        json=usage or {"providers": [], "poll_seconds": 300, "stale_seconds": 900,
                       "warning_percent": 80, "critical_percent": 90}))


async def test_cascading_picker_collapse_pills_and_carryover_across_all_slots(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await _setup_cascade_routes(page)
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")

    # 1. Antigravity: 4 Hydrogen variants collapse to 1 row + Orchestrator = 3 rows.
    await page.select_option("#cc-harness-inline", "gemini")
    agy_opts = await page.evaluate(
        "[...document.getElementById('cc-model-inline').options].map(o => ({v: o.value, t: o.textContent}))")
    assert len(agy_opts) == 3, agy_opts
    assert agy_opts[0]["t"] == "Gemini 4 Hydrogen"
    assert not await page.locator("#cc-effort-inline").is_disabled()
    await page.select_option("#cc-effort-inline", "medium")
    await page.wait_for_function("document.getElementById('cc-model-inline').value === 'gemini:gemini-4-hydrogen-medium'")
    assert await page.locator("#cc-1m-inline").is_hidden()
    assert await page.locator("#cc-smart-inline").is_hidden()

    # Cross-harness carry-over: Antigravity Gemini 4 Hydrogen -> Goose -> OpenRouter.
    await page.select_option("#cc-harness-inline", "goose")
    await page.wait_for_function(
        "document.getElementById('cc-model-inline').value === 'goose:openrouter:google/gemini-4-hydrogen'")
    assert await page.locator("#cc-smart-inline").is_visible()
    assert await page.locator("#cc-1m-inline").is_hidden()
    await page.click("#cc-smart-inline")
    await page.wait_for_function(
        "document.getElementById('cc-model-inline').value === 'goose:auto:openrouter:google/gemini-4-hydrogen'")
    assert await page.locator("#cc-smart-inline").get_attribute("aria-pressed") == "true"

    await page.select_option("#cc-harness-inline", "openrouter")
    await page.wait_for_function(
        "document.getElementById('cc-model-inline').value === 'openrouter:google/gemini-4-hydrogen'")
    assert await page.locator("#cc-smart-inline").is_hidden()

    # 2. Anthropic: [1m] twins collapse + contextual 1M pill + sibling sync + hidden when absent.
    await page.select_option("#cc-harness-inline", "claude")
    claude_opts = await page.evaluate(
        "[...document.getElementById('cc-model-inline').options].map(o => ({v: o.value, t: o.textContent}))")
    assert len(claude_opts) == 4, claude_opts  # Sonnet, Opus, Haiku, Fable 5.2 (no duplicated [1m] rows)
    await page.select_option("#cc-model-inline", "sonnet")
    assert await page.locator("#cc-1m-inline").is_visible()
    await page.click("#cc-1m-inline")
    await page.wait_for_function("document.getElementById('cc-model-inline').value === 'sonnet[1m]'")
    assert await page.locator("#cc-1m-inline").get_attribute("aria-pressed") == "true"
    # Switching to Opus keeps 1M mode active because sibling options synced on toggle.
    await page.select_option("#cc-model-inline", "opus[1m]")
    await page.wait_for_function("document.getElementById('cc-model-inline').value === 'opus[1m]'")
    assert await page.locator("#cc-1m-inline").get_attribute("aria-pressed") == "true"
    # Switching to Haiku hides the 1M pill.
    await page.select_option("#cc-model-inline", "haiku")
    assert await page.locator("#cc-1m-inline").is_hidden()

    # Switching Opus -> Antigravity lands on ExoGoo · Claude Opus 5.5 via family carry-over.
    await page.select_option("#cc-model-inline", "opus[1m]")
    await page.select_option("#cc-harness-inline", "gemini")
    await page.wait_for_function("document.getElementById('cc-model-inline').value === 'gemini:claude-opus-5-5-medium' || document.getElementById('cc-model-inline').value === 'gemini:claude-opus-5-5-high'")

    # Fixed non-variant Gemini model hides effort.
    await page.select_option("#cc-model-inline", "gemini:orchestrator-fixed")
    assert await page.locator("#cc-effort-inline").is_hidden()

    # Last-used per-harness memory when switching across disjoint harnesses.
    await page.select_option("#cc-harness-inline", "codex")
    await page.select_option("#cc-model-inline", "codex-gpt-6.1-terra")
    await page.select_option("#cc-harness-inline", "claude")
    await page.select_option("#cc-model-inline", "haiku")
    await page.select_option("#cc-harness-inline", "codex")
    await page.wait_for_function("document.getElementById('cc-model-inline').value === 'codex-gpt-6.1-terra'")

    # 3. Verify the other 3 slots: Settings (#cfg-cc-*), New Conversation (#cc-*), ExoHome New Chat (#workspace-new-*).
    await page.click("#btn-settings")
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.select_option("#cfg-cc-harness", "claude")
    await page.select_option("#cfg-cc-model", label="Sonnet")
    if await page.locator("#cfg-cc-1m").get_attribute("aria-pressed") == "true":
        await page.click("#cfg-cc-1m")
    assert await page.locator("#cfg-cc-model").input_value() == "sonnet"
    await page.click("#cfg-cc-1m")
    assert await page.locator("#cfg-cc-model").input_value() == "sonnet[1m]"
    await page.click("#cfg-cc-1m")
    assert await page.locator("#cfg-cc-model").input_value() == "sonnet"
    await page.evaluate("closeModal('modal-settings')")

    await page.evaluate("openNewConvModal()")
    await page.wait_for_selector("#cc-harness")
    await page.select_option("#cc-harness", "goose")
    assert await page.locator("#cc-smart").is_visible()
    if await page.locator("#cc-smart").get_attribute("aria-pressed") == "true":
        await page.click("#cc-smart")
    assert await page.locator("#cc-model").input_value() == "goose:openrouter:google/gemini-4-hydrogen"
    await page.click("#cc-smart")
    assert await page.locator("#cc-model").input_value() == "goose:auto:openrouter:google/gemini-4-hydrogen"
    await page.evaluate("closeModal('modal-new-conv')")

    await page.evaluate("startCasualChat()")
    await page.wait_for_selector("#workspace-new-harness")
    await page.select_option("#workspace-new-harness", "gemini")
    assert len(await page.evaluate("[...document.getElementById('workspace-new-model').options]")) == 3
    await page.select_option("#workspace-new-model", label="Gemini 4 Hydrogen")
    await page.select_option("#workspace-new-effort", "xhigh")
    assert await page.locator("#workspace-new-model").input_value() == "gemini:gemini-4-hydrogen-xhigh"


async def test_quota_spent_skipped_on_harness_switch_and_pareto_disabled_state(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    # Catalog without Pareto + disabled benchmark payload simulates extension toggled off.
    no_pareto_catalog = [g for g in CASCADE_CATALOG if g["group"] != "Pareto"]
    usage = {
        "providers": [
            {"provider": "antigravity", "label": "Antigravity", "status": "ok", "observed_at": 1.0,
             "windows": [
                 {"label": "Gemini Models: Weekly", "pool": "google", "used_percent": 100,
                  "resets_at": None, "window_minutes": 10080},
                 {"label": "Claude and GPT models: Weekly", "pool": "third_party", "used_percent": 20,
                  "resets_at": None, "window_minutes": 10080},
             ]},
        ],
        "poll_seconds": 300, "stale_seconds": 900,
        "warning_percent": 80, "critical_percent": 90,
    }
    await _setup_cascade_routes(
        page,
        catalog=no_pareto_catalog,
        benchmarks={"available": False, "disabled": True, "rows": []},
        usage=usage,
    )
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")

    harness_values = await page.evaluate("[...document.getElementById('cc-harness-inline').options].map(o => o.value)")
    assert "pareto" not in harness_values

    # Switching from Codex (no matching logical model in Antigravity) skips spent google pool and picks third_party pool.
    await page.wait_for_function("() => !!_providerUsageCache")
    await page.select_option("#cc-harness-inline", "gemini")
    await page.wait_for_function("document.getElementById('cc-model-inline').value === 'gemini:claude-opus-5-5-high'")

    await page.click("#btn-settings")
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.click("#btn-picker-order")
    await page.wait_for_function("document.getElementById('btn-picker-order').textContent.includes('Pareto off')")


@pytest.mark.parametrize("lifecycle_browser", [{"mobile": True}], indirect=True)
async def test_cascading_picker_mobile_geometry_no_overflow(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    await _setup_cascade_routes(page)
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")

    await page.select_option("#cc-harness-inline", "claude")
    await page.select_option("#cc-model-inline", "opus")
    assert await page.locator("#cc-1m-inline").is_visible()
    assert await page.locator("#cc-effort-inline").is_visible()

    for width, height in [(320, 740), (390, 844)]:
        await page.set_viewport_size({"width": width, "height": height})
        await page.wait_for_timeout(150)
        await page.evaluate("syncWorkspaceLayout()")
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        boxes = await page.evaluate("""() => {
            const ids = ['cc-harness-inline', 'cc-model-inline', 'cc-1m-inline', 'cc-effort-inline'];
            return Object.fromEntries(ids.map(id => {
                const el = document.getElementById(id);
                const r = el.getBoundingClientRect();
                return [id, {x: r.x, y: r.y, width: r.width, height: r.height}];
            }));
        }""")
        for cid, box in boxes.items():
            assert box["width"] > 0 and box["height"] == 36, (width, cid, box)
            assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1, (width, cid, box)
        # All 4 inline model controls share Row 1 at the same vertical baseline.
        ys = [boxes[cid]["y"] for cid in boxes]
        assert max(ys) - min(ys) < 4, (width, boxes)


async def test_benchmark_model_allows_switching_to_harness_and_picking_model(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    benchmarks = {
        "available": True,
        "rows": [
            {"id": "claude-fable-5-2", "base": "claude-fable-5-2", "effort": "max",
             "aa": 62, "cost": 8.0, "status": "frontier"},
            {"id": "opus", "base": "opus", "effort": "high",
             "aa": 58, "cost": 5.0, "status": "frontier"},
            {"id": "sonnet", "base": "sonnet", "effort": "high",
             "aa": 52, "cost": 3.0, "status": "frontier"},
            {"id": "codex-gpt-6.1-sol", "base": "gpt-6.1-sol", "effort": "max",
             "aa": 55, "cost": 2.86, "status": "frontier"},
            {"id": "gemini:gemini-4-hydrogen-xhigh", "base": "gemini-4-hydrogen", "effort": "xhigh",
             "aa": 54, "cost": 2.2, "status": "frontier"},
        ],
    }
    await client.put(f"/api/conversations/{conv['id']}", json={"cc_model": "opus", "cc_effort": "high"})
    await _setup_cascade_routes(page, benchmarks=benchmarks, order="benchmark")
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function(
        "State.ws?.readyState === WebSocket.OPEN && !State._restoringView"
        " && document.getElementById('cc-harness-inline')?.value === 'benchmark'")

    # Switch from Benchmark to Claude Code (carried-over model is also benchmarked)
    # and wait for the async updateInlineCCControls roundtrip to complete.
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
    ):
        await page.select_option("#cc-harness-inline", "claude")
    await page.wait_for_timeout(150)
    assert await page.locator("#cc-harness-inline").input_value() == "claude"

    # Now pick a different model under Claude Code and confirm it stays on Claude Code.
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
        and (r.request.post_data_json or {}).get("cc_model") == "haiku"
    ):
        await page.select_option("#cc-model-inline", "haiku")
    assert await page.locator("#cc-harness-inline").input_value() == "claude"
    assert await page.locator("#cc-model-inline").input_value() == "haiku"

    # Switch to Benchmark again, pick a benchmark model, then switch to Codex and pick Terra.
    await page.select_option("#cc-harness-inline", "benchmark")
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
    ):
        await page.select_option("#cc-harness-inline", "codex")
    assert await page.locator("#cc-harness-inline").input_value() == "codex"
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
        and (r.request.post_data_json or {}).get("cc_model") == "codex-gpt-6.1-terra"
    ):
        await page.select_option("#cc-model-inline", "codex-gpt-6.1-terra")
    assert await page.locator("#cc-harness-inline").input_value() == "codex"

    # Also verify Settings Save (directly, without refresh) + Refresh + Save preserve harness switches.
    await page.click("#btn-settings")
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.select_option("#cfg-cc-harness", "claude")
    await page.select_option("#cfg-cc-model", label="Opus")
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
    ):
        await page.click("#btn-save-settings")
    await page.wait_for_function("document.getElementById('modal-settings').classList.contains('hidden')")
    await page.wait_for_timeout(700)
    assert await page.locator("#cc-harness-inline").input_value() == "claude"
    assert await page.locator("#cc-model-inline").input_value() == "opus"

    await page.click("#btn-settings")
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.select_option("#cfg-cc-harness", "claude")
    await page.select_option("#cfg-cc-model", label="Sonnet")
    async with page.expect_response(lambda r: r.url.endswith("/api/cc-models/refresh?provider=all")):
        await page.route("**/api/cc-models/refresh?provider=all",
                         lambda r: r.fulfill(json={"refreshed": [], "outcomes": {}, "skipped": {}}))
        await page.click("#btn-refresh-cc-models")
    assert await page.locator("#cfg-cc-harness").input_value() == "claude"
    assert await page.locator("#cfg-cc-model").input_value() == "sonnet"
    await page.click("#btn-save-settings")
    await page.wait_for_function("document.getElementById('modal-settings').classList.contains('hidden')")
    assert await page.locator("#cc-harness-inline").input_value() == "claude"
    assert await page.locator("#cc-model-inline").input_value() == "sonnet"

    await page.evaluate("openNewConvModal()")
    await page.wait_for_selector("#cc-harness")
    await page.select_option("#cc-harness", "claude")
    await page.select_option("#cc-model", label="Haiku")
    assert await page.locator("#cc-harness").input_value() == "claude"
    await page.evaluate("closeModal('modal-new-conv')")

    await page.evaluate("startCasualChat()")
    await page.wait_for_selector("#workspace-new-harness")
    await page.select_option("#workspace-new-harness", "claude")
    await page.select_option("#workspace-new-model", label="Haiku")
    assert await page.locator("#workspace-new-harness").input_value() == "claude"
    assert await page.locator("#workspace-new-model").input_value() == "haiku"


async def test_switching_branches_resets_harness_and_matches_reload(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    from exo.core import database as db

    benchmarks = {
        "available": True,
        "rows": [
            {"id": "claude-fable-5-2", "base": "claude-fable-5-2", "effort": "max",
             "aa": 62, "cost": 8.0, "status": "frontier"},
            {"id": "opus", "base": "opus", "effort": "high",
             "aa": 58, "cost": 5.0, "status": "frontier"},
            {"id": "codex-gpt-6.1-sol", "base": "gpt-6.1-sol", "effort": "max",
             "aa": 55, "cost": 2.86, "status": "frontier"},
            {"id": "gemini:gemini-4-hydrogen-xhigh", "base": "gemini-4-hydrogen", "effort": "xhigh",
             "aa": 54, "cost": 2.2, "status": "frontier"},
        ],
    }

    u1 = await db.add_message(conv["id"], "user", "branch one prompt")
    a1 = await db.add_message(conv["id"], "assistant", "branch one reply", parent_id=u1["id"])
    await db.update_message_content(
        a1["id"], cc_session_id="sess-1", cc_session_mode="claude",
        cc_model_used="haiku", turn_lifecycle_state="completed")

    u2 = await db.add_message(conv["id"], "user", "branch two prompt")
    a2 = await db.add_message(conv["id"], "assistant", "branch two reply", parent_id=u2["id"])
    await db.update_message_content(
        a2["id"], cc_session_id="sess-2", cc_session_mode="claude",
        cc_model_used="opus", turn_lifecycle_state="completed")

    u3 = await db.add_message(conv["id"], "user", "branch three prompt")
    a3 = await db.add_message(conv["id"], "assistant", "branch three reply", parent_id=u3["id"])
    await db.update_message_content(
        a3["id"], cc_session_id="sess-3", cc_session_mode="gemini",
        cc_model_used="gemini:gemini-4-hydrogen-xhigh", turn_lifecycle_state="completed")

    u4 = await db.add_message(conv["id"], "user", "branch four prompt")
    a4 = await db.add_message(conv["id"], "assistant", "branch four reply", parent_id=u4["id"])
    await db.update_message_content(
        a4["id"], cc_session_id="sess-4", cc_session_mode="codex",
        cc_model_used="codex-gpt-6.1-terra", turn_lifecycle_state="completed")

    await client.put(f"/api/conversations/{conv['id']}", json={"cc_model": "haiku", "cc_effort": "max"})
    await _setup_cascade_routes(page, benchmarks=benchmarks, order="benchmark")
    base = page.url.split("?")[0]
    await page.goto(f"{base}?conversation={conv['id']}&view=chat&branch={a1['id']}",
                    wait_until="domcontentloaded")
    await page.wait_for_function(
        "State.ws?.readyState === WebSocket.OPEN && !State._restoringView"
        " && document.getElementById('cc-model-inline')?.value === 'haiku'")

    # Explicitly choose Claude Code -> Opus on Branch 1 (sets userHarness/userPicked).
    await page.select_option("#cc-harness-inline", "claude")
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
    ):
        await page.select_option("#cc-model-inline", "opus")
    assert await page.locator("#cc-harness-inline").input_value() == "claude"

    # Switch in-tab to Branch 3 (Antigravity Gemini 4 Hydrogen XHigh).
    await page.evaluate(f"switchToBranch({a3['id']}, {a3['id']}, {{ exact: true }})")
    await page.wait_for_function(
        "document.getElementById('cc-model-inline')?.value === 'gemini:gemini-4-hydrogen-xhigh'"
        " && (State.messages || []).some(m => m.id === " + str(a3['id']) + ")")
    await page.wait_for_timeout(150)
    b3_intab = {
        "harness": await page.locator("#cc-harness-inline").input_value(),
        "model": await page.locator("#cc-model-inline").input_value(),
        "effort": await page.locator("#cc-effort-inline").input_value(),
    }
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function(
        "State.ws?.readyState === WebSocket.OPEN && !State._restoringView"
        " && document.getElementById('cc-model-inline')?.value === 'gemini:gemini-4-hydrogen-xhigh'")
    b3_reload = {
        "harness": await page.locator("#cc-harness-inline").input_value(),
        "model": await page.locator("#cc-model-inline").input_value(),
        "effort": await page.locator("#cc-effort-inline").input_value(),
    }
    assert b3_intab == b3_reload, (b3_intab, b3_reload)

    # Switch in-tab from Branch 3 to Branch 2 (Opus). Must match a fresh reload of Branch 2.
    await page.select_option("#cc-harness-inline", "claude")
    async with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith(f"/api/conversations/{conv['id']}")
    ):
        await page.select_option("#cc-model-inline", "haiku")
    await page.evaluate(f"switchToBranch({a2['id']}, {a2['id']}, {{ exact: true }})")
    await page.wait_for_function(
        "document.getElementById('cc-model-inline')?.value === 'opus'"
        " && (State.messages || []).some(m => m.id === " + str(a2['id']) + ")")
    await page.wait_for_timeout(150)
    b2_intab = {
        "harness": await page.locator("#cc-harness-inline").input_value(),
        "model": await page.locator("#cc-model-inline").input_value(),
        "effort": await page.locator("#cc-effort-inline").input_value(),
    }
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function(
        "State.ws?.readyState === WebSocket.OPEN && !State._restoringView"
        " && document.getElementById('cc-model-inline')?.value === 'opus'")
    b2_reload = {
        "harness": await page.locator("#cc-harness-inline").input_value(),
        "model": await page.locator("#cc-model-inline").input_value(),
        "effort": await page.locator("#cc-effort-inline").input_value(),
    }
    assert b2_intab == b2_reload, (b2_intab, b2_reload)

    # Switch in-tab via sidebar branch click to Branch 4 (Codex Terra, not in Benchmark).
    branch4_btn = page.locator(f'.workspace-branch-button[data-leaf-id="{a4["id"]}"]')
    if await branch4_btn.count():
        await branch4_btn.click()
    else:
        await page.evaluate(f"switchToBranch({a4['id']}, {a4['id']}, {{ exact: true }})")
    await page.wait_for_function(
        "document.getElementById('cc-model-inline')?.value === 'codex-gpt-6.1-terra'"
        " && (State.messages || []).some(m => m.id === " + str(a4['id']) + ")")
    await page.wait_for_timeout(150)
    assert await page.locator("#cc-harness-inline").input_value() == "codex"
    assert await page.locator("#cc-model-inline").input_value() == "codex-gpt-6.1-terra"

    # Starting a new standalone thread clears Branch 4's turn model instead of lingering.
    await page.evaluate("startNewConversationThread()")
    await page.wait_for_function(
        "State.loomCursor?.leaf_message_id == null"
        " && (State.messages || []).length === 0"
        " && document.getElementById('cc-model-inline')?.value !== 'codex-gpt-6.1-terra'")
    assert await page.locator("#cc-model-inline").input_value() == "haiku"



