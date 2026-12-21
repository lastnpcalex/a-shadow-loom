"""Permission bridge state, resolution, and socket delivery helpers.

Extracted from ``server.py``. Live server state (pending permissions, remembered
rules, active generations, snapshots, WebSockets, event router/sequencer) is
injected through keyword-only parameters so ``server.py`` never needs to be
imported here and test monkeypatches on ``server`` continue to take effect.
"""

import asyncio
import json
import os
import uuid

from exo.core import database as _database
from exo.permissions import permission_rules
from exo.providers import claude_client as _claude_client
from exo.runtime import agent_access
from exo.runtime.event_router import LoomEventEnvelope, canonical_run_id
from exo.web import loom_auth
from exo.workspace.workspace_integrity import revalidate_integrity

_PERMISSION_WAIT_MARGIN_SECONDS = 30
_PERMISSION_DEFAULT_WAIT_SECONDS = 24 * 60 * 60


def _stable_json(value) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        return str(value)


def _permission_fingerprint(tool_name: str, tool_input, approval_method: str = "") -> str:
    """Stable key for the exact permission request a Loom approval grants."""
    method = str(approval_method or "")
    tool = str(tool_name or "Unknown")
    if method == "item/permissions/requestApproval":
        requested = {}
        if isinstance(tool_input, dict):
            for key in ("permissions", "requestedPermissions", "requested_permissions"):
                if isinstance(tool_input.get(key), dict):
                    requested = tool_input[key]
                    break
        return f"{method}:{_stable_json(requested)}"
    if method == "item/fileChange/requestApproval":
        return f"{method}:{_stable_json(tool_input)}"
    if method == "item/commandExecution/requestApproval":
        command = ""
        if isinstance(tool_input, dict):
            command = str(tool_input.get("command") or tool_input.get("cmd") or tool_input.get("execCommand") or "")
            if not command and isinstance(tool_input.get("argv"), list):
                command = " ".join(str(part) for part in tool_input["argv"])
        return f"{method}:{command or _stable_json(tool_input)}"
    if method:
        return f"{method}:{tool}"
    return tool


def _permission_scope_gen_id(permission_scope: str) -> int | None:
    scope = str(permission_scope or "")
    if not scope.startswith("gen:"):
        return None
    try:
        return int(scope.split(":", 1)[1])
    except ValueError:
        return None


def _permission_policy_shadow_enabled() -> bool:
    """Run the formal-policy runtime beside the legacy gate without enforcing it."""
    return str(os.environ.get("LOOM_PERMISSION_POLICY_SHADOW", "1")).strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _permission_wait_limit(source: str, *, claude_client_mod=None) -> int:
    """Seconds Loom keeps a request open, bounded by the caller's own limit."""
    cc = _claude_client if claude_client_mod is None else claude_client_mod
    if source == "claude_code":
        return cc.PERMISSION_HOOK_TIMEOUT_SECONDS - _PERMISSION_WAIT_MARGIN_SECONDS
    return _PERMISSION_DEFAULT_WAIT_SECONDS


def _permission_scope_for_active_generation(
    conv_id: int,
    explicit_scope: str = "",
    *,
    active_generations: dict,
) -> str:
    """Return the branch-generation scope for remembered permissions."""
    explicit = str(explicit_scope or "").strip()
    if explicit:
        return explicit
    active = [
        gk for gk, task in active_generations.items()
        if gk[0] == conv_id and not task.done()
    ]
    if len(active) == 1:
        return f"gen:{active[0][2]}"
    return "manual"


def _generation_branch_for_scope(
    conv_id: int,
    permission_scope: str,
    *,
    generation_snapshots: dict,
) -> dict:
    """Return branch identifiers for a generation-scoped permission request."""
    gen_id = _permission_scope_gen_id(permission_scope)
    if gen_id is None:
        return {}
    for key, snapshot in generation_snapshots.items():
        if key[0] == conv_id and key[2] == gen_id:
            return {
                "gen_id": gen_id,
                "parent_id": snapshot.get("parent_id"),
                "draft_msg_id": snapshot.get("draft_msg_id"),
                "client_instance_id": snapshot.get("client_instance_id"),
            }
    return {"gen_id": gen_id}


async def _permission_context(
    conv: dict,
    scope: str,
    child: dict | None = None,
    *,
    db=None,
    generation_branch_for_scope_fn=None,
    generation_snapshots: dict | None = None,
) -> dict:
    database = _database if db is None else db
    if generation_branch_for_scope_fn is not None:
        branch = generation_branch_for_scope_fn(conv["id"], scope)
    else:
        branch = _generation_branch_for_scope(
            conv["id"], scope, generation_snapshots=generation_snapshots or {}
        )
    root = str((child or {}).get("project_dir") or conv.get("project_dir") or "")
    anchor = (child or {}).get("parent_message_id")
    if not child:
        anchor = branch.get("draft_msg_id") or branch.get("parent_id")
        if not anchor and scope.startswith("gen:"):
            lease = await database.get_generation_lease(scope)
            if lease and lease["conv_id"] == conv["id"] and not lease.get("released_at"):
                anchor = lease.get("draft_msg_id") or lease.get("user_msg_id")
    ancestors = await database.get_message_ancestor_ids(conv["id"], anchor) if anchor else set()
    return {
        "workspace": permission_rules.workspace_identity(root),
        "branch_id": anchor if anchor in ancestors else None,
        "ancestor_ids": ancestors,
        "conversation_id": conv["id"],
    }


def _remember_permission_rule(pending: dict, *, permission_rules_store: dict) -> bool:
    candidate = pending.get("rule_candidate")
    if not candidate or not pending.get("supports_allow_all"):
        return False
    # Repeated approval of the same capability does not grow the cache.
    for rule in permission_rules_store.values():
        if all(
            rule.get(k) == candidate.get(k)
            for k in ("conversation_id", "workspace", "branch_id", "shape")
        ):
            return True
    rule_id = str(uuid.uuid4())
    permission_rules_store[rule_id] = {"id": rule_id, **candidate}
    return True


async def _broadcast_permission_resolved(
    request_id: str,
    pending: dict,
    *,
    allow: bool,
    feedback: str,
    decision_source: str,
    permission_scope: str,
    websocket=None,
    ws_broadcast_all_fn,
    event_router,
    event_sequencer,
    active_websockets: dict,
    find_client_websocket_fn,
) -> None:
    """Tell subscribed pages a request is settled so its card stops accepting clicks."""
    pending_conv_id = int(pending["conv_id"])
    await ws_broadcast_all_fn({
        "type": "permission_notice",
        "request_id": request_id,
        "conv_id": pending_conv_id,
        "status": "resolved",
    })
    resolved = LoomEventEnvelope.from_payload(
        {
            "type": "permission_resolved",
            "request_id": request_id,
            "allowed": allow,
            "conv_id": pending_conv_id,
            "permission_scope": permission_scope,
            "feedback": feedback,
            "decision_source": decision_source,
        },
        conversation_id=pending_conv_id,
        run_id=pending.get("run_id")
        or (permission_scope if permission_scope.startswith(("gen:", "agent:")) else None),
        parent_id=pending.get("parent_id"),
        draft_id=pending.get("draft_msg_id"),
        client_instance_id=pending.get("client_instance_id"),
        sequence=event_sequencer.next(
            canonical_run_id(
                pending.get("run_id")
                or (permission_scope if permission_scope.startswith(("gen:", "agent:")) else None)
            ),
            pending_conv_id,
        ),
    )
    recipients = event_router.recipients(
        resolved, active_websockets.get(pending_conv_id, set())
    )
    origin = find_client_websocket_fn(pending_conv_id, pending.get("client_instance_id"))
    if origin is not None:
        recipients.add(origin)  # The request can precede this page's run subscription.
    if websocket is not None:
        recipients.add(websocket)  # Acknowledge the answering chat page.
    for target in list(recipients):
        try:
            await target.send_json(resolved.as_dict())
        except Exception:
            active_websockets.get(pending_conv_id, set()).discard(target)
            event_router.unregister(target)


async def _answer_pending_permission(
    request_id: str,
    data: dict,
    *,
    websocket=None,
    channel: str | None = None,
    db=None,
    pending_hook_permissions: dict,
    permission_scope_for_active_generation_fn,
    remember_permission_rule_fn,
    broadcast_permission_resolved_fn,
) -> bool:
    """Shared first-response-wins resolver; callers establish UI authority.

    ``decision_source`` stays "user" (providers such as Goose key on it);
    ``decision_channel`` records which authenticated surface answered.
    """
    database = _database if db is None else db
    pending = pending_hook_permissions.get(request_id)
    if not pending or pending.get("response") is not None or pending.get("resolving"):
        return False
    pending["resolving"] = True
    new_grant_id = None
    try:
        allow = bool(data.get("allow", False))
        feedback = str(data.get("feedback") or "").strip()[:4000]
        integrity = pending.get("integrity_check")
        integrity_error = await asyncio.to_thread(revalidate_integrity, integrity) if allow and integrity else ""
        if integrity_error:
            allow = False
            feedback = integrity_error
        resolution_source = "loom_policy" if integrity_error else "user"
        if channel is None:
            channel = "browser" if websocket is not None else "unknown"
        pending_conv_id = int(pending["conv_id"])
        permission_scope = pending.get("permission_scope") or permission_scope_for_active_generation_fn(pending_conv_id)
        always = bool(data.get("always")) and bool(
            pending.get("supports_allow_all", True)
        )
        is_push = pending.get("approval_method") == "loom_file_push"
        chosen_grant_dir = None
        if allow and always and is_push:
            push_req = pending.get("push_request") or {}
            options = list(push_req.get("grant_scope_options") or [])
            raw_grant = data.get("grant_dir")
            chosen = (
                str(push_req.get("default_grant_dir") or "").strip()
                if raw_grant is None
                else str(raw_grant).strip()
            )
            if not chosen or chosen not in options or not push_req.get("workspace"):
                return False
            chosen_grant_dir = chosen
        if pending_hook_permissions.get(request_id) is not pending or pending.get("response") is not None:
            return False
        if chosen_grant_dir is not None:
            # Keep the ID even if persistence is cancelled after SQLite commits.
            new_grant_id = uuid.uuid4().hex
            await database.add_workspace_push_grant(
                pending["push_request"]["workspace"], chosen_grant_dir, grant_id=new_grant_id,
            )
            if pending_hook_permissions.get(request_id) is not pending or pending.get("response") is not None:
                return False
            remembered = True
        else:
            remembered = allow and always and (not is_push) and remember_permission_rule_fn(pending)
        pending["response"] = {
            "allow": allow,
            "always": False,
            "remembered": bool(remembered),
            "granted_folder": chosen_grant_dir,
            "feedback": feedback,
            "decision_source": resolution_source,
            "decision_channel": channel,
        }
        new_grant_id = None
        pending["event"].set()
        await database.save_permission_resolution(
            request_id,
            pending_conv_id,
            pending.get("tool_name") or "Unknown",
            allow,
            feedback,
            source=pending.get("source") or "loom_permission_hook",
            decision_source=resolution_source,
            decision_channel=channel,
            run_id=pending.get("run_id"),
            parent_id=pending.get("parent_id"),
            draft_msg_id=pending.get("draft_msg_id"),
            permission_scope=permission_scope,
        )
        # Also clean up from DB
        await database.delete_pending_permission(request_id)
        await broadcast_permission_resolved_fn(
            request_id,
            pending,
            allow=allow,
            feedback=feedback,
            decision_source=resolution_source,
            permission_scope=permission_scope,
            websocket=websocket,
        )
        return True
    finally:
        try:
            if new_grant_id is not None:
                # A grant that was already saved under another ID still belongs to its original approval.
                await asyncio.shield(database.delete_workspace_push_grant(new_grant_id))
        finally:
            pending.pop("resolving", None)


async def _resolve_pending_permissions_for_scope(
    conv_id: int,
    permission_scope: str,
    *,
    message: str,
    decision_source: str = "loom_lifecycle",
    db=None,
    pending_hook_permissions: dict,
) -> None:
    """Finish unresolved approvals without impersonating a user denial.

    ACP permission requests are long-lived HTTP calls.  When their owning
    generation ends, wake those calls with a lifecycle result before removing
    the durable pending row.  Selecting a provider's reject option is reserved
    for an actual Deny click in Loom.
    """
    database = _database if db is None else db
    for request_id, pending in list(pending_hook_permissions.items()):
        if (
            pending.get("conv_id") != conv_id
            or pending.get("permission_scope") != permission_scope
            or pending.get("response") is not None
        ):
            continue
        pending["response"] = {
            "allow": False,
            "always": False,
            "feedback": message,
            "decision_source": decision_source,
        }
        # Wake the provider bridge before persistence. Database shutdown or a
        # transient lock must not strand the adapter until its HTTP timeout.
        pending["event"].set()
        try:
            await database.save_permission_resolution(
                request_id,
                conv_id,
                pending.get("tool_name") or "Unknown",
                False,
                message,
                source=pending.get("source") or "loom_permission_hook",
                decision_source=decision_source,
                run_id=pending.get("run_id"),
                parent_id=pending.get("parent_id"),
                draft_msg_id=pending.get("draft_msg_id"),
                permission_scope=permission_scope,
            )
            await database.delete_pending_permission(request_id)
        except Exception as exc:
            print(
                f"[PERM] Failed to persist {decision_source} outcome for "
                f"{request_id}: {exc}"
            )


async def _permission_socket_is_on_exact_draft(
    websocket,
    conv_id: int,
    draft_msg_id: int | str | None,
    *,
    db=None,
) -> bool:
    """Allow recovery on the owning draft, never an observing descendant."""
    if draft_msg_id is None:
        return False
    client_instance_id = str(
        getattr(websocket, "_client_instance_id", "") or ""
    ).strip()
    if not client_instance_id:
        return False
    database = _database if db is None else db
    cursor = await database.get_client_loom_cursor(conv_id, client_instance_id)
    return bool(
        cursor
        and cursor.get("leaf_message_id") is not None
        and str(cursor["leaf_message_id"]) == str(draft_msg_id)
    )


async def _permission_socket_can_recover(
    websocket,
    conv_id,
    run_id,
    draft_msg_id,
    *,
    event_router,
    websocket_can_subscribe_run_fn,
    permission_socket_is_on_exact_draft_fn,
) -> bool:
    """Child controls are conversation-scoped; parent approvals remain draft-exact."""
    if str(run_id or "").startswith("agent:"):
        return (
            run_id in event_router.subscriptions(websocket)
            and await websocket_can_subscribe_run_fn(websocket, conv_id, run_id)
        )
    return await permission_socket_is_on_exact_draft_fn(websocket, conv_id, draft_msg_id)


async def _child_permission_response_authorized(
    websocket,
    conv_id,
    pending,
    *,
    find_client_websocket_fn,
    permission_socket_can_recover_fn,
) -> bool:
    if int(pending.get("conv_id") or 0) != int(conv_id):
        return False
    origin_id = str(pending.get("client_instance_id") or "")
    if origin_id:
        if origin_id == str(getattr(websocket, "_client_instance_id", "") or ""):
            return True
        if find_client_websocket_fn(conv_id, origin_id) is not None:
            return False
    return await permission_socket_can_recover_fn(
        websocket, conv_id, pending.get("run_id") or pending.get("permission_scope"), None
    )


async def _send_pending_permissions_to_socket(
    websocket,
    conv_id: int,
    *,
    only_new: bool = False,
    db=None,
    event_router,
    event_sequencer,
    pending_hook_permissions: dict,
    find_client_websocket_fn,
    permission_socket_can_recover_fn,
    generation_branch_for_scope_fn,
    scrub_surrogates_fn,
) -> None:
    """Replay only permissions visible to this socket's explicit runs."""
    database = _database if db is None else db
    try:
        rows = await database.get_pending_permissions_for_conv(conv_id)
    except Exception as exc:
        print(f"[WS] Could not load pending permissions for conv={conv_id}: {exc}")
        return
    subscriptions = event_router.subscriptions(websocket)
    delivered = getattr(websocket, "_delivered_permission_ids", set())
    for row in rows:
        if only_new and row.get("request_id") in delivered:
            continue
        pending = pending_hook_permissions.get(row.get("request_id"), {})
        if pending.get("response") is not None:
            continue
        permission_scope = (
            pending.get("permission_scope")
            or row.get("permission_scope")
            or ""
        )
        raw_run_id = pending.get("run_id") or row.get("run_id")
        if raw_run_id is None and permission_scope.startswith(("gen:", "agent:")):
            raw_run_id = permission_scope
        run_id = canonical_run_id(raw_run_id)
        if run_id and run_id.startswith("agent:"):
            child = await database.get_agent_run(run_id.split(":", 1)[1])
            if child and agent_access.sensitive(child) and not loom_auth.browser_request(getattr(websocket, "scope", {})):
                continue
        origin_client_id = (
            pending.get("client_instance_id")
            or row.get("client_instance_id")
            or ""
        )
        websocket_client_id = str(
            getattr(websocket, "_client_instance_id", "") or ""
        )
        if origin_client_id:
            if str(origin_client_id) != websocket_client_id:
                origin_connected = (
                    find_client_websocket_fn(conv_id, origin_client_id) is not None
                )
                if origin_connected or not await permission_socket_can_recover_fn(
                    websocket, conv_id, run_id, row.get("draft_msg_id")
                ):
                    continue
        elif run_id is not None and run_id not in subscriptions:
            continue
        payload = {
            "type": "permission_request",
            "request_id": row.get("request_id"),
            "conv_id": conv_id,
            "tool_name": pending.get("tool_name") or row.get("tool_name"),
            "tool_input": pending.get("tool_input") or row.get("tool_input"),
            "input_summary": pending.get("input_summary") or row.get("input_summary"),
            "approval_method": pending.get("approval_method", ""),
            "permission_scope": permission_scope,
            "source": pending.get("source") or row.get("source") or "",
            "parent_id": pending.get("parent_id") or row.get("parent_id"),
            "draft_msg_id": pending.get("draft_msg_id") or row.get("draft_msg_id"),
            "client_instance_id": pending.get("client_instance_id") or row.get("client_instance_id"),
            "supports_allow_all": pending.get("supports_allow_all", False),
            "rule_preview": pending.get("rule_preview", "This request supports one-time approval only."),
            "policy": pending.get("policy"),
            "risk_level": pending.get("risk_level", ""),
            "risk_reason": pending.get("risk_reason", ""),
        }
        push_request = pending.get("push_request") or (
            row.get("tool_input").get("push_request")
            if isinstance(row.get("tool_input"), dict)
            else None
        )
        if push_request is not None:
            payload["push_request"] = push_request
        payload.update(generation_branch_for_scope_fn(conv_id, permission_scope))
        envelope = LoomEventEnvelope.from_payload(
            payload,
            conversation_id=conv_id,
            run_id=run_id,
            draft_id=payload.get("draft_msg_id"),
            parent_id=payload.get("parent_id"),
            client_instance_id=payload.get("client_instance_id"),
            sequence=event_sequencer.next(run_id, conv_id),
        )
        try:
            await websocket.send_json(scrub_surrogates_fn(envelope.as_dict()))
            delivered.add(row.get("request_id"))
            websocket._delivered_permission_ids = delivered
        except Exception as exc:
            print(f"[WS] Failed to replay permission {row.get('request_id')}: {exc}")
