"""Navigation and quota accounting against isolated browser routes."""
import asyncio
from urllib.parse import parse_qs, urlparse

from playwright.async_api import expect
from tests.test_admin_restart_browser import dashboard


async def test_llama_switch_lists_one_option_per_split_gguf_and_sends_first_shard():
    first = 'Qwen4-UD-Q4_K_XL-00001-of-00002.gguf'
    second = 'Qwen4-UD-Q4_K_XL-00002-of-00002.gguf'
    standalone = 'Standalone.gguf'
    models = {
        'models': [first, second, standalone, 'Orphan-00003-of-00003.gguf'],
        'configured': 'C:/Models/' + second,
        'loaded': ['C:/Models/' + standalone],
    }
    async with dashboard({'pid': 101}) as (page, posts, _):
        await page.route('**/api/llama-models', lambda route: route.fulfill(json=models))
        switch_requests = []

        async def restart_llama(route):
            model = parse_qs(urlparse(route.request.url).query)['model'][0]
            switch_requests.append((route.request.method, model))
            await route.fulfill(json={'status': 'ok', 'output': 'Fixture started selected model'})

        await page.route('**/tools/llama-restart?*', restart_llama)
        await page.locator('[data-view="overview"]').click()
        picker = page.locator('#llama-model-switch')
        await expect(picker.locator('option')).to_have_text([
            'Qwen4-UD-Q4_K_XL.gguf (2 parts) - default',
            'Standalone.gguf - loaded',
        ])
        await expect(picker).to_have_value(standalone)

        refresh_started = asyncio.Event()
        release_refresh = asyncio.Event()

        async def delayed_models(route):
            refresh_started.set()
            await release_refresh.wait()
            await route.fulfill(json=models)

        await page.route('**/api/llama-models', delayed_models, times=1)
        refresh = asyncio.create_task(page.evaluate('loadLlamaModels({ force: true })'))
        try:
            await asyncio.wait_for(refresh_started.wait(), timeout=5)
            await picker.select_option(label='Qwen4-UD-Q4_K_XL.gguf (2 parts) - default')
        finally:
            release_refresh.set()
            await refresh

        await expect(picker).to_have_value(first)
        await page.locator('#btn-llama-switch').click()
        await expect(page.locator('#confirm-message')).to_contain_text('Qwen4-UD-Q4_K_XL.gguf (2 parts)')
        await page.get_by_role('button', name='OK', exact=True).click()
        await expect(page.locator('#out-llama')).to_have_text('Fixture started selected model')
        assert switch_requests == [('POST', first)]
        assert not posts


async def test_named_cards_share_standard_grid_and_offer_studio():
    async with dashboard({'pid': 101}) as (page, posts, _):
        await page.route('**/api/status', lambda route: route.fulfill(json={'instances': [{
            'name': 'work', 'label': 'Work', 'data_root': 'C:/Loom/Work',
            'workspace_root': 'C:/Work', 'port': 61041, 'theme': 'studio', 'status': 'offline'}]}))
        await page.evaluate('refreshInstances()')
        await page.locator('[data-view="overview"]').click()
        sizes = await page.evaluate('''() => ({
            main: document.querySelector('[data-server="main"]').getBoundingClientRect().width,
            named: document.getElementById('named-card-work').getBoundingClientRect().width
        })''')
        assert abs(sizes['main'] - sizes['named']) < 1, sizes
        await page.locator('[data-loom-edit]').click()
        assert await page.locator('#named-card-work select[name="theme"]').input_value() == 'studio'
        assert await page.locator('#new-loom-form option[value="studio"]').count() == 1
        assert not posts


async def test_layout_preserves_controls_and_distinguishes_period_caps():
    snapshot = {'api_key_configured': True, 'management_key_configured': True,
                'current_key': {'usage_daily': 2, 'usage_weekly': 12, 'usage_monthly': 30,
                                'limit': 50, 'limit_remaining': 38, 'limit_reset': 'weekly'},
                'limits': {'monthly_limit_usd': 100},
                'account': {'total_credits': 200, 'total_usage': 80}}
    async with dashboard({'pid': 101, 'openrouter': snapshot}) as (page, posts, _):
        await page.locator('[data-view="quotas"]').click()
        await expect(page.locator('#view-quotas #openrouter-monitor')).to_be_visible()
        await expect(page.locator('[data-period="weekly"]')).to_contain_text('$38.00 left')
        await expect(page.locator('[data-period="monthly"]')).to_contain_text('$70.00 left')
        await expect(page.locator('[data-period="daily"]')).to_contain_text('No daily budget')
        await expect(page.locator('#openrouter-account')).to_contain_text('$120.00 left')
        await expect(page.locator('#view-settings #db-folder')).to_have_count(1)
        await expect(page.locator('#view-diagnostics #acceptance-monitor')).to_have_count(1)
        await page.locator('[data-view="overview"]').click()
        await expect(page.locator('#service-health')).to_contain_text('Unknown')
        await expect(page.locator('#view-overview [data-server="dream"]')).to_have_count(0)
        assert not posts


async def test_sidebar_groups_subagent_order_placement_and_exposed_tools():
    async with dashboard({'pid': 101}) as (page, posts, _):
        calls = []
        await page.route('**/tools/system-specs', lambda route: (
            calls.append('system-specs'),
            route.fulfill(json={'status': 'ok_html', 'output': '<div>Fixture specs</div>'}),
        )[-1])
        await page.route('**/tools/auth-status', lambda route: (
            calls.append('auth-status'),
            route.fulfill(json={'status': 'ok', 'output': 'auth ok'}),
        )[-1])
        await page.route('**/tools/disk-usage', lambda route: (
            calls.append('disk-usage'),
            route.fulfill(json={'status': 'ok', 'output': 'loom.db: 4.2 MB'}),
        )[-1])
        await page.route('**/api/cron-proxy*', lambda route: (
            calls.append('cron-proxy:' + route.request.method),
            route.fulfill(json=[{
                'id': 7, 'conv_id': 1, 'workspace': 'C:/Work',
                'script': 'scripts/sync.py', 'description': 'Sync cache',
                'every_seconds': 3600, 'enabled': True, 'archived': False,
                'run_count': 2, 'skip_count': 0,
            }]),
        )[-1])

        nav_sections = await page.locator('#nav .nav-section-label').all_text_contents()
        assert nav_sections == ['Operations', 'Models & Services', 'System'], nav_sections
        nav_count = await page.locator('#nav .nav-item').count()
        svg_count = await page.locator('#nav .nav-item svg.loom-nav-icon').count()
        assert nav_count == 10 and svg_count == nav_count, (nav_count, svg_count)

        # Models & OR puts Subagent model order first inside #view-openrouter
        await page.locator('[data-view="openrouter"]').click()
        await expect(page.locator('#view-openrouter')).to_have_class('view active')
        await expect(page.locator('#view-title-icon svg.loom-nav-icon')).to_have_count(1)
        first_card_id = await page.locator('#view-openrouter > .card').first.get_attribute('id')
        assert first_card_id == 'subagent-order-card', first_card_id

        # Diagnostics exposes Claude auth, Host maintenance, and ttyd controls with zero auto-POSTs
        await page.locator('[data-view="diagnostics"]').click()
        await expect(page.locator('#claude-auth-card')).to_be_visible()
        await expect(page.locator('#host-tools-card')).to_be_visible()
        await expect(page.locator('#ttyd-shell')).to_be_visible()
        await expect(page.locator('#btn-ttyd-start')).to_be_visible()
        await expect(page.locator('#btn-ttyd-stop')).to_be_visible()
        assert not posts

        await page.locator('#btn-auth-status').click()
        await expect(page.locator('#out-claude-auth')).to_contain_text('auth ok')
        await page.locator('#btn-tool-disk-usage').click()
        await expect(page.locator('#out-host-tools')).to_contain_text('loom.db: 4.2 MB')

        # Activity exposes Scheduled jobs (cron) via GET /api/cron-proxy
        await page.locator('[data-view="activity"]').click()
        await page.locator('#btn-cron-refresh').click()
        await expect(page.locator('#cron-jobs-list')).to_contain_text('scripts/sync.py')
        assert 'auth-status' in calls
        assert 'disk-usage' in calls
        assert 'cron-proxy:GET' in calls
        assert not posts


async def test_subagent_panel_reorders_toggles_and_saves_preferences():
    models = {
        'harnesses': {
            'claude': ['sonnet', 'haiku', 'opus'],
            'codex': ['codex-a', 'codex-b'],
        },
        'recommended': {'claude': 'sonnet', 'codex': 'codex-a'},
        'order': ['sonnet', 'haiku', 'opus', 'codex-a', 'codex-b'],
        'disabled_models': [], 'disabled_harnesses': [], 'disfavored_harnesses': [],
    }
    saved = []
    async with dashboard({'pid': 101}) as (page, _posts, _navigations):
        await page.route('**/api/subagent/models', lambda route: route.fulfill(json=models))

        async def save_preferences(route):
            body = route.request.post_data_json
            saved.append(body)
            await route.fulfill(json={
                'ok': True, 'order': body['order'],
                'disabled_models': body.get('disabled_models', []),
                'disabled_harnesses': body.get('disabled_harnesses', []),
                'disfavored_harnesses': body.get('disfavored_harnesses', []),
                'instances': [],
            })

        await page.route('**/api/subagent/order', save_preferences)
        await page.locator('[data-view="openrouter"]').click()
        await page.locator('#btn-subagent-order-reload').click()
        claude = page.locator('.subagent-order-group[data-harness="claude"]')
        codex = page.locator('.subagent-order-group[data-harness="codex"]')
        await expect(claude.locator('.subagent-order-row')).to_have_count(3)
        await expect(claude.locator('.subagent-order-row').first).to_contain_text('Recommended')

        # Move to end is one click, reports the position, and moves Recommended.
        await claude.locator('.subagent-order-row[data-value="sonnet"] [data-move="bottom"]').click()
        await expect(page.locator('#subagent-order-status')).to_contain_text('Moved "sonnet" to #3 of 3')
        await expect(page.locator('#subagent-order-dirty')).to_be_visible()
        await expect(claude.locator('.subagent-order-row').first).to_have_attribute('data-value', 'haiku')
        await expect(claude.locator('.subagent-order-row').first).to_contain_text('Recommended')
        assert await claude.locator('.subagent-order-row').evaluate_all(
            'rows => rows.map(row => row.dataset.value)') == ['haiku', 'opus', 'sonnet']

        # Drag the second codex row above the first.
        first_codex = codex.locator('.subagent-order-row[data-value="codex-a"]')
        await codex.locator('.subagent-order-row[data-value="codex-b"]').drag_to(
            first_codex, target_position={'x': 10, 'y': 3})
        await expect(page.locator('#subagent-order-status')).to_contain_text('Moved "codex-b"')
        assert await codex.locator('.subagent-order-row').evaluate_all(
            'rows => rows.map(row => row.dataset.value)') == ['codex-b', 'codex-a']

        # Disable one model and one harness, and disfavor a harness.
        await claude.locator('.subagent-order-row[data-value="haiku"] [data-model-action="disable"]').click()
        await expect(claude.locator('.subagent-order-disabled')).to_contain_text('haiku')
        await expect(claude.locator('.subagent-order-row.is-disabled')).to_have_count(1)
        await codex.locator('[data-harness-action="disfavor"]').click()
        await expect(codex).to_have_class('subagent-order-group is-disfavored is-flash')
        await expect(codex.locator('[data-harness-action="disfavor"]')).to_have_text('Favor')
        await codex.locator('[data-harness-action="disable"]').click()
        await expect(codex).to_have_class('subagent-order-group is-disabled is-flash')
        await expect(codex).to_contain_text('Disabled — child agents cannot see or launch this harness.')

        await page.locator('#btn-subagent-order-save').click()
        await expect(page.locator('#subagent-order-status')).to_contain_text('Saved on Main')
        assert len(saved) == 1
        assert saved[0]['order'] == ['haiku', 'opus', 'sonnet', 'codex-b', 'codex-a']
        assert saved[0]['disabled_models'] == ['haiku']
        assert saved[0]['disabled_harnesses'] == ['codex']
        assert saved[0]['disfavored_harnesses'] == ['codex']
        assert not _posts
