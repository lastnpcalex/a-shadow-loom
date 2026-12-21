"""Real Search Space DOM against an isolated Loom API; no model/network calls."""

import asyncio
import json

import pytest
import uvicorn
from playwright.async_api import expect

from exo.core import database as db
from search_space import SearchIndex, SearchOperator
from tests.test_fullstack_queue_isolation import _eventually, _free_port
from tests.test_search_history import FixtureEncoder


playwright = pytest.importorskip("playwright.async_api")


async def test_branch_finder_limits_results_to_requested_conversations(tmp_database):
    selected = await db.create_conversation('Selected tree', mode='codex')
    other = await db.create_conversation('Other tree', mode='codex')
    root = await db.add_message(selected['id'], 'user', 'Start here')
    leaf = await db.add_message(selected['id'], 'assistant', 'Recent navigation target', parent_id=root['id'])
    await db.add_branch_pin(selected['id'], root['id'], 'Saved checkpoint')
    hidden = await db.add_message(other['id'], 'assistant', 'Private navigation target')
    await db.add_branch_pin(other['id'], hidden['id'], 'Other pin')
    rows = await db.find_workspace_branches([selected['id']])
    assert [row['message_id'] for row in rows] == [root['id'], leaf['id']]
    assert [row['message_id'] for row in await db.find_workspace_branches([selected['id']], 'CHECKPOINT')] == [root['id']]
    assert await db.find_workspace_branches([]) == []
    assert await db.find_workspace_branches([selected['id']], '%') == []


async def test_search_space_classification_route_and_cited_result(
    tmp_database, tmp_path, monkeypatch, isolate_model_discovery
):
    import server

    isolate_model_discovery()
    workspace = tmp_path / "cloud-workspace"
    workspace.mkdir()
    conversation = await db.create_conversation("Phoenix project", mode="codex", project_dir=str(workspace))
    message = await db.add_message(conversation["id"], "assistant", "The Phoenix migration landed and validation passed.")
    await db.add_branch_pin(conversation['id'], message['id'], 'Migration checkpoint')
    monkeypatch.setattr(server, "_search_index", SearchIndex(tmp_path / "machine-state" / "search.sqlite3", embeddings=FixtureEncoder()))
    response_ready = asyncio.Event()

    async def fake_complete(self, messages, route):
        assert route == "cloud"
        await response_ready.wait()
        if "Initial search results" in messages[-1]["content"]:
            return json.dumps({"tool":"read_conversation_context", "arguments":{"message_id":message["id"]}})
        return json.dumps({"answer":"Phoenix was completed [S1]."})

    monkeypatch.setattr(SearchOperator, "_complete", fake_complete)
    port = _free_port()
    fixture = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning", ws="websockets-sansio"))
    task = asyncio.create_task(fixture.serve())
    await _eventually(lambda: fixture.started)
    try:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("**/api/local/all-models", lambda route: route.fulfill(json={"models": []}))
            await page.route("**/api/health", lambda route: route.fulfill(json={"status": "mock"}))
            await page.goto(f"http://127.0.0.1:{port}/search", wait_until="domcontentloaded")
            await expect(page.locator('#view-search')).to_be_visible()
            row = page.locator(".search-space-workspace")
            await expect(row).to_have_count(1)
            select_all = page.get_by_role('checkbox', name='Select all', exact=True)
            await expect(select_all).to_be_disabled()
            await expect(page.locator('#search-space-scope-settings')).to_be_visible()
            sidebar = page.locator('.search-space-sidebar')
            conversation_panel = page.locator('.search-space-conversation')
            sidebar_box = await sidebar.bounding_box()
            conversation_box = await conversation_panel.bounding_box()
            assert sidebar_box['x'] + sidebar_box['width'] <= conversation_box['x']
            await row.locator("select").select_option("cloud")
            await expect(row.locator('input[type="checkbox"]')).to_be_enabled()
            await select_all.check()
            await expect(row.locator('input[type="checkbox"]')).to_be_checked()
            await expect(page.locator("#search-space-route")).to_contain_text("GLM 5.3 Flash")
            await select_all.uncheck()
            await expect(row.locator('input[type="checkbox"]')).not_to_be_checked()
            await row.locator('input[type="checkbox"]').check()
            await expect(select_all).to_be_checked()
            await page.locator("#search-space-question").fill("Where did Phoenix land?")
            await page.locator("#btn-search-space-run").click()
            await expect(page.locator('.search-space-pending .search-space-user')).to_have_text('Where did Phoenix land?')
            await expect(page.locator('#search-space-question')).to_have_value('')
            await expect(page.locator('.search-space-pending .clotho-spinner')).to_be_visible()
            await expect(select_all).to_be_disabled()
            await expect(row).to_be_visible()
            first_frame = await page.locator('.search-space-pending .clotho-spinner').text_content()
            await page.wait_for_function("first => document.querySelector('.search-space-pending .clotho-spinner').textContent !== first", arg=first_frame)
            await page.clock.install()
            await page.clock.fast_forward(16000)
            await expect(page.locator('.search-space-waiting-text')).to_contain_text('Still looming')
            await page.clock.fast_forward(30000)
            await expect(page.locator('.search-space-waiting-text')).to_contain_text('taking longer')
            await expect(page.locator('#btn-search-space-run')).to_be_disabled()
            response_ready.set()
            await expect(page.locator(".search-space-reply")).to_contain_text("completed [S1]")
            await expect(page.locator('.search-space-pending')).to_have_count(0)
            await expect(page.locator('#search-space-question')).to_be_enabled()
            await expect(select_all).to_be_enabled()
            await expect(page.locator(".search-space-source")).to_have_count(1)
            await expect(page.locator(".search-space-source")).to_contain_text("Phoenix migration landed")
            href = await page.locator(".search-space-source").get_attribute("href")
            assert href == f"http://127.0.0.1:{port}/?conversation={conversation['id']}&branch={message['id']}&view=chat"
            await page.locator("#search-space-question").fill("The validation one")
            await page.locator("#search-space-question").press("Enter")
            await expect(page.locator('#search-space-question')).to_have_value('The validation one\n')
            await expect(page.locator('.search-space-pending')).to_have_count(0)
            await expect(page.locator('.search-space-reply')).to_have_count(1)
            await page.locator("#search-space-question").press("Shift+Enter")
            await expect(page.locator(".search-space-reply")).to_have_count(2)
            await page.get_by_role("button", name="New search").click()
            await expect(page.locator(".search-space-turn")).to_have_count(0)
            await page.locator("#search-space-question").fill("Where did Phoenix land?")
            await page.locator("#btn-search-space-run").click()
            await expect(page.locator(".search-space-reply")).to_have_count(1)
            await page.reload(wait_until="domcontentloaded")
            await expect(page.locator('#view-search')).to_be_visible()
            await expect(page.locator(".search-space-turn")).to_have_count(0)
            await expect(page.locator('#search-space-workspaces input[type="checkbox"]')).to_be_checked()
            await page.route('**/api/search-space/sessions/*/messages', lambda route: route.fulfill(status=503, json={'detail': 'Search unavailable'}))
            await page.locator('#search-space-question').fill('Retry this question\nwith detail')
            await page.locator('#search-space-question').press('Shift+Enter')
            await expect(page.locator('.search-space-waiting')).to_contain_text('Search failed')
            await expect(page.locator('#search-space-question')).to_have_value('Retry this question\nwith detail')
            await expect(page.locator('#search-space-question')).to_be_enabled()
            await expect(page.locator('.clotho-spinner')).to_have_count(0)
            await page.set_viewport_size({'width': 390, 'height': 844})
            sidebar_box = await sidebar.bounding_box()
            conversation_box = await conversation_panel.bounding_box()
            assert sidebar_box['y'] + sidebar_box['height'] <= conversation_box['y']
            assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            await page.locator('#search-space-scope-settings summary').click()
            await expect(row).to_be_hidden()
            await page.locator('#search-space-scope-settings summary').click()
            await expect(row).to_be_visible()
            assert not errors, errors
            await browser.close()
    finally:
        fixture.should_exit = True
        await asyncio.wait_for(task, timeout=10)


async def test_search_space_shows_titles_filters_pins_current_and_bulk_toggles(
    tmp_database, tmp_path, monkeypatch, isolate_model_discovery
):
    import server

    isolate_model_discovery()
    alpha = tmp_path / "alpha-project"
    beta = tmp_path / "beta-project"
    alpha.mkdir()
    beta.mkdir()
    conv_alpha = await db.create_conversation("Alpha Atlas", mode="codex", project_dir=str(alpha))
    conv_beta = await db.create_conversation("Beta Beacon", mode="codex", project_dir=str(beta))
    await db.add_message(conv_alpha["id"], "assistant", "Alpha note")
    await db.add_message(conv_beta["id"], "assistant", "Beta note")
    monkeypatch.setattr(server, "_search_index", SearchIndex(tmp_path / "machine-state" / "search.sqlite3", embeddings=FixtureEncoder()))
    port = _free_port()
    fixture = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning", ws="websockets-sansio"))
    task = asyncio.create_task(fixture.serve())
    await _eventually(lambda: fixture.started)
    try:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("**/api/local/all-models", lambda route: route.fulfill(json={"models": []}))
            await page.route("**/api/health", lambda route: route.fulfill(json={"status": "mock"}))
            await page.goto(f"http://127.0.0.1:{port}/?conversation={conv_alpha['id']}&view=chat", wait_until="domcontentloaded")
            await expect(page.locator('#header-search-space')).to_be_visible()
            await page.locator('#header-search-space').click()
            await expect(page.locator('#search-space-panel')).to_be_visible()
            rows = page.locator(".search-space-workspace")
            await expect(rows).to_have_count(2)
            first = rows.nth(0)
            await expect(first).to_contain_text("alpha-project")
            await expect(first).to_contain_text("Alpha Atlas")
            await expect(first.locator(".search-space-current-badge")).to_have_text("Current")

            filter_input = page.get_by_role("searchbox", name="Filter workspaces", exact=True)
            await filter_input.fill("Beacon")
            await expect(page.locator(".search-space-workspace:not(.hidden)")).to_have_count(1)
            await expect(page.locator(".search-space-workspace:not(.hidden)")).to_contain_text("beta-project")

            await page.locator("#search-space-bulk-policy").select_option("cloud")
            await page.locator("#btn-search-space-bulk-apply").click()
            await expect(page.locator(".search-space-workspace:not(.hidden) select")).to_have_value("cloud")
            await filter_input.fill("")
            await expect(page.locator(".search-space-workspace:not(.hidden)")).to_have_count(2)
            await expect(first.locator("select")).to_have_value("excluded")
            assert not errors, errors
            await browser.close()
    finally:
        fixture.should_exit = True
        await asyncio.wait_for(task, timeout=10)
