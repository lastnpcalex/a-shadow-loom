"""Usage projections and browser counters, with no provider or host traffic."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from playwright.async_api import expect

import admin_server as admin
from tests.test_admin_restart_browser import dashboard
from tests.test_usage_activity_integration import admin_client


def usage():
    return {
        'api_key_configured': True, 'management_key_configured': True,
        'limits': {'weekly_limit_usd': 12.5, 'monthly_limit_usd': 50},
        'current_key': {'usage_daily': 2, 'usage_weekly': 13, 'usage_monthly': 20,
                        'limit': 75, 'limit_remaining': 55, 'limit_reset': 'monthly'},
        'account': {'total_credits': 100, 'total_usage': 40},
        'fetched_at': 1700000000, 'warnings': [],
    }


@pytest.fixture
def main_only(monkeypatch):
    monkeypatch.setattr(admin, 'INSTANCES', {'main': {'port': 61011}, 'other': {'port': 61012}})


async def test_admin_reads_main_loaded_budgets_and_only_projects_monitor_fields(main_only, monkeypatch):
    data = usage()
    # Provider identity/credential fields must not travel into this monitor.
    data['secrets'] = {'api_key': {'preview': 'PRIVATE_FIXTURE'}}
    data['current_key']['label'] = 'PRIVATE_FIXTURE'
    data['current_key']['creator_user_id'] = 'PRIVATE_FIXTURE'
    upstream = AsyncMock(return_value=httpx.Response(200, json=data))
    monkeypatch.setattr(admin, '_get_instance', upstream)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url='http://admin') as client:
        response = await client.get('/api/openrouter/usage')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    upstream.assert_awaited_once_with(61011, '/api/openrouter/usage', timeout=12.0)
    result = response.json()
    assert result['current_key']['usage_daily'] == 2
    assert result['current_key']['usage_weekly'] == 13
    assert result['current_key']['usage_monthly'] == 20
    assert result['limits'] == data['limits']
    assert 'daily_limit_usd' not in result['limits']
    assert result['account']['total_credits'] == 100
    assert 'PRIVATE_FIXTURE' not in response.text and 'secrets' not in result


@pytest.mark.parametrize('failure,status,error', [
    ('offline', 503, 'Main EXO is unreachable; OpenRouter usage is unavailable.'),
    ('http', 502, 'Main EXO usage endpoint returned HTTP 500.'),
    ('invalid', 502, 'Main EXO returned an invalid usage snapshot.'),
])
async def test_unavailable_main_never_falls_back_to_other_instance_or_reports_zero(
        main_only, monkeypatch, failure, status, error, admin_client):
    upstream = AsyncMock()
    if failure == 'offline':
        upstream.side_effect = ConnectionError('PRIVATE_FIXTURE')
    else:
        upstream.return_value = httpx.Response(500 if failure == 'http' else 200, text='PRIVATE_FIXTURE')
    monkeypatch.setattr(admin, '_get_instance', upstream)
    response = await admin_client.get('/api/openrouter/usage')
    assert response.status_code == status
    assert response.json() == {'error': error}
    assert response.headers['cache-control'] == 'no-store'
    assert 'PRIVATE_FIXTURE' not in response.text
    assert 'usage_daily' not in response.text
    upstream.assert_awaited_once_with(61011, '/api/openrouter/usage', timeout=12.0)


async def test_partial_missing_and_zero_values_remain_distinct(main_only, monkeypatch, admin_client):
    data = usage()
    data['current_key'] = {'usage_daily': 0, 'usage_weekly': 'invalid', 'limit': 0,
                           'limit_remaining': 0, 'limit_reset': 'daily'}
    data['account_error'] = 'PRIVATE_FIXTURE'
    monkeypatch.setattr(admin, '_get_instance', AsyncMock(return_value=httpx.Response(200, json=data)))
    result = (await admin_client.get('/api/openrouter/usage')).json()
    assert result['current_key']['usage_daily'] == 0
    assert result['current_key']['usage_weekly'] is None
    assert result['current_key']['usage_monthly'] is None
    assert result['current_key']['limit'] == 0
    assert result['account'] is None
    assert result['warnings'] == ['OpenRouter account credits are unavailable.']
    data['current_key_error'] = 'PRIVATE_FIXTURE'
    monkeypatch.setattr(admin, '_get_instance', AsyncMock(return_value=httpx.Response(200, json=data)))
    result = (await admin_client.get('/api/openrouter/usage')).json()
    assert result['current_key'] is None
    assert 'PRIVATE_FIXTURE' not in str(result)


async def test_missing_main_usage_is_unavailable_without_probing_other_instances(monkeypatch, admin_client):
    monkeypatch.setattr(admin, 'INSTANCES', {'other': {'port': 61012}})
    upstream = AsyncMock()
    monkeypatch.setattr(admin, '_get_instance', upstream)
    response = await admin_client.get('/api/openrouter/usage')
    assert response.status_code == 503
    assert response.json() == {'error': 'Main EXO is not configured.'}
    assert response.headers['cache-control'] == 'no-store'
    upstream.assert_not_awaited()


async def test_browser_counters_limits_stale_recovery_and_narrow_layout():
    state = {'pid': 101, 'openrouter': usage()}
    async with dashboard(state) as (page, posts, _):
        # The hardware panel's separate POST probe is outside this read-only test.
        await page.evaluate("specsLoaded = true; setView('quotas')")
        daily = page.locator('[data-period="daily"]')
        weekly = page.locator('[data-period="weekly"]')
        monthly = page.locator('[data-period="monthly"]')
        await expect(daily.locator('.openrouter-spend')).to_have_text('$2.00')
        await expect(daily).to_contain_text('No daily budget configured')
        await expect(weekly).to_contain_text('$0.50 over')
        await expect(weekly.locator('[role="progressbar"]')).to_have_attribute('aria-valuenow', '100.0')
        await expect(monthly).to_contain_text('OpenRouter key cap: $75.00')
        await expect(monthly).to_contain_text('$55.00 left')
        await expect(page.locator('#openrouter-key-cap')).to_contain_text('$75.00 · $55.00 remaining · monthly')
        await expect(page.locator('#openrouter-account')).to_contain_text('$60.00 left')

        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.locator('#openrouter-monitor').evaluate('card => card.scrollWidth <= card.clientWidth')

        # Repeated calls within the minute and background views do not poll.
        await page.evaluate('Promise.all([loadOpenRouterUsage(), loadOpenRouterUsage()])')
        assert state['openrouter_gets'] == 1
        await page.evaluate("setView('activity')")
        await page.clock.fast_forward(65000)
        assert state['openrouter_gets'] == 1
        state['openrouter_status'] = 503
        state['openrouter'] = {'error': 'Main EXO is unreachable'}
        await page.evaluate("setView('quotas')")
        await expect(page.locator('#openrouter-monitor-status')).to_contain_text('not current')
        await expect(daily.locator('.openrouter-spend')).to_have_text('$2.00')

        # A partial provider failure also keeps the last successful counters.
        state['openrouter_status'] = 200
        state['openrouter'] = {**usage(), 'current_key': None, 'warnings': ['Key status failed']}
        await page.evaluate("setView('quotas')")
        await page.locator('#btn-openrouter-refresh').click()
        await expect(page.locator('#openrouter-monitor-status')).to_contain_text('Key status failed')
        await expect(daily.locator('.openrouter-spend')).to_have_text('$2.00')
        state['openrouter'] = usage()
        state['openrouter']['current_key']['usage_daily'] = 3
        await page.locator('#btn-openrouter-refresh').click()
        await expect(daily.locator('.openrouter-spend')).to_have_text('$3.00')
        await expect(page.locator('#openrouter-monitor')).not_to_have_class('card stale')
        assert posts == []


async def test_browser_zero_daily_cap_unknown_usage_and_unconfigured_key():
    data = usage()
    data['current_key'] = {'usage_daily': 0, 'limit': 0, 'limit_remaining': 0, 'limit_reset': 'daily'}
    state = {'pid': 101, 'openrouter': data}
    async with dashboard(state) as (page, posts, _):
        await page.evaluate("specsLoaded = true; setView('quotas')")
        daily = page.locator('[data-period="daily"]')
        await expect(daily).to_contain_text('OpenRouter key cap: $0.00')
        await expect(daily.locator('[role="progressbar"]')).to_have_attribute('aria-valuenow', '100.0')
        await expect(page.locator('[data-period="weekly"] .openrouter-spend')).to_have_text('Unavailable')
        state['openrouter'] = {**data, 'api_key_configured': False, 'current_key': None}
        await page.evaluate("setView('quotas')")
        await page.locator('#btn-openrouter-refresh').click()
        await expect(page.locator('#openrouter-key-cap')).to_contain_text('Set an OpenRouter API key')
        await expect(daily.locator('.openrouter-spend')).to_have_text('Unavailable')
        assert posts == []


async def test_browser_monitor_single_flight_and_hidden_tab():
    state = {'pid': 101}
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0
    async with dashboard(state) as (page, posts, _):
        async def delayed(route):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            await route.fulfill(json=usage())
        await page.route('**/api/openrouter/usage', delayed)
        try:
            await page.evaluate("specsLoaded = true; setView('quotas')")
            await asyncio.wait_for(started.wait(), 5)
            await page.evaluate('Promise.all([loadOpenRouterUsage({force:true}), loadOpenRouterUsage({force:true})])')
            assert calls == 1
        finally:
            release.set()
        await expect(page.locator('#openrouter-monitor-status')).to_contain_text('Updated')
        await page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true, value:true})")
        await page.clock.fast_forward(65000)
        await page.evaluate('loadOpenRouterUsage()')
        assert calls == 1 and posts == []


async def test_monitor_loads_only_when_quotas_tab_is_opened():
    state = {'pid': 101, 'openrouter': usage()}
    async with dashboard(state) as (page, posts, _):
        await page.evaluate("specsLoaded = true; setView('overview'); setView('openrouter')")
        await page.evaluate('loadOpenRouterUsage()')
        assert state.get('openrouter_gets', 0) == 0
        await page.evaluate("setView('quotas')")
        await expect(page.locator('[data-period="daily"] .openrouter-spend')).to_have_text('$2.00')
        assert state['openrouter_gets'] == 1 and posts == []


SHIPPED_MODELS = [
    {'id': 'z-ai/glm-5.2', 'label': 'GLM 5.2', 'context_length': 1000000,
     'routes': ['openrouter', 'goose', 'goose_smart', 'weave'], 'aliases': []},
    {'id': 'openai/gpt-5.6-luna', 'label': 'GPT 5.6 Luna', 'context_length': 1050000,
     'routes': ['openrouter', 'goose', 'weave'], 'aliases': []},
]


def models_projection(state):
    """Mirror Main's model projection: shipped rows unless removed or replaced, then saved rows."""
    overrides = state['overrides']
    replaced = {m['id'].casefold() for m in overrides}
    removed = {h.casefold() for h in state['hidden']} - replaced
    shipped = {m['id'].casefold() for m in SHIPPED_MODELS}

    def entry(model, overridden):
        return {**model, 'overridden': overridden, 'shipped': model['id'].casefold() in shipped}

    return {
        'models': [entry(m, False) for m in SHIPPED_MODELS if m['id'].casefold() not in replaced | removed]
        + [entry(m, True) for m in overrides],
        'hidden': [entry(m, False) for m in SHIPPED_MODELS if m['id'].casefold() in removed],
        'overrides_active': bool(overrides),
    }


async def test_removed_shipped_model_stays_removed_until_restored():
    state = {'pid': 101, 'openrouter': usage(), 'overrides': [], 'hidden': []}
    posts = []

    async def models_route(route):
        if route.request.method == 'POST':
            body = route.request.post_data_json
            posts.append(body)
            state['overrides'], state['hidden'] = body['models'], body.get('hidden', [])
        await route.fulfill(json=models_projection(state))

    async with dashboard(state) as (page, _, __):
        await page.route('**/api/models/openrouter', models_route)
        await page.evaluate("specsLoaded = true; setView('openrouter')")
        rows = page.locator('#or-models-rows .or-model-row')
        removed = page.locator('#or-models-removed')
        await expect(rows).to_have_count(2)
        await page.evaluate("""id => [...document.querySelectorAll('#or-models-rows .or-model-row')]
            .find(row => row.querySelector('[data-field="id"]').value === id)
            .querySelector('.or-row-remove').click()""", 'z-ai/glm-5.2')
        await page.locator('#btn-or-models-save').click()
        await expect(rows).to_have_count(1)
        await expect(removed).to_contain_text('z-ai/glm-5.2')
        assert posts[-1]['hidden'] == ['z-ai/glm-5.2']

        await page.locator('#btn-or-models-reload').click()
        await expect(rows).to_have_count(1)
        await expect(removed).to_contain_text('z-ai/glm-5.2')

        await removed.get_by_role('button', name='Restore').click()
        await expect(rows).to_have_count(2)
        await page.locator('#btn-or-models-save').click()
        await expect(rows).to_have_count(2)
        assert posts[-1]['hidden'] == []
        await expect(removed).to_be_hidden()


async def test_admin_projects_media_key_usage_without_leaking_identity(main_only, monkeypatch, admin_client):
    data = {
        **usage(),
        'media_key_configured': True,
        'media_key': {
            'usage_daily': 0.25, 'usage_weekly': 1.5, 'usage_monthly': 3.0,
            'limit': 10, 'limit_remaining': 7, 'limit_reset': 'monthly',
            'label': 'PRIVATE_MEDIA_LABEL', 'creator_user_id': 'PRIVATE_USER',
        },
    }
    monkeypatch.setattr(admin, '_get_instance', AsyncMock(return_value=httpx.Response(200, json=data)))
    response = await admin_client.get('/api/openrouter/usage')
    assert response.status_code == 200
    result = response.json()
    assert result['media_key_configured'] is True
    assert result['media_key']['usage_daily'] == 0.25
    assert result['media_key']['limit_remaining'] == 7
    assert 'PRIVATE_MEDIA_LABEL' not in response.text
    assert 'PRIVATE_USER' not in response.text


async def test_admin_browser_configures_and_clears_media_openrouter_key():
    secrets = {
        'api_key': {'configured': True, 'source': '.env', 'preview': 'sk-or-v...1111'},
        'media_api_key': {'configured': False, 'source': None, 'preview': ''},
        'management_key': {'configured': False, 'source': None, 'preview': ''},
    }
    state = {
        'pid': 101,
        'openrouter': usage(),
        'openrouter_settings': {'settings': {}, 'secrets': secrets, 'instances': []},
    }
    async with dashboard(state) as (page, _, __):
        secret_posts = []

        async def handle_secrets(route):
            body = route.request.post_data_json
            secret_posts.append(body)
            if body.get('clear_media_api_key'):
                secrets['media_api_key'] = {'configured': False, 'source': None, 'preview': ''}
                state['openrouter'] = usage()
            elif body.get('media_api_key'):
                secrets['media_api_key'] = {'configured': True, 'source': '.env', 'preview': 'sk-or-v...9999'}
                state['openrouter'] = {
                    **usage(),
                    'media_key_configured': True,
                    'media_key': {
                        'usage_daily': 0.1, 'usage_weekly': 0.5, 'usage_monthly': 1.2,
                        'limit': 10, 'limit_remaining': 8.8, 'limit_reset': 'monthly',
                    },
                }
            await route.fulfill(json={'ok': True, 'secrets': secrets})

        await page.route('**/api/openrouter/secrets', handle_secrets)
        await page.evaluate("specsLoaded = true; setView('openrouter')")
        await expect(page.locator('#or-keys-status')).to_contain_text('Media key: missing')
        await expect(page.locator('#btn-or-media-key-clear')).to_be_hidden()

        await page.fill('#or-media-api-key', 'sk-or-v1-media-secret-9999')
        await page.locator('#btn-or-keys-save').click()
        assert secret_posts[-1] == {'media_api_key': 'sk-or-v1-media-secret-9999'}
        await expect(page.locator('#or-media-api-key')).to_have_value('')
        await expect(page.locator('#or-keys-status')).to_contain_text('Media key: sk-or-v...9999 (.env)')
        await expect(page.locator('#btn-or-media-key-clear')).to_be_visible()

        await page.evaluate("setView('quotas')")
        media = page.locator('#media-usage-monitor')
        await expect(media.locator('[data-media-period="daily"] .media-usage-spend')).to_have_text('$0.10')
        await expect(media.locator('.media-usage-key-cap')).to_contain_text('$8.80 left')

        await page.evaluate("setView('openrouter')")
        await page.locator('#btn-or-media-key-clear').click()
        assert secret_posts[-1] == {'clear_media_api_key': True}
        await expect(page.locator('#or-keys-status')).to_contain_text('Media key: missing')
        await expect(page.locator('#btn-or-media-key-clear')).to_be_hidden()


async def test_admin_projects_media_limits_without_changing_llm_limits(main_only, monkeypatch, admin_client):
    data = {
        **usage(),
        'media_limits': {'weekly_limit_usd': 7.5, 'monthly_limit_usd': 25.0},
        'media_key_configured': True,
        'media_key': {
            'usage_daily': 0.5, 'usage_weekly': 2.0, 'usage_monthly': 5.0,
            'limit': None, 'limit_remaining': None, 'limit_reset': None,
        },
    }
    monkeypatch.setattr(admin, '_get_instance', AsyncMock(return_value=httpx.Response(200, json=data)))
    response = await admin_client.get('/api/openrouter/usage')
    assert response.status_code == 200
    result = response.json()
    assert result['limits'] == {'weekly_limit_usd': 12.5, 'monthly_limit_usd': 50}
    assert result['media_limits'] == {'weekly_limit_usd': 7.5, 'monthly_limit_usd': 25.0}


async def test_admin_browser_saves_separate_media_limits_and_renders_media_budget():
    settings = {
        'openrouter_weekly_limit_usd': 12.5, 'openrouter_monthly_limit_usd': 50,
        'openrouter_media_weekly_limit_usd': 7.5, 'openrouter_media_monthly_limit_usd': 25,
        'openrouter_max_prompt_price_per_mtok': 1, 'openrouter_max_completion_price_per_mtok': 4,
        'openrouter_base_url': 'https://openrouter.ai/api/v1',
    }
    state = {
        'pid': 101,
        'allow_openrouter_save': True,
        'openrouter': {
            **usage(),
            'media_limits': {'weekly_limit_usd': 7.5, 'monthly_limit_usd': 25},
            'media_key_configured': True,
            'media_key': {
                'usage_daily': 0.5, 'usage_weekly': 2.0, 'usage_monthly': 5.0,
                'limit': None, 'limit_remaining': None, 'limit_reset': None,
            },
        },
        'openrouter_settings': {'settings': settings, 'secrets': {}, 'instances': []},
        'openrouter_save': {'ok': True, 'main_missing': [], 'instances': []},
    }
    async with dashboard(state) as (page, _, __):
        await page.evaluate("specsLoaded = true; setView('quotas')")
        await expect(page.locator('[data-period="weekly"]')).to_have_count(1)
        await expect(page.locator('[data-period="monthly"]')).to_have_count(1)
        media = page.locator('#media-usage-monitor')
        weekly = media.locator('[data-media-period="weekly"]')
        monthly = media.locator('[data-media-period="monthly"]')
        await expect(weekly).to_contain_text('Weekly Loom budget $7.50 · $5.50 left')
        await expect(monthly).to_contain_text('Monthly Loom budget $25.00 · $20.00 left')
        await expect(monthly.locator('progress')).to_have_attribute('value', '20')
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await media.evaluate('card => card.scrollWidth <= card.clientWidth')

        await page.evaluate("setView('openrouter')")
        await expect(page.locator('#or-media-weekly-limit')).to_have_value('7.5')
        await expect(page.locator('#or-media-monthly-limit')).to_have_value('25')
        await page.fill('#or-media-weekly-limit', '15')
        await page.fill('#or-media-monthly-limit', '35')
        await page.locator('#btn-or-settings-save').click()
        assert state['openrouter_saved']['openrouter_media_weekly_limit_usd'] == 15
        assert state['openrouter_saved']['openrouter_media_monthly_limit_usd'] == 35


async def test_media_tracker_refreshes_independently_of_text_key_and_retains_last_values():
    state = {'pid': 101, 'openrouter': {
        **usage(), 'current_key': None, 'media_key_configured': True,
        'media_limits': {'weekly_limit_usd': 5, 'monthly_limit_usd': 6},
        'media_key': {'usage_daily': 0.004, 'usage_weekly': 9, 'usage_monthly': 7,
                      'limit': 20, 'limit_remaining': 2, 'limit_reset': 'weekly', 'include_byok_in_limit': True},
    }}
    async with dashboard(state) as (page, posts, _):
        await page.get_by_role('button', name='Quotas', exact=True).click()
        media = page.get_by_role('region', name='Media usage')
        weekly = media.locator('[data-media-period="weekly"]')
        cap = media.get_by_role('progressbar', name='OpenRouter media key cap')
        await expect(media.locator('[data-media-period="daily"] .media-usage-spend')).to_have_text('$0.004')
        await expect(weekly.locator('h3')).to_have_css('font-size', '12px')
        await expect(weekly.locator('.media-usage-spend')).to_have_css('font-size', '12px')
        await expect(weekly.locator('.media-usage-spend')).to_have_text('$7.00')
        await expect(weekly).to_contain_text('140.0% used')
        await expect(weekly.get_by_role('progressbar')).to_have_attribute('aria-valuetext', '140.0% used, $2.00 over')
        await expect(cap).to_have_attribute('aria-valuetext', '90.0% used, $2.00 left')
        for meter, segments in [
            (weekly.get_by_role('progressbar'), '7'),
            (media.locator('[data-media-period="monthly"] progress'), '4'),
            (cap, '7'),
        ]:
            await expect(meter).to_have_class('quota-segmented')
            assert await meter.evaluate("el => getComputedStyle(el).getPropertyValue('--quota-segments')") == segments
            assert await meter.evaluate('el => getComputedStyle(el).maskImage') != 'none'
        await expect(media).to_contain_text('Includes BYOK')
        state['openrouter']['media_key'] = None
        await media.get_by_role('button', name='Refresh media usage').click()
        await expect(media.get_by_role('status')).to_contain_text('Showing the last known values.')
        await expect(cap).to_have_attribute('value', '90')
        state['openrouter']['media_key'] = {'usage_daily': 0, 'limit': None}
        await media.get_by_role('button', name='Refresh media usage').click()
        await expect(media.get_by_role('status')).to_contain_text('Updated ')
        state['openrouter']['media_key_configured'] = False
        await media.get_by_role('button', name='Refresh media usage').click()
        await expect(media.get_by_role('status')).to_have_text('No OpenRouter media key configured.')
        await expect(cap).to_have_count(0)
        assert state['openrouter_gets'] == 4
        assert not posts


async def test_openrouter_and_media_key_cap_burn_rate_overlays():
    state = {'pid': 101, 'openrouter': {
        **usage(),
        'current_key': {'usage_daily': 0.5, 'usage_weekly': 4.0, 'usage_monthly': 12.0,
                        'limit': 20, 'limit_remaining': 5, 'limit_reset': 'weekly'},
        'limits': {'daily_limit_usd': 1.0, 'weekly_limit_usd': 5.0, 'monthly_limit_usd': 20.0},
        'media_key_configured': True,
        'media_limits': {'weekly_limit_usd': 5, 'monthly_limit_usd': 10},
        'media_key': {'usage_daily': 0.5, 'usage_weekly': 4.5, 'usage_monthly': 6.0,
                      'limit': 20, 'limit_remaining': 2, 'limit_reset': 'weekly'},
    }}
    async with dashboard(state) as (page, _, __):
        await page.get_by_role('button', name='Quotas', exact=True).click()
        await expect(page.locator('#openrouter-periods .openrouter-meter .quota-pace-overlay')).to_have_count(3)
        media = page.locator('#media-usage-monitor')
        await expect(media.locator('.media-usage-key-cap .quota-pace-overlay')).to_have_count(1)
        await expect(media.locator('.media-usage-key-cap .quota-pace-overlay')).to_have_class('quota-pace-overlay quota-segmented')

        aligned = await page.evaluate('''() => {
            const cap = document.querySelector('#media-usage-monitor .media-usage-key-cap');
            const p = cap.querySelector('progress').getBoundingClientRect();
            const o = cap.querySelector('.quota-pace-overlay').getBoundingClientRect();
            return { dt: Math.abs(p.top - o.top), dl: Math.abs(p.left - o.left), dw: Math.abs(p.width - o.width) };
        }''')
        assert aligned['dt'] <= 1.0 and aligned['dl'] <= 1.0 and aligned['dw'] <= 1.0

        # Lifetime media key cap (limit_reset=None) omits the time-burn overlay.
        state['openrouter']['media_key']['limit_reset'] = None
        await media.get_by_role('button', name='Refresh media usage').click()
        await expect(media.locator('.media-usage-key-cap')).to_contain_text('No scheduled reset')
        await expect(media.locator('.media-usage-key-cap .quota-pace-overlay')).to_have_count(0)
