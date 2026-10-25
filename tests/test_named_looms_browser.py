"""Named-instance setup and UI defaults in Chromium; no live lifecycle calls."""
from playwright.async_api import expect

from tests.test_admin_restart_browser import dashboard
from tests.test_agent_activity_browser import activity_browser


async def test_admin_can_create_rename_and_open_named_loom():
    state = {'pid':101}
    instances = []
    requests = []
    async with dashboard(state) as (page, _, _):
        await page.route('**/api/status', lambda route: route.fulfill(json={'instances':instances}))
        await page.route('**/api/instances/options', lambda route: route.fulfill(json={'available_ports':[61041], 'registry_errors':[]}))
        async def create(route):
            data = route.request.post_data_json
            requests.append(data)
            instance = {**data, 'name':'loom-fixture', 'status':'offline', 'db':'fixture.db', 'pid':None}
            instances.append(instance)
            await route.fulfill(status=201, json=instance)
        async def edit(route):
            instances[0].update(route.request.post_data_json)
            await route.fulfill(json=instances[0])
        await page.route('**/api/instances', create)
        await page.route('**/api/instances/loom-fixture', edit)
        await page.locator('[data-view="overview"]').click()
        await page.locator('#btn-new-loom').click()
        form = page.locator('#new-loom-form')
        await form.locator('[name="label"]').fill('Work <Agents>')
        await form.locator('[name="data_root"]').fill('C:\\Fixture\\Data')
        await form.locator('[name="workspace_root"]').fill('C:\\Fixture\\Work')
        await form.locator('[name="copy_from"]').fill('C:\\Fixture\\Work Agents')
        await form.locator('[type="submit"]').click()
        await expect(page.locator('#new-loom-status')).to_contain_text('created')
        card = page.locator('#named-card-loom-fixture')
        await expect(card.locator('[data-loom-label]')).to_have_text('Work <Agents>')
        await expect(card.locator('[data-loom-link]')).to_have_attribute('href', 'https://admin.fixture:61041/?folders')
        assert requests[0]['enable_braid'] is False and requests[0]['enable_weave'] is False
        assert requests[0]['copy_from'] == 'C:\\Fixture\\Work Agents'
        await card.locator('[data-loom-edit]').click()
        await card.locator('form [name="label"]').fill('Office')
        await card.locator('form [name="enable_weave"]').check()
        await card.locator('form [type="submit"]').click()
        await expect(card.locator('[data-loom-label]')).to_have_text('Office')
        assert instances[0]['enable_weave'] is True


async def test_named_loom_starts_in_folders_with_private_defaults(activity_browser):
    page, conv, *_ = activity_browser
    instance = {'name':'loom-fixture', 'label':'Work Loom', 'theme':'legacy',
                'workspace_root':conv['project_dir'], 'enable_braid':False, 'enable_weave':False}
    async def config(route):
        response = await route.fetch()
        data = await response.json()
        await route.fulfill(json={**data, 'instance':instance})
    await page.route('**/api/config', config)
    await page.evaluate("localStorage.removeItem('exo-appearance-v1')")
    await page.reload(wait_until='domcontentloaded')
    await expect(page.locator('#view-home')).to_have_class('view active')
    await expect(page.locator('#loom-instance-name')).to_have_text('Work Loom')
    await page.evaluate('openNewConvModal()')
    await expect(page.locator('#project-dir')).to_have_value(conv['project_dir'])
    await expect(page.locator('#mode-toggle [data-value="weave"]')).to_be_hidden()
    await expect(page.locator('#mode-toggle [data-value="local"]')).to_be_hidden()
    assert await page.evaluate('EXOAppearance.settings().theme') == 'legacy'
