"""Bell review uses explicit authenticated requests, never global tool payloads."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from playwright.async_api import expect

from exo.web import admin_auth
from exo.core import database as db
from exo.web import loom_auth
import server
from tests.test_agent_activity_browser import activity_browser, open_conversation


@pytest.fixture
async def pending(monkeypatch):
    conv = await db.create_conversation('Notification owner', mode='codex')
    item = {'conv_id': conv['id'], 'run_id': 'gen:777', 'tool_name': 'Write',
            'tool_input': {'path': 'review.txt', 'content': 'Exact reviewed contents'},
            'input_summary': 'Write review.txt', 'supports_allow_all': False,
            'response': None, 'event': asyncio.Event()}
    monkeypatch.setattr(server, '_pending_hook_permissions', {'bell-test': item})
    monkeypatch.setattr(server, '_broadcast_permission_resolved', AsyncMock())
    return item


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app, client=('127.0.0.1', 123)),
                            base_url='https://localhost')


@pytest.mark.parametrize('credential', [None, 'relay'])
async def test_bell_review_requires_human_session_even_on_loopback(pending, monkeypatch, credential):
    monkeypatch.setattr(loom_auth, 'credential', lambda scope: credential)
    async with client() as http:
        assert (await http.get('/api/notification-permissions/bell-test')).status_code == 403
        assert (await http.post('/api/notification-permissions/bell-test', json={'allow': True})).status_code == 403
    assert pending['response'] is None


async def test_existing_admin_session_can_review_but_revoked_session_cannot(pending, monkeypatch):
    monkeypatch.setattr(loom_auth, 'credential', lambda scope: None)
    monkeypatch.setattr(admin_auth.store, 'session', lambda token: {'id': 1} if token == 'fixture' else None)
    async with client() as http:
        http.cookies.set(admin_auth.COOKIE, 'fixture')
        review = await http.get('/api/notification-permissions/bell-test')
        assert review.status_code == 200
        assert review.headers['cache-control'] == 'no-store'
        assert review.json()['tool_input'] == pending['tool_input']
        monkeypatch.setattr(admin_auth.store, 'session', lambda token: None)
        assert (await http.post('/api/notification-permissions/bell-test', json={
            'allow': True, 'conv_id': 777, 'run_id': 'gen:777'})).status_code == 403
    assert pending['response'] is None


@pytest.mark.parametrize('allow', [True, False])
async def test_bell_decision_validates_owner_and_first_response_wins(pending, monkeypatch, allow):
    monkeypatch.setattr(loom_auth, 'credential', lambda scope: 'browser')
    answer = {'allow': allow, 'always': False, 'conv_id': pending['conv_id'], 'run_id': 'gen:777', 'feedback': 'User note'}
    async with client() as http:
        for invalid in ({'conv_id': 778}, {'run_id': 'gen:778'}, {'allow': 'true'}, {'always': True}):
            response = await http.post('/api/notification-permissions/bell-test', json={**answer, **invalid})
            assert response.status_code in (409, 422)
            assert pending['response'] is None
        assert (await http.post('/api/notification-permissions/bell-test', json=answer)).status_code == 200
        assert (await http.post('/api/notification-permissions/bell-test', json=answer)).status_code == 409
    assert pending['response']['allow'] is allow
    assert pending['response']['feedback'] == 'User note'
    assert pending['response']['decision_channel'] == 'notification'
    assert pending['event'].is_set()


@pytest.mark.parametrize('allow', [True, False])
async def test_bell_review_and_decision_without_moving_chat(activity_browser, pending, monkeypatch, allow):
    page, conv, user, assistant, runs = activity_browser
    monkeypatch.setattr(loom_auth, 'credential', lambda scope: 'browser')
    await open_conversation(page, conv, assistant)
    before = await page.evaluate('JSON.stringify(State.loomCursor)')
    await page.evaluate("() => addInfoNotification('Background info notice')")
    await page.evaluate("id => handleWSMessage({type:'permission_notice', status:'pending', request_id:'bell-test', conv_id:id})", pending['conv_id'])
    await page.locator('#notif-bell').click()
    card = page.locator('#notif-list .notif-permission')
    await expect(page.locator('#notif-list > section').first).to_have_class('notif-section perm-activity-section')
    await expect(card.get_by_role('button', name='Allow', exact=True)).to_be_visible()
    await expect(card.get_by_role('button', name='Deny', exact=True)).to_be_visible()
    await card.locator('details').click()
    await expect(card).to_contain_text('Exact reviewed contents')
    assert await card.evaluate("el => getComputedStyle(el).borderLeftWidth") == '0px'
    assert await card.evaluate("el => getComputedStyle(el).boxShadow") != 'none'
    await card.locator('input').fill('Bell feedback')
    # A failed decision must remain actionable, not look resolved.
    async def unavailable(route):
        if route.request.method == 'POST':
            await route.fulfill(status=503, json={'detail': 'Fixture temporarily unavailable'})
        else:
            await route.continue_()
    await page.route('**/api/notification-permissions/bell-test', unavailable)
    label = 'Allow' if allow else 'Deny'
    await card.get_by_role('button', name=label, exact=True).click()
    await expect(card.get_by_role('button', name=label, exact=True)).to_be_enabled()
    assert pending['response'] is None
    await page.unroute('**/api/notification-permissions/bell-test', unavailable)
    await card.get_by_role('button', name=label, exact=True).click()
    await expect(card).to_contain_text('Allowed' if allow else 'Denied')
    assert pending['response']['allow'] is allow
    assert pending['response']['feedback'] == 'Bell feedback'
    assert before == await page.evaluate('JSON.stringify(State.loomCursor)')
    assert conv['id'] == await page.evaluate('State.currentConvId')



def _portal_gateway():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('exo_gateway_fixture', Path(__file__).parents[1] / 'exoloom-portal' / 'gateway.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Gateway('fixture-only-' + 'p' * 64, None)


async def test_portal_gateway_proof_allows_bell_review_like_tailscale(pending, monkeypatch, tmp_path):
    from pathlib import Path
    if not (Path(__file__).parents[1] / 'exoloom-portal' / 'gateway.py').is_file():
        pytest.skip('exoloom-portal package is excluded from public checkout')
    import json
    import uuid
    key = tmp_path / 'bridge.key'
    key.write_text('fixture-only-' + 'p' * 64, encoding='utf-8')
    monkeypatch.setenv('LOOM_PORTAL_BRIDGE_KEY', str(key))
    monkeypatch.setattr(loom_auth, 'credential', lambda scope: None)
    monkeypatch.setattr(admin_auth.store, 'session', lambda token: None)
    gateway = _portal_gateway()
    path = '/api/notification-permissions/bell-test'
    portal = {'host': loom_auth.PORTAL_HOST, 'x-forwarded-host': loom_auth.PORTAL_HOST}

    def proven(method, body=b'', **patch):
        return {**portal, **gateway.approval_headers(method, path, str(uuid.uuid4()), body), **patch}

    async with client() as http:
        review = await http.get(path, headers=proven('GET'))
        assert review.status_code == 200 and review.json()['tool_input'] == pending['tool_input']
        replay = proven('GET')
        assert (await http.get(path, headers=replay)).status_code == 200
        assert (await http.get(path, headers=replay)).status_code == 403  # single-use
        assert (await http.get(path, headers=portal)).status_code == 403  # proxy headers alone
        assert (await http.get(path, headers=proven('GET', host='localhost'))).status_code == 403
        assert (await http.get(path, headers=proven('POST'))).status_code == 403  # method bound
        body = json.dumps({'allow': True, 'conv_id': pending['conv_id'], 'run_id': 'gen:777'}).encode()
        tampered = json.dumps({'allow': True, 'always': True, 'conv_id': pending['conv_id'], 'run_id': 'gen:777'}).encode()
        sent = {**proven('POST', body), 'content-type': 'application/json'}
        assert (await http.post(path, content=tampered, headers=sent)).status_code == 403  # body bound
        assert pending['response'] is None
        answer = await http.post(path, content=body, headers={**proven('POST', body), 'content-type': 'application/json'})
        assert answer.status_code == 200 and pending['response']['allow'] is True
    monkeypatch.setenv('LOOM_PORTAL_BRIDGE_KEY', str(tmp_path / 'missing.key'))
    assert not loom_auth.portal_approval({'client': ('127.0.0.1', 1), 'headers': [], 'path': path}, b'')
