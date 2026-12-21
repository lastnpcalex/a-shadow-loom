"""Exercise the modular routes and the actual Admin DOM without live services."""
import asyncio
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from exo.metrics import usage_activity
from tests.test_usage_activity import _insert_conversation, _insert_assistant_message


@pytest.fixture
async def admin_client(monkeypatch, tmp_path):
    """Exercise registered Admin routes with an isolated browser gate."""
    import admin_server
    from exo.web import admin_auth, loom_auth

    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'admin-fixture-state'))

    async def fixture_gate(self, scope, receive, send):
        await loom_auth.LoomAccessMiddleware(self.app)(scope, receive, send)

    monkeypatch.setattr(admin_auth.AdminGate, '__call__', fixture_gate)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_server.app),
                                base_url='http://admin.fixture') as client:
        yield client


@pytest.fixture
def activity_api(monkeypatch, isolated_request_sources):
    now = datetime(2026,10,13,12,tzinfo=ZoneInfo('America/Los_Angeles'))
    monkeypatch.setattr(usage_activity,'activity',usage_activity.UsageActivity(clock=lambda:now.timestamp()))
    app=FastAPI()
    app.include_router(usage_activity.router)
    return app,now


async def test_module_routes_and_validation(activity_api):
    app,now=activity_api
    conv=await _insert_conversation()
    await _insert_assistant_message(conv,now.timestamp()-86400,input_tokens=12,output_tokens=8)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        response=await client.get('/api/usage/activity')
        assert response.status_code==200
        assert response.headers['cache-control']=='no-store'
        assert len(response.json()['daily'])==60
        report=(await client.post('/api/usage/snapshots/yesterday')).json()
        assert report['total']==20
        assert report['markdown'].startswith('# My day in tokens')
        assert (await client.post('/api/usage/snapshots/yesterday')).json()==report
        assert (await client.put('/api/usage/settings',json={'timezone':'bad','hour':7,'enabled':True})).status_code==400
        assert (await client.put('/api/usage/settings',json={'timezone':'UTC','hour':9,'enabled':False})).status_code==200


async def test_get_activity_serves_the_cached_snapshot_without_rebuilding(activity_api, monkeypatch):
    app, _now = activity_api
    activity = usage_activity.activity
    await activity.snapshot(force=True)

    async def fail(*_args, **_kwargs):
        raise AssertionError('the read path must not rebuild the snapshot')

    monkeypatch.setattr(activity, 'snapshot', fail)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/usage/activity')
        assert response.status_code == 200
        assert response.json()['periods']


async def test_get_activity_reports_warming_until_first_snapshot(activity_api):
    app, _now = activity_api
    activity = usage_activity.activity
    activity._background_started = True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/usage/activity')
        assert response.status_code == 200
        assert response.json()['status'] == 'warming'
        await activity.snapshot(force=True)
        ready = (await client.get('/api/usage/activity')).json()
        assert ready.get('status') != 'warming'
        assert len(ready['daily']) == 60


async def test_admin_proxy_propagates_validation(monkeypatch, admin_client):
    import admin_server
    async def put(port,path,data):
        assert port==1234
        assert path=='/api/usage/settings'
        assert data=={'timezone':'bad','hour':7,'enabled':True}
        return httpx.Response(400,json={'detail':'Unknown IANA timezone'})
    monkeypatch.setattr(admin_server,'INSTANCES',{'main':{'port':1234}})
    monkeypatch.setattr(admin_server,'_put_instance',put)
    response=await admin_client.put('/api/usage/settings',json={'timezone':'bad','hour':7,'enabled':True})
    assert response.status_code==400
    assert response.headers['cache-control']=='no-store'
    assert response.json()['detail']=='Unknown IANA timezone'


@pytest.mark.parametrize('method,path,transport,data,status,payload', [
    ('POST', '/api/usage/snapshots/yesterday', '_post_instance', None, 201,
     {'total': 20, 'markdown': '# My day in tokens'}),
    ('PUT', '/api/usage/settings', '_put_instance',
     {'timezone': 'America/Los_Angeles', 'hour': 9, 'enabled': False}, 202,
     {'saved': True}),
])
async def test_admin_write_relays_preserve_data_status_and_live_dependencies(
        monkeypatch, admin_client, method, path, transport, data, status, payload):
    import admin_server

    for port in (1234, 5678):
        # Rebind both after router registration and between requests.
        monkeypatch.setattr(admin_server, 'INSTANCES',
                            {'main': {'port': port}, 'other': {'port': 9999}})
        relay = AsyncMock(return_value=httpx.Response(status, json=payload))
        monkeypatch.setattr(admin_server, transport, relay)
        response = await admin_client.request(method, path, json=data)
        assert response.status_code == status
        assert response.json() == payload
        assert response.headers['cache-control'] == 'no-store'
        args = (port, path, data) if data is not None else (port, path)
        relay.assert_awaited_once_with(*args)


@pytest.mark.parametrize('method,path,transport', [
    ('GET', '/api/usage/chart', '_get_instance'),
    ('POST', '/api/usage/snapshots/yesterday', '_post_instance'),
    ('PUT', '/api/usage/settings', '_put_instance'),
])
@pytest.mark.parametrize('failure', ['missing', 'offline', 'invalid', 'timeout'])
async def test_admin_chart_and_write_failures_preserve_fallbacks(
        monkeypatch, admin_client, method, path, transport, failure):
    import admin_server
    from exo.web import admin_usage

    relay = AsyncMock(return_value=httpx.Response(200, text='PRIVATE_FIXTURE'))
    if failure == 'offline':
        relay.side_effect = RuntimeError('PRIVATE_FIXTURE')
    elif failure == 'timeout':
        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()
        relay.side_effect = stalled
        monkeypatch.setattr(admin_usage, '_PROVIDER_USAGE_PROXY_TIMEOUT', .02)
    instances = {'other': {'port': 9999}}
    if failure != 'missing':
        instances['main'] = {'port': 1234}
    monkeypatch.setattr(admin_server, 'INSTANCES', instances)
    monkeypatch.setattr(admin_server, transport, relay)
    async with asyncio.timeout(1):
        response = await admin_client.request(method, path, json={})
    assert response.status_code == 503
    error = ('Main EXO usage chart is unavailable.' if method == 'GET'
             else 'Main EXO usage reports are unavailable.')
    assert response.json() == {'error': error}
    assert 'cache-control' not in response.headers
    assert 'PRIVATE_FIXTURE' not in response.text
    assert relay.await_count == (0 if failure == 'missing' else 1)


@pytest.mark.parametrize('path,valid,error', [
    ('/api/provider-usage', {'providers': [], 'poll_seconds': 300},
     'Main EXO quota monitor is unavailable.'),
    ('/api/usage/activity', {'periods': {}, 'daily': []},
     'Main EXO usage aggregation is unavailable.'),
])
@pytest.mark.parametrize('failure', [None, 'missing', 'http', 'shape', 'invalid', 'offline', 'timeout'])
async def test_admin_read_relays_validate_main_snapshots(
        monkeypatch, admin_client, path, valid, error, failure):
    import admin_server
    from exo.web import admin_usage

    relay = AsyncMock(return_value=httpx.Response(200, json=valid))
    if failure == 'http':
        relay.return_value = httpx.Response(500, json=valid)
    elif failure == 'shape':
        relay.return_value = httpx.Response(200, json={'private': 'PRIVATE_FIXTURE'})
    elif failure == 'invalid':
        relay.return_value = httpx.Response(200, text='PRIVATE_FIXTURE')
    elif failure == 'offline':
        relay.side_effect = RuntimeError('PRIVATE_FIXTURE')
    elif failure == 'timeout':
        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()
        relay.side_effect = stalled
        monkeypatch.setattr(admin_usage, '_PROVIDER_USAGE_PROXY_TIMEOUT', .02)
    instances = {'other': {'port': 9999}}
    if failure != 'missing':
        instances['main'] = {'port': 1234}
    monkeypatch.setattr(admin_server, 'INSTANCES', instances)
    monkeypatch.setattr(admin_server, '_get_instance', relay)
    async with asyncio.timeout(1):
        response = await admin_client.get(path)
    assert response.status_code == (503 if failure else 200)
    assert response.json() == ({'error': error} if failure else valid)
    assert response.headers['cache-control'] == 'no-store'
    assert 'PRIVATE_FIXTURE' not in response.text
    if failure == 'missing':
        relay.assert_not_awaited()
    else:
        relay.assert_awaited_once_with(1234, path, timeout=.02 if failure == 'timeout' else 25.0)


async def test_admin_dashboard_snapshot_and_downloads(activity_api,tmp_path):
    playwright=pytest.importorskip('playwright.async_api')
    app,now=activity_api
    conv=await _insert_conversation()
    await _insert_assistant_message(conv,now.timestamp()-86400,input_tokens=1234,output_tokens=567)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://usage.test') as client:
        async with playwright.async_playwright() as pw:
            browser=await pw.chromium.launch(headless=True)
            try:
                page=await browser.new_page(viewport={'width':390,'height':844},accept_downloads=True)
                errors=[]
                page.on('pageerror',lambda e:errors.append(str(e)))
                async def api(route):
                    request=route.request
                    result=await client.request(request.method,request.url,content=request.post_data,
                        headers={'Content-Type':'application/json'})
                    await route.fulfill(status=result.status_code,body=result.content,content_type='application/json')
                await page.route('**/api/usage/**',api)
                await page.route('http://usage.test/',lambda route:route.fulfill(body='<html><body></body></html>',content_type='text/html'))
                await page.goto('http://usage.test/')
                html=Path('static/admin/index.html').read_text(encoding='utf-8')
                section=html[html.index('<section id="view-usage"'):html.index('<section id="view-activity"')]
                await page.set_content(section)
                await page.add_style_tag(path='static/admin/admin.css')
                await page.add_style_tag(path='static/admin/admin-activity.css')
                await page.add_script_tag(content="function esc(s){return String(s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}")
                await page.add_script_tag(path='static/admin/admin-activity.js')
                await page.evaluate("document.getElementById('view-usage').classList.add('active'); loadUsageActivity({force:true})")
                await playwright.expect(page.locator('.usage-bar')).to_have_count(31)
                await playwright.expect(page.locator('.usage-grid-line')).to_have_count(5)
                await playwright.expect(page.locator('.usage-y-tick')).to_have_count(5)
                await playwright.expect(page.locator('.usage-y-title')).to_have_text('Tokens (thousands)')
                await playwright.expect(page.locator('.usage-x-title')).to_have_text('Date · America/Los_Angeles')
                ticks=await page.locator('.usage-x-tick').all_text_contents()
                assert len(ticks)>=2 and 'Sep' in ticks[0] and 'Oct' in ticks[-1]
                labels=await page.locator('.usage-x-tick').evaluate_all('(nodes)=>nodes.map(n=>({left:n.getBoundingClientRect().left,right:n.getBoundingClientRect().right}))')
                assert all(a['right'] <= b['left'] for a,b in zip(labels,labels[1:]))
                await page.locator('#usage-daily').screenshot(path=str(tmp_path/'chart-axes-mobile.png'))
                await page.set_viewport_size({'width':1280,'height':844})
                await playwright.expect(page.locator('.usage-x-tick')).to_have_count(7)
                await page.set_viewport_size({'width':390,'height':844})
                await playwright.expect(page.locator('.usage-x-tick')).to_have_count(3)
                await page.locator('#usage-chart-period').select_option('day')
                await playwright.expect(page.locator('.usage-bar')).to_have_count(12)
                await playwright.expect(page.locator('.usage-x-title')).to_have_text('Date / time · America/Los_Angeles')
                await page.locator('#usage-chart-period').select_option('week')
                await playwright.expect(page.locator('.usage-bar')).to_have_count(7)
                await page.locator('#usage-chart-period').select_option('year')
                await playwright.expect(page.locator('.usage-bar')).to_have_count(13)
                await playwright.expect(page.locator('.usage-x-title')).to_have_text('Month · America/Los_Angeles')
                await page.locator('#usage-chart-period').select_option('max')
                await playwright.expect(page.locator('.usage-bar')).to_have_count(36)
                await page.locator('#usage-chart-period').select_option('custom')
                await page.locator('#usage-chart-start').fill('2026-10-10')
                await page.locator('#usage-chart-end').fill('2026-10-12')
                await page.locator('#usage-chart-custom button').click()
                await playwright.expect(page.locator('.usage-bar')).to_have_count(3)
                await page.locator('#usage-chart-category').select_option('unlabeled')
                await playwright.expect(page.locator('#usage-chart-status')).to_contain_text('1 requests')
                await page.locator('#usage-chart-group').select_option('provider')
                await playwright.expect(page.locator('#usage-chart-breakdown th').first).to_contain_text('Reported source')
                await page.locator('#usage-chart-colors').select_option('io')
                await playwright.expect(page.locator('.usage-bar-output')).to_have_count(3)
                await playwright.expect(page.locator('#usage-report-preview')).to_contain_text('2026-10-12')
                await playwright.expect(page.locator('#usage-report-card h3')).to_have_text('October 12, 2026')
                await playwright.expect(page.locator('.usage-snapshot-total')).to_contain_text('1,801')
                await playwright.expect(page.locator('.usage-snapshot-stats')).to_contain_text('1,234')
                await playwright.expect(page.locator('.usage-snapshot-stats')).to_contain_text('567')
                await playwright.expect(page.locator('.usage-snapshot footer')).to_contain_text('America/Los_Angeles')
                await page.locator('#usage-report-card').screenshot(path=str(tmp_path/'daily-snapshot-mobile.png'))
                assert await page.locator('#usage-report-card').evaluate('(el)=>el.scrollWidth <= el.clientWidth')
                await page.locator('#btn-usage-yesterday').click()
                await playwright.expect(page.locator('#usage-report-status')).to_contain_text('saved')
                for fmt,ext in [('png','png'),('markdown','md'),('json','json')]:
                    async with page.expect_download() as info:
                        await page.locator(f'[data-usage-export="{fmt}"]').click()
                    download=await info.value
                    assert download.suggested_filename==f'my-day-in-tokens-2026-10-12.{ext}'
                    target=tmp_path/f'report.{ext}'
                    await download.save_as(target)
                    if fmt == 'png':
                        import struct
                        data = target.read_bytes()
                        assert data[:8] == b'\x89PNG\r\n\x1a\n'
                        width, height = struct.unpack('>II', data[16:24])
                        assert width > 300 and height > 400
                        print(f'PNG snapshot: {target}')
                    else:
                        text=target.read_text(encoding='utf-8')
                        assert '1801' in text if fmt=='json' else '1,801' in text
                # A historical footer report keeps its numbers and timestamp,
                # while every user-visible/exported view labels the old method.
                import json
                from exo.core import database as db
                conn = await db.get_db()
                old = {'day':'2026-10-11', 'timezone':str(now.tzinfo),
                    'generated_at':'2026-10-12T07:00:00-07:00', 'input':400, 'output':44,
                    'total':444, 'turns':2, 'counted_turns':2, 'coverage':'reported',
                    'change_pct':None, 'providers':[], 'markdown':'# Original saved report\n444 tokens'}
                raw = json.dumps(old)
                await conn.execute('INSERT INTO usage_activity_reports VALUES (?, ?, ?, ?)',
                    (old['day'],old['timezone'],old['generated_at'],raw))
                await conn.commit()
                await page.locator('#btn-usage-refresh').click()
                await playwright.expect(page.locator('#usage-report-picker')).to_contain_text('old accounting')
                await page.locator('#usage-report-picker').select_option('2026-10-11')
                await playwright.expect(page.locator('.usage-snapshot-eyebrow')).to_contain_text('old accounting')
                await playwright.expect(page.locator('.usage-snapshot-total')).to_contain_text('444')
                await playwright.expect(page.locator('#usage-report-preview')).to_contain_text('Old accounting:')
                async with page.expect_download() as info:
                    await page.locator('[data-usage-export="json"]').click()
                download = await info.value
                await download.save_as(tmp_path/'legacy-report.json')
                downloaded = json.loads((tmp_path/'legacy-report.json').read_text(encoding='utf-8'))
                assert downloaded['accounting'] == 'legacy-footer-v1'
                assert downloaded['total'] == 444 and downloaded['generated_at'] == old['generated_at']
                stored = await conn.execute_fetchall('SELECT payload FROM usage_activity_reports WHERE day=?', (old['day'],))
                assert stored[0][0] == raw
                await page.locator('#usage-timezone').fill('UTC')
                await page.locator('#usage-hour').fill('9')
                await page.locator('#btn-usage-schedule').click()
                await playwright.expect(page.locator('#usage-report-status')).to_have_text('Schedule saved.')
                assert not errors
            finally:
                await browser.close()
