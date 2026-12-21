"""Child agent launch: target resolution, parent context, event fan-out and teardown.

Extracted from ``server.py``. Server-owned registries, sockets and helper
functions are keyword-only parameters so ``server.py`` can pass its live objects
(and its own monkeypatchable seams) per call. Modules owned by other packages
are imported directly and may be overridden through keyword-only parameters.
"""

import asyncio
import hashlib
import json
import time
from functools import partial
from pathlib import Path

from exo.core import database as _database
from exo.core import model_registry
from exo.core.config import config as _config
from exo.generation import compaction_markers
from exo.providers import claude_client as _claude_client
from exo.providers import codex_client as _codex_client
from exo.providers import gemini_client as _gemini_client
from exo.providers import goose_client as _goose_client
from exo.providers import openrouter_client as _openrouter_client
from exo.runtime import agent_access
from exo.runtime import image_generation
from exo.runtime.agent_supervisor import AgentTeardownError
from exo.runtime.event_router import LoomEventEnvelope
from exo.runtime.model_routing import (
    _dream_claude_model_id,
    _mode_for_cc_model,
    is_dream_claude_model,
)
from exo.web import loom_auth
from exo.workspace.canvas_workspace import add_canvas_notice


def _search_source_id(*, db=None) -> str:
    """Keep identical message IDs from switchable Loom databases separate."""
    db = _database if db is None else db
    identity = str(Path(db.DB_PATH).expanduser().resolve())
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _truthy_setting(value) -> bool:
    """Normalize SQLite/API boolean-ish values without making "0" truthy."""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


_AGENT_WORKSPACE_MODES = frozenset({
    "claude", "local", "gemini",
    "codex", "goose", "umans", "openrouter",
})


def _resolve_agent_target(run: dict, conv: dict | None, *, config=None) -> tuple[str, str]:
    """Resolve a child request without silently changing its model."""
    config = _config if config is None else config
    requested_harness = str(run.get("requested_harness") or "").strip().lower()
    profile = str(run.get("model_profile") or "").strip().lower()
    harness = requested_harness
    if profile == "local":
        harness = "local"
    if not harness:
        harness = str((conv or {}).get("mode") or "claude").strip().lower()
    aliases = {
        "agy": "gemini",
        "antigravity": "gemini",
        "cc": "claude",
        "dream_claude": "dream-claude",
    }
    harness = aliases.get(harness, harness)

    model = str(run.get("requested_model") or "").strip()
    inherited_harness = not requested_harness and profile != "local"
    if not model and inherited_harness and conv:
        if harness in {"claude", "codex", "gemini", "goose", "openrouter", "umans", "dream-claude"}:
            model = str(conv.get("cc_model") or "").strip()
        elif harness == "local":
            model = str(conv.get("local_model") or "").strip()
    if inherited_harness and model and harness in {"claude", "openrouter", "umans"}:
        routed = _mode_for_cc_model(model)
        if is_dream_claude_model(model):
            harness = "dream-claude"
        elif routed:
            harness = routed
    if reason := model_registry.retirement_reason(harness, model):
        raise ValueError(reason)
    if harness not in {
        "claude", "codex", "gemini", "goose", "local",
        "openrouter", "umans", "dream-claude",
    }:
        raise ValueError(f"Unsupported child harness: {harness}")
    if not model and profile == "local":
        model = (
            str((conv or {}).get("local_model") or "")
            if (conv or {}).get("mode") == "local" else ""
        ) or config.llama_model
    if not model:
        defaults = {
            "claude": "sonnet",
            "codex": "Codex (GPT-4o)",
            "gemini": "gemini:gemini-4-hydrogen-medium",
            "goose": config.goose_model,
            "local": config.llama_model,
            "dream-claude": (
                f"dream:{config.dream_model}" if getattr(config, "dream_model", None) else ""
            ),
            "openrouter": "",
            "umans": "",
        }
        model = str(defaults[harness] or "").strip()
    if not model:
        raise ValueError(f"No model configured for child harness: {harness}")
    if harness == "local" and is_dream_claude_model(model):
        harness = "dream-claude"
    return harness, model


async def _resolve_parent_run_context(
    conv_id: int,
    parent_run_id: str | None,
    *,
    db=None,
    generation_snapshots=None,
    recent_generations=None,
) -> dict | None:
    if not parent_run_id:
        return None
    db = _database if db is None else db
    parent_id = str(parent_run_id).removeprefix("agent:")
    if not parent_id.startswith("gen:"):
        return await db.get_agent_run(parent_id)

    try:
        gen_seq = int(parent_id.split(":", 1)[1])
    except (TypeError, ValueError):
        return None

    for key, snapshot in generation_snapshots.items():
        if int(key[0]) == int(conv_id) and int(key[2]) == gen_seq:
            model = snapshot.get("cc_model")
            harness = snapshot.get("harness") or (_mode_for_cc_model(model) if model else None)
            draft_msg_id = snapshot.get("draft_msg_id")
            parent_msg_id = draft_msg_id or snapshot.get("parent_id") or key[1]
            return {
                "run_id": f"gen:{gen_seq}",
                "conversation_id": conv_id,
                "effective_model": model,
                "requested_model": model,
                "effective_harness": harness,
                "requested_harness": harness,
                "parent_message_id": parent_msg_id,
                "project_dir": snapshot.get("project_dir"),
                "loom_thread_id": snapshot.get("loom_thread_id"),
            }

    recent = recent_generations.get((int(conv_id), gen_seq))
    if recent:
        model = recent.get("cc_model")
        harness = recent.get("harness") or (_mode_for_cc_model(model) if model else None)
        draft_msg_id = recent.get("draft_msg_id")
        parent_msg_id = draft_msg_id or recent.get("parent_id")
        return {
            "run_id": f"gen:{gen_seq}",
            "conversation_id": conv_id,
            "effective_model": model,
            "requested_model": model,
            "effective_harness": harness,
            "requested_harness": harness,
            "parent_message_id": parent_msg_id,
            "project_dir": recent.get("project_dir"),
            "loom_thread_id": recent.get("loom_thread_id"),
        }

    return None


def _agent_inheritance_context(conv: dict | None, parent: dict | None) -> dict:
    """Nested defaults come from the caller, not mutable conversation settings."""
    context = dict(conv or {})
    if parent:
        harness = parent.get("effective_harness") or parent.get("requested_harness")
        model = parent.get("effective_model") or parent.get("requested_model")
        if harness:
            context["mode"] = harness
        if model:
            context.update(cc_model=model, local_model=model)
    return context


def _agent_event_envelope(run: dict, stored_event: dict):
    payload = dict(stored_event.get("payload") or {})
    kind = stored_event.get("event_kind") or payload.get("type") or "agent_event"
    return LoomEventEnvelope.from_payload(
        {**payload, "type": kind},
        conversation_id=run.get("conversation_id"),
        loom_thread_id=run.get("loom_thread_id"),
        run_id=run.get("run_id"),
        parent_id=run.get("parent_message_id"),
        sequence=stored_event.get("sequence") or 0,
        event_id=stored_event.get("event_id"),
        scope="run",
    )


async def _publish_agent_event(
    run: dict,
    stored_event: dict,
    *,
    event_router=None,
    active_websockets=None,
    scrub_surrogates_fn=None,
) -> None:
    """Publish a child event only to sockets subscribed to that run."""
    await _publish_agent_events(
        run,
        [stored_event],
        event_router=event_router,
        active_websockets=active_websockets,
        scrub_surrogates_fn=scrub_surrogates_fn,
    )


async def _publish_agent_events(
    run: dict,
    stored_events: list[dict],
    *,
    event_router=None,
    active_websockets=None,
    scrub_surrogates_fn=None,
) -> None:
    if not stored_events:
        return
    events = [_agent_event_envelope(run, event) for event in stored_events]
    event = events[-1]
    frames = [scrub_surrogates_fn(item.as_dict()) for item in events]
    batch = _agent_event_envelope(run, {
        "event_kind": "agent_event_batch", "payload": {"events": frames},
        "sequence": event.sequence,
    }).as_dict()
    conv_id = int(run["conversation_id"])
    recipients = event_router.recipients(event, active_websockets.get(conv_id, set()))
    for websocket in list(recipients):
        try:
            if agent_access.sensitive(run) and not loom_auth.browser_request(getattr(websocket, "scope", {})):
                # No raw deltas, error strings, tool inputs or artifact paths.
                safe_events = [{**stored, "payload": agent_access.event_status(stored.get("payload") or {})}
                               for stored in stored_events]
                for safe in safe_events:
                    await websocket.send_json(_agent_event_envelope(run, safe).as_dict())
                continue
            if len(frames) > 1 and getattr(websocket, "_agent_event_batches", False):
                await websocket.send_json(batch)
            else:
                # Long-lived tabs with the previous bundle keep receiving the
                # original wire format until they refresh.
                for frame in frames:
                    await websocket.send_json(frame)
        except Exception:
            active_websockets.get(conv_id, set()).discard(websocket)
            event_router.unregister(websocket)


async def _teardown_child_provider(
    proc,
    harness: str,
    *,
    claude_client_mod=None,
    codex_client_mod=None,
    gemini_client_mod=None,
    goose_client_mod=None,
) -> None:
    """Use the provider's tree cleanup and await exit before releasing a child."""
    claude_client_mod = _claude_client if claude_client_mod is None else claude_client_mod
    codex_client_mod = _codex_client if codex_client_mod is None else codex_client_mod
    gemini_client_mod = _gemini_client if gemini_client_mod is None else gemini_client_mod
    goose_client_mod = _goose_client if goose_client_mod is None else goose_client_mod
    cancel = {
        "codex": codex_client_mod.cancel_codex,
        "gemini": gemini_client_mod.cancel_gemini,
        "goose": goose_client_mod.cancel_goose,
        "claude": claude_client_mod.cancel_claude,
        "local": claude_client_mod.cancel_claude,
        "openrouter": claude_client_mod.cancel_claude,
        "umans": claude_client_mod.cancel_claude,
        "dream-claude": claude_client_mod.cancel_claude,
    }.get(harness)
    descendants = []
    try:
        if getattr(proc, "returncode", None) is None:
            if getattr(proc, "pid", None):
                import psutil
                try:
                    descendants = await asyncio.to_thread(
                        lambda: psutil.Process(proc.pid).children(recursive=True)
                    )
                except psutil.NoSuchProcess:
                    pass
            if cancel is None:
                raise RuntimeError(f"No child cleanup routine for {harness}")
            await cancel(proc)
        # Adapters that already reaped their process need no second wait.
        if getattr(proc, "returncode", None) is None:
            await asyncio.wait_for(proc.wait(), timeout=5)
        if getattr(proc, "returncode", None) is None:
            raise RuntimeError("Provider still has no exit status")
        if descendants:
            import psutil
            _gone, alive = await asyncio.to_thread(psutil.wait_procs, descendants, timeout=5)
            if alive:
                raise RuntimeError("Provider descendants are still alive")
    except Exception as exc:
        raise AgentTeardownError(
            f"{harness} child cleanup could not confirm process-tree exit; scope retained: {exc}"
        ) from exc


def _child_terminal_error(item: dict) -> str:
    """Normalize provider terminal failures without mistaking tool errors for failures."""
    kind = item.get("type")
    reason = str(item.get("stop_reason") or item.get("stopReason") or "").lower()
    if kind != "error" and not (
        kind == "result" and (item.get("is_error") or reason in {
            "error", "failed", "incomplete", "cancelled", "canceled", "interrupted",
        })
    ):
        return ""
    detail = item.get("error") or item.get("message") or reason or "Provider failed"
    if isinstance(detail, dict):
        detail = detail.get("message") or json.dumps(detail)
    return str(detail)


async def _launch_agent_run(
    run: dict,
    emit,
    *,
    db=None,
    config=None,
    generation_snapshots=None,
    recent_generations=None,
    auto_approve_permissions=None,
    resolve_pending_permissions_fn=None,
    handle_cc_permission_fn=None,
    claude_client_mod=None,
    codex_client_mod=None,
    gemini_client_mod=None,
    goose_client_mod=None,
    openrouter_client_mod=None,
    resolve_agent_target_fn=None,
    resolve_parent_run_context_fn=None,
    teardown_child_provider_fn=None,
    child_terminal_error_fn=None,
) -> dict:
    """Run one child provider turn without creating a conversation message."""
    db = _database if db is None else db
    config = _config if config is None else config
    claude_client_mod = _claude_client if claude_client_mod is None else claude_client_mod
    codex_client_mod = _codex_client if codex_client_mod is None else codex_client_mod
    gemini_client_mod = _gemini_client if gemini_client_mod is None else gemini_client_mod
    goose_client_mod = _goose_client if goose_client_mod is None else goose_client_mod
    openrouter_client_mod = _openrouter_client if openrouter_client_mod is None else openrouter_client_mod
    if resolve_agent_target_fn is None:
        resolve_agent_target_fn = partial(_resolve_agent_target, config=config)
    if resolve_parent_run_context_fn is None:
        resolve_parent_run_context_fn = partial(
            _resolve_parent_run_context, db=db,
            generation_snapshots=generation_snapshots, recent_generations=recent_generations,
        )
    if teardown_child_provider_fn is None:
        teardown_child_provider_fn = partial(
            _teardown_child_provider,
            claude_client_mod=claude_client_mod, codex_client_mod=codex_client_mod,
            gemini_client_mod=gemini_client_mod, goose_client_mod=goose_client_mod,
        )
    if child_terminal_error_fn is None:
        child_terminal_error_fn = _child_terminal_error
    conv = await db.get_conversation(int(run["conversation_id"]))
    # Provider adapters read these attributes when constructing MCP/hook
    # configuration.  They live on the supervisor task, never on the parent
    # conversation generation task.
    current_task = asyncio.current_task()
    if current_task is not None:
        current_task._client_instance_id = run.get("client_instance_id")
        current_task._agent_run_id = run.get("run_id")
        current_task._parent_run_id = run.get("parent_run_id")
        current_task._context_plan = None
        current_task._context_replay_region = ""
    parent = await resolve_parent_run_context_fn(int(run["conversation_id"]), run.get("parent_run_id"))
    harness, model = resolve_agent_target_fn(run, _agent_inheritance_context(conv, parent))
    cwd = run.get("project_dir") or (conv or {}).get("project_dir") or "."
    cwd = str(Path(cwd).resolve())
    scope = run.get("path_scope") or []
    if agent_access.sensitive(run) and harness != "local":
        raise ValueError("Sensitive children require local inference")
    image_request = run.get("image_request")
    if image_request is not None:
        if harness != "gemini":
            raise ValueError("Image jobs require the Antigravity harness")
        image_request = await asyncio.to_thread(
            image_generation.prepare_image_request, cwd, image_request,
        )
        if image_request != run["image_request"]:
            raise ValueError("Image request paths changed since admission")
    bounded_task = image_generation.image_task(image_request) if image_request else run["task"]
    scope_note = (
        "\n\nLoom child-run scope: work only within these relative paths: "
        + ", ".join(str(item) for item in scope)
        + ". Do not modify files outside this scope."
        if scope else ""
    )
    child_task = (
        "You are a Loom-managed durable child run. Complete only the bounded "
        "task below and return a concise result for the parent agent. Your "
        "parent may finish before you; Loom persists your result independently. "
        "Do not assume you received the parent conversation transcript.\n\n"
        f"Task:\n{bounded_task}{scope_note}"
    )
    if run.get("access") is not None:
        child_task += "\nDeclared access: " + json.dumps(run["access"])
        child_task += (
            "\nRead-only access permits structured file reads within the declared paths; "
            "it does not require execute or write access. Use your native Read tool, "
            "or discover loom-workspace's read_text_file tool (file_path, max_chars, "
            "offset_chars) when native file reading is unavailable. Resolve relative "
            "paths against your workspace. Page large files with offset_chars; do not "
            "use shell commands just to read review inputs. If neither reader is "
            "available, report the missing tool and stop; do not claim a file review "
            "without successful read results."
        )
        if agent_access.sensitive(run):
            child_task += "\nSensitive local task: keep raw information in this child. The human releases any parent handoff."
    child_task = add_canvas_notice(child_task, conv)
    if image_request is None:
        from exo.context.child_context import prepare as prepare_child_context
        async def context_status(text):
            await emit("status", {"text": text})
        backend = "llama" if harness == "local" else None
        if harness == "goose":
            backend = goose_client_mod.split_goose_model(model)[0]
        child_task = await prepare_child_context(
            run, child_task, model=model, harness=harness,
            backend=backend, status=context_status,
        )
    port = int(config.port)
    await emit(
        "agent_launch_info",
        {
            "requested_harness": run.get("requested_harness"),
            "requested_model": run.get("requested_model"),
            "requested_effort": run.get("requested_effort"),
            "effective_harness": harness,
            "effective_model": model,
            "profile": run.get("model_profile"),
            "cwd": cwd,
            "path_scope": scope,
            "context_plan": getattr(current_task, "_context_plan", None),
        },
    )
    await db.update_agent_run(
        run["run_id"], effective_harness=harness, effective_model=model,
        model_attestation={
            "status": "configured", "harness": harness,
            "requested_model": run.get("requested_model"), "launch_model": model,
            "effective_model": None, "source": "loom_child_launch",
            "verification_level": "launch_config",
        },
    )

    permission_scope = f"agent:{run['run_id']}"
    common = {
        "conv_id": int(run["conversation_id"]),
        "server_port": port,
        "permission_mode": "default",
        "permission_scope": permission_scope,
    }
    client_instance_id = run.get("client_instance_id")
    proc = None
    stream = None
    if harness == "codex":
        proc, stream = await codex_client_mod.run_codex(
            child_task, cwd, model=model, **common,
            agent_run_id=run["run_id"],
            permission_request_handler=handle_cc_permission_fn,
        )
    elif harness == "gemini":
        proc, stream = await gemini_client_mod.run_gemini(
            child_task, cwd, model=model,
            **({"effort": run["requested_effort"]} if run.get("requested_effort") else {}),
            **common,
            agent_run_id=run["run_id"],
        )
    elif harness == "goose":
        proc, stream = await goose_client_mod.run_goose(
            child_task, conv_id=int(run["conversation_id"]), cwd=cwd, model=model, loom_port=port,
            permission_mode="default", permission_scope=permission_scope,
            agent_run_id=run["run_id"], parent_run_id=run.get("parent_run_id"),
            client_instance_id=client_instance_id,
            context_replay_history=getattr(current_task, "_context_replay_region", ""),
        )
    elif harness in {"claude", "local", "openrouter", "umans", "dream-claude"}:
        requested_model = model
        provider_model = model
        route_options = {}
        if harness == "local":
            # Local mode is Claude Code backed by llama-server, with the same
            # tools, contract, permission hook and nested-control MCP as its parent.
            route_options["use_llama"] = True
        elif harness == "openrouter":
            provider_model = openrouter_client_mod.model_slug(model)
            route_options["use_openrouter"] = True
        elif harness == "umans":
            route_options["use_umans"] = True
        elif harness == "dream-claude":
            provider_model = _dream_claude_model_id(model)
            route_options["use_dream"] = True
        # Execution is its own grant: a reviewed program may run without a
        # workspace write, and a writer keeps the legacy shell capability.
        # Nested Agent/Task stays available unless the run is sensitive.
        disallowed = ["Agent", "Task"] if agent_access.sensitive(run) else None
        if run.get("access") is not None:
            disallowed = list(disallowed or [])
            if not run["access"]["write"]:
                disallowed += ["Write", "Edit", "NotebookEdit"]
            if not agent_access.can_execute(run):
                disallowed += ["Bash", "PowerShell"]
            disallowed = disallowed or None
        proc, stream = await claude_client_mod.run_claude(
            child_task, cwd, model=provider_model, requested_model=requested_model,
            **({"effort": run["requested_effort"]} if run.get("requested_effort") else {}),
            **common, **route_options,
            context_replay_history=getattr(current_task, "_context_replay_region", ""),
            extra_env={
                "LOOM_AGENT_RUN_ID": run["run_id"],
                "LOOM_PARENT_RUN_ID": run.get("parent_run_id"),
            },
            extra_disallowed_tools=disallowed,
        )
    else:
        raise ValueError(f"Unsupported child harness: {harness}")

    compaction_since = time.time()
    full_text = ""
    tool_capabilities = None
    final: dict = {}
    failure = ""
    from exo.runtime.agent_tool_guard import ChildToolFailureGuard
    tool_guard = ChildToolFailureGuard()
    repeated_tool_error = False
    saw_result = False
    image_evidence = image_generation.NativeImageEvidence()
    try:
        if proc is not None and getattr(proc, "pid", None):
            # Identity is (pid, create_time) so a reused Windows PID never
            # inherits this run's workspace reservation after a restart.
            await db.record_agent_run_process(run["run_id"], int(proc.pid))
        async for item in stream:
            item = dict(item or {})
            if image_request is not None:
                image_evidence.observe(item)
            kind = item.get("type") or "status"
            if kind == "compact_boundary":
                item["text"] = compaction_markers.marker_text(harness, tokens=item.get("pre_tokens"))
            if kind == "tool_capabilities":
                tool_capabilities = item
            # ACP adapters also expose their native numeric approval request.
            # Only the Loom bridge owns the actionable UUID and resolution.
            if kind == "permission_request":
                continue
            failure = failure or child_terminal_error_fn(item)
            attestation = agent_access.public_model_attestation(item.get("model_attestation"))
            previous_identity = {}
            if attestation or kind in {"session_info", "result"}:
                previous_identity = ((await db.get_agent_run(run["run_id"])) or {}).get("model_attestation") or {}
            evidence_rank = {"launch_config": 0, "none": 0, "harness": 1, "provider_response": 2}
            if attestation and evidence_rank.get(attestation.get("verification_level"), 0) < evidence_rank.get(previous_identity.get("verification_level"), 0):
                attestation = None
            if attestation:
                identity_fields = {"model_attestation": attestation}
                if attestation.get("effective_model"):
                    identity_fields["effective_model"] = attestation["effective_model"]
                await db.update_agent_run(run["run_id"], **identity_fields)
            if kind in {"text_delta", "stream_chunk"}:
                full_text += item.get("text") or item.get("content") or ""
            if kind in {"session_info", "result"}:
                if item.get("session_id"):
                    await db.update_agent_run(
                        run["run_id"], provider_session_id=str(item["session_id"])
                    )
                effective = item.get("model") or item.get("effective_model")
                if effective and (attestation or evidence_rank.get(previous_identity.get("verification_level"), 0) == 0):
                    await db.update_agent_run(run["run_id"], effective_model=str(effective))
            if kind == "result":
                final = item
                saw_result = True
                if not full_text:
                    full_text = str(item.get("result_text") or item.get("text") or "")
            await emit(kind, item)
            if image_request is None and tool_guard.observe(item):
                repeated_tool_error = True
                break
    finally:
        async def finish_child():
            try:
                if proc is not None:
                    await teardown_child_provider_fn(proc, harness)
                    await db.update_agent_run(run["run_id"], pid=None)
                if repeated_tool_error and hasattr(stream, "aclose"):
                    await stream.aclose()
                if harness == "goose":
                    session = ((await db.get_agent_run(run["run_id"])) or {}).get("provider_session_id")
                    for _ in compaction_markers.goose_compaction_calls(session or "", compaction_since):
                        await emit("compact_boundary", {"type": "compact_boundary", "harness": "goose",
                                                       "text": compaction_markers.marker_text("goose")})
            finally:
                await resolve_pending_permissions_fn(
                    int(run["conversation_id"]), permission_scope,
                    message="Loom child run ended before a permission decision; this was not a user denial.",
                )
                auto_approve_permissions.pop((int(run["conversation_id"]), permission_scope), None)

        # Repeated stop clicks cannot detach teardown or permission retirement.
        cleanup = asyncio.create_task(finish_child())
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        cleanup.result()
        if cancelled:
            raise asyncio.CancelledError
    error = ("Child paused after repeated identical tool failures. Review recorded outcomes and change strategy before resuming."
             if repeated_tool_error else failure or ("Provider stream ended without a terminal result" if not saw_result else ""))
    failure_kind = ("repeated_tool_error" if repeated_tool_error else "provider_error" if failure
                    else "missing_terminal_result" if not saw_result else None)
    image_result = {}
    if image_request is not None and not error:
        if not image_evidence.succeeded:
            error = "No successful native Antigravity image generation call (generate_image or invoke_subagent:image-generator) was observed"
            failure_kind = "image_validation"
        else:
            try:
                artifact = await asyncio.to_thread(
                    image_generation.image_artifact,
                    cwd,
                    image_request,
                    int(run["conversation_id"]),
                    native_tool=image_evidence.native_tool,
                )
                image_result = {"artifacts": [artifact]}
            except (ValueError, OSError) as exc:
                error = f"Image artifact validation failed: {exc}"
                failure_kind = "image_validation"
    return {
        "text": full_text,
        "result": final,
        "harness": harness,
        "model": model,
        "error": error,
        "failure_kind": failure_kind,
        "pause_requested": repeated_tool_error,
        **({"tool_capabilities": tool_capabilities} if tool_capabilities is not None else {}),
        **image_result,
    }
