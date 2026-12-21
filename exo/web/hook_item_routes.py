"""Permission-rule, chat-item and Claude Code permission hook HTTP routes.

Main injects the shared database, live permission/generation state and the
hook, presentation and gemini modules so these routes keep their original paths
without importing `server`.
"""

import asyncio
import json
from pathlib import Path
import uuid

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse

from exo.web import loom_auth, loom_instances
from exo.workspace import file_push


def create_hook_item_router(
    *,
    database,
    chat_presentations_mod,
    agent_access_mod,
    permission_rules_mod,
    cc_hook_mod,
    gemini_client_mod,
    canonical_run_id_fn,
    permission_rules_fn,
    active_generations_fn,
    generation_snapshots_fn,
    search_source_id_fn,
    ws_send_fn,
    cc_hook_deps_fn,
) -> APIRouter:
    """Compose permission-rule, chat-item and CC hook routes."""
    router = APIRouter()

    async def _chat_presentation_owner(conv_id: int, run_id: str):
        """Only a live exact run may publish; never infer ownership from focus."""
        run_id = canonical_run_id_fn(run_id)
        if not run_id:
            raise HTTPException(400, 'Exact run identity required')
        if run_id.startswith('gen:'):
            for key, snapshot in list(generation_snapshots_fn().items()):
                if key[0] == conv_id and f'gen:{key[2]}' == run_id:
                    task = active_generations_fn().get(key)
                    if task is None or task.done():
                        break
                    draft_id = snapshot.get('draft_msg_id')
                    message = await database.get_message(draft_id) if draft_id else None
                    if not message or message['conversation_id'] != conv_id or message['role'] != 'assistant':
                        break
                    conv = await database.get_conversation(conv_id)
                    return run_id, snapshot.get('project_dir') or (conv or {}).get('project_dir') or '.', draft_id, None
            raise HTTPException(409, 'Generation is no longer active or has no draft')
        run = await database.get_agent_run(run_id.removeprefix('agent:'))
        if not run or run['conversation_id'] != conv_id or run['status'] != 'running':
            raise HTTPException(409, 'Child run is not active in this conversation')
        if agent_access_mod.sensitive(run):
            raise HTTPException(403, 'Sensitive children require a human-released handoff')
        return run_id, run['project_dir'], None, run

    router._chat_presentation_owner = _chat_presentation_owner

    async def _verified_run_capability(conv_id: int, data: dict, action_label: str):
        run_id, workspace, message_id, child = await _chat_presentation_owner(conv_id, data.get('run_id'))
        # Reuse the server-issued run capability, without invoking history search.
        # Numeric generation IDs alone can be reused after a host restart.
        from search_space.scopes import resolve_scope
        from search_space.index import workspace_key
        capability = resolve_scope(data.get('scope_token'))
        # Name the binding that failed: an agent can only report what this
        # refusal tells it, and a bare 403 sends it guessing at permissions.
        refusal = None
        if not capability:
            refusal = 'missing, expired or already-finished run capability'
        elif capability.conversation_id != conv_id:
            refusal = 'capability belongs to another conversation'
        elif canonical_run_id_fn(capability.run_id) != run_id:
            refusal = 'capability belongs to another run'
        elif capability.workspace_key != workspace_key(workspace):
            refusal = 'capability was issued for a different workspace'
        elif capability.source_id != search_source_id_fn():
            refusal = 'capability belongs to another database'
        if refusal:
            raise HTTPException(403, f'{action_label} requires this live run capability: {refusal}')
        return run_id, workspace, message_id, child

    # ── Permission rules ──

    @router.get("/api/conversations/{conv_id}/permission-rules")
    async def list_permission_rules(conv_id: int):
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        return {"profile": conv.get("permission_profile") or "balanced", "lifetime": "server_session",
                "rules": [permission_rules_mod.public_rule(r) for r in permission_rules_fn().values()
                          if r["conversation_id"] == conv_id]}

    @router.delete("/api/conversations/{conv_id}/permission-rules/{rule_id}")
    async def revoke_permission_rule(conv_id: int, rule_id: str):
        rules = permission_rules_fn()
        rule = rules.get(rule_id)
        if not rule or rule["conversation_id"] != conv_id:
            raise HTTPException(404, "Permission rule not found")
        del rules[rule_id]
        return {"revoked": True}

    # ── Chat items ──

    @router.post('/api/conversations/{conv_id}/chat-items')
    async def api_publish_chat_item(conv_id: int, data: dict = Body(...)):
        run_id, workspace, message_id, child = await _verified_run_capability(
            conv_id, data, 'Chat publication'
        )
        try:
            if not isinstance(data.get('request_id'), str):
                raise ValueError('A UUID request_id is required')
            request_id = str(uuid.UUID(data.get('request_id', '')))
            existing = await chat_presentations_mod.get_item(request_id)
            if existing:
                if existing['conversation_id'] != conv_id or existing['run_id'] != run_id or existing['message_id'] != message_id:
                    raise ValueError('Presentation request belongs to another run')
                return chat_presentations_mod.public_item(existing['item'])
            source_id = data.get('source_id')
            if source_id:
                if not isinstance(source_id, str):
                    raise ValueError('source_id must be an attachment ID')
                if data.get('path') is not None or data.get('content') is not None or data.get('mode') != 'attach':
                    raise ValueError('source_id must be used alone with attach')
                source = await chat_presentations_mod.get_item(source_id)
                if not source or source['conversation_id'] != conv_id or source['item']['mode'] != 'attach':
                    raise ValueError('Attachment source unavailable in this conversation')
                # Sensitive items are never admitted, and children cannot broaden access
                # by copying a selection belonging to a different child.
                if child and source['run_id'] != run_id:
                    raise ValueError('Children may only reuse their own selected attachments')
                item = {**source['item'], 'id': request_id}
            else:
                if child and data.get('path') is not None:
                    target = chat_presentations_mod.workspace_file(workspace, data['path'])
                    if not any(agent_access_mod.contains(p, str(target)) for p in agent_access_mod.scopes(child)[0]):
                        raise ValueError('File is outside the child read scope')
                item = await asyncio.to_thread(chat_presentations_mod.prepare, workspace, {**data, 'request_id': request_id})
            # Recheck ownership after file IO in case cancellation happened while reading.
            await _chat_presentation_owner(conv_id, run_id)
            result = await chat_presentations_mod.save(conv_id, run_id, message_id, item)
        except (ValueError, TypeError, OSError, UnicodeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        if message_id is not None:
            message = await database.get_message(message_id)
            await ws_send_fn(conv_id, {'type': 'chat_item', 'run_id': run_id, 'gen_id': int(run_id.split(':')[1]),
                                       'draft_msg_id': message_id, 'loom_thread_id': message.get('loom_thread_id'),
                                       'parent_id': message.get('parent_id'), 'item': result})
        return result

    @router.get('/api/chat-items/{item_id}/file')
    async def api_download_chat_item(item_id: str, download: bool = False):
        stored = await chat_presentations_mod.get_item(item_id)
        if not stored:
            raise HTTPException(404, 'File reference unavailable')
        item = stored['item']
        try:
            target = await asyncio.to_thread(chat_presentations_mod.download_path, item)
        except (ValueError, OSError) as exc:
            raise HTTPException(404, 'File no longer available') from exc
        # Only validated raster snapshots may render inline. Live files always download.
        inline = item['mode'] == 'attach' and item['kind'] == 'image' and not download
        return FileResponse(target, media_type=item.get('media_type') if inline else 'application/octet-stream',
                            filename=Path(item.get('path') or item['label']).name,
                            content_disposition_type='inline' if inline else 'attachment',
                            headers={'Content-Security-Policy': "sandbox; default-src 'none'",
                                     'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    @router.delete('/api/conversations/{conv_id}/messages/{msg_id}/chat-items/{item_id}')
    async def api_remove_chat_item(conv_id: int, msg_id: int, item_id: str):
        """Human removal of one attachment from a reply. Agents have no delete path."""
        stored = await chat_presentations_mod.get_item(item_id)
        if not stored or stored['conversation_id'] != conv_id or stored['message_id'] != msg_id:
            raise HTTPException(404, 'Attachment not found on this reply')
        # The publication owner decides liveness: a streaming reply can still publish,
        # so its attachments stay until the run ends. Not-live is 400 or 409 only.
        try:
            await _chat_presentation_owner(conv_id, stored['run_id'])
        except HTTPException as exc:
            if exc.status_code not in (400, 409):
                raise
        else:
            raise HTTPException(409, 'Wait for this reply to finish before removing an attachment')
        try:
            await chat_presentations_mod.remove(conv_id, msg_id, item_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {'ok': True, 'id': item_id}

    # ── External File Push Airlock ──

    def _require_browser_session(request: Request) -> None:
        # Grant management is a human decision. Local agent processes reach
        # Main without browser Origin/Referer/Fetch Metadata, so they cannot
        # self-grant an external destination through these routes.
        if not loom_auth.browser_request(request.scope):
            raise HTTPException(403, "Only a browser session can manage push grants.")

    async def _push_grants_workspace(conv_id: int) -> str:
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        return str(Path(conv.get("project_dir") or ".").expanduser().resolve(strict=False))

    @router.get("/api/conversations/{conv_id}/push-grants")
    async def list_push_grants(
        conv_id: int,
        request: Request,
        run_id: str | None = None,
        scope_token: str | None = None,
    ):
        if run_id:
            # Agent MCP callers prove the exact live run with its capability;
            # the owner check already refuses sensitive children.
            _run_id, raw_ws, _message_id, child = await _verified_run_capability(
                conv_id, {"run_id": run_id, "scope_token": scope_token}, "Listing push destinations",
            )
            if child is not None and agent_access_mod.sensitive(child):
                raise HTTPException(403, "Sensitive children require a human-released handoff")
            workspace = str(Path(raw_ws or ".").expanduser().resolve(strict=False))
        else:
            _require_browser_session(request)
            workspace = await _push_grants_workspace(conv_id)
        grants = await database.list_workspace_push_grants(workspace)
        return {
            "workspace": workspace,
            "elevated": loom_instances.is_elevated_workspace(workspace),
            "grants": grants,
        }

    @router.post("/api/conversations/{conv_id}/push-grants", status_code=201)
    async def add_push_grant(conv_id: int, request: Request, data: dict = Body(...)):
        _require_browser_session(request)
        workspace = await _push_grants_workspace(conv_id)
        try:
            dest_dir = await asyncio.to_thread(
                file_push.validate_grant_dir_for_settings,
                workspace,
                data.get("destination_dir") or "",
            )
        except file_push.PushPolicyError as exc:
            raise HTTPException(403, str(exc)) from exc
        except file_push.PushValidationError as exc:
            raise HTTPException(400, str(exc)) from exc
        return await database.add_workspace_push_grant(
            workspace,
            str(dest_dir),
            label=str(data.get("label") or ""),
        )

    @router.delete("/api/conversations/{conv_id}/push-grants/{grant_id}")
    async def delete_push_grant(conv_id: int, grant_id: str, request: Request):
        _require_browser_session(request)
        workspace = await _push_grants_workspace(conv_id)
        deleted = await database.delete_workspace_push_grant(grant_id, workspace=workspace)
        if not deleted:
            raise HTTPException(404, "Push grant not found")
        return {"revoked": True, "id": grant_id}

    @router.post("/api/conversations/{conv_id}/push-files")
    async def api_push_files(conv_id: int, data: dict = Body(...)):
        run_id, workspace, message_id, child_run = await _verified_run_capability(
            conv_id, data, "File push"
        )
        grants = await database.list_workspace_push_grants(workspace)
        try:
            plan = await asyncio.to_thread(
                file_push.plan_push,
                workspace,
                destination_dir=data.get("destination_dir") or "",
                sources=data.get("sources"),
                items=data.get("items"),
                grants=grants,
                child_run=child_run,
            )
        except file_push.PushPolicyError as exc:
            raise HTTPException(403, str(exc)) from exc
        except file_push.PushValidationError as exc:
            raise HTTPException(400, str(exc)) from exc

        async def _run_execute():
            await _chat_presentation_owner(conv_id, run_id)
            try:
                return await asyncio.to_thread(
                    file_push.execute_push, plan, conv_id=conv_id, run_id=run_id
                )
            except file_push.PushPolicyError as exc:
                raise HTTPException(403, str(exc)) from exc
            except (file_push.PushValidationError, OSError) as exc:
                raise HTTPException(400, str(exc)) from exc

        if plan.all_granted:
            files = await _run_execute()
            branch_info = cc_hook_deps_fn().generation_branch_for_scope(conv_id, run_id)
            parent_id = (
                (child_run or {}).get("parent_message_id")
                or branch_info.get("parent_id")
            )
            await database.save_permission_resolution(
                f"push-{uuid.uuid4().hex}",
                conv_id,
                "PushFiles",
                True,
                f"Auto-allowed by workspace push grant ({len(files)} file(s)).",
                source="loom_file_push",
                decision_source="workspace_push_grant",
                run_id=run_id,
                parent_id=parent_id,
                draft_msg_id=message_id,
                permission_scope=run_id,
            )
            return {
                "status": "pushed",
                "approved_by": "workspace_grant",
                "granted_folder": None,
                "files": files,
            }

        if hasattr(gemini_client_mod, "record_hook_activity"):
            gemini_client_mod.record_hook_activity(conv_id, run_id)
        try:
            decision = await cc_hook_mod.run_file_push_approval(
                conv_id=conv_id,
                run_id=run_id,
                message_id=message_id,
                child_run=child_run,
                workspace=workspace,
                plan=plan,
                deps=cc_hook_deps_fn(),
            )
        finally:
            if hasattr(gemini_client_mod, "record_hook_activity"):
                gemini_client_mod.record_hook_activity(conv_id, run_id)

        if not decision.get("allow"):
            return {
                "status": "denied",
                "decision_source": decision.get("decision_source", "user"),
                "message": decision.get("message", "Denied by user in Loom UI"),
                "feedback": decision.get("feedback", ""),
            }

        files = await _run_execute()
        granted_folder = decision.get("granted_folder")
        return {
            "status": "pushed",
            "approved_by": "user_always" if granted_folder else "user_once",
            "granted_folder": granted_folder,
            "files": files,
        }

    # ── Claude Code permission hook ──

    @router.post("/api/cc-permission")
    async def handle_cc_permission(
        data: dict
    ):
        """Body moved to exo.permissions.cc_hook."""
        conv_id = data.get("loom_conv_id", 0)
        permission_scope = str(data.get("permission_scope") or "").strip()
        if not permission_scope and data.get("agent_run_id"):
            permission_scope = f"agent:{data['agent_run_id']}"
        if hasattr(gemini_client_mod, "record_hook_activity"):
            gemini_client_mod.record_hook_activity(conv_id, permission_scope)
        try:
            return await cc_hook_mod.run_cc_permission_hook(
                data,
                deps=cc_hook_deps_fn(),
            )
        finally:
            if hasattr(gemini_client_mod, "record_hook_activity"):
                gemini_client_mod.record_hook_activity(conv_id, permission_scope)

    @router.post("/api/cc-tool-start")
    async def handle_cc_tool_start(data: dict):
        """Receive tool start event from CC hook script, forward to event stream."""
        conv_id = int(data.get("loom_conv_id", 0))
        tool_name = data.get("tool_name", "")
        tool_id = data.get("tool_id", "")
        tool_input = data.get("tool_input", {})
        permission_scope = str(data.get("permission_scope") or "").strip()
        if not permission_scope and data.get("agent_run_id"):
            permission_scope = f"agent:{data['agent_run_id']}"

        print(f"[PERM] Hook tool-start: conv={conv_id} tool={tool_name} id={tool_id}")

        if hasattr(gemini_client_mod, "record_hook_activity"):
            gemini_client_mod.record_hook_activity(conv_id, permission_scope)
        queue = gemini_client_mod.active_queue(conv_id, permission_scope)
        if queue is not None:
            queue.put_nowait({
                "type": "tool_start",
                "name": tool_name,
                "tool_id": tool_id,
            })
            if tool_input:
                queue.put_nowait({
                    "type": "tool_input_delta",
                    "json": json.dumps(tool_input, indent=2),
                    "tool_id": tool_id,
                })
        return {"status": "ok"}

    @router.post("/api/cc-tool-result")
    async def handle_cc_tool_result(data: dict):
        """Receive tool result event from CC hook script, forward to event stream."""
        conv_id = int(data.get("loom_conv_id", 0))
        tool_name = data.get("tool_name", "")
        tool_id = data.get("tool_id", "")
        content = data.get("content", "")
        is_error = data.get("is_error", False)
        permission_scope = str(data.get("permission_scope") or "").strip()
        if not permission_scope and data.get("agent_run_id"):
            permission_scope = f"agent:{data['agent_run_id']}"

        print(f"[PERM] Hook tool-result: conv={conv_id} tool={tool_name} id={tool_id} error={is_error}")

        if hasattr(gemini_client_mod, "record_hook_activity"):
            gemini_client_mod.record_hook_activity(conv_id, permission_scope)
        queue = gemini_client_mod.active_queue(conv_id, permission_scope)
        if queue is not None:
            queue.put_nowait({
                "type": "tool_result",
                "content": content,
                "tool_id": tool_id,
                "is_error": is_error,
            })
        return {"status": "ok"}

    return router
