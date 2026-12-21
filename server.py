"""FastAPI server with REST endpoints and WebSocket streaming."""

import sys

# Windows defaults stdout/stderr to the system codepage (CP1252), which cannot
# encode characters outside Latin-1 (e.g. Greek, Cyrillic).  Reconfigure to
# UTF-8 so print() / logging never raises UnicodeEncodeError.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
import time as _time  # alias used by generation_ms timing in CC/OODA/Weave handlers
import uuid
from pathlib import Path

from exo.core.asyncio_compat import (
    install_windows_accept_retry,
    install_windows_transport_cleanup,
)

install_windows_transport_cleanup()
install_windows_accept_retry()

from fastapi import (
    Body,
    FastAPI,
    Header,
    WebSocket,
    WebSocketDisconnect,
    UploadFile,
    File,
    HTTPException,
    Request,
)
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.websockets import WebSocketState

from exo.workspace.canvas_slug import generate_canvas_slug, is_valid_slug
from exo.workspace.canvas_workspace import add_canvas_notice, canvas_revision, canvas_root, ensure_canvas_workspace

import httpx
from exo.core import database as db
from exo.runtime import coordination
from exo.runtime.application_lifespan import LifespanDeps, application_lifespan
from exo.runtime.cron import CronRepository, CronService
from exo.web.cron_routes import create_cron_router
from exo.web.conversation_tree_routes import GREEK, _compute_branch_names, create_conversation_tree_router
from exo.web.hook_item_routes import create_hook_item_router
from exo.web.settings_model_routes import create_settings_model_router
from exo.web.secret_broker_routes import create_secret_broker_router
from exo.web.supervision_agent_routes import create_supervision_agent_router
from exo.web.model_picker_routes import create_model_picker_router
from exo.runtime import model_discovery
from exo.runtime.generation_timing import GenerationTiming, bind_task_timing, mark_current
from exo.runtime import agent_access
from exo.runtime import subagent_models
from exo.workspace import chat_presentations
from exo.generation import dream_turn
from exo.permissions import cc_hook
from exo.generation import claude_turn
from exo.generation import goose_turn
from exo.generation import ooda_turn
from exo.generation import weave_turn
from exo.runtime import generation_dispatch
from exo.runtime.generation_dispatch import GenerationLaneOccupied
from exo.web import ws_chat as ws_chat_routes
from exo.core.config import config
from exo.web import loom_instances
from exo.web.bookmark_state_routes import _branch_pin_label, create_bookmark_state_router
from exo.web.canvas_routes import (
    BSKY_API,
    BSKY_PUBLIC_API,
    CANVAS_CLAUDE_MD,
    DEFAULT_STATUS_TARGETS as _STATUS_TARGETS,
    _BSKY_PUBLIC_ENDPOINTS,
    _do_bsky_proxy as _canvas_do_bsky_proxy,
    _resolve_bsky_handle,
    create_canvas_router,
)
from exo.web.resource_routes import create_resource_router
from exo.web.router_support import endpoint_for
from exo.web.search_routes import create_search_router
from exo.web.skill_module_routes import create_skill_module_router
from exo.web.transfer_routes import _ALLOWED_EXTS, _IMAGE_EXTS, _TEXT_EXTS, create_transfer_router
from exo.web.workspace_extensions import create_workspace_extensions_router
from exo.web.workspace_routes import create_workspace_router
from exo.extensions.managed_extensions import ExtensionRegistry
from exo.core.exo_state import state_path
from exo.workspace.character_loader import (
    load_character,
    load_persona,
    load_lore_entry,
)
from exo.roleplay.local_llm import health_check, stream_chat, sync_chat, describe_image
from exo.roleplay.ooda_harness import (
    build_ooda_system_prompt,
    parse_ooda_block,
    repair_ooda_block,
    extract_post_ooda_prose,
    execute_ooda_reads,
    execute_ooda_updates,
)
from exo.roleplay.prompt_engine import (
    build_system_prompt,
    assemble_prompt,
    get_style_nudge,
    STYLE_NUDGES,
)
from exo.context.context_manager import get_context_for_generation
from exo.providers import claude_client
from exo.providers import gemini_client
from exo.providers import codex_client
from exo.providers import goose_client
from exo.core import model_context
from exo.core import model_registry
from exo.permissions import permission_policy as permission_policy_model
from exo.permissions import permission_rules
from exo.context import turn_recovery
from dataclasses import replace as dataclass_replace
from exo.context.provider_contract import (
    ResumeDecision,
    add_continuity_notice,
    add_permission_feedback_notice,
    recovery_evidence,
    partial_replay_text,
    resume_rejected,
    context_exhausted,
    select_resume_session,
)
from exo.runtime.failure_text import describe_failure, is_timeout
from exo.runtime.generation_state import (
    GenerationState,
    install_module_aliases as install_generation_state_aliases,
)
from exo.runtime.application_state import (
    LEGACY_ATTRIBUTES as APPLICATION_LEGACY_ATTRIBUTES,
    ApplicationState,
)
from exo.runtime.state_aliases import install_state_aliases
from exo.workspace import turn_preparation
from exo.workspace.workspace_integrity import prepare_integrity_check, revalidate_integrity
from exo.runtime.event_router import (
    canonical_run_id,
    GLOBAL_NOTIFICATION_KINDS,
    LoomEventEnvelope,
    content_free_notification,
)
from exo.roleplay import local_summary
from exo.providers import openrouter_client
from search_space import (
    SearchBackendUnavailable,
    SearchIndex,
    SearchOperator,
    SearchPolicyError,
    canonical_workspace,
    workspace_key,
)
from search_space.service import SearchService
from search_space.chat import SearchChat
from search_space.scopes import resolve_scope
from search_space.policy import Policy, may_read
from exo.workspace.skill_scanner import get_all_skills, BUILTIN_COMMANDS
from exo.runtime.agent_supervisor import AgentSupervisor, AgentTeardownError
from exo.runtime import image_generation
from exo.runtime.model_routing import (
    _MODEL_ATTESTATION_SOURCE_DEFAULTS,
    _attach_preparation_provenance,
    _dream_claude_model_id,
    _dream_shim_url,
    _ensure_dream_shim_running,
    _extension_registry,
    _goose_selector_for_model,
    _mode_for_cc_model,
    _model_attestation_status_text,
    _normalize_turn_model_attestation,
    _reject_disabled_umans_for_new_selection,
    _umans_disabled_detail,
    is_codex_model,
    is_dream_claude_model,
    is_gemini_model,
    is_goose_model,
    is_umans_model,
    models_match,
)
from exo.runtime.model_routing import _operator_block_reason as _mr__operator_block_reason
from exo.runtime.model_routing import _operator_mcp_names as _mr__operator_mcp_names
from exo.runtime.model_routing import _operator_profiles as _mr__operator_profiles
from exo.runtime.model_routing import (
    _record_turn_model_attestation as _mr__record_turn_model_attestation,
)
from exo.web import loom_auth
from exo.validation.acceptance_status import source_identity as acceptance_source_identity

# Admission, auxiliary tasks, the child supervisor and the uvicorn handle have
# one owner; legacy ``server._application_tasks`` etc. are descriptors over it
# (see exo.runtime.application_state). Read ``_application_state.<field>``.
_application_state = ApplicationState()
install_state_aliases(__name__, "_application_state", ApplicationState, APPLICATION_LEGACY_ATTRIBUTES)
_cron_service = CronService(CronRepository(Path("loom_cron.db")), _application_state.tasks)
_search_index = SearchIndex()
# ExoHome follows the named instance (LOOM_INSTANCE_ID), not LOOM_DATA_ROOT
# alone: a bare data root has no workspace_root and must not crash import.
_CURRENT_INSTANCE = loom_instances.current_instance()
_CASUAL_CHAT_ROOT = ((Path(_CURRENT_INSTANCE["workspace_root"])
                      if _CURRENT_INSTANCE else Path(__file__).parent) / "ExoHome")


from exo.runtime import child_launch as _child_launch
from exo.runtime.child_launch import (
    _AGENT_WORKSPACE_MODES,
    _agent_event_envelope,
    _agent_inheritance_context,
    _child_terminal_error,
    _truthy_setting,
)


def _search_source_id() -> str:
    """Keep identical message IDs from switchable Loom databases separate."""
    return _child_launch._search_source_id(db=db)


def _minimal_ooda_enabled(conv: dict | None) -> bool:
    if not conv or conv.get("minimal_ooda_enabled") is None:
        return True
    return _truthy_setting(conv.get("minimal_ooda_enabled"))


def _minimal_weave_system_prompt(conv: dict | None) -> str:
    """Minimal Weave must not fall back to the full RP system prompt."""
    ooda_guidance = """Optional private OODA continuity check: observe the latest request and relevant conversation context, orient using the system message above, decide what response serves that request, then answer in the requested format.

The system message above governs role, style, length, viewpoint and character control. This helper does not choose a genre, word count or authorship rules. Do not print the OODA steps or analysis. Follow explicit requests to discuss the process when relevant."""
    if not conv:
        return ooda_guidance
    value = conv.get("system_prompt")
    base = value.strip() if isinstance(value, str) else ""
    if not _minimal_ooda_enabled(conv):
        return base
    if not base:
        return ooda_guidance
    return f"{base}\n\n{ooda_guidance}"


def _resolve_agent_target(run: dict, conv: dict | None) -> tuple[str, str]:
    """Resolve a child request without silently changing its model."""
    return _child_launch._resolve_agent_target(run, conv, config=config)


async def _resolve_parent_run_context(conv_id: int, parent_run_id: str | None) -> dict | None:
    return await _child_launch._resolve_parent_run_context(
        conv_id,
        parent_run_id,
        db=db,
        generation_snapshots=_generation_state.generation_snapshots,
        recent_generations=_generation_state.recent_generations,
    )


async def _publish_agent_event(run: dict, stored_event: dict) -> None:
    """Publish a child event only to sockets subscribed to that run."""
    await _publish_agent_events(run, [stored_event])


async def _publish_agent_events(run: dict, stored_events: list[dict]) -> None:
    await _child_launch._publish_agent_events(
        run,
        stored_events,
        event_router=_generation_state.event_router,
        active_websockets=_generation_state.active_websockets,
        scrub_surrogates_fn=_scrub_surrogates,
    )


async def _teardown_child_provider(proc, harness: str) -> None:
    """Use the provider's tree cleanup and await exit before releasing a child."""
    await _child_launch._teardown_child_provider(
        proc,
        harness,
        claude_client_mod=claude_client,
        codex_client_mod=codex_client,
        gemini_client_mod=gemini_client,
        goose_client_mod=goose_client,
    )


async def _launch_agent_run(run: dict, emit) -> dict:
    """Run one child provider turn without creating a conversation message."""
    return await _child_launch._launch_agent_run(
        run,
        emit,
        db=db,
        config=config,
        generation_snapshots=_generation_state.generation_snapshots,
        recent_generations=_generation_state.recent_generations,
        auto_approve_permissions=_generation_state.auto_approve_permissions,
        resolve_pending_permissions_fn=_resolve_pending_permissions_for_scope,
        handle_cc_permission_fn=handle_cc_permission,
        claude_client_mod=claude_client,
        codex_client_mod=codex_client,
        gemini_client_mod=gemini_client,
        goose_client_mod=goose_client,
        openrouter_client_mod=openrouter_client,
        resolve_agent_target_fn=_resolve_agent_target,
        resolve_parent_run_context_fn=_resolve_parent_run_context,
        teardown_child_provider_fn=_teardown_child_provider,
        child_terminal_error_fn=_child_terminal_error,
    )


from exo.runtime import process_reconcile as _process_reconcile
from exo.runtime.process_reconcile import _kill_pid, _pid_alive


def _request_generation_shutdown() -> None:
    """Reject new launch admissions without waiting on an in-flight launch."""
    _application_state.tasks.stopping = True


async def _close_generation_admission() -> None:
    """Reject new launches, then wait until earlier admission is registered."""
    _request_generation_shutdown()
    async with _application_state.admission_lock:
        pass


async def _drain_active_generations_for_shutdown() -> None:
    """Interrupt active turns and wait for provider process-tree teardown."""
    await _process_reconcile._drain_active_generations_for_shutdown(
        active_generations=_generation_state.active_generations,
        db=db,
        request_stop_fn=_request_generation_stop,
        pid_alive_fn=_pid_alive,
        kill_pid_fn=_kill_pid,
        wait_for_pid_exit_fn=_wait_for_pid_exit,
    )


async def _warm_model_caches():
    """Fill the local-model caches once Llama Server is up so Settings opens instantly."""
    await asyncio.sleep(2)  # let _ensure_llama finish first
    try:
        await _refresh_local_models_cache()
        await _refresh_vision_models_cache()
        await _refresh_all_engines_cache()
        caches = _model_cache_state
        print(f"[CACHE] Warmed model caches: {len((caches.local_models or {}).get('models', []))} models, {len((caches.vision_models or {}).get('models', []))} vision-capable, {len((caches.all_engines or {}).get('models', []))} cross-engine")
    except Exception as e:
        print(f"[CACHE] Initial warm failed (will fetch on demand): {e}")


async def _refresh_remote_models_on_startup():
    await asyncio.sleep(3)
    # One ticketed refresh: live discovery, falling back to each local
    # cache. A user refresh started later wins over this one.
    try:
        result = await model_discovery.refresh(_model_catalog)
        print(f"[STARTUP] Model discovery: refreshed={result['refreshed']} skipped={sorted(result['skipped'])}")
    except Exception as e:
        print(f"[STARTUP] Model discovery failed: {e}")


def _lifespan_deps() -> LifespanDeps:
    # Built when the lifespan is entered; functions resolve Main's current
    # attributes at call time so test replacements take effect.
    return LifespanDeps(
        state=_application_state,
        database=db,
        cron_service=_cron_service,
        reap_orphan_generations=lambda: _reap_orphan_generations(),
        cleanup_stale_drafts=lambda: _cleanup_stale_drafts(),
        reload_pending_permissions=lambda: _reload_pending_permissions(),
        ensure_llama=lambda: _ensure_llama(),
        warm_model_caches=lambda: _warm_model_caches(),
        update_model_ids=lambda: _update_model_ids_on_startup(),
        refresh_remote_models=lambda: _refresh_remote_models_on_startup(),
        queued_generation_scheduler=lambda: _queued_generation_scheduler_loop(),
        create_agent_supervisor=lambda: _create_agent_supervisor(),
        close_generation_admission=lambda: _close_generation_admission(),
        drain_active_generations=lambda: _drain_active_generations_for_shutdown(),
    )


def lifespan(app):
    """Startup/shutdown order lives in exo.runtime.application_lifespan."""
    return application_lifespan(_lifespan_deps())


async def _wait_for_pid_exit(pid: int | None, timeout: float = 10.0) -> bool:
    """Wait until an exact provider PID is gone without blocking the event loop."""
    return await _process_reconcile._wait_for_pid_exit(
        pid, timeout=timeout, pid_alive_fn=_pid_alive
    )


async def _reap_orphan_generations():
    """On server startup, any row in active_generations came from a prior
    server instance that didn't finalize before shutdown. Kill the subprocess
    if it's still alive, mark the draft errored, and delete the tracking row."""
    await _process_reconcile._reap_orphan_generations(
        db=db,
        pid_alive_fn=_pid_alive,
        kill_pid_fn=_kill_pid,
        wait_for_pid_exit_fn=_wait_for_pid_exit,
    )


async def _cleanup_stale_drafts():
    """Retain and repair empty assistant draft messages older than 30 minutes on startup."""
    await _process_reconcile._cleanup_stale_drafts(db=db)


async def _reload_pending_permissions():
    """Keep pending permissions durable; route them on the owning socket."""
    await _process_reconcile._reload_pending_permissions(db=db)


async def _ensure_llama():
    """Check if Llama Server is reachable; warn if not."""
    await _process_reconcile._ensure_llama(health_check_fn=health_check)


try:
    _STARTUP_SOURCE_IDENTITY = acceptance_source_identity()
except Exception as _identity_error:
    print(f"[ACCEPTANCE] Build identity unavailable: {_identity_error}")
    _STARTUP_SOURCE_IDENTITY = None


app = FastAPI(title="EX umbra Omnia", lifespan=lifespan)

# Loopback/Tailscale gate plus remote browser authentication by default. Agent
# processes (hooks, MCP servers, child runs) call only these routes, from
# loopback, and never carry the browser cookie. They request; they don't approve.
loom_auth.install(
    app,
    public_prefixes=("/static/",),
    agent_routes=(
        r"/api/media/[a-z_]+",
        r"/api/cc-permission",
        r"/api/cc-tool-start",
        r"/api/cc-tool-result",
        r"/api/local/describe-image",
        r"/api/conversations/\d+/agent-runs",
        r"/api/conversations/\d+/chat-items",
        r"/api/agent-runs/[^/]+(/cancel|/resume|/context-retrieval)?",
        r"/api/conversations/\d+/context-retrieval",
        r"/api/search-space/(query|retrieve)",
        r"/api/history/(search_conversations|read_conversation_context|get_conversation_details)",
        r"/api/state-schemas",
        r"/api/conversations/\d+/state",
        r"/api/state/[^/]+",
        r"/api/conversations/\d+/extensions",
        r"/api/conversations/\d+/extensions/[^/]+/(start|stop|restart|update|start-dashboard|stop-dashboard|restart-dashboard|logs)",
        r"/api/swarms/(action|post|read|wait)",
    ),
)


def _require_admin_relay(request: Request) -> None:
    # The admin UI is a privileged surface. Browser requests go through the
    # admin server, which relays with the machine secret; a constant header
    # would let any local process (including an agent's shell) approve itself.
    if (not request.client or not loom_auth.is_loopback(request.client.host)
            or request.headers.get("origin")
            # Checked here, not via middleware state, so the gate holds even
            # if the route is mounted without the access middleware.
            or loom_auth.credential(request.scope) != "relay"):
        raise HTTPException(403, "Admin loopback relay required")


def _admin_child_metadata(child):
    return {"conv_id": child["conversation_id"], "run_id": f"agent:{child['run_id']}",
            "kind": "child", "branch_id": child.get("parent_message_id"),
            "mode": child.get("effective_harness") or child.get("requested_harness"),
            "model": child.get("effective_model") or child.get("requested_model"),
            "status": child["status"], "started_at": child.get("started_at"),
            "completed_at": child.get("completed_at"), "queue_reason": child.get("queue_reason"),
            "project_dir": child.get("project_dir"), "pid": child.get("pid"),
            "model_attestation": agent_access.public_model_attestation(child.get("model_attestation")),
            **agent_access.run_metadata(child)}


from exo.runtime.notification_permissions import install as _install_notification_permissions
_install_notification_permissions(
    app,
    pending_permissions_fn=lambda: _generation_state.pending_hook_permissions,
    scrub_surrogates_fn=lambda *a, **kw: _scrub_surrogates(*a, **kw),
    answer_pending_permission_fn=lambda *a, **kw: _answer_pending_permission(*a, **kw),
)


def _child_control_lock(run_id):
    # Hold a strong reference for the duration of each control operation;
    # idle runs leave no permanent lock registry. Sharing and resuming the
    # same attempt cannot race and label new private work as already released.
    locks = _application_state.child_control_locks
    lock = locks.get(run_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[run_id] = lock
    return lock


app.include_router(create_cron_router(service=_cron_service, database=db))


# Ensure upload directory exists
os.makedirs(config.upload_dir, exist_ok=True)

# Generation tasks, provider processes, sockets, subscriptions, snapshots and
# permission registries have one owner. The legacy ``server._name`` attributes
# are descriptors over it (see exo.runtime.generation_state); inside this
# module always read ``_generation_state.<field>`` at call time.
_generation_state = GenerationState()
install_generation_state_aliases(__name__)


from exo.web import ws_transport as _ws_transport
from exo.web.ws_transport import _STREAM_EVENT_TYPES, _scrub_surrogates
from exo.runtime import turn_lifecycle as _turn_lifecycle
from exo.runtime.turn_lifecycle import (
    _generation_providers_exited,
    _generation_stop_disposition,
    _generation_timed_await,
    _mark_generation_timing,
    _new_generation_timing,
    _request_generation_stop,
    _track_generation_provider,
)
from exo.permissions import bridge as _permission_bridge
from exo.permissions.bridge import (
    _PERMISSION_DEFAULT_WAIT_SECONDS,
    _PERMISSION_WAIT_MARGIN_SECONDS,
    _permission_fingerprint,
    _permission_policy_shadow_enabled,
    _permission_scope_gen_id,
    _stable_json,
)


async def _permission_context(conv: dict, scope: str, child: dict | None = None) -> dict:
    return await _permission_bridge._permission_context(
        conv,
        scope,
        child,
        db=db,
        generation_branch_for_scope_fn=_generation_branch_for_scope,
        generation_snapshots=_generation_state.generation_snapshots,
    )


def _remember_permission_rule(pending: dict) -> bool:
    return _permission_bridge._remember_permission_rule(
        pending, permission_rules_store=_generation_state.permission_rules
    )


async def _answer_pending_permission(request_id: str, data: dict, *, websocket=None,
                                     channel: str | None = None) -> bool:
    return await _permission_bridge._answer_pending_permission(
        request_id,
        data,
        websocket=websocket,
        channel=channel,
        db=db,
        pending_hook_permissions=_generation_state.pending_hook_permissions,
        permission_scope_for_active_generation_fn=_permission_scope_for_active_generation,
        remember_permission_rule_fn=_remember_permission_rule,
        broadcast_permission_resolved_fn=_broadcast_permission_resolved,
    )


async def _broadcast_permission_resolved(request_id: str, pending: dict, *, allow: bool, feedback: str,
                                         decision_source: str, permission_scope: str,
                                         websocket=None) -> None:
    await _permission_bridge._broadcast_permission_resolved(
        request_id,
        pending,
        allow=allow,
        feedback=feedback,
        decision_source=decision_source,
        permission_scope=permission_scope,
        websocket=websocket,
        ws_broadcast_all_fn=_ws_broadcast_all,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
        active_websockets=_generation_state.active_websockets,
        find_client_websocket_fn=_find_client_websocket,
    )


async def _resolve_pending_permissions_for_scope(
    conv_id: int,
    permission_scope: str,
    *,
    message: str,
    decision_source: str = "loom_lifecycle",
) -> None:
    await _permission_bridge._resolve_pending_permissions_for_scope(
        conv_id,
        permission_scope,
        message=message,
        decision_source=decision_source,
        db=db,
        pending_hook_permissions=_generation_state.pending_hook_permissions,
    )


def _permission_scope_for_active_generation(conv_id: int, explicit_scope: str = "") -> str:
    return _permission_bridge._permission_scope_for_active_generation(
        conv_id, explicit_scope, active_generations=_generation_state.active_generations
    )


def _generation_branch_for_scope(conv_id: int, permission_scope: str) -> dict:
    return _permission_bridge._generation_branch_for_scope(
        conv_id, permission_scope, generation_snapshots=_generation_state.generation_snapshots
    )


async def _permission_socket_is_on_exact_draft(
    websocket: WebSocket,
    conv_id: int,
    draft_msg_id: int | str | None,
) -> bool:
    return await _permission_bridge._permission_socket_is_on_exact_draft(
        websocket, conv_id, draft_msg_id, db=db
    )


# Shell, git and Goose permission recognition lives in exo.permissions.shell_policy.
from exo.permissions.shell_policy import (
    _BROAD_TARGET_RE,
    _COMMAND_KEYS,
    _DESTRUCTIVE_COMMAND_PATTERNS,
    _DESTRUCTIVE_GIT_PATTERNS,
    _DESTRUCTIVE_VERB_RE,
    _GOOSE_AUTO_ALLOW_TOOL_NAMES,
    _SHELL_TOOL_HINTS,
    _TOOL_NAME_KEYS,
    _dangerous_executable_reason,
    _destructive_git_command_reason,
    _effective_shell_segments,
    _extract_permission_command,
    _goose_auto_allow_reason,
    _has_unclosed_quote,
    _iter_permission_dicts,
    _iter_permission_strings,
    _looks_like_goose_permission,
    _looks_like_shell_permission,
    _permission_tool_names,
    _read_shell_word,
    _shell_payload,
    _split_shell_segments,
    _strip_outer_shell_quotes,
    _unbounded_scan_reason,
    _unsafe_shell_command_reason,
)



def _update_gen_snapshot(gen_key: tuple, **fields):
    """Update the live snapshot for an active generation (called on every stream event)."""
    return _ws_transport._update_gen_snapshot(
        gen_key,
        generation_snapshots=_generation_state.generation_snapshots,
        recent_generations=_generation_state.recent_generations,
        max_recent_generations=_generation_state.max_recent_generations,
        application_tasks=_application_state.tasks,
        advance_unambiguous_generation_cursors_fn=_advance_unambiguous_generation_cursors,
        db=db,
        **fields,
    )


async def _advance_unambiguous_generation_cursors(gen_key: tuple) -> None:
    await _ws_transport._advance_unambiguous_generation_cursors(
        gen_key,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        db=db,
    )


# Turn prompt, history and attachment helpers live in exo.generation.turn_prompts.
from exo.generation import turn_prompts
from exo.generation.turn_prompts import (
    _append_attachment_notes,
    _append_cc_interrupt_note,
    _append_cc_text_block,
    _append_prior_acp_permission_feedback,
    _append_provider_failure_note,
    _build_claude_history_prompt,
    _cc_has_streamed_output,
    _cc_result_error_detail,
    _cc_should_adopt_result_text,
    _copy_latest_user_attachments_for_goose,
    _detect_model_fallback,
    _failed_session_attestation,
    _format_rate_limit_note,
    _format_synthetic_error_note,
    _local_replay_region,
    _model_family,
    _parse_image_paths,
    _turn_error_text,
)


# ── Static files ──

class _LoomStaticFiles(StaticFiles):
    """Revalidate executable UI assets so source and browser cannot drift."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if Path(path).suffix.lower() in {".html", ".js", ".css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", _LoomStaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")


# ── Canvas, Health, and Bluesky Proxy ──


async def _do_bsky_proxy(
    method: str,
    path: str,
    body: dict = None,
    query_params: dict = None,
    auth_header: str = None,
):
    return await _canvas_do_bsky_proxy(
        method,
        path,
        body,
        query_params=query_params,
        auth_header=auth_header,
        bsky_api=BSKY_API,
        bsky_public_api=BSKY_PUBLIC_API,
        public_endpoints=_BSKY_PUBLIC_ENDPOINTS,
        resolve_handle_fn=_resolve_bsky_handle,
    )


_canvas_router = create_canvas_router(
    database=db,
    config=config,
    health_check_fn=lambda: health_check(),
    status_targets=_STATUS_TARGETS,
    do_bsky_proxy_fn=lambda *a, **kw: _do_bsky_proxy(*a, **kw),
)
app.include_router(_canvas_router)
toggle_canvas = endpoint_for(_canvas_router, "/api/conversations/{conv_id}/canvas", method="POST")
canvas_share_link = endpoint_for(_canvas_router, "/api/canvas/{conv_id}/share-link", method="GET")
list_canvas_files = endpoint_for(_canvas_router, "/api/canvas/{conv_id}", method="GET")
get_canvas_revision = endpoint_for(_canvas_router, "/api/conversations/{conv_id}/canvas/revision", method="GET")
serve_canvas_file = endpoint_for(_canvas_router, "/api/canvas/{conv_id}/{file_path:path}", method="GET")
index = endpoint_for(_canvas_router, "/", method="GET")
canvas_by_slug = endpoint_for(_canvas_router, "/{slug}", method="GET")
api_health = endpoint_for(_canvas_router, "/api/health", method="GET")
api_server_status = endpoint_for(_canvas_router, "/api/server-status/{target}", method="GET")
proxy_bsky_post = endpoint_for(_canvas_router, "/api/proxy/bsky/{path:path}", method="POST")
proxy_bsky_get = endpoint_for(_canvas_router, "/api/proxy/bsky/{path:path}", method="GET")
get_bsky_token = endpoint_for(_canvas_router, "/api/bluesky-token/{conv_id}", method="GET")
set_bsky_token = endpoint_for(_canvas_router, "/api/bluesky-token/{conv_id}", method="PUT")
delete_bsky_token = endpoint_for(_canvas_router, "/api/bluesky-token/{conv_id}", method="DELETE")
api_admin_status = endpoint_for(_canvas_router, "/api/admin-status", method="GET")


# ── Local model list cache ────────────────────────────────────────────────
# Serves the .gguf file list from disk so the UI model dropdown is instant.

from exo.runtime import model_config_helpers as _model_config_helpers
from exo.runtime.model_config_helpers import (
    MODEL_CACHE_LEGACY_ATTRIBUTES,
    _ALL_ENGINES_CACHE_TTL_SEC,
    _KV_QUANT_OPTIONS,
    ModelCacheState,
    _default_ctx,
    _new_model_default,
)

# Served model lists have one owner; legacy ``server._LOCAL_MODELS_CACHE`` etc.
# are descriptors over it. Read ``_model_cache_state.<field>`` in this module.
_model_cache_state = ModelCacheState()
install_state_aliases(__name__, "_model_cache_state", ModelCacheState, MODEL_CACHE_LEGACY_ATTRIBUTES)
MODEL_CONFIG_PATH = Path(os.environ.get("LOOM_DATA_ROOT") or Path(__file__).parent) / "models_config.json"


async def _refresh_local_models_cache() -> dict:
    _model_cache_state.local_models = await _model_config_helpers._refresh_local_models_cache(
        config=config,
        health_check_fn=health_check,
    )
    return _model_cache_state.local_models


async def _refresh_vision_models_cache() -> dict:
    """Vision model list — same as main models (llama-server uses same model for all tasks)."""
    _model_cache_state.vision_models = await _model_config_helpers._refresh_vision_models_cache(
        config=config,
    )
    return _model_cache_state.vision_models


def _cache_is_stale(cache: dict | None) -> bool:
    """Returns True if the cache was built against a different host than current config."""
    return _model_config_helpers._cache_is_stale(cache, config=config)


def _all_engines_cache_fresh() -> bool:
    """True if the all-engines cache exists and is within its TTL."""
    return _model_config_helpers._all_engines_cache_fresh(_model_cache_state.all_engines)


async def _refresh_all_engines_cache() -> dict:
    """Scan disk for .gguf files and probe llama-server for loaded models."""
    _model_cache_state.all_engines = await _model_config_helpers._refresh_all_engines_cache(
        config=config,
    )
    return _model_cache_state.all_engines


def _with_openrouter_models(cache: dict) -> dict:
    """Serve cached engine models plus registry OpenRouter selectors."""
    return _model_config_helpers._with_openrouter_models(
        cache, model_registry_mod=model_registry
    )


def _load_model_configs() -> dict:
    return _model_config_helpers._load_model_configs(config_path=MODEL_CONFIG_PATH)


def _save_model_configs(cfg: dict):
    _model_config_helpers._save_model_configs(cfg, config_path=MODEL_CONFIG_PATH)


def _sync_disk_models():
    """Add new .gguf files to config with defaults. Never deletes."""
    return _model_config_helpers._sync_disk_models(config_path=MODEL_CONFIG_PATH)


async def _update_model_ids_on_startup():
    """On server startup, sync server_model_id from the running Llama Server."""
    await _model_config_helpers._update_model_ids_on_startup(
        config=config, config_path=MODEL_CONFIG_PATH
    )


app.include_router(create_resource_router(config=config))

# ── Conversations ──


_search_router = create_search_router(
    database=db,
    search_index_fn=lambda: _search_index,
    search_source_id_fn=lambda: _search_source_id(),
    find_client_websocket_fn=lambda conv_id, client_instance_id: _find_client_websocket(conv_id, client_instance_id),
)
app.include_router(_search_router)
_search_workspace_catalog = _search_router._search_workspace_catalog
_sync_search_workspaces = _search_router._sync_search_workspaces
_search_chat = _search_router._search_chat
_history_service = _search_router._history_service
_history_origin = _search_router._history_origin
api_search = endpoint_for(_search_router, "/api/search", method="GET")
api_search_session_create = endpoint_for(_search_router, "/api/search-space/sessions", method="POST")
api_search_session_get = endpoint_for(_search_router, "/api/search-space/sessions/{session_id}", method="GET")
api_search_sessions_list = endpoint_for(_search_router, "/api/search-space/sessions", method="GET")
api_search_session_ask = endpoint_for(_search_router, "/api/search-space/sessions/{session_id}/messages", method="POST")
api_search_session_delete = endpoint_for(_search_router, "/api/search-space/sessions/{session_id}", method="DELETE")
api_history_tool = endpoint_for(_search_router, "/api/history/{tool}", method="POST")
api_search_space_workspaces = endpoint_for(_search_router, "/api/search-space/workspaces", method="GET")
api_search_space_branches = endpoint_for(_search_router, "/api/search-space/branches", method="POST")
api_search_space_policy = endpoint_for(_search_router, "/api/search-space/workspaces/policy", method="PUT")
api_search_space_index = endpoint_for(_search_router, "/api/search-space/index", method="POST")
api_search_space_query = endpoint_for(_search_router, "/api/search-space/query", method="POST")
api_search_space_retrieve = endpoint_for(_search_router, "/api/search-space/retrieve", method="POST")
api_search_conversation = endpoint_for(_search_router, "/api/conversations/{conv_id}/search", method="GET")


# ── Bookmarks, Branch Pins, and State Cards ──

_bookmark_state_router = create_bookmark_state_router(database=db, config=config)
app.include_router(_bookmark_state_router)
api_get_all_bookmarks = endpoint_for(_bookmark_state_router, "/api/bookmarks", method="GET")
api_agent_notification_dismissals = endpoint_for(_bookmark_state_router, "/api/agent-notification-dismissals", method="GET")
api_dismiss_agent_notifications = endpoint_for(_bookmark_state_router, "/api/agent-notification-dismissals", method="POST")
api_bookmark_message = endpoint_for(_bookmark_state_router, "/api/bookmarks/{bookmark_id}/message", method="GET")
api_get_bookmarks = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/bookmarks", method="GET")
api_add_bookmark = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/bookmarks", method="POST")
api_update_bookmark = endpoint_for(_bookmark_state_router, "/api/bookmarks/{bookmark_id}", method="PUT")
api_delete_bookmark = endpoint_for(_bookmark_state_router, "/api/bookmarks/{bookmark_id}", method="DELETE")
api_get_branch_pins = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/branch-pins", method="GET")
api_add_branch_pin = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/branch-pins", method="POST")
api_update_branch_pin = endpoint_for(_bookmark_state_router, "/api/branch-pins/{pin_id}", method="PUT")
api_delete_branch_pin = endpoint_for(_bookmark_state_router, "/api/branch-pins/{pin_id}", method="DELETE")
api_get_state_schemas = endpoint_for(_bookmark_state_router, "/api/state-schemas", method="GET")
api_get_state_cards = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/state", method="GET")
api_create_state_card = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/state", method="POST")
api_update_state_card = endpoint_for(_bookmark_state_router, "/api/state/{card_id}", method="PUT")
api_delete_state_card = endpoint_for(_bookmark_state_router, "/api/state/{card_id}", method="DELETE")
api_update_scoped_state_card = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/state/{card_id}", method="PUT")
api_delete_scoped_state_card = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/state/{card_id}", method="DELETE")
api_get_branch_state = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/branch-state/{msg_id}", method="GET")
api_get_or_create_backstage = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/backstage", method="POST")
api_seed_state_cards = endpoint_for(_bookmark_state_router, "/api/conversations/{conv_id}/state/seed", method="POST")


# ── Export / Import & File Upload ──

_transfer_router = create_transfer_router(database=db, config=config)
app.include_router(_transfer_router)
api_export_conversation = endpoint_for(_transfer_router, "/api/conversations/{conv_id}/export", method="GET")
api_import_conversation = endpoint_for(_transfer_router, "/api/conversations/import", method="POST")
api_export_character = endpoint_for(_transfer_router, "/api/characters/{char_id}/export", method="GET")
api_import_character = endpoint_for(_transfer_router, "/api/characters/import", method="POST")
api_export_persona = endpoint_for(_transfer_router, "/api/personas/{persona_id}/export", method="GET")
api_import_persona = endpoint_for(_transfer_router, "/api/personas/import", method="POST")
api_export_lore = endpoint_for(_transfer_router, "/api/lore/{lore_id}/export", method="GET")
api_import_lore = endpoint_for(_transfer_router, "/api/lore/import", method="POST")
api_upload = endpoint_for(_transfer_router, "/api/upload", method="POST")


# ── Config ──


def _resolve_llama_server_exe_for_config(raw: str | None, models_dir: str | None) -> str | None:
    return _model_config_helpers._resolve_llama_server_exe_for_config(
        raw, models_dir, config=config
    )


def _normalized_config_dict() -> dict:
    return _model_config_helpers._normalized_config_dict(config=config)


# ── OpenRouter ──


from exo.metrics.usage_activity import router as usage_activity_router
app.include_router(usage_activity_router)


# ── OpenRouter model registry editor (admin-managed) ──


def _openrouter_model_projection() -> dict:
    """List merged OpenRouter models, plus the shipped models the user removed."""
    return _model_config_helpers._openrouter_model_projection(
        model_registry_mod=model_registry
    )


# ── Model catalog ──
# exo.runtime.model_discovery owns the catalog, discovery and its outcomes.
_model_catalog = model_discovery.ModelCatalog(model_discovery.initial_groups())
_dream_picker_probe = model_discovery.DreamPickerProbe()


def _visible_cc_models(dream_available: bool | None = None) -> list[dict]:
    """Launchable picker groups; None uses the last cached Dream probe."""
    return _model_config_helpers._visible_cc_models(
        dream_available,
        model_catalog=_model_catalog,
        dream_probe=_dream_picker_probe,
        model_discovery_mod=model_discovery,
    )


async def _dream_available_cached() -> bool | None:
    return await _model_config_helpers._dream_available_cached(
        dream_probe=_dream_picker_probe
    )


async def _canonical_picker_catalog() -> list[dict]:
    """Launchable selectors before user curation; preferences only filter/order."""
    return _visible_cc_models(dream_available=await _dream_available_cached())

def _subagent_model_order() -> list[str]:
    """Saved machine-wide child model order; a changed config file is re-read."""
    config.refresh()
    return list(config.subagent_model_order or [])


def _subagent_model_preferences() -> dict:
    """Saved machine-wide child model visibility and harness preferences."""
    config.refresh()
    return {
        "disabled_models": list(config.subagent_disabled_models or []),
        "disabled_harnesses": list(config.subagent_disabled_harnesses or []),
        "disfavored_harnesses": list(config.subagent_disfavored_harnesses or []),
    }


app.include_router(create_model_picker_router(catalog=_canonical_picker_catalog, database=db))


# ── Directory Browser (for Claude mode project picker) ──


# Read-only workspace browsing and file preview; publication stays in Main.
app.include_router(create_workspace_router(database=db, instances=loom_instances))

_workspace_extension_locks: dict[str, asyncio.Lock] = {}


def _workspace_extension_lock(extension_id: str) -> asyncio.Lock:
    return _workspace_extension_locks.setdefault(extension_id, asyncio.Lock())


app.include_router(
    create_workspace_extensions_router(
        database=db,
        registry=lambda: ExtensionRegistry(),
        lock_for=_workspace_extension_lock,
    )
)


# —— Claude Code Permission Hook Endpoint ——


def _permission_wait_limit(source: str) -> int:
    """Seconds Loom keeps a request open, bounded by the caller's own limit."""
    return _permission_bridge._permission_wait_limit(
        source, claude_client_mod=claude_client
    )


# ── Skills & Modules ──

_skill_module_router = create_skill_module_router(
    database=db,
    instances=loom_instances,
    codex_client_mod=codex_client,
    operator_mcp_names_fn=lambda: _operator_mcp_names(),
)
app.include_router(_skill_module_router)

# ── Routers from exo/web own the route bodies; this module composes the state owners
# and helpers. Every dependency is a callable or getter that resolves the owner field at
# request time, so tests that monkeypatch server attributes still take effect.


def _set_agent_supervisor(supervisor):
    _application_state.agent_supervisor = supervisor


def _create_agent_supervisor():
    async def _maintenance():
        try:
            await _media_service.tick(_application_state.tasks)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await _swarm_manager.tick()

    return AgentSupervisor(
        launcher=_launch_agent_run,
        event_sink=_publish_agent_event,
        batch_sink=_publish_agent_events,
        target_resolver=_resolve_agent_target,
        maintenance=_maintenance,
        run_preparer=_swarm_manager.prepare_agent_run,
    )


def _clear_all_engines_cache():
    _model_cache_state.all_engines = None


def _cc_hook_turn_deps():
    return cc_hook.TurnDeps(
        active_websockets=_generation_state.active_websockets,
        broadcast_permission_resolved=_broadcast_permission_resolved,
        destructive_git_command_reason=_destructive_git_command_reason,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
        find_client_websocket=_find_client_websocket,
        generation_branch_for_scope=_generation_branch_for_scope,
        pending_hook_permissions=_generation_state.pending_hook_permissions,
        permission_context=_permission_context,
        permission_fingerprint=_permission_fingerprint,
        permission_rules=_generation_state.permission_rules,
        permission_scope_for_active_generation=_permission_scope_for_active_generation,
        permission_socket_can_recover=_permission_socket_can_recover,
        permission_wait_limit=_permission_wait_limit,
        scrub_surrogates=_scrub_surrogates,
        unsafe_shell_command_reason=_unsafe_shell_command_reason,
        ws_broadcast_all=_ws_broadcast_all,
    )


_supervision_router = create_supervision_agent_router(
    database_fn=lambda: db,
    config_fn=lambda: config,
    loom_auth_fn=lambda: loom_auth,
    loom_instances_fn=lambda: loom_instances,
    agent_access_fn=lambda: agent_access,
    subagent_models_fn=lambda: subagent_models,
    image_generation_fn=lambda: image_generation,
    chat_presentations_fn=lambda: chat_presentations,
    server_ref_fn=lambda: _application_state.server_ref,
    startup_source_identity_fn=lambda: _STARTUP_SOURCE_IDENTITY,
    active_generations_fn=lambda: _generation_state.active_generations,
    generation_snapshots_fn=lambda: _generation_state.generation_snapshots,
    pending_hook_permissions_fn=lambda: _generation_state.pending_hook_permissions,
    active_goose_procs_fn=lambda: _generation_state.active_goose_procs,
    active_claude_procs_fn=lambda: _generation_state.active_claude_procs,
    active_websockets_fn=lambda: _generation_state.active_websockets,
    stream_state_fn=lambda: _generation_state.stream_state,
    event_router_fn=lambda: _generation_state.event_router,
    get_agent_supervisor_fn=lambda: _application_state.agent_supervisor,
    set_agent_supervisor_fn=_set_agent_supervisor,
    request_generation_shutdown_fn=lambda: _request_generation_shutdown(),
    require_admin_relay_fn=lambda *a, **kw: _require_admin_relay(*a, **kw),
    admin_child_metadata_fn=lambda *a, **kw: _admin_child_metadata(*a, **kw),
    scrub_surrogates_fn=lambda *a, **kw: _scrub_surrogates(*a, **kw),
    answer_pending_permission_fn=lambda *a, **kw: _answer_pending_permission(*a, **kw),
    canonical_picker_catalog_fn=lambda: _canonical_picker_catalog(),
    create_agent_supervisor_fn=_create_agent_supervisor,
    resolve_parent_run_context_fn=lambda *a, **kw: _resolve_parent_run_context(*a, **kw),
    resolve_agent_target_fn=lambda *a, **kw: _resolve_agent_target(*a, **kw),
    agent_inheritance_context_fn=lambda *a, **kw: _agent_inheritance_context(*a, **kw),
    find_client_websocket_fn=lambda *a, **kw: _find_client_websocket(*a, **kw),
    publish_agent_event_fn=lambda *a, **kw: _publish_agent_event(*a, **kw),
    child_control_lock_fn=lambda *a, **kw: _child_control_lock(*a, **kw),
    add_message_fn=lambda *a, **kw: api_add_message(*a, **kw),
    pid_alive_fn=lambda *a, **kw: _pid_alive(*a, **kw),
    kill_pid_fn=lambda *a, **kw: _kill_pid(*a, **kw),
    wait_for_pid_exit_fn=lambda *a, **kw: _wait_for_pid_exit(*a, **kw),
    active_generation_keys_for_cancel_fn=lambda *a, **kw: _active_generation_keys_for_cancel(*a, **kw),
    pause_serial_queue_for_cancel_fn=lambda *a, **kw: _pause_serial_queue_for_cancel(*a, **kw),
    request_generation_stop_fn=lambda *a, **kw: _request_generation_stop(*a, **kw),
    send_generation_idle_if_quiescent_fn=lambda *a, **kw: _send_generation_idle_if_quiescent(*a, **kw),
    subagent_order_fn=_subagent_model_order,
    subagent_preferences_fn=lambda: _subagent_model_preferences(),
)
app.include_router(_supervision_router)

_hook_item_router = create_hook_item_router(
    database=db,
    chat_presentations_mod=chat_presentations,
    agent_access_mod=agent_access,
    permission_rules_mod=permission_rules,
    cc_hook_mod=cc_hook,
    gemini_client_mod=gemini_client,
    canonical_run_id_fn=canonical_run_id,
    permission_rules_fn=lambda: _generation_state.permission_rules,
    active_generations_fn=lambda: _generation_state.active_generations,
    generation_snapshots_fn=lambda: _generation_state.generation_snapshots,
    search_source_id_fn=lambda: _search_source_id(),
    ws_send_fn=lambda *a, **kw: _ws_send(*a, **kw),
    cc_hook_deps_fn=_cc_hook_turn_deps,
)
app.include_router(_hook_item_router)

# Media jobs use live run capabilities and the ordinary Loom permission path.
from exo.runtime.media_service import MediaService
from exo.core.media_contract import MediaError
from exo.web.media_routes import create_media_router


async def _authorize_media_job(ctx, prepared):
    owner = _hook_item_router._chat_presentation_owner
    await owner(ctx.conversation_id, ctx.requester)
    result = await cc_hook.run_cc_permission_hook({
        "loom_conv_id": ctx.conversation_id, "permission_scope": ctx.requester,
        "agent_run_id": ctx.requester.removeprefix("agent:") if ctx.child else None,
        "client_instance_id": ctx.client_id,
        "tool_id": "media-" + uuid.uuid4().hex,
        "tool_name": "mcp__loom-agent-control__submit_media_job",
        "tool_input": {"selection": prepared["selection"], "operation": prepared["effective_request"]["operation"],
                       "output_directory": prepared["effective_request"]["output_directory"],
                       "parameters": prepared["effective_request"]["parameters"],
                       "references": [{"path": asset["path"], "role": item["role"], "mime": asset["mime"]}
                                      for item, asset in zip(prepared["effective_request"]["inputs"], prepared["assets"])],
                       "estimate": prepared["estimate"],
                       "max_cost_usd": prepared["effective_request"]["max_cost_usd"]},
    }, deps=_cc_hook_turn_deps())
    _, workspace, _, child = await owner(ctx.conversation_id, ctx.requester)
    if (workspace != ctx.workspace or bool(child) != bool(ctx.child)
            or child and agent_access.scopes(child) != agent_access.scopes(ctx.child)):
        return False
    return result.get("allow") is True


async def _admit_media_job(ctx, job, digest):
    async with _application_state.admission_lock:
        if _application_state.tasks.stopping:
            raise MediaError("backend_unavailable", "Loom is shutting down; media was not admitted", status=503)
        _, workspace, _, child = await _hook_item_router._chat_presentation_owner(ctx.conversation_id, ctx.requester)
        if (workspace != ctx.workspace or bool(child) != bool(ctx.child)
                or child and agent_access.scopes(child) != agent_access.scopes(ctx.child)):
            raise MediaError("permission_denied", "Run grants changed before media admission", status=403)
        return await _media_service.store.admit(ctx, job, digest, lambda found: _media_service.require_job(ctx, found))


async def _notify_media_job(job):
    # Exact requester routing; notification never starts a generation.
    await _ws_send(job["conversation_id"], {"type": "media_job", "run_id": job["requester"],
        "job_id": job["job_id"], "state": job["state"]})


_media_service = MediaService(db, supervisor=lambda: _application_state.agent_supervisor,
                             authorize=_authorize_media_job, notify=_notify_media_job, admit=_admit_media_job)
app.include_router(create_media_router(service=_media_service,
    owner=_hook_item_router._chat_presentation_owner, source_id=lambda: _search_source_id()))

from exo.runtime.swarm_manager import SwarmManager, normalize_workspace_key
from exo.web.swarm_routes import create_swarm_router

_swarm_sup_lock = asyncio.Lock()


async def _ensure_swarm_supervisor() -> None:
    if _application_state.tasks.stopping:
        return
    async with _swarm_sup_lock:
        if _application_state.agent_supervisor is None and not _application_state.tasks.stopping:
            sup = _create_agent_supervisor()
            _set_agent_supervisor(sup)
            await sup.start()


async def _broadcast_swarm_ws(payload: dict) -> None:
    target_wkey = payload.get("workspace_key") or normalize_workspace_key(payload.get("project_dir"))
    target_convs: set[int] = set()
    if payload.get("conversation_id") is not None:
        target_convs.add(int(payload["conversation_id"]))
    for cid in list(_generation_state.active_websockets.keys()):
        try:
            conv = await db.get_conversation(int(cid))
            if conv and normalize_workspace_key(conv.get("project_dir")) == target_wkey:
                target_convs.add(int(cid))
        except Exception:
            continue
    for cid in list(target_convs):
        try:
            await _ws_send(int(cid), payload)
        except Exception:
            continue


_swarm_manager = SwarmManager(
    database_fn=lambda: db,
    get_agent_supervisor_fn=lambda: _application_state.agent_supervisor,
    ensure_agent_supervisor_fn=_ensure_swarm_supervisor,
    canonical_picker_catalog_fn=lambda: _canonical_picker_catalog(),
    subagent_models_fn=lambda: subagent_models,
    resolve_agent_target_fn=lambda *a, **kw: _resolve_agent_target(*a, **kw),
    ws_broadcast_fn=_broadcast_swarm_ws,
)
_swarm_router = create_swarm_router(
    swarm_manager_fn=lambda: _swarm_manager,
    database_fn=lambda: db,
    loom_auth_fn=lambda: loom_auth,
)
app.include_router(_swarm_router)
app.include_router(create_secret_broker_router(
    database_fn=lambda: db,
    loom_auth_fn=lambda: loom_auth,
    get_supervisor_fn=lambda: _application_state.agent_supervisor,
    cc_hook_deps_fn=_cc_hook_turn_deps,
))


@app.post("/api/admin/media/{job_id}/reconcile")
async def api_reconcile_media_liability(job_id: str, request: Request, data: dict):
    _require_admin_relay(request)
    # Human-only accounting action. It does not retry or alter a provider job.
    job = await _media_service.store.job(job_id)
    if job and job["state"] not in {"completed", "failed", "cancelled", "submission_unknown"}:
        raise HTTPException(409, "Wait for a terminal or unknown media outcome before reconciliation")
    try:
        await asyncio.to_thread(_media_service.budget.reconcile, job_id, data.get("evidence"))
    except MediaError as exc:
        raise HTTPException(exc.status, exc.public) from None
    return {"reconciled": True}

_settings_model_router = create_settings_model_router(
    config=config,
    loom_instances=loom_instances,
    model_registry=model_registry,
    model_discovery=model_discovery,
    openrouter_client=openrouter_client,
    goose_client=goose_client,
    cache_is_stale_fn=lambda *a, **kw: _cache_is_stale(*a, **kw),
    get_local_models_cache_fn=lambda: _model_cache_state.local_models,
    get_vision_models_cache_fn=lambda: _model_cache_state.vision_models,
    refresh_local_models_cache_fn=lambda: _refresh_local_models_cache(),
    refresh_vision_models_cache_fn=lambda: _refresh_vision_models_cache(),
    all_engines_cache_fresh_fn=lambda: _all_engines_cache_fresh(),
    get_all_engines_cache_fn=lambda: _model_cache_state.all_engines,
    clear_all_engines_cache_fn=_clear_all_engines_cache,
    get_all_engines_refresh_lock_fn=lambda: _model_cache_state.all_engines_refresh_lock,
    refresh_all_engines_cache_fn=lambda: _refresh_all_engines_cache(),
    with_openrouter_models_fn=lambda *a, **kw: _with_openrouter_models(*a, **kw),
    sync_disk_models_fn=lambda: _sync_disk_models(),
    save_model_configs_fn=lambda *a, **kw: _save_model_configs(*a, **kw),
    load_model_configs_fn=lambda: _load_model_configs(),
    kv_quant_options=_KV_QUANT_OPTIONS,
    normalized_config_dict_fn=lambda: _normalized_config_dict(),
    resolve_llama_server_exe_fn=lambda *a, **kw: _resolve_llama_server_exe_for_config(*a, **kw),
    openrouter_model_projection_fn=lambda: _openrouter_model_projection(),
    get_model_catalog_fn=lambda: _model_catalog,
    visible_cc_models_fn=lambda *a, **kw: _visible_cc_models(*a, **kw),
    dream_available_cached_fn=lambda: _dream_available_cached(),
    describe_image_fn=lambda *a, **kw: describe_image(*a, **kw),
)
app.include_router(_settings_model_router)

_conversation_tree_router = create_conversation_tree_router(
    database=lambda: db,
    config=lambda: config,
    model_registry=lambda: model_registry,
    loom_instances=lambda: loom_instances,
    openrouter_client=lambda: openrouter_client,
    codex_client=lambda: codex_client,
    permission_policy_model=lambda: permission_policy_model,
    agent_workspace_modes=lambda: _AGENT_WORKSPACE_MODES,
    truthy_setting_fn=lambda *a, **kw: _truthy_setting(*a, **kw),
    operator_block_reason_fn=lambda *a, **kw: _operator_block_reason(*a, **kw),
    state_path_fn=lambda *a, **kw: state_path(*a, **kw),
    mode_for_cc_model_fn=lambda *a, **kw: _mode_for_cc_model(*a, **kw),
    is_umans_model_fn=lambda *a, **kw: is_umans_model(*a, **kw),
    reject_disabled_umans_fn=lambda *a, **kw: _reject_disabled_umans_for_new_selection(*a, **kw),
    load_character_fn=lambda *a, **kw: load_character(*a, **kw),
    load_persona_fn=lambda *a, **kw: load_persona(*a, **kw),
    load_lore_entry_fn=lambda *a, **kw: load_lore_entry(*a, **kw),
    casual_chat_root_fn=lambda: _CASUAL_CHAT_ROOT,
    is_codex_model_fn=lambda *a, **kw: is_codex_model(*a, **kw),
    models_match_fn=lambda *a, **kw: models_match(*a, **kw),
    generate_canvas_slug_fn=lambda *a, **kw: generate_canvas_slug(*a, **kw),
    get_db_fn=lambda: db.get_db(),
    ws_send_fn=lambda *a, **kw: _ws_send(*a, **kw),
    prune_client_generation_subscriptions_fn=lambda *a, **kw: _prune_client_generation_subscriptions(*a, **kw),
    resolve_queue_target_fn=lambda *a, **kw: _resolve_queue_target(*a, **kw),
    single_lane_queue_barrier_draft_id_fn=lambda *a, **kw: _single_lane_queue_barrier_draft_id(*a, **kw),
    application_tasks_fn=lambda: _application_state.tasks,
    dispatch_ready_queued_generations_fn=lambda *a, **kw: _dispatch_ready_queued_generations(*a, **kw),
    find_client_websocket_fn=lambda *a, **kw: _find_client_websocket(*a, **kw),
    launch_generation_task_fn=lambda *a, **kw: _launch_generation_task(*a, **kw),
    stop_active_generations_fn=lambda *a, **kw: _stop_active_generations(*a, **kw),
    parse_image_paths_fn=lambda *a, **kw: _parse_image_paths(*a, **kw),
    describe_image_fn=lambda *a, **kw: describe_image(*a, **kw),
)
app.include_router(_conversation_tree_router)

# Bindings keep every original server name callable (tests and server internals use them).
shutdown = endpoint_for(_supervision_router, "/shutdown", method="POST")
api_list_generations = endpoint_for(_supervision_router, "/api/generations", method="GET")
api_build_identity = endpoint_for(_supervision_router, "/api/build-identity", method="GET")
api_admin_supervision = endpoint_for(_supervision_router, "/api/admin/supervision", method="GET")
api_admin_permission_response = endpoint_for(_supervision_router, "/api/admin/permissions/{request_id}", method="POST")
api_context_retrieval = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/context-retrieval", method="POST")
api_child_context_retrieval = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}/context-retrieval", method="POST")
api_agent_models = endpoint_for(_supervision_router, "/api/agent-models", method="GET")
api_spawn_agent_run = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/agent-runs", method="POST")
api_list_agent_runs = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/agent-runs", method="GET")
api_get_agent_run = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}", method="GET")
api_list_agent_events = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}/events", method="GET")
api_release_agent_result = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}/release", method="POST")
api_get_airlock_policy = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/airlock-policy", method="GET")
api_set_airlock_policy = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/airlock-policy", method="PUT")
api_scan_agent_run = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}/scan", method="POST")
api_release_airlock_batch = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/airlock/release-batch", method="POST")
api_dismiss_airlock_runs = endpoint_for(_supervision_router, "/api/conversations/{conv_id}/airlock/dismiss", method="POST")
api_cancel_agent_run = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}/cancel", method="POST")
api_resume_agent_run = endpoint_for(_supervision_router, "/api/agent-runs/{run_id}/resume", method="POST")
api_admin_child_action = endpoint_for(_supervision_router, "/api/admin/agent-runs/{run_id}/{action}", method="POST")
api_kill_generation = endpoint_for(_supervision_router, "/api/generations/{draft_msg_id}/kill", method="POST")
api_debug_state = endpoint_for(_supervision_router, "/api/debug/state", method="GET")
api_debug_stream_state = endpoint_for(_supervision_router, "/api/debug/stream-state/{conv_id}", method="GET")
list_permission_rules = endpoint_for(_hook_item_router, "/api/conversations/{conv_id}/permission-rules", method="GET")
revoke_permission_rule = endpoint_for(_hook_item_router, "/api/conversations/{conv_id}/permission-rules/{rule_id}", method="DELETE")
api_local_models = endpoint_for(_settings_model_router, "/api/local/models", method="GET")
api_local_vision_models = endpoint_for(_settings_model_router, "/api/local/vision-models", method="GET")
api_local_refresh_models = endpoint_for(_settings_model_router, "/api/local/refresh-models", method="POST")
api_local_all_models = endpoint_for(_settings_model_router, "/api/local/all-models", method="GET")
api_local_refresh_all_models = endpoint_for(_settings_model_router, "/api/local/refresh-all-models", method="POST")
api_get_models_config = endpoint_for(_settings_model_router, "/api/models-config", method="GET")
api_update_models_config = endpoint_for(_settings_model_router, "/api/models-config", method="PUT")
api_get_disk_models = endpoint_for(_settings_model_router, "/api/disk-models", method="GET")
api_update_model_ids = endpoint_for(_settings_model_router, "/api/update-model-ids", method="POST")
api_list_conversations = endpoint_for(_conversation_tree_router, "/api/conversations", method="GET")
api_create_conversation = endpoint_for(_conversation_tree_router, "/api/conversations", method="POST")
api_create_casual_chat = endpoint_for(_conversation_tree_router, "/api/casual-chats", method="POST")
api_update_codex_goal = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/codex-goal", method="POST")
api_get_conversation = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}", method="GET")
api_update_conversation = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}", method="PUT")
api_delete_conversation = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}", method="DELETE")
api_weave_capabilities = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/weave/capabilities", method="GET")
api_weave_verify_budget = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/weave/verify-budget", method="POST")
api_weave_memory = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/weave/memory", method="GET")
api_correct_weave_memory = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/weave/memory", method="PUT")
api_get_tree = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/tree", method="GET")
api_get_tree_map = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/tree/map", method="GET")
api_update_message = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/messages/{msg_id}", method="PUT")
api_delete_branch = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/messages/{msg_id}", method="DELETE")
api_get_branch = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/branch/{leaf_id}", method="GET")
api_switch_branch = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/switch-branch/{leaf_id}", method="POST")
api_list_loom_threads = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/threads", method="GET")
api_get_loom_cursor = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/cursor/{client_instance_id}", method="GET")
api_select_loom_cursor = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/cursor", method="POST")
api_create_loom_thread = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/threads", method="POST")
api_add_message = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/messages", method="POST")
api_generation_queue = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/generation-queue", method="GET")
api_resume_queued_generation = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/generation-queue/{user_msg_id}/resume", method="POST")
api_get_siblings = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/messages/{msg_id}/siblings", method="GET")
api_get_children = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/messages/{msg_id}/children", method="GET")
api_regenerate = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/regenerate/{msg_id}", method="POST")
api_stop_generation = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/stop", method="POST")
api_redescribe = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/redescribe/{msg_id}", method="POST")
api_fork_conversation = endpoint_for(_conversation_tree_router, "/api/conversations/{conv_id}/fork/{msg_id}", method="POST")
api_get_config = endpoint_for(_settings_model_router, "/api/config", method="GET")
api_visual_settings = endpoint_for(_settings_model_router, "/api/visual-settings", method="GET")
api_update_config = endpoint_for(_settings_model_router, "/api/config", method="PUT")
api_get_openrouter_secrets = endpoint_for(_settings_model_router, "/api/openrouter/secrets", method="GET")
api_post_openrouter_secrets = endpoint_for(_settings_model_router, "/api/openrouter/secrets", method="POST")
api_get_openrouter_usage = endpoint_for(_settings_model_router, "/api/openrouter/usage", method="GET")
api_get_provider_usage = endpoint_for(_settings_model_router, "/api/provider-usage", method="GET")
api_post_openrouter_provision = endpoint_for(_settings_model_router, "/api/openrouter/provision", method="POST")
api_get_openrouter_models = endpoint_for(_settings_model_router, "/api/models/openrouter", method="GET")
api_post_openrouter_models = endpoint_for(_settings_model_router, "/api/models/openrouter", method="POST")
api_cc_models = endpoint_for(_settings_model_router, "/api/cc-models", method="GET")
api_model_registry_script = endpoint_for(_settings_model_router, "/api/model-registry.js", method="GET")
api_goose_diagnostics = endpoint_for(_settings_model_router, "/api/goose/diagnostics", method="GET")
api_cc_models_refresh = endpoint_for(_settings_model_router, "/api/cc-models/refresh", method="POST")
api_cc_models_status = endpoint_for(_settings_model_router, "/api/cc-models/status", method="GET")
api_llama_models = endpoint_for(_settings_model_router, "/api/llama/models", method="GET")
api_publish_chat_item = endpoint_for(_hook_item_router, "/api/conversations/{conv_id}/chat-items", method="POST")
api_download_chat_item = endpoint_for(_hook_item_router, "/api/chat-items/{item_id}/file", method="GET")
handle_cc_permission = endpoint_for(_hook_item_router, "/api/cc-permission", method="POST")
handle_cc_tool_start = endpoint_for(_hook_item_router, "/api/cc-tool-start", method="POST")
handle_cc_tool_result = endpoint_for(_hook_item_router, "/api/cc-tool-result", method="POST")
_release_agent_result = _supervision_router._release_agent_result
_cancel_agent_run = _supervision_router._cancel_agent_run
_resume_agent_run = _supervision_router._resume_agent_run
_chat_presentation_owner = _hook_item_router._chat_presentation_owner
list_skills = endpoint_for(_skill_module_router, "/api/skills", method="GET")
get_cc_hooks = endpoint_for(_skill_module_router, "/api/cc-hooks", method="GET")
codex_diagnostics = endpoint_for(_skill_module_router, "/api/codex-diagnostics", method="GET")
list_modules = endpoint_for(_skill_module_router, "/api/modules", method="GET")
sync_modules = endpoint_for(_skill_module_router, "/api/modules/sync", method="POST")
toggle_module = endpoint_for(_skill_module_router, "/api/modules/{module_id}/enabled", method="PUT")
create_user_skill = endpoint_for(_skill_module_router, "/api/skills/create", method="POST")
list_user_skills = endpoint_for(_skill_module_router, "/api/skills/user", method="GET")
delete_user_skill = endpoint_for(_skill_module_router, "/api/skills/user/{skill_name}", method="DELETE")


# ── WebSocket Chat ──


async def _ws_send(conv_id: int, data: dict):
    await _ws_transport._ws_send(
        conv_id,
        data,
        generation_snapshots=_generation_state.generation_snapshots,
        active_websockets=_generation_state.active_websockets,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
        stream_state=_generation_state.stream_state,
        stream_event_types=_STREAM_EVENT_TYPES,
        scrub_surrogates_fn=_scrub_surrogates,
    )


async def _ws_reply(websocket: WebSocket, conv_id: int, data: dict) -> None:
    await _ws_transport._ws_reply(
        websocket,
        conv_id,
        data,
        event_sequencer=_generation_state.event_sequencer,
        scrub_surrogates_fn=_scrub_surrogates,
    )


def _has_active_generation_for_conv(conv_id: int) -> bool:
    return _turn_lifecycle._has_active_generation_for_conv(
        conv_id, active_generations=_generation_state.active_generations
    )


async def _provider_lane_occupied(conv_id: int) -> bool:
    return await _turn_lifecycle._provider_lane_occupied(
        conv_id,
        db=db,
        active_generations=_generation_state.active_generations,
        pid_alive_fn=_pid_alive,
    )


async def _single_lane_queue_barrier_draft_id(conv_id: int) -> int | None:
    return await _turn_lifecycle._single_lane_queue_barrier_draft_id(
        conv_id,
        db=db,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        pid_alive_fn=_pid_alive,
    )


async def _pause_serial_queue_for_cancel(
    conv_id: int, *, draft_msg_id: int | None = None
) -> int:
    return await _turn_lifecycle._pause_serial_queue_for_cancel(
        conv_id,
        draft_msg_id=draft_msg_id,
        db=db,
        truthy_setting_fn=_truthy_setting,
        ws_send_fn=_ws_send,
    )


def _active_generation_keys_for_cancel(
    conv_id: int,
    gen_id: int | str | None = None,
    draft_msg_id: int | str | None = None,
) -> list[tuple[int, int | None, int]]:
    return _turn_lifecycle._active_generation_keys_for_cancel(
        conv_id,
        gen_id,
        draft_msg_id,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
    )


async def _stop_active_generations(
    conv_id: int,
    action: str,
    *,
    gen_id: int | str | None = None,
    draft_msg_id: int | str | None = None,
) -> dict:
    return await _turn_lifecycle._stop_active_generations(
        conv_id,
        action,
        gen_id=gen_id,
        draft_msg_id=draft_msg_id,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        active_generation_keys_for_cancel_fn=_active_generation_keys_for_cancel,
        pause_serial_queue_for_cancel_fn=_pause_serial_queue_for_cancel,
        request_generation_stop_fn=_request_generation_stop,
        resolve_pending_permissions_for_scope_fn=_resolve_pending_permissions_for_scope,
        ws_send_fn=_ws_send,
    )


async def _finalize_user_stopped_generation(
    conv_id: int,
    draft_msg_id: int | None,
    *,
    partial_text: str = "",
    content_blocks=None,
    session_id: str | None = None,
    session_mode: str | None = None,
    model_used: str | None = None,
    model_attestation=None,
    generation_ms: int | None = None,
    time_to_first_token_ms: int | None = None,
) -> dict | None:
    return await _turn_lifecycle._finalize_user_stopped_generation(
        conv_id,
        draft_msg_id,
        partial_text=partial_text,
        content_blocks=content_blocks,
        session_id=session_id,
        session_mode=session_mode,
        model_used=model_used,
        model_attestation=model_attestation,
        generation_ms=generation_ms,
        time_to_first_token_ms=time_to_first_token_ms,
        db=db,
        generation_stop_disposition_fn=_generation_stop_disposition,
        ws_send_fn=_ws_send,
    )


async def _send_generation_idle_if_quiescent(conv_id: int):
    await _turn_lifecycle._send_generation_idle_if_quiescent(
        conv_id,
        provider_lane_occupied_fn=_provider_lane_occupied,
        ws_send_fn=_ws_send,
    )


async def _probe_followed_generation(websocket, conv_id: int, data: dict):
    await _turn_lifecycle._probe_followed_generation(
        websocket,
        conv_id,
        data,
        db=db,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
        websocket_can_subscribe_run_fn=_websocket_can_subscribe_run,
        send_active_gen_state_fn=_send_active_gen_state,
    )


async def _record_first_response(conv_id, draft_id, gen_key, started_at, first_ms):
    return await _turn_lifecycle._record_first_response(
        conv_id,
        draft_id,
        gen_key,
        started_at,
        first_ms,
        db=db,
        mark_generation_timing_fn=_mark_generation_timing,
        update_gen_snapshot_fn=_update_gen_snapshot,
        ws_send_fn=_ws_send,
    )


async def _permission_socket_can_recover(websocket, conv_id, run_id, draft_msg_id) -> bool:
    return await _permission_bridge._permission_socket_can_recover(
        websocket, conv_id, run_id, draft_msg_id,
        event_router=_generation_state.event_router,
        websocket_can_subscribe_run_fn=_websocket_can_subscribe_run,
        permission_socket_is_on_exact_draft_fn=_permission_socket_is_on_exact_draft,
    )


async def _child_permission_response_authorized(websocket, conv_id, pending) -> bool:
    return await _permission_bridge._child_permission_response_authorized(
        websocket, conv_id, pending,
        find_client_websocket_fn=_find_client_websocket,
        permission_socket_can_recover_fn=_permission_socket_can_recover,
    )


async def _send_pending_permissions_to_socket(
    websocket: WebSocket, conv_id: int, *, only_new: bool = False
) -> None:
    await _permission_bridge._send_pending_permissions_to_socket(
        websocket, conv_id,
        only_new=only_new,
        db=db,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
        pending_hook_permissions=_generation_state.pending_hook_permissions,
        find_client_websocket_fn=_find_client_websocket,
        permission_socket_can_recover_fn=_permission_socket_can_recover,
        generation_branch_for_scope_fn=_generation_branch_for_scope,
        scrub_surrogates_fn=_scrub_surrogates,
    )


async def _handle_generation_with_workspace_safety(
    websocket: WebSocket | None, conv_id: int, data: dict
):
    """Wrap every tool-capable provider turn in one neutral recovery boundary."""
    conv = await db.get_conversation(conv_id)
    project_dir = conv.get("project_dir") if conv else None
    mode = conv.get("mode") if conv else None
    try:
        loom_instances.require_mode(mode)
        if project_dir or loom_instances.current_instance():
            loom_instances.require_workspace(project_dir)
    except ValueError as exc:
        await _ws_send(conv_id, {"type": "error", "error": str(exc)})
        return
    gen_key = getattr(asyncio.current_task(), "_gen_key", None)
    generation_id = gen_key[2] if gen_key else data.get("_gen_id")

    async def _preparing(phase: str, text: str, **extra) -> None:
        if gen_key:
            _update_gen_snapshot(
                gen_key,
                phase=phase,
                status_text=text,
                **extra,
            )
        await _ws_send(
            conv_id,
            {
                "type": "generation_preparing",
                "phase": phase,
                "text": text,
                "parent_id": data.get("parent_id"),
                "cc_model": data.get("cc_model") or (conv or {}).get("cc_model"),
                **extra,
            },
        )

    await turn_preparation.run_prepared_turn(
        project_dir,
        conversation_id=conv_id,
        generation_id=generation_id,
        recovery_enabled=(mode in _AGENT_WORKSPACE_MODES
                          and bool(getattr(config, "turn_start_snapshot", False))),
        canvas_enabled=bool(conv and conv.get("canvas_enabled")),
        snapshot_timeout=getattr(config, "workspace_snapshot_timeout_seconds", 60),
        canvas_guidance=CANVAS_CLAUDE_MD,
        on_preparing=_preparing,
        on_report=lambda report: _ws_send(conv_id, report),
        run_provider=lambda: _handle_generation(websocket, conv_id, data),
        timed_await=_generation_timed_await,
    )


async def _ws_broadcast_all(data: dict):
    await _ws_transport._ws_broadcast_all(
        data,
        active_websockets=_generation_state.active_websockets,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
    )


async def _send_active_gen_state(websocket: WebSocket, conv_id: int) -> bool:
    return await _ws_transport._send_active_gen_state(
        websocket,
        conv_id,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
    )


async def _websocket_can_subscribe_run(
    websocket: WebSocket,
    conv_id: int,
    run_id: str | int | None,
) -> bool:
    return await _ws_transport._websocket_can_subscribe_run(
        websocket,
        conv_id,
        run_id,
        db=db,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
    )


async def _prune_client_generation_subscriptions(
    conv_id: int, client_instance_id: str | None
) -> None:
    await _ws_transport._prune_client_generation_subscriptions(
        conv_id,
        client_instance_id,
        active_websockets=_generation_state.active_websockets,
        event_router=_generation_state.event_router,
        websocket_can_subscribe_run_fn=_websocket_can_subscribe_run,
        subscribe_cursor_generation_fn=_subscribe_cursor_generation,
    )


async def _subscribe_cursor_generation(websocket: WebSocket, conv_id: int) -> str | None:
    return await _ws_transport._subscribe_cursor_generation(
        websocket,
        conv_id,
        db=db,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        event_router=_generation_state.event_router,
    )


@app.websocket("/ws/chat/{conv_id}")
async def ws_chat(websocket: WebSocket, conv_id: int):
    await websocket.accept()
    websocket._loom_connected_at = time.monotonic()
    websocket_client_instance_id = websocket.query_params.get("client_instance_id")
    websocket_run_id = websocket.query_params.get("run_id")
    websocket._client_instance_id = websocket_client_instance_id
    websocket._agent_event_batches = websocket.query_params.get("child_event_batches") == "1"
    print(f"[WS] Connection opened for conv={conv_id}")
    if conv_id not in _generation_state.active_websockets:
        _generation_state.active_websockets[conv_id] = set()
    _generation_state.active_websockets[conv_id].add(websocket)
    _generation_state.event_router.register(websocket, conv_id)

    # The durable cursor is the authority. A remembered run id is only a hint;
    # it cannot subscribe a page positioned on another thread.
    if websocket_run_id and await _websocket_can_subscribe_run(
        websocket, conv_id, websocket_run_id
    ):
        _generation_state.event_router.subscribe(websocket, canonical_run_id(websocket_run_id))
    else:
        await _subscribe_cursor_generation(websocket, conv_id)
    try:
        await _continue_ws_chat(
            websocket, conv_id, websocket_client_instance_id
        )
    except WebSocketDisconnect:
        # The peer can close between accept() and the first replay send.
        pass
    except RuntimeError as exc:
        # Starlette reports a disappeared transport as a RuntimeError. It
        # is a disconnect, not an ASGI application failure.
        if 'not connected' not in str(exc).lower() and 'disconnect' not in str(exc).lower():
            print(f'[WS] Socket setup failed conv={conv_id}: {exc}')


def _active_generation_snapshots_for_conv(conv_id: int) -> list[dict]:
    return _turn_lifecycle._active_generation_snapshots_for_conv(
        conv_id,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
    )


async def _resolve_queue_target(
    conv_id: int,
    anchor_id: int | None,
    explicit_draft_id: int | str | None = None,
) -> int | None:
    return await _turn_lifecycle._resolve_queue_target(
        conv_id,
        anchor_id,
        explicit_draft_id,
        db=db,
        active_generation_snapshots_for_conv_fn=_active_generation_snapshots_for_conv,
    )


def _find_client_websocket(conv_id: int, client_instance_id: str | None):
    return _ws_transport._find_client_websocket(
        conv_id, client_instance_id, active_websockets=_generation_state.active_websockets
    )


async def _run_id_belongs_to_conversation(run_id: str | int | None, conv_id: int) -> bool:
    return await _ws_transport._run_id_belongs_to_conversation(
        run_id, conv_id, db=db, active_generations=_generation_state.active_generations
    )


async def _create_generation_draft(
    conv_id: int,
    conv: dict,
    parent_id: int,
) -> dict:
    return await _turn_lifecycle._create_generation_draft(
        conv_id,
        conv,
        parent_id,
        db=db,
        agent_workspace_modes=_AGENT_WORKSPACE_MODES,
        truthy_setting_fn=_truthy_setting,
    )


async def _finish_deferred_generation_teardown(task, conv_id, draft_msg_id, lease_id, terminal_state):
    await _turn_lifecycle._finish_deferred_generation_teardown(
        task,
        conv_id,
        draft_msg_id,
        lease_id,
        terminal_state,
        db=db,
        generation_providers_exited_fn=_generation_providers_exited,
        mark_generation_timing_fn=_mark_generation_timing,
        send_generation_idle_if_quiescent_fn=_send_generation_idle_if_quiescent,
    )


def _next_generation_seq() -> int:
    """Take the next generation id.  The state owns the counter; tests restore it."""
    return _generation_state.next_generation_seq()


def _dispatch_deps() -> generation_dispatch.DispatchDeps:
    """Resolve every launch/dispatch seam from Main at call time.

    Tests replace these names on ``server``; building the bundle per call keeps
    the replacement in force inside the moved bodies.
    """
    return generation_dispatch.DispatchDeps(
        db=db,
        active_generations=_generation_state.active_generations,
        generation_snapshots=_generation_state.generation_snapshots,
        application_tasks=_application_state.tasks,
        event_router=_generation_state.event_router,
        generation_admission_lock=_application_state.admission_lock,
        dispatch_lock=_generation_state.queued_dispatch_lock,
        agent_workspace_modes=_AGENT_WORKSPACE_MODES,
        next_generation_seq=_next_generation_seq,
        mode_for_cc_model=_mode_for_cc_model,
        new_generation_timing=_new_generation_timing,
        generation_task_entry=_generation_task_entry,
        update_gen_snapshot=_update_gen_snapshot,
        find_client_websocket=_find_client_websocket,
        launch_generation_task_admitted=_launch_generation_task_admitted,
        launch_generation_task=_launch_generation_task,
        handle_compact=_handle_compact,
        handle_generation_with_workspace_safety=_handle_generation_with_workspace_safety,
        create_generation_draft=_create_generation_draft,
        advance_unambiguous_generation_cursors=_advance_unambiguous_generation_cursors,
        finish_deferred_generation_teardown=_finish_deferred_generation_teardown,
        generation_providers_exited=_generation_providers_exited,
        generation_stop_disposition=_generation_stop_disposition,
        mark_generation_timing=_mark_generation_timing,
        send_generation_idle_if_quiescent=_send_generation_idle_if_quiescent,
        ws_send=_ws_send,
        dispatch_ready_queued_generations=_dispatch_ready_queued_generations,
        active_generation_snapshots_for_conv=_active_generation_snapshots_for_conv,
        provider_lane_occupied=_provider_lane_occupied,
        truthy_setting=_truthy_setting,
    )


async def _generation_task_entry(
    websocket: WebSocket | None,
    conv_id: int,
    payload: dict,
    lease_id: str | None,
) -> None:
    """Run one turn.  Body lives in exo.runtime.generation_dispatch."""
    await generation_dispatch.run_generation_task_entry(
        websocket, conv_id, payload, lease_id, deps=_dispatch_deps()
    )


async def _launch_generation_task(
    websocket: WebSocket | None,
    conv_id: int,
    data: dict,
    client_instance_id: str | None = None,
    *,
    preacquired_lease_id: str | None = None,
) -> tuple[tuple[int, int | None, int], asyncio.Task]:
    """Serialize launch admission against Loom shutdown."""
    return await generation_dispatch.run_launch_generation_task(
        websocket,
        conv_id,
        data,
        client_instance_id,
        preacquired_lease_id=preacquired_lease_id,
        deps=_dispatch_deps(),
    )


async def _launch_generation_task_admitted(
    websocket: WebSocket | None,
    conv_id: int,
    data: dict,
    client_instance_id: str | None = None,
    *,
    preacquired_lease_id: str | None = None,
) -> tuple[tuple[int, int | None, int], asyncio.Task]:
    """Reserve the durable lane and create the turn task.

    Body lives in exo.runtime.generation_dispatch.
    """
    return await generation_dispatch.run_launch_generation_task_admitted(
        websocket,
        conv_id,
        data,
        client_instance_id,
        preacquired_lease_id=preacquired_lease_id,
        deps=_dispatch_deps(),
    )


async def _dispatch_ready_queued_generations(conv_id: int | None = None):
    """Launch durable continuations whose prerequisite draft has finished."""
    return await generation_dispatch.run_dispatch_ready_queued_generations(
        conv_id, deps=_dispatch_deps()
    )


def _ws_chat_deps() -> ws_chat_routes.WsChatDeps:
    """Resolve the socket loop's seams from Main at call time."""
    return ws_chat_routes.WsChatDeps(
        db=db,
        active_generations=_generation_state.active_generations,
        active_websockets=_generation_state.active_websockets,
        event_router=_generation_state.event_router,
        event_sequencer=_generation_state.event_sequencer,
        pending_hook_permissions=_generation_state.pending_hook_permissions,
        answer_pending_permission=_answer_pending_permission,
        child_permission_response_authorized=_child_permission_response_authorized,
        find_client_websocket=_find_client_websocket,
        launch_generation_task=_launch_generation_task,
        permission_socket_can_recover=_permission_socket_can_recover,
        probe_followed_generation=_probe_followed_generation,
        send_active_gen_state=_send_active_gen_state,
        send_pending_permissions_to_socket=_send_pending_permissions_to_socket,
        stop_active_generations=_stop_active_generations,
        truthy_setting=_truthy_setting,
        websocket_can_subscribe_run=_websocket_can_subscribe_run,
        ws_reply=_ws_reply,
    )


async def _continue_ws_chat(
    websocket: WebSocket,
    conv_id: int,
    websocket_client_instance_id: str | None,
):
    """Read and route this page's messages.  Body in exo.web.ws_chat."""
    await ws_chat_routes.run_ws_chat(
        websocket, conv_id, websocket_client_instance_id, deps=_ws_chat_deps()
    )


async def _queued_generation_scheduler_loop():
    """Recovery loop for reconnects, races, and server-restored queues."""
    while True:
        try:
            await _dispatch_ready_queued_generations()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[QUEUE] Scheduler pass failed: {exc!r}")
        await asyncio.sleep(1)


from exo.generation import compaction
from exo.generation.compaction import _compactable_anthropic_source


async def _handoff_payload_budget(branch, model, harness, *, backend=None):
    # Keep the server signature; the compaction module takes its history and
    # image-path helpers explicitly so it never imports this module.
    return await compaction._handoff_payload_budget(
        branch, model, harness, backend=backend,
        build_history_prompt_fn=_build_claude_history_prompt,
        parse_image_paths_fn=_parse_image_paths,
    )


async def _recheck_completed_codex_boundary(branch, decision, model, project_dir):
    # The live client module is passed in so monkeypatching server.codex_client still applies.
    return await turn_prompts._recheck_completed_codex_boundary(
        branch, decision, model, project_dir, codex_client_mod=codex_client,
    )


async def _patch_marker_with_summary(conv_id: int, marker_id: int, new_session: str):
    await compaction._patch_marker_with_summary(
        conv_id, marker_id, new_session,
        ws_send_fn=_ws_send, db=db, claude_client=claude_client,
    )


async def _run_compact_handoff(
    conv_id: int,
    conv: dict,
    parent_leaf_id: int,
    target_model: str,
    cc_effort: str,
    project_dir: str,
):
    return await compaction._run_compact_handoff(
        conv_id, conv, parent_leaf_id, target_model, cc_effort, project_dir,
        ws_send_fn=_ws_send, application_tasks=_application_state.tasks,
        db=db, claude_client=claude_client,
    )


async def _handle_compact(websocket: WebSocket, conv_id: int, data: dict):
    await compaction._handle_compact(
        websocket, conv_id, data,
        ws_send_fn=_ws_send, ws_reply_fn=_ws_reply,
        workspace_modes=_AGENT_WORKSPACE_MODES, db=db,
    )


def _operator_profiles() -> list[dict]:
    """Approved operator profiles, read through Main's registry seam."""
    return _mr__operator_profiles(extension_registry_fn=_extension_registry)


def _operator_mcp_names() -> list[str]:
    """Expected operator MCP names for the Codex diagnostics endpoint."""
    return _mr__operator_mcp_names(extension_registry_fn=_extension_registry)


def _operator_block_reason(cc_model: str, *, use_umans: bool = False) -> str | None:
    """Refuse operator traffic that has no approved profile or lockdown port."""
    return _mr__operator_block_reason(
        cc_model, use_umans=use_umans, operator_profiles_fn=_operator_profiles,
    )


async def _record_turn_model_attestation(
    conv_id: int,
    draft_msg_id: int,
    parent_id: int | None,
    attestation: dict | None,
    gen_key=None,
) -> dict | None:
    """Persist and broadcast the strongest model identity evidence for a turn."""
    return await _mr__record_turn_model_attestation(
        conv_id, draft_msg_id, parent_id, attestation, gen_key,
        db=db, ws_send_fn=_ws_send, update_gen_snapshot_fn=_update_gen_snapshot,
    )


async def _handle_generation(websocket: WebSocket, conv_id: int, data: dict):
    """Handle a generation request over WebSocket — routes by conversation mode."""
    parent_id = data.get("parent_id")
    if parent_id is None:
        raise ValueError("Generation requires an explicit persisted parent message")
    parent_msg = await db.get_message(parent_id)
    if not parent_msg or int(parent_msg.get("conversation_id") or 0) != int(conv_id):
        raise ValueError("Generation parent does not belong to this conversation")
    parent_thread_id = parent_msg.get("loom_thread_id")
    if not parent_thread_id:
        raise ValueError("Generation parent has no Loom thread identity")
    if data.get("loom_thread_id") and str(data["loom_thread_id"]) != str(
        parent_thread_id
    ):
        raise ValueError("Generation thread identity does not match its parent")
    data["loom_thread_id"] = parent_thread_id

    conv = await db.get_conversation(conv_id)
    if reason := model_registry.retirement_reason((conv or {}).get("mode"), data.get("cc_model") or (conv or {}).get("cc_model")):
        raise HTTPException(410, reason)
    if conv and conv.get("local_model") and config.llama_model:
        local_model = conv["local_model"]
        if models_match(local_model, config.llama_model):
            if local_model != config.llama_model:
                await db.update_conversation_fields(conv_id, local_model=config.llama_model)
                conv = dict(conv)
                conv["local_model"] = config.llama_model
    if conv and conv.get("cc_model") and config.llama_model:
        cc_model = conv["cc_model"]
        is_api = any(
            cc_model.startswith(prefix)
            for prefix in ("claude-", "fable", "sonnet", "haiku", "opus", "gemini", "Gemini", "gpt", "GPT", "goose:", "openrouter:", "dream:", "umans-", "codex", "o3", "o4")
        )
        if not is_api and models_match(cc_model, config.llama_model):
            if cc_model != config.llama_model:
                await db.update_conversation_fields(conv_id, cc_model=config.llama_model)
                conv = dict(conv)
                conv["cc_model"] = config.llama_model

    mode = conv.get("mode", "weave") if conv else "weave"
    if mode in {"claude", "codex", "gemini", "openrouter", "umans", "goose", "local"}:
        requested_cc_model = data.get("cc_model") or (conv.get("local_model") if mode == "local" else None) or conv.get("cc_model") or ""
        if requested_cc_model or mode != "local":
            target_mode = _mode_for_cc_model(requested_cc_model)
            if target_mode is None:
                await _ws_send(
                    conv_id,
                    {
                        "type": "error",
                        "provider": mode,
                        "stage": "model_resolution",
                        "requested_model": requested_cc_model,
                        "error": (
                            f"Unknown model selector '{requested_cc_model}'; "
                            "refresh the picker or choose an available model"
                        ),
                    },
                )
                return
            if target_mode != mode:
                conv = dict(conv)
                conv["mode"] = target_mode
                conv["cc_model"] = requested_cc_model
                if target_mode == "local":
                    conv["local_model"] = requested_cc_model
                mode = target_mode
                if not _truthy_setting(conv.get("parallel_agents_enabled")):
                    updates = {"mode": target_mode, "cc_model": requested_cc_model}
                    if target_mode == "local":
                        updates["local_model"] = requested_cc_model
                    await db.update_conversation_fields(conv_id, **updates)

    if mode in ("claude", "gemini", "codex", "openrouter"):
        await _handle_claude_generation(websocket, conv_id, conv, data)
        return

    if mode == "goose":
        await _handle_goose_generation(websocket, conv_id, conv, data)
        return

    if mode == "local":
        await _handle_local_generation(websocket, conv_id, conv, data)
        return

    if mode == "umans":
        await _handle_umans_generation(websocket, conv_id, conv, data)
        return

    # NOTE: A dream-model short-circuit used to live here, routing weave convs
    # that picked the DiffusionGemma model to _handle_dream_completion. It was
    # removed so dream-model weave convs flow into _handle_ooda_generation /
    # _handle_weave_generation, which build the full structured prompt
    # (character + style + state cards + persona/lore) via prompt_engine and
    # pass it to llama_client.stream_chat/sync_chat — and llama_client already
    # routes dream models to config.dream_host transparently
    # (_is_dream_model / _chat_host_for_model). _handle_dream_completion is
    # retained below but no longer reached from this dispatcher.

    # Backstage convs always go through OODA so state card tools are available.
    # The model is picked from cc-inline-controls in the UI and sent as cc_model;
    # inject it as local_model so the OODA handler uses it for the llama call.
    if conv.get("backstage_parent_id") and data.get("cc_model"):
        conv = dict(conv)
        conv["local_model"] = data["cc_model"]
        # Also persist so the dropdown re-selects on next load
        await db.update_conversation_fields(conv_id, local_model=data["cc_model"])

    from exo.roleplay import weave_settings
    legacy_weave = weave_settings.resolve(conv).get("full_mode") == "legacy"
    from exo.providers import llama_client as _weave_llama
    _selected_weave_model = conv.get("local_model") or config.llama_model
    legacy_weave = legacy_weave or _weave_llama._is_dream_model(_selected_weave_model) or _weave_llama.openrouter_client.is_openrouter_model(_selected_weave_model)
    if legacy_weave and _truthy_setting(conv.get("ooda_enabled")) and not _truthy_setting(conv.get("system_only")):
        await _handle_ooda_generation(websocket, conv_id, conv, data)
    else:
        await _handle_weave_generation(websocket, conv_id, conv, data)


async def _handle_claude_generation(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Turn body moved to exo.generation.claude_turn."""
    await claude_turn.run_claude_generation(
        websocket, conv_id, conv, data,
        deps=claude_turn.TurnDeps(
            IMAGE_EXTS=_IMAGE_EXTS,
            active_claude_procs=_generation_state.active_claude_procs,
            active_generations=_generation_state.active_generations,
            append_cc_interrupt_note=_append_cc_interrupt_note,
            application_tasks=_application_state.tasks,
            auto_approve_permissions=_generation_state.auto_approve_permissions,
            build_claude_history_prompt=_build_claude_history_prompt,
            cc_has_streamed_output=_cc_has_streamed_output,
            cc_result_error_detail=_cc_result_error_detail,
            cc_should_adopt_result_text=_cc_should_adopt_result_text,
            create_generation_draft=_create_generation_draft,
            detect_model_fallback=_detect_model_fallback,
            dream_claude_model_id=_dream_claude_model_id,
            ensure_dream_shim_running=_ensure_dream_shim_running,
            failed_session_attestation=_failed_session_attestation,
            finalize_user_stopped_generation=_finalize_user_stopped_generation,
            format_rate_limit_note=_format_rate_limit_note,
            format_synthetic_error_note=_format_synthetic_error_note,
            generation_providers_exited=_generation_providers_exited,
            generation_snapshots=_generation_state.generation_snapshots,
            local_replay_region=_local_replay_region,
            mark_generation_timing=_mark_generation_timing,
            operator_block_reason=_operator_block_reason,
            parse_image_paths=_parse_image_paths,
            patch_marker_with_summary=_patch_marker_with_summary,
            prepare_agent_handoff=_prepare_agent_handoff,
            recheck_completed_codex_boundary=_recheck_completed_codex_boundary,
            record_turn_model_attestation=_record_turn_model_attestation,
            resolve_pending_permissions_for_scope=_resolve_pending_permissions_for_scope,
            send_generation_idle_if_quiescent=_send_generation_idle_if_quiescent,
            teardown_child_provider=_teardown_child_provider,
            track_generation_provider=_track_generation_provider,
            truthy_setting=_truthy_setting,
            turn_error_text=_turn_error_text,
            update_gen_snapshot=_update_gen_snapshot,
            ws_broadcast_all=_ws_broadcast_all,
            ws_send=_ws_send,
            handle_cc_permission=handle_cc_permission,
            is_codex_model=is_codex_model,
            is_dream_claude_model=is_dream_claude_model,
            is_gemini_model=is_gemini_model,
            is_umans_model=is_umans_model,
        ),
    )


async def _prepare_agent_handoff(branch, conv, model, harness, *, project_dir=None, reason="handoff", frozen_tail=False):
    return await compaction._prepare_agent_handoff(
        branch, conv, model, harness,
        project_dir=project_dir, reason=reason, frozen_tail=frozen_tail,
        ws_send_fn=_ws_send, update_gen_snapshot_fn=_update_gen_snapshot,
        build_history_prompt_fn=_build_claude_history_prompt, goose_client=goose_client,
    )


async def _handle_goose_generation(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Turn body moved to exo.generation.goose_turn."""
    await goose_turn.run_goose_generation(
        websocket, conv_id, conv, data,
        deps=goose_turn.TurnDeps(
            send=_ws_send,
            broadcast=_ws_broadcast_all,
            create_draft=_create_generation_draft,
            finalize_stopped=_finalize_user_stopped_generation,
            send_idle=_send_generation_idle_if_quiescent,
            update_snapshot=_update_gen_snapshot,
            record_attestation=_record_turn_model_attestation,
            active_generations=_generation_state.active_generations,
            snapshots=_generation_state.generation_snapshots,
            truthy_setting=_truthy_setting,
            active_goose_procs=_generation_state.active_goose_procs,
            append_attachment_notes=_append_attachment_notes,
            append_permission_feedback=_append_prior_acp_permission_feedback,
            append_provider_failure_note=_append_provider_failure_note,
            cc_has_streamed_output=_cc_has_streamed_output,
            cc_result_error_detail=_cc_result_error_detail,
            copy_latest_user_attachments=_copy_latest_user_attachments_for_goose,
            failed_session_attestation=_failed_session_attestation,
            generation_providers_exited=_generation_providers_exited,
            goose_selector_for_model=_goose_selector_for_model,
            local_replay_region=_local_replay_region,
            mark_generation_timing=_mark_generation_timing,
            model_attestation_status_text=_model_attestation_status_text,
            operator_block_reason=_operator_block_reason,
            prepare_agent_handoff=_prepare_agent_handoff,
            resolve_pending_permissions=_resolve_pending_permissions_for_scope,
            teardown_child_provider=_teardown_child_provider,
            track_generation_provider=_track_generation_provider,
        ),
    )


async def _handle_local_generation(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Handle Local mode: Claude Code launched against llama-server."""
    print(f"[LOCAL-GEN] Starting: conv_id={conv_id}, local_model={conv.get('local_model')}, action={data.get('action')}, parent_id={data.get('parent_id')}")
    # Local mode = Claude Code powered by a local model. Standard .gguf models
    # route through llama-server; the explicit Dream model routes through the
    # isolated Anthropic->Dream shim.
    conv = dict(conv)  # mutable copy
    # Map local_model into cc_model so _handle_claude_generation uses it
    local_model = data.get("cc_model") or conv.get("local_model") or config.llama_model
    if is_dream_claude_model(local_model):
        conv["cc_model"] = f"dream:{_dream_claude_model_id(local_model)}"
        conv["_use_llama"] = False
    else:
        conv["cc_model"] = local_model
        conv["_use_llama"] = True
    await _handle_claude_generation(websocket, conv_id, conv, data)


async def _handle_umans_generation(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Handle Umans mode: Claude Code launched against api.code.umans.ai."""
    print(f"[UMANS-GEN] Starting: conv_id={conv_id}, cc_model={conv.get('cc_model')}, action={data.get('action')}, parent_id={data.get('parent_id')}")
    # Umans mode = Claude Code powered by Umans AI remote models.
    # Reuse the full CC handler but with use_umans=True.
    conv = dict(conv)  # mutable copy
    conv["cc_model"] = conv.get("cc_model") or config.umans_model or "umans-coder"
    conv["_use_umans"] = True
    await _handle_claude_generation(websocket, conv_id, conv, data)

async def _handle_dream_completion(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Dream Engine one-shot completion; the turn itself is exo.generation.dream_turn.

    Deprecated and unreached: dream-model weave conversations flow through
    _handle_ooda_generation / _handle_weave_generation.
    """
    await dream_turn.run_dream_completion(
        websocket, conv_id, conv, data,
        deps=dream_turn.DreamTurnDeps(
            build_history_prompt=_build_claude_history_prompt,
            append_permission_feedback=_append_prior_acp_permission_feedback,
            create_draft=_create_generation_draft,
            send=_ws_send,
            broadcast=_ws_broadcast_all,
            finalize_stopped=_finalize_user_stopped_generation,
            send_idle=_send_generation_idle_if_quiescent,
            active_generations=_generation_state.active_generations,
            snapshots=_generation_state.generation_snapshots,
        ),
    )


async def _handle_ooda_generation(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Turn body moved to exo.generation.ooda_turn."""
    await ooda_turn.run_ooda_generation(
        websocket, conv_id, conv, data,
        deps=ooda_turn.TurnDeps(
            send=_ws_send,
            broadcast=_ws_broadcast_all,
            create_draft=_create_generation_draft,
            finalize_stopped=_finalize_user_stopped_generation,
            send_idle=_send_generation_idle_if_quiescent,
            update_snapshot=_update_gen_snapshot,
            record_first_response=_record_first_response,
            record_attestation=_record_turn_model_attestation,
            sync_chat=sync_chat,
            active_generations=_generation_state.active_generations,
            snapshots=_generation_state.generation_snapshots,
        ),
    )


async def _handle_weave_generation(
    websocket: WebSocket, conv_id: int, conv: dict, data: dict
):
    """Turn body moved to exo.generation.weave_turn."""
    await weave_turn.run_weave_generation(
        websocket, conv_id, conv, data,
        deps=weave_turn.TurnDeps(
            send=_ws_send,
            broadcast=_ws_broadcast_all,
            create_draft=_create_generation_draft,
            finalize_stopped=_finalize_user_stopped_generation,
            send_idle=_send_generation_idle_if_quiescent,
            update_snapshot=_update_gen_snapshot,
            record_first_response=_record_first_response,
            record_attestation=_record_turn_model_attestation,
            active_generations=_generation_state.active_generations,
            snapshots=_generation_state.generation_snapshots,
            minimal_ooda_enabled=_minimal_ooda_enabled,
            minimal_weave_system_prompt=_minimal_weave_system_prompt,
            stream_chat=stream_chat,
            truthy_setting=_truthy_setting,
        ),
    )


if __name__ == "__main__":
    import uvicorn

    ssl_kwargs = {}
    if os.path.exists(config.ssl_certfile) and os.path.exists(config.ssl_keyfile):
        ssl_kwargs["ssl_certfile"] = config.ssl_certfile
        ssl_kwargs["ssl_keyfile"] = config.ssl_keyfile
        print(f"[SSL] HTTPS enabled — cert={config.ssl_certfile}")
    else:
        print("[SSL] No certs found — running plain HTTP")

    uv_config = uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        ws="websockets-sansio",
        ws_ping_interval=20,
        ws_ping_timeout=20,
        # Keep the transport peer authoritative for network/authentication gates.
        proxy_headers=False,
        **ssl_kwargs,
    )
    from exo.network.tls import configure_uvicorn_tls

    tls_info = configure_uvicorn_tls(uv_config)
    if tls_info["enabled"]:
        pq_label = tls_info["pq_kex"] or f"unavailable on {tls_info['openssl']}"
        print(f"[SSL] TLS 1.3 minimum enforced; PQ key exchange={pq_label}")
    server = uvicorn.Server(uv_config)
    _application_state.server_ref.append(server)
    from exo.runtime.windows_shutdown import windows_shutdown_guard

    def _on_windows_shutdown(_ctrl_type: int) -> None:
        _request_generation_shutdown()
        server.should_exit = True

    with windows_shutdown_guard(_on_windows_shutdown):
        server.run()
