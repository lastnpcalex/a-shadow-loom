"""Explicit authenticated human review and decisions from the notification bell."""
import asyncio

from fastapi import Body, HTTPException, Request
from fastapi.responses import JSONResponse

from exo.web import loom_auth
from exo.web import admin_auth


def install(app, *, pending_permissions_fn, scrub_surrogates_fn, answer_pending_permission_fn):
    """Add the bell routes. Collaborators are resolved per request so Main's
    current registry and answer path are used."""
    async def require_browser(request):
        # Local processes and machine relays cannot use this human surface.
        if loom_auth.credential(request.scope) == 'browser':
            return
        # EXOLOOM portal: login is verified by Access/the gateway, proven per request.
        if loom_auth.portal_approval(request.scope, await request.body()):
            return
        # Main pairing is retired. Admin's existing secure cookie is shared
        # across ports on this host; keep its direct-network and session gates.
        if (request.url.scheme == 'https' and admin_auth.network_allowed(request.scope)
                and await asyncio.to_thread(admin_auth.store.session,
                                            admin_auth.cookie(request.scope, admin_auth.COOKIE))):
            return
        raise HTTPException(403, 'Sign in to Admin on this host to review requests here, or open the originating page.')

    def pending_request(request_id):
        pending = pending_permissions_fn().get(request_id)
        if not pending or pending.get('response') is not None:
            raise HTTPException(409, 'Request already resolved or no longer active')
        return pending

    @app.get('/api/notification-permissions/{request_id}')
    async def review(request_id: str, request: Request):
        await require_browser(request)
        pending = pending_request(request_id)
        fields =('conv_id', 'run_id', 'parent_id', 'draft_msg_id', 'tool_name', 'tool_input',
                  'input_summary', 'approval_method', 'supports_allow_all', 'risk_level',
                  'risk_reason', 'rule_preview')
        result = {key: pending.get(key) for key in fields}
        if pending.get('push_request') is not None:
            result['push_request'] = pending['push_request']
        result.update(request_id=request_id, supports_allow_all=bool(pending.get('supports_allow_all')))
        return JSONResponse(scrub_surrogates_fn(result), headers={'Cache-Control': 'no-store'})

    @app.post('/api/notification-permissions/{request_id}')
    async def answer(request_id: str, request: Request, data: dict = Body(...)):
        await require_browser(request)
        pending = pending_request(request_id)
        if type(data.get('allow')) is not bool or type(data.get('always', False)) is not bool:
            raise HTTPException(422, 'Approval choices must be booleans')
        if data.get('conv_id') != pending.get('conv_id') or data.get('run_id') != pending.get('run_id'):
            raise HTTPException(409, 'Permission owner changed; review the request again')
        if data.get('always') and not pending.get('supports_allow_all'):
            raise HTTPException(422, 'This request supports one-time approval only')
        if (pending.get('approval_method') == 'loom_file_push' and data.get('allow')
                and data.get('always') and 'grant_dir' in data):
            options = (pending.get('push_request') or {}).get('grant_scope_options') or []
            raw_grant = data['grant_dir']
            if not isinstance(raw_grant, str) or (grant_dir := raw_grant.strip()) not in options:
                raise HTTPException(422, 'Invalid push grant destination')
            data['grant_dir'] = grant_dir
        if not await answer_pending_permission_fn(request_id, data, channel='notification'):
            raise HTTPException(409, 'Request already resolved or no longer active')
        return {'resolved': True, 'allowed': pending['response']['allow']}
