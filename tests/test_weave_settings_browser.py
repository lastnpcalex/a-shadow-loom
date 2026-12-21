import json
import asyncio
import re

from playwright.async_api import expect

from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_weave_controls_are_local_validated_and_resettable(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv['id'], mode='weave', system_only=1,
        local_model='Qwen3.8-27B.gguf', weave_settings='{"temperature":0.6,"response_length":"medium"}')
    writes = []
    page.on('request', lambda req: writes.append(req.url) if req.method == 'PUT' else None)
    await page.route('**/weave/capabilities', lambda route: route.fulfill(json={
        'local': True, 'capabilities': {'thinking': True, 'tools': True, 'reasoning_effort': False, 'reasoning_budget': False},
        'effective': {'temperature': 1, 'top_p': .95, 'max_tokens': 2048, 'thinking': 'off'}}))
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await expect(page.locator('#weave-temperature')).to_have_value('0.6')
    await expect(page.locator('#weave-response_length')).to_have_value('medium')
    await expect(page.locator('#weave-reasoning_effort')).to_be_disabled()
    await expect(page.locator('#weave-response_length option').first).to_have_text('Inherit system message')
    await expect(page.locator('#weave-thinking option').first).to_have_text('Inherit Minimal default')
    await expect(page.locator('#weave-capabilities')).to_contain_text('Effective thinking: off')
    await expect(page.locator('#weave-control-guidance')).to_contain_text('does not enable model thinking')
    await page.locator('#weave-temperature').fill('0')
    await page.locator('#cfg-weave-max-tokens').fill('1024')
    await page.locator('#btn-save-settings').click()
    await expect(page.locator('#modal-settings')).to_be_hidden()
    saved = json.loads((await db.get_conversation(conv['id']))['weave_settings'])
    assert saved['temperature'] == 0 and saved['max_tokens'] == 1024
    assert not any('/api/config' in url for url in writes)
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.get_by_role('button', name='Reset overrides', exact=True).click()
    await page.locator('#btn-save-settings').click()
    await expect(page.locator('#modal-settings')).to_be_hidden()
    assert json.loads((await db.get_conversation(conv['id']))['weave_settings']) == {}


async def test_weave_mobile_memory_correction_stays_on_selected_branch(activity_browser):
    from exo.roleplay import weave_store
    from exo.context.continuity_engine import BranchSnapshot
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv['id'], mode='weave', system_only=1,
                                         local_model='Qwen3.8-27B.gguf')
    snapshot = BranchSnapshot.from_messages(await db.get_branch_to_root(assistant['id']))
    world = await weave_store.state(snapshot)
    await weave_store.correct(snapshot, world['revision'], [{'entity_id': 'scene', 'name': 'Scene',
        'category': 'facts', 'field': 'location', 'value': 'kitchen', 'source_ids': [user['id']]}], {})
    await page.route('**/weave/capabilities', lambda route: route.fulfill(json={
        'local': True, 'capabilities': {'thinking': True, 'tools': True}, 'effective': {}}))
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({'width': 390, 'height': 844})
    await page.locator('#btn-settings').click()
    await page.wait_for_function("document.getElementById('modal-settings').dataset.loading === '0'")
    await page.get_by_text('Branch memory and generation details', exact=True).click()
    await page.get_by_role('button', name='Inspect selected branch', exact=True).click()
    value = page.locator('.weave-memory-content textarea').first
    await expect(value).to_have_value('kitchen')
    await value.fill('library')
    async with page.expect_response(lambda r: '/weave/memory' in r.url and r.request.method == 'PUT') as saved:
        await page.get_by_role('button', name='Save correction', exact=True).click()
    assert (await saved.value).status == 200
    await expect(page.locator('.weave-memory-content textarea').first).to_have_value('library')
    changed = await weave_store.state(snapshot)
    assert changed['entities']['scene']['facts']['location']['value'] == 'library'
    assert await page.locator('#modal-settings').evaluate('el => el.scrollWidth <= el.clientWidth')


async def test_minimal_creation_commits_reload_route_before_slow_load(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    release = asyncio.Event()
    started = asyncio.Event()

    async def hold_new_tree(route):
        if f"/{conv['id']}/tree" not in route.request.url:
            started.set()
            await release.wait()
        await route.continue_()

    await page.route('**/api/conversations/*/tree', hold_new_tree)
    await page.evaluate('openNewConvModal()')
    await page.locator('#mode-toggle [data-value="weave"]').click()
    await page.locator('#weave-system-only').check()
    await page.locator('#weave-system-prompt').fill('Answer precisely. Preserve my requested format.')
    await page.locator('#new-conv-title').fill('Reload during creation')
    try:
        async with page.expect_response(lambda r: r.url.endswith('/api/conversations') and r.request.method == 'POST') as created:
            await page.locator('#btn-create-conv').click()
        new_conv = await (await created.value).json()
        await asyncio.wait_for(started.wait(), timeout=10)
        await expect(page.locator('#modal-new-conv')).to_be_hidden()
        # Deliberately hold loading open: URL ownership cannot wait for its responses.
        await expect(page).to_have_url(re.compile(rf'[?&]conversation={new_conv["id"]}(?:&|$)'))
    finally:
        release.set()
    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function('id => State.currentConvId === id && State.currentConv?.id === id', arg=new_conv['id'])
    assert (await db.get_conversation(new_conv['id']))['system_prompt'].startswith('Answer precisely.')
