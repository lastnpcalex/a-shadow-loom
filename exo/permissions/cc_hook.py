"""Claude Code permission hook intake: normalizes a hook request, routes it to the
UI, waits for an answer, and resolves or broadcasts it. Registries, routers and
websocket state belong to Main and arrive as callbacks."""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, MutableMapping

from dataclasses import replace as dataclass_replace
from exo.core import database as db
from exo.permissions import permission_policy as permission_policy_model
from exo.permissions import permission_rules
from exo.runtime import agent_access
from exo.runtime.event_router import LoomEventEnvelope
from exo.runtime.event_router import canonical_run_id
from exo.web import loom_auth
from exo.web import loom_instances
from exo.workspace.workspace_integrity import prepare_integrity_check
from exo.workspace.workspace_integrity import revalidate_integrity
from collections import OrderedDict
from pathlib import Path
import asyncio
import json
import time
import uuid


_ACTIVE_PERMISSION_COUNTS: dict[tuple[int, str], int] = {}


def _permission_key(
    conv_id: int | str | None, permission_scope: str | None = ""
) -> tuple[int, str]:
    try:
        cid = int(conv_id or 0)
    except (TypeError, ValueError):
        cid = 0
    return (cid, str(permission_scope or "").strip())


def has_active_permission(
    conv_id: int | str | None, permission_scope: str | None = ""
) -> bool:
    """Return True while a hooked permission request is awaiting a decision."""
    cid, scope = _permission_key(conv_id, permission_scope)
    if scope:
        return _ACTIVE_PERMISSION_COUNTS.get((cid, scope), 0) > 0
    return any(
        count > 0
        for (c, _s), count in _ACTIVE_PERMISSION_COUNTS.items()
        if c == cid
    )


@dataclass(frozen=True)
class TurnDeps:
    """What this handler needs from the running server."""

    active_websockets: MutableMapping
    broadcast_permission_resolved: Callable[..., Any]
    destructive_git_command_reason: Callable[..., Any]
    event_router: Any
    event_sequencer: Any
    find_client_websocket: Callable[..., Any]
    generation_branch_for_scope: Callable[..., Any]
    pending_hook_permissions: MutableMapping
    permission_context: Callable[..., Any]
    permission_fingerprint: Callable[..., Any]
    permission_rules: MutableMapping
    permission_scope_for_active_generation: Callable[..., Any]
    permission_socket_can_recover: Callable[..., Any]
    permission_wait_limit: Callable[..., Any]
    scrub_surrogates: Callable[..., Any]
    unsafe_shell_command_reason: Callable[..., Any]
    ws_broadcast_all: Callable[..., Any]


# Workspace-isolation and child-access refusals are deterministic for the same run
# and input, so a repeat is answered from memory instead of checked again. The
# memory is bounded and lost on restart by design. It can only refuse, never allow.
_REFUSED_CALLS: "OrderedDict[tuple[int, str], OrderedDict[str, None]]" = OrderedDict()
_REFUSED_RUNS_MAX = 256
_REFUSED_CALLS_PER_RUN_MAX = 128
_REPEAT_REFUSAL = (
    "Refused earlier in this run with the same input, and the refusal still stands. "
    "Stop and report it to the user instead of retrying."
)


def _refusal_key(conv_id, permission_scope, tool_name, tool_input):
    # Only real runs are remembered. The "manual" fallback scope is not a run.
    if not str(permission_scope or "").startswith(("gen:", "agent:")):
        return None
    body = json.dumps(tool_input, sort_keys=True, ensure_ascii=False, default=str)
    return (conv_id, permission_scope), f"{tool_name}\n{body}"


def _earlier_refusal(conv_id, permission_scope, tool_name, tool_input) -> bool:
    key = _refusal_key(conv_id, permission_scope, tool_name, tool_input)
    return key is not None and key[1] in _REFUSED_CALLS.get(key[0], {})


def _remember_refusal(conv_id, permission_scope, tool_name, tool_input) -> None:
    key = _refusal_key(conv_id, permission_scope, tool_name, tool_input)
    if key is None:
        return
    run, call = key
    calls = _REFUSED_CALLS.setdefault(run, OrderedDict())
    calls[call] = None
    calls.move_to_end(call)
    while len(calls) > _REFUSED_CALLS_PER_RUN_MAX:
        calls.popitem(last=False)
    _REFUSED_CALLS.move_to_end(run)
    while len(_REFUSED_CALLS) > _REFUSED_RUNS_MAX:
        _REFUSED_CALLS.popitem(last=False)


async def _audit_refusal(request_id, conv_id, action, permission_scope, kind) -> None:
    """Record a refusal. These return before the policy audit, so they need their own row."""
    print(f"[PERM] Refused ({kind}): conv={conv_id} scope={permission_scope or '-'} tool={action.tool_name}")
    try:
        await db.save_permission_policy_audit(
            request_id, conv_id,
            {"mode": "enforced", "legacy_outcome": "not_evaluated",
             "decision": f"refused_{kind}", "action": action.audit_dict()},
            run_id=canonical_run_id(permission_scope if permission_scope.startswith(("gen:", "agent:")) else None),
            permission_scope=permission_scope,
        )
    except Exception as exc:
        print(f"[PERM] Refusal audit failed: {type(exc).__name__}")


def _sanitize_json_strings(obj):
    """Replace lone surrogates so WebSocket JSON serialization cannot fail."""
    if isinstance(obj, str):
        return obj.encode("utf-8", errors="replace").decode("utf-8")
    if isinstance(obj, dict):
        return {k: _sanitize_json_strings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_strings(v) for v in obj]
    return obj


async def _dispatch_and_wait_permission(
    *,
    request_id: str,
    conv_id: int,
    tool_name: str,
    tool_input: Any,
    input_summary: str,
    permission_scope: str,
    permission_run_id: str | None,
    source: str,
    perm_msg: dict,
    pending_entry: dict,
    child_run: dict | None,
    deps: TurnDeps,
    preserve_always: bool = False,
) -> dict:
    """Persist, broadcast to owning sockets, and wait for a human or lifecycle resolution."""
    await db.save_pending_permission(
        request_id,
        conv_id,
        tool_name,
        tool_input,
        input_summary,
        run_id=permission_run_id,
        parent_id=perm_msg.get("parent_id"),
        draft_msg_id=perm_msg.get("draft_msg_id"),
        client_instance_id=perm_msg.get("client_instance_id"),
        permission_scope=permission_scope,
        source=source,
    )
    print(f"[PERM] Persisted permission request to DB: {request_id}")

    perm_active_key = _permission_key(conv_id, permission_scope)
    _ACTIVE_PERMISSION_COUNTS[perm_active_key] = (
        _ACTIVE_PERMISSION_COUNTS.get(perm_active_key, 0) + 1
    )
    perm_data = None
    try:
        deps.pending_hook_permissions[request_id] = pending_entry

        permission_event = LoomEventEnvelope.from_payload(
            perm_msg,
            conversation_id=conv_id,
            run_id=permission_run_id,
            draft_id=perm_msg.get("draft_msg_id"),
            parent_id=perm_msg.get("parent_id"),
            client_instance_id=perm_msg.get("client_instance_id"),
            sequence=deps.event_sequencer.next(permission_run_id, conv_id),
        )
        recipients = deps.event_router.recipients(
            permission_event, deps.active_websockets.get(conv_id, set())
        )
        origin_client_id = str(perm_msg.get("client_instance_id") or "").strip()
        if origin_client_id:
            origin = deps.find_client_websocket(conv_id, origin_client_id)
            if origin is not None:
                recipients = {origin}
            else:
                recipients = {
                    ws
                    for ws in recipients
                    if await deps.permission_socket_can_recover(
                        ws, conv_id, permission_run_id, perm_msg.get("draft_msg_id")
                    )
                }
        sent_count = 0
        for ws in list(recipients):
            try:
                if child_run and agent_access.sensitive(child_run) and not loom_auth.browser_request(getattr(ws, "scope", {})):
                    continue
                await ws.send_json(deps.scrub_surrogates(permission_event.as_dict()))
                sent_count += 1
            except Exception as exc:
                print(f"[PERM] Failed to send scoped permission to conv={conv_id}: {exc}")
                deps.active_websockets.get(conv_id, set()).discard(ws)
                deps.event_router.unregister(ws)
        print(f"[PERM] Routed permission_request to {sent_count} subscribed websocket(s)")
        await deps.ws_broadcast_all({
            "type": "permission_notice",
            "request_id": request_id,
            "conv_id": conv_id,
            "status": "pending",
            "message_id": perm_msg.get("draft_msg_id") or perm_msg.get("parent_id"),
        })
        if str(permission_run_id or "").startswith("gen:"):
            run_identity = LoomEventEnvelope.from_payload(
                {"type": "permission_run", "request_id": request_id},
                conversation_id=conv_id, run_id=permission_run_id, scope="conversation",
            ).as_dict()
            for ws in list(deps.active_websockets.get(conv_id, set())):
                if not await deps.permission_socket_can_recover(
                    ws, conv_id, permission_run_id, perm_msg.get("draft_msg_id")
                ):
                    continue
                try:
                    await ws.send_json(deps.scrub_surrogates(run_identity))
                except Exception as exc:
                    print(f"[PERM] Failed to send run identity to conv={conv_id}: {exc}")

        await db.mark_permission_broadcasted(request_id)

        _PERM_TOTAL_DEADLINE = deps.permission_wait_limit(source)
        _PERM_POLL_INTERVAL = 30

        elapsed = 0
        user_response = None
        decision_source = ""
        while elapsed < _PERM_TOTAL_DEADLINE:
            perm_data = deps.pending_hook_permissions.get(request_id)
            if not perm_data:
                decision_source = "loom_lifecycle"
                break
            if perm_data.get("response") is not None:
                user_response = perm_data["response"]
                decision_source = str(
                    user_response.get("decision_source") or "user"
                )
                deps.pending_hook_permissions.pop(request_id, None)
                break

            wait = min(_PERM_POLL_INTERVAL, _PERM_TOTAL_DEADLINE - elapsed)
            try:
                await asyncio.wait_for(perm_data["event"].wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            elapsed += wait
        else:
            perm_data = deps.pending_hook_permissions.get(request_id)
            if perm_data is not None and perm_data.get("response") is not None:
                user_response = perm_data["response"]
                decision_source = str(user_response.get("decision_source") or "user")
            elif perm_data is not None:
                decision_source = "loom_timeout"
                perm_data["response"] = {
                    "allow": False,
                    "always": False,
                    "feedback": "",
                    "decision_source": decision_source,
                }
            deps.pending_hook_permissions.pop(request_id, None)
    except asyncio.CancelledError:
        if (
            source == "loom_file_push"
            and deps.pending_hook_permissions.get(request_id) is pending_entry
            and pending_entry.get("response") is None
        ):
            deps.pending_hook_permissions.pop(request_id)
            await db.delete_pending_permission(request_id)
        raise
    finally:
        remaining = _ACTIVE_PERMISSION_COUNTS.get(perm_active_key, 0) - 1
        if remaining > 0:
            _ACTIVE_PERMISSION_COUNTS[perm_active_key] = remaining
        else:
            _ACTIVE_PERMISSION_COUNTS.pop(perm_active_key, None)

    if user_response is None:
        if not decision_source:
            decision_source = "loom_timeout"
        message = (
            "Loom permission request expired without a user decision; the agent was told no."
            if decision_source == "loom_timeout"
            else "Loom permission request was cancelled because its owning agent turn ended before a user decision."
        )
        if decision_source == "loom_timeout" and perm_data is not None:
            await deps.broadcast_permission_resolved(
                request_id, perm_data, allow=False, feedback=message,
                decision_source=decision_source, permission_scope=permission_scope)
        print(f"[PERM] Unresolved permission ended via {decision_source}: {request_id}")
        await db.save_permission_resolution(
            request_id,
            conv_id,
            tool_name,
            False,
            message,
            source=source,
            decision_source=decision_source,
            run_id=permission_run_id,
            parent_id=perm_msg.get("parent_id"),
            draft_msg_id=perm_msg.get("draft_msg_id"),
            permission_scope=permission_scope,
        )
        await db.delete_pending_permission(request_id)
        result = {
            "allow": False,
            "message": message,
            "feedback": message,
            "decision_source": decision_source,
        }
        if preserve_always:
            result.update({"always": False, "granted_folder": None})
        return result

    allowed = user_response.get("allow", False)
    if decision_source == "user":
        print(f"[PERM] User decision: {'allow' if allowed else 'deny'}")
    else:
        print(f"[PERM] Permission resolved by {decision_source}: {'allow' if allowed else 'cancel'}")

    if allowed:
        granted_folder = user_response.get("granted_folder") if preserve_always else None
        response = {
            "allow": True,
            # Native rules stay off so Loom rechecks scope; file-push reports its saved folder.
            "always": bool(granted_folder) if preserve_always else False,
            "decision_source": decision_source,
        }
        if preserve_always:
            response["granted_folder"] = granted_folder
    else:
        response = {
            "allow": False,
            "message": (
                "Denied by user in Loom UI"
                if decision_source == "user"
                else str(user_response.get("feedback") or "Permission request cancelled by Loom")
            ),
            "decision_source": decision_source,
        }
        if preserve_always:
            response.update({"always": False, "granted_folder": None})
    feedback = str(user_response.get("feedback") or "").strip()[:4000]
    if feedback:
        response["feedback"] = feedback
        response["message"] = feedback
    return response


async def run_file_push_approval(
    *,
    conv_id: int,
    run_id: str,
    message_id: int | None,
    child_run: dict | None,
    workspace: str,
    plan,
    deps: TurnDeps,
) -> dict:
    """Ask the user via Loom UI before pushing files to an unapproved external folder.

    Full Trust * (trust_review) never bypasses this check. Only explicit
    workspace push grants in SQLite auto-allow without prompting.
    """
    request_id = str(uuid.uuid4())
    push_payload = _sanitize_json_strings(plan.to_ui_payload())
    files = push_payload.get("files") or []
    summary_lines = [
        f"{item['source_rel']} -> {item['destination']}"
        + (" (OVERWRITE)" if item.get("will_overwrite") else "")
        for item in files[:6]
    ]
    if len(files) > 6:
        summary_lines.append(f"... and {len(files) - 6} more file(s)")
    input_summary = "\n".join(summary_lines)
    warnings = [str(w) for w in (push_payload.get("warnings") or []) if w]
    risk_reason = " ".join(warnings)
    options = push_payload.get("grant_scope_options") or []
    supports_allow_all = bool(options)
    default_grant = push_payload.get("default_grant_dir") or ""
    rule_preview = (
        f"Allow always saves {default_grant} (and subfolders) for workspace "
        f"{push_payload.get('workspace', workspace)} across restarts; Deny is always one-time."
        if supports_allow_all
        else "Allow always is unavailable for this batch (no safe common folder ceiling). "
             "One-time approval only; Deny is always one-time."
    )
    tool_input = {
        "files": files,
        "push_request": push_payload,
    }
    branch = deps.generation_branch_for_scope(conv_id, run_id)
    if child_run:
        branch = {
            **branch,
            "parent_id": child_run.get("parent_message_id") or branch.get("parent_id"),
            "client_instance_id": child_run.get("client_instance_id") or branch.get("client_instance_id"),
        }
    elif message_id is not None and not branch.get("draft_msg_id"):
        branch = {**branch, "draft_msg_id": message_id}

    permission_run_id = canonical_run_id(
        run_id if str(run_id or "").startswith(("gen:", "agent:")) else None
    )
    permission_key = deps.permission_fingerprint("PushFiles", tool_input, "loom_file_push")
    perm_msg = {
        "type": "permission_request",
        "request_id": request_id,
        "conv_id": conv_id,
        "tool_name": "PushFiles",
        "tool_input": tool_input,
        "input_summary": input_summary,
        "approval_method": "loom_file_push",
        "permission_key": permission_key,
        "permission_scope": run_id,
        "client_instance_id": branch.get("client_instance_id"),
        "agent_run_id": child_run.get("run_id") if child_run else None,
        "parent_run_id": child_run.get("parent_run_id") if child_run else None,
        "source": "loom_file_push",
        "push_request": push_payload,
        "supports_allow_all": supports_allow_all,
        "rule_preview": rule_preview,
        "run_id": permission_run_id,
        **branch,
    }
    if risk_reason:
        perm_msg.update({"risk_level": "destructive", "risk_reason": risk_reason})

    pending_entry = {
        "event": asyncio.Event(),
        "started_at": time.time(),
        "response": None,
        "conv_id": conv_id,
        "tool_name": "PushFiles",
        "tool_input": tool_input,
        "input_summary": input_summary,
        "approval_method": "loom_file_push",
        "permission_key": permission_key,
        "permission_scope": run_id,
        "run_id": permission_run_id,
        "risk_level": "destructive" if risk_reason else "",
        "risk_reason": risk_reason,
        "supports_allow_all": supports_allow_all,
        "rule_candidate": None,
        "integrity_check": None,
        "rule_preview": rule_preview,
        "policy": None,
        "push_request": push_payload,
        "parent_id": perm_msg.get("parent_id"),
        "draft_msg_id": perm_msg.get("draft_msg_id"),
        "client_instance_id": perm_msg.get("client_instance_id"),
        "agent_run_id": perm_msg.get("agent_run_id"),
        "source": "loom_file_push",
    }
    return await _dispatch_and_wait_permission(
        request_id=request_id,
        conv_id=conv_id,
        tool_name="PushFiles",
        tool_input=tool_input,
        input_summary=input_summary,
        permission_scope=run_id,
        permission_run_id=permission_run_id,
        source="loom_file_push",
        perm_msg=perm_msg,
        pending_entry=pending_entry,
        child_run=child_run,
        deps=deps,
        preserve_always=True,
    )


async def run_cc_permission_hook(
    data, *, deps: TurnDeps
):
    """Receive permission request from CC hook script, forward to UI, wait for response.

    The hook script (cc_permission_hook.py) POSTs here when CC needs tool approval.
    This endpoint long-polls until the user responds in the browser UI (no timeout).
    """
    conv_id = int(data.get("loom_conv_id", 0))
    request_id = str(uuid.uuid4())

    tool_name = data.get("tool_name", "Unknown")
    tool_input = data.get("tool_input", {})
    source = str(data.get("source") or "loom_permission_hook").strip()[:80]

    print(
        f"[PERM] Hook request: conv={conv_id} request_id={request_id}"
    )

    approval_method = data.get("approval_method", "")
    explicit_scope = data.get("permission_scope", "")
    if not explicit_scope and data.get("agent_run_id"):
        explicit_scope = f"agent:{data['agent_run_id']}"
    permission_scope = deps.permission_scope_for_active_generation(
        conv_id,
        explicit_scope,
    )
    child_run = None
    if permission_scope.startswith("agent:"):
        child_run = await db.get_agent_run(permission_scope.split(":", 1)[1])
        if (
            not child_run or int(child_run["conversation_id"]) != conv_id
            or child_run.get("status") not in {"launching", "running"}
        ):
            return {
                "allow": False, "decision_source": "loom_lifecycle",
                "message": "Loom child permission has no matching conversation/run owner.",
            }
        data = {**data, "agent_run_id": child_run["run_id"],
                "client_instance_id": child_run.get("client_instance_id")}
    conv = await db.get_conversation(conv_id) if conv_id else None
    if not conv:
        return {"allow": False, "decision_source": "loom_lifecycle",
                "message": "Loom permission request has no conversation owner."}
    context = await deps.permission_context(conv, permission_scope, child_run)
    # Existing command patterns annotate asks only; they cannot veto policy.
    risk_reason = (deps.destructive_git_command_reason(tool_name, tool_input)
                   or deps.unsafe_shell_command_reason(tool_name, tool_input))
    risk_reason = risk_reason.replace("is blocked", "requires review")
    normalized_input = tool_input
    if isinstance(tool_input, dict) and data.get("cwd") and not tool_input.get("cwd"):
        normalized_input = {**tool_input, "cwd": data["cwd"]}
    action = permission_policy_model.normalize_permission_request(
        tool_name=tool_name, tool_input=normalized_input, approval_method=approval_method,
        harness=source, workspace_root=context["workspace"], warned=bool(risk_reason))
    if _earlier_refusal(conv_id, permission_scope, tool_name, normalized_input):
        await _audit_refusal(request_id, conv_id, action, permission_scope, "repeat")
        return {"allow": False, "decision_source": "loom_policy", "message": _REPEAT_REFUSAL}
    if not permission_policy_model.is_push_airlock_tool(tool_name):
        if isolation_error := loom_instances.file_tool_error(normalized_input, context["workspace"]):
            _remember_refusal(conv_id, permission_scope, tool_name, normalized_input)
            await _audit_refusal(request_id, conv_id, action, permission_scope, "isolation")
            return {"allow": False, "decision_source": "loom_policy", "message": isolation_error}
    if child_run:
        access_error = agent_access.tool_error(child_run, tool_name, normalized_input, action.effect.value)
        if access_error:
            _remember_refusal(conv_id, permission_scope, tool_name, normalized_input)
            await _audit_refusal(request_id, conv_id, action, permission_scope, "child_access")
            return {"allow": False, "decision_source": "loom_policy", "message": access_error}
    candidate = permission_rules.action_rule(action, normalized_input)
    if candidate and context["branch_id"]:
        candidate = {**candidate, **{k: context[k] for k in
                                   ("workspace", "branch_id", "conversation_id")}}
    else:
        candidate = None
    matched = any(permission_rules.matches(
        rule, conversation_id=conv_id, workspace=context["workspace"],
        ancestor_ids=context["ancestor_ids"], candidate=candidate,
    ) for rule in deps.permission_rules.values())
    action = dataclass_replace(action, rule_matched=matched)
    profile = permission_policy_model.profile_from_value(conv.get("permission_profile"))
    destructive_review = profile is permission_policy_model.PermissionProfile.TRUST_REVIEW and action.destructive
    if profile is permission_policy_model.PermissionProfile.TRUST_REVIEW:
        # Only explicit destructive evidence prompts in this opt-in profile.
        # Leave legacy warning/approval behavior untouched in other profiles.
        risk_reason = action.destructive_reason
        action = dataclass_replace(action, warned=bool(risk_reason))
        if destructive_review:
            candidate = None  # one-time only, including after an older branch grant
    decision = permission_policy_model.decide(profile, action)
    # File preservation is a precondition, not a model/profile permission or
    # a remembered grant. All harnesses reaching this endpoint share it.
    integrity = await asyncio.to_thread(
        prepare_integrity_check, tool_name, normalized_input,
        workspace=context["workspace"], approval_method=approval_method,
        conversation_id=conv_id, scope=permission_scope,
    )
    effective_review_reason = (
        integrity.delete_review_reason
        if profile is permission_policy_model.PermissionProfile.TRUST_REVIEW
        else integrity.review_reason
    )
    if effective_review_reason:
        candidate = None
        risk_reason = effective_review_reason
    effective_decision = (permission_policy_model.PolicyDecision.INVALID_REQUEST if integrity.error else
                          permission_policy_model.PolicyDecision.ASK_WITH_WARNING
                          if effective_review_reason else decision)
    if tool_name == "run_with_secrets":
        candidate = None  # one-time explicit approval per blind secret execution
        effective_decision = permission_policy_model.PolicyDecision.ASK_WITH_WARNING
        risk_reason = "Blind secret execution requires explicit approval (cleartext values are never shown)."
    policy = {"mode": "enforced", "profile": profile.value, "decision": decision.value,
              "action": action.audit_dict(), "legacy_outcome": "not_evaluated",
              "effective_decision": effective_decision.value,
              "integrity_review": bool(effective_review_reason),
              "integrity_blocked": bool(integrity.error)}
    branch_info = deps.generation_branch_for_scope(conv_id, permission_scope)
    try:
        await db.save_permission_policy_audit(
            request_id, conv_id, policy,
            run_id=canonical_run_id(permission_scope if permission_scope.startswith(("gen:", "agent:")) else None),
            parent_id=branch_info.get("parent_id"), draft_msg_id=branch_info.get("draft_msg_id"),
            permission_scope=permission_scope)
    except Exception as exc:
        print(f"[PERM] Policy audit persistence failed: {type(exc).__name__}")
    if integrity.error:
        return {"allow": False, "decision_source": "loom_policy",
                "message": integrity.error, "feedback": integrity.error}
    if decision is permission_policy_model.PolicyDecision.INVALID_REQUEST:
        return {"allow": False, "decision_source": "loom_policy", "message": "Invalid Loom permission request."}
    if effective_decision is permission_policy_model.PolicyDecision.AUTO_ALLOW:
        integrity_error = await asyncio.to_thread(revalidate_integrity, integrity)
        if integrity_error:
            return {"allow": False, "decision_source": "loom_policy",
                    "message": integrity_error, "feedback": integrity_error}
        return {"allow": True, "always": False, "decision_source": "loom_policy",
                "message": "Allowed by Loom branch rule." if matched else f"Allowed by Loom {profile.value} policy.",
                "policy": policy}
    permission_key = deps.permission_fingerprint(tool_name, tool_input, approval_method)

    # Build a human-readable summary
    input_summary = ""
    if isinstance(tool_input, dict):
        if tool_name == "run_with_secrets":
            names = ", ".join(tool_input.get("secret_names") or [])
            input_summary = f"secrets=[{names}] cmd={tool_input.get('command', '')}"
        elif "command" in tool_input:
            input_summary = tool_input["command"]
        elif "file_path" in tool_input:
            input_summary = tool_input["file_path"]
        elif "description" in tool_input:
            input_summary = tool_input["description"]
        else:
            input_summary = json.dumps(tool_input)[:500]
    elif isinstance(tool_input, str):
        input_summary = tool_input[:500]

    # For ExitPlanMode, read the actual plan file content
    if tool_name in ("ExitPlanMode", "exit_plan_mode"):
        plan_content = ""
        # Check project-local .claude/plans/ first, then user-level
        conv = await db.get_conversation(conv_id) if conv_id else None
        plan_dirs = []
        if conv and conv.get("project_dir"):
            plan_dirs.append(Path(conv["project_dir"]) / ".claude" / "plans")
        plan_dirs.append(Path.home() / ".claude" / "plans")
        for plan_dir in plan_dirs:
            if plan_dir.is_dir():
                plan_files = sorted(plan_dir.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
                if plan_files:
                    try:
                        plan_content = plan_files[0].read_text(encoding="utf-8")
                        print(f"[PERM] Read plan file: {plan_files[0]} ({len(plan_content)} chars)")
                    except Exception as e:
                        print(f"[PERM] Failed to read plan file: {e}")
                    break
        if plan_content:
            input_summary = plan_content
            tool_input = {"plan": plan_content, "planFilePath": str(plan_files[0])}

    # Build permission message once — broadcast to all active WebSockets globally
    perm_msg = {
        "type": "permission_request",
        "request_id": request_id,
        "conv_id": conv_id,
        "tool_name": tool_name,
        "tool_input": _sanitize_json_strings(tool_input),
        "input_summary": _sanitize_json_strings(input_summary),
        "approval_method": approval_method,
        "permission_key": permission_key,
        "permission_scope": permission_scope,
        "client_instance_id": data.get("client_instance_id"),
        "agent_run_id": data.get("agent_run_id"),
        "parent_run_id": data.get("parent_run_id"),
        "source": source,
    }
    perm_msg.update({"policy": policy, "supports_allow_all": candidate is not None,
                     "rule_preview": (f"{candidate['description']}; workspace {context['workspace']}; "
                                      f"branch #{context['branch_id']} and descendants; until revoked or server restart.")
                                      if candidate else "File preservation review is one-time; branch grants cannot bypass it." if effective_review_reason
                                      else "Destructive review is one-time; branch grants cannot bypass it." if destructive_review
                                      else permission_rules.unavailable_reason(action, has_branch=bool(context["branch_id"]))})
    if risk_reason:
        perm_msg.update(
            {
                "risk_level": "destructive",
                "risk_reason": risk_reason,
            }
        )
    perm_msg.update(deps.generation_branch_for_scope(conv_id, permission_scope))
    # ``gen:<n>`` identifies a normal conversation generation while
    # ``agent:<uuid>`` identifies a supervisor-owned child run.  Both are
    # exact run scopes; neither may fall back to a conversation-wide socket.
    permission_run_id = canonical_run_id(
        permission_scope
        if permission_scope.startswith(("gen:", "agent:"))
        else None
    )
    perm_msg["run_id"] = permission_run_id
    pending_entry = {
        "event": asyncio.Event(),
        "started_at": time.time(),
        "response": None,
        "conv_id": conv_id,
        "tool_name": tool_name,
        "tool_input": tool_input,
        "input_summary": input_summary,
        "approval_method": approval_method,
        "permission_key": permission_key,
        "permission_scope": permission_scope,
        "run_id": permission_run_id,
        "risk_level": "destructive" if risk_reason else "",
        "risk_reason": risk_reason,
        "supports_allow_all": candidate is not None,
        "rule_candidate": candidate,
        "integrity_check": integrity,
        "rule_preview": perm_msg["rule_preview"],
        "policy": policy,
        "parent_id": perm_msg.get("parent_id"),
        "draft_msg_id": perm_msg.get("draft_msg_id"),
        "client_instance_id": perm_msg.get("client_instance_id"),
        "agent_run_id": data.get("agent_run_id"),
        "source": source,
    }
    return await _dispatch_and_wait_permission(
        request_id=request_id,
        conv_id=conv_id,
        tool_name=tool_name,
        tool_input=tool_input,
        input_summary=input_summary,
        permission_scope=permission_scope,
        permission_run_id=permission_run_id,
        source=source,
        perm_msg=perm_msg,
        pending_entry=pending_entry,
        child_run=child_run,
        deps=deps,
        preserve_always=False,
    )


