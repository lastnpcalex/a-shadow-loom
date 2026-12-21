"""Goose ACP turn: one agent session per generation.

The turn owns its session, streaming and persistence; the draft lifecycle,
websocket fan-out, permission routing and running-turn registry belong to
Main and arrive as callbacks.
"""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, MutableMapping

from exo.context import turn_recovery
from exo.context.provider_contract import ResumeDecision
from exo.context.provider_contract import add_continuity_notice
from exo.context.provider_contract import context_exhausted
from exo.context.provider_contract import resume_rejected
from exo.context.provider_contract import select_resume_session
from exo.core import database as db
from exo.runtime.model_routing import requested_turn_model_attestation
from exo.core.config import config
from exo.generation import compaction_markers
from exo.providers import goose_client
from exo.runtime.failure_text import describe_failure
from exo.runtime.failure_text import is_timeout
from exo.workspace.canvas_workspace import add_canvas_notice
import asyncio
import json
import os


@dataclass(frozen=True)
class TurnDeps:
    """What the Goose turn needs from the running server."""

    send: Callable[..., Any]
    broadcast: Callable[..., Any]
    create_draft: Callable[..., Any]
    finalize_stopped: Callable[..., Any]
    send_idle: Callable[..., Any]
    update_snapshot: Callable[..., Any]
    record_attestation: Callable[..., Any]
    active_generations: MutableMapping
    snapshots: MutableMapping
    truthy_setting: Callable[..., Any]
    active_goose_procs: MutableMapping
    append_attachment_notes: Callable[..., Any]
    append_permission_feedback: Callable[..., Any]
    append_provider_failure_note: Callable[..., Any]
    cc_has_streamed_output: Callable[..., Any]
    cc_result_error_detail: Callable[..., Any]
    copy_latest_user_attachments: Callable[..., Any]
    failed_session_attestation: Callable[..., Any]
    generation_providers_exited: Callable[..., Any]
    goose_selector_for_model: Callable[..., Any]
    local_replay_region: Callable[..., Any]
    mark_generation_timing: Callable[..., Any]
    model_attestation_status_text: Callable[..., Any]
    operator_block_reason: Callable[..., Any]
    prepare_agent_handoff: Callable[..., Any]
    resolve_pending_permissions: Callable[..., Any]
    teardown_child_provider: Callable[..., Any]
    track_generation_provider: Callable[..., Any]


async def run_goose_generation(
    websocket, conv_id: int, conv: dict, data: dict, *, deps: TurnDeps
):
    """Handle Goose mode through ACP over stdio."""
    import time as _time

    if asyncio.current_task() is not None:
        asyncio.current_task()._context_plan = None
        asyncio.current_task()._context_replay_region = ""

    draft_msg_id = None
    full_text = ""
    content_blocks: list[dict] = []
    current_block: dict | None = None
    new_session_id = ""
    input_tokens = 0
    output_tokens = 0
    got_error = False
    last_error = ""
    last_error_stage = ""
    last_error_retryable = False
    result_info: dict = {}
    model_attestation: dict | None = None
    first_token_ms: int | None = None
    start_t = _time.time()
    proc = None

    def _goose_error_text(value, default: str = "Goose error") -> str:
        if isinstance(value, BaseException):
            # httpx timeouts have an empty str() and are not TimeoutError
            # subclasses; never surface a bare class name such as "ReadTimeout".
            if is_timeout(value):
                text = describe_failure(value, "Goose operation")
            else:
                text = str(value).strip() or describe_failure(value, "Goose operation")
        else:
            text = str(value or "").strip()
        return text or default

    try:
        action = data.get("action")
        parent_id = data.get("parent_id")
        if parent_id is None:
            raise ValueError("Goose generation requires an explicit parent message")

        project_dir = conv.get("project_dir") or "."
        if project_dir != "." and not os.path.isdir(project_dir):
            await deps.send(conv_id, {"type": "error", "error": f"Working directory not found: {project_dir}"})
            return

        requested_model = data.get("cc_model") or conv.get("cc_model") or config.goose_model
        cc_model = requested_model
        if not goose_client.is_goose_model(cc_model):
            cc_model = deps.goose_selector_for_model(cc_model)
            if not cc_model:
                await deps.send(conv_id, {
                    "type": "error",
                    "provider": "goose",
                    "stage": "model_resolution",
                    "requested_model": requested_model,
                    "error": (
                        f"Goose model resolution failed for '{requested_model}': "
                        "the selector is not a Goose, OpenRouter, loaded GGUF, or Dream model"
                    ),
                })
                return
        cc_permission_mode = data.get("cc_permission_mode") or conv.get("cc_permission_mode") or config.goose_mode or "approve"
        cc_permission_mode = goose_client.permission_mode_for_model(cc_model, cc_permission_mode)
        cc_effort = data.get("cc_effort") or conv.get("cc_effort") or "high"
        settings_updates = {}
        if cc_model != conv.get("cc_model"):
            settings_updates["cc_model"] = cc_model
        if cc_effort != conv.get("cc_effort"):
            settings_updates["cc_effort"] = cc_effort
        if cc_permission_mode != conv.get("cc_permission_mode"):
            settings_updates["cc_permission_mode"] = cc_permission_mode
        if settings_updates and not deps.truthy_setting(conv.get("parallel_agents_enabled")):
            await db.update_conversation_fields(conv_id, **settings_updates)
        if conv.get("nrol_operator"):
            blocked = deps.operator_block_reason(cc_model)
            if blocked:
                await deps.send(conv_id, {"type": "error", "error": blocked})
                return

        branch = await db.get_branch_to_root(parent_id) if parent_id else []
        resume_session_id = None
        use_resume = False
        resume_decision = select_resume_session(
            branch,
            "goose",
            target_model=cc_model,
            models_match=lambda recorded, target: (
                goose_client.model_label(recorded) == goose_client.model_label(target)
            ),
            # Goose ignores GOOSE_MODEL when it loads or forks a session and
            # restores the model recorded in it, so a model change is only real
            # if the session is retargeted in place. Same-backend, non-shrinking
            # switches do that with ACP session/set_config_option (the adapter
            # verifies the reported model); a downshift or a backend/host change
            # rebuilds, because Loom cannot prove a native session's next
            # request fits a smaller window.
            model_switch=goose_client.can_switch_model_in_session,
        )
        if not conv.get("nrol_operator"):
            from exo.context.context_runtime import respect_manual_boundary
            resume_decision = await respect_manual_boundary(branch, resume_decision)
        resume_session_id = resume_decision.session_id
        use_resume = resume_decision.can_resume
        switch_model_on_resume = resume_decision.reason == "model_switch"
        if not use_resume:
            print(
                f"[GOOSE] Native session rebuild: reason={resume_decision.reason} "
                f"boundary_msg={resume_decision.message_id}"
            )

        session_continuity = {
            "status": "forked" if use_resume else "rebuilt",
            "reason": resume_decision.reason,
            "source_session_id": resume_session_id if use_resume else None,
        }

        if use_resume:
            latest_user = next((m for m in reversed(branch) if m.get("role") == "user"), None)
            prompt = (latest_user or {}).get("content") or "(continue)"
        else:
            prompt = await deps.prepare_agent_handoff(branch, conv, cc_model, "goose")

        prompt = await deps.append_permission_feedback(prompt, branch)

        if not conv.get("nrol_operator"):
            if use_resume:
                from exo.context.context_runtime import renew_native_retrieval
                prompt = await renew_native_retrieval(prompt, branch)
            prompt = add_continuity_notice(
                prompt,
                resume_decision,
                branch,
                "goose",
                target_model=cc_model,
            )

        goose_image_paths, goose_file_notes = deps.copy_latest_user_attachments(branch, project_dir)
        prompt = deps.append_attachment_notes(prompt, goose_file_notes)

        draft_msg = await deps.create_draft(conv_id, conv, parent_id)
        draft_msg_id = draft_msg["id"]
        await db.update_message_content(draft_msg_id, cc_model_used=cc_model)
        await db.set_active_branch(conv_id, draft_msg_id)

        _gen_key_local = getattr(asyncio.current_task(), "_gen_key", None)
        # Selection is known before budget checks or CLI startup. Keep it on
        # the draft even if launch fails before Goose can report its identity.
        model_attestation = await deps.record_attestation(
            conv_id, draft_msg_id, parent_id,
            requested_turn_model_attestation(
                cc_model, "Goose ACP", fallback_allowed=False,
                session_continuity=session_continuity["status"],
                session_continuity_reason=session_continuity["reason"],
            ), _gen_key_local,
        )
        if _gen_key_local:
            deps.update_snapshot(
                _gen_key_local,
                full_text="",
                content_blocks=[],
                input_tokens=0,
                output_tokens=0,
                started_at=_time.time(),
                draft_msg_id=draft_msg_id,
                parent_id=parent_id,
                cc_model=cc_model,
                mode="goose",
            )

        await deps.send(
            conv_id,
            {
                "type": "status",
                "text": f"Launching Goose ACP ({goose_client.model_label(cc_model)})"
                        + (" (forking session)" if use_resume else " (building history)"),
                "parent_id": parent_id,
            },
        )
        await deps.send(
            conv_id,
            {
                "type": "stream_start",
                "parent_id": parent_id,
                "draft_msg_id": draft_msg_id,
                "cc_model": cc_model,
                "model_attestation": model_attestation,
                "session_continuity": session_continuity,
            },
        )

        async def _register_goose_proc() -> None:
            if proc is None:
                return
            deps.active_goose_procs[conv_id] = proc
            deps.track_generation_provider(proc)
            try:
                await db.register_active_generation(
                    draft_msg_id=draft_msg_id,
                    conv_id=conv_id,
                    pid=getattr(proc, "pid", 0) or 0,
                    project_dir=project_dir,
                    mode="goose",
                )
            except Exception:
                pass

        async def _retire_goose_proc() -> None:
            nonlocal proc
            old_proc = proc
            if deps.active_goose_procs.get(conv_id) is old_proc:
                deps.active_goose_procs.pop(conv_id, None)
            proc = None
            if old_proc is None:
                return
            try:
                await asyncio.wait_for(old_proc.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                try:
                    await goose_client.cancel_goose(old_proc)
                except Exception:
                    pass
            except Exception:
                pass

        async def _start_goose(
            start_prompt: str,
            *,
            start_resume_session_id: str | None = None,
            start_fork_session: bool = False,
            start_switch_model: bool = False,
        ):
            nonlocal proc
            start_prompt = add_canvas_notice(start_prompt, conv)
            proc, start_stream = await goose_client.run_goose(
                start_prompt,
                conv_id=conv_id,
                model=cc_model,
                cwd=project_dir,
                loom_port=config.port,
                goose_exe=config.goose_exe or None,
                permission_mode=cc_permission_mode,
                branch=branch,
                context_replay_history=deps.local_replay_region(branch),
                resume_session_id=start_resume_session_id,
                fork_session=start_fork_session,
                switch_model_on_resume=start_switch_model,
                nrol_operator=bool(conv.get("nrol_operator")),
                builtins=config.goose_builtins,
                effort=cc_effort,
                image_paths=goose_image_paths,
                is_first_turn=not bool(start_resume_session_id),
                progress_timeout_seconds=config.goose_progress_timeout_seconds,
            )
            await _register_goose_proc()
            return start_stream

        async def _mark_goose_first_output(event_type: str) -> None:
            nonlocal first_token_ms
            if first_token_ms is not None or event_type not in {
                "text_delta", "thinking_delta", "tool_start", "tool_result"
            }:
                return
            deps.mark_generation_timing("first_provider_event")
            first_token_ms = int((_time.time() - start_t) * 1000)
            await db.update_message_content(
                draft_msg_id, time_to_first_token_ms=first_token_ms
            )
            if _gen_key_local:
                deps.update_snapshot(
                    _gen_key_local, time_to_first_token_ms=first_token_ms
                )
            await deps.send(
                conv_id,
                {"type": "first_token", "elapsed_ms": first_token_ms},
            )

        async def _consume_goose_stream(event_stream, recovery_event_prefix="") -> None:
            nonlocal full_text, content_blocks, current_block
            nonlocal new_session_id, input_tokens, output_tokens
            nonlocal got_error, last_error, result_info
            nonlocal last_error_stage, last_error_retryable
            nonlocal model_attestation

            async for evt in turn_recovery.events(event_stream):
                evt = turn_recovery.namespace_event(evt, recovery_event_prefix)
                etype = evt.get("type")
                if etype == "session_info":
                    new_session_id = evt.get("session_id") or new_session_id
                    attestation = evt.get("model_attestation")
                    if isinstance(attestation, dict):
                        attestation = {
                            **attestation,
                            "session_continuity": session_continuity["status"],
                            "session_continuity_reason": session_continuity["reason"],
                            "source_session_id": session_continuity.get("source_session_id"),
                        }
                        recorded = await deps.record_attestation(
                            conv_id,
                            draft_msg_id,
                            parent_id,
                            attestation,
                            _gen_key_local,
                        )
                        if recorded:
                            model_attestation = recorded
                            await deps.send(
                                conv_id,
                                {
                                    "type": "status",
                                    "text": deps.model_attestation_status_text(recorded),
                                    "parent_id": parent_id,
                                },
                            )
                    if model_attestation and model_attestation.get("status") == "mismatch":
                        raise RuntimeError(
                            f"Goose model mismatch: requested '{cc_model}', ACP reported "
                            f"'{model_attestation.get('effective_model')}'"
                        )
                    try:
                        await db.update_active_generation_session(draft_msg_id, new_session_id)
                    except Exception:
                        pass
                elif etype == "compact_boundary":
                    await compaction_markers.insert_marker(
                        db, conv_id, compaction_markers.marker_text("local"),
                        parent_id=parent_id, anchor_message_id=draft_msg_id,
                        deps=deps, harness="local", trigger=evt.get("trigger", "local_guard"),
                    )
                elif etype == "status":
                    await deps.send(conv_id, {"type": "status", "text": evt.get("text", ""), "parent_id": parent_id})
                elif etype == "text_delta":
                    text = evt.get("text", "")
                    if not text:
                        continue
                    await _mark_goose_first_output(etype)
                    full_text += text
                    if current_block and current_block.get("type") == "text":
                        current_block["text"] += text
                    else:
                        current_block = {"type": "text", "text": text}
                        content_blocks.append(current_block)
                    await deps.send(conv_id, {"type": "stream_chunk", "content": text})
                elif etype == "thinking_delta":
                    text = evt.get("text", "")
                    if text:
                        await _mark_goose_first_output(etype)
                        if current_block and current_block.get("type") == "thinking":
                            current_block["text"] += text
                        else:
                            current_block = {"type": "thinking", "text": text}
                            content_blocks.append(current_block)
                        await deps.send(conv_id, {"type": "thinking_chunk", "content": text})
                elif etype == "tool_start":
                    await _mark_goose_first_output(etype)
                    current_block = {
                        "type": "tool_use",
                        "name": evt.get("name", "goose_tool"),
                        "tool_id": evt.get("tool_id", ""),
                        "input": "",
                        "result": "",
                    }
                    content_blocks.append(current_block)
                    await deps.send(conv_id, {"type": "tool_start", "name": current_block["name"], "tool_id": current_block["tool_id"]})
                elif etype == "tool_input_delta":
                    if current_block and current_block.get("type") == "tool_use":
                        current_block["input"] += evt.get("json", "")
                    await deps.send(conv_id, {"type": "tool_input_chunk", "content": evt.get("json", ""), "tool_id": evt.get("tool_id", "")})
                elif etype == "tool_result":
                    await _mark_goose_first_output(etype)
                    tool_id = evt.get("tool_id", "")
                    result = evt.get("content", "")
                    for block in reversed(content_blocks):
                        if block.get("type") == "tool_use" and block.get("tool_id") == tool_id:
                            block["result"] = result
                            block["outcome_recorded"] = evt.get("outcome_recorded", True) is True
                            block["is_error"] = bool(evt.get("is_error"))
                            break
                    current_block = None
                    await deps.send(conv_id, {"type": "tool_result", "content": result, "tool_id": tool_id, "is_error": evt.get("is_error", False)})
                elif etype == "usage":
                    input_tokens += int(evt.get("input_tokens") or 0)
                    output_tokens += int(evt.get("output_tokens") or 0)
                    await db.update_message_content(draft_msg_id, turn_input_tokens=input_tokens,
                                                    turn_output_tokens=output_tokens)
                    await deps.send(conv_id, {"type": "usage", "input_tokens": input_tokens, "output_tokens": output_tokens})
                elif etype == "permission_request":
                    pass
                elif etype == "error":
                    got_error = True
                    last_error = _goose_error_text(evt.get("error") or evt.get("message"), "")
                    last_error_stage = str(evt.get("stage") or "generation")
                    last_error_retryable = bool(evt.get("retryable"))
                elif etype == "result":
                    result_info = evt
                    new_session_id = evt.get("session_id") or new_session_id
                    stop_reason = str(evt.get("stop_reason") or "").strip().lower()
                    if evt.get("is_error") or stop_reason in {"error", "failed", "incomplete"}:
                        got_error = True
                        if not last_error:
                            last_error = _goose_error_text(
                                deps.cc_result_error_detail(evt),
                                f"Goose ended with {stop_reason}",
                            )

                if _gen_key_local:
                    deps.update_snapshot(
                        _gen_key_local,
                        full_text=full_text,
                        content_blocks=content_blocks,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                    )

        try:
            event_stream = await _start_goose(
                prompt,
                start_resume_session_id=resume_session_id if use_resume else None,
                start_fork_session=use_resume,
                start_switch_model=use_resume and switch_model_on_resume,
            )
            await _consume_goose_stream(event_stream)
        except Exception as exc:
            if not use_resume and not context_exhausted(exc):
                raise
            got_error = True
            last_error = _goose_error_text(exc)
            last_error_stage = "generation"
            last_error_retryable = goose_client.is_retryable_goose_failure(last_error)

        # ACP may wrap a pre-inference context rejection in assistant text.
        # Normalize that exact terminal envelope before deciding whether real
        # output occurred. Never erase partial work or tool activity to retry.
        clean_text, wrapped_error = goose_client.split_goose_terminal_failure(full_text)
        if wrapped_error:
            full_text = clean_text
            last_error = wrapped_error
            got_error = True
            cleaned_blocks = []
            for block in content_blocks:
                if isinstance(block, dict) and block.get("type") == "text":
                    clean, wrapped = goose_client.split_goose_terminal_failure(block.get("text") or "")
                    if wrapped:
                        if clean:
                            cleaned_blocks.append({**block, "text": clean})
                        continue
                cleaned_blocks.append(block)
            content_blocks = cleaned_blocks
        streamed_before_failure = deps.cc_has_streamed_output(full_text, content_blocks)
        empty_resume = use_resume and bool(result_info) and not got_error and not streamed_before_failure
        model_switch_refused = use_resume and "goose model switch rejected" in last_error.casefold()
        safe_resume_failure = use_resume and got_error and (
            resume_rejected(last_error) or context_exhausted(last_error) or model_switch_refused
        ) and not streamed_before_failure
        recovery = turn_recovery.decide(last_error if got_error else "", content_blocks,
            attempts=getattr(asyncio.current_task(), "_context_recovery_attempts", 0),
            enabled=not (conv.get("nrol_operator") or conv.get("backstage_parent_id")))
        recovering_partial = recovery.allowed and streamed_before_failure
        if recovery.reason == "unresolved_tool_outcome":
            last_error += " Automatic recovery paused: a tool outcome is unresolved or reported an error. Retained evidence requires reconciliation before repeating actions."
        if recovery.allowed or (use_resume and (safe_resume_failure or empty_resume)):
            session_continuity = {
                "status": "rebuilt",
                "reason": (
                    "model_switch_refused"
                    if model_switch_refused else "native_resume_empty_response"
                    if empty_resume else "native_resume_runtime_error"
                ),
                "source_session_id": resume_session_id,
            }
            if recovery.allowed:
                session_continuity["reason"] = recovery.reason
                session_continuity["source_session_id"] = new_session_id or resume_session_id
            if empty_resume:
                status_text = "Goose session returned no response - retrying with full history..."
            elif model_switch_refused:
                status_text = "Goose could not switch this session's model - rebuilding from history..."
            else:
                status_text = "Goose session failed - rebuilding from history..."
            if recovering_partial:
                status_text = "Context exhausted — preserving recorded outcomes and preparing continuation..."
            await deps.send(conv_id, {"type": "status", "text": status_text, "parent_id": parent_id})
            if proc is not None:
                await deps.teardown_child_provider(proc, "goose")
            await _retire_goose_proc()
            if recovering_partial:
                await db.update_message_content(draft_msg_id, content=full_text, content_blocks=json.dumps(content_blocks),
                    cc_session_id=new_session_id or None, cc_session_mode="goose", cc_model_used=cc_model,
                    turn_lifecycle_state="partial_failed")
                branch = await db.get_branch_to_root(draft_msg_id)
            else:
                full_text = ""
                content_blocks = []
            current_block = None
            new_session_id = ""
            if not recovering_partial:
                input_tokens = 0
                output_tokens = 0
            got_error = False
            last_error = ""
            last_error_stage = ""
            last_error_retryable = False
            result_info = {}
            if _gen_key_local:
                deps.update_snapshot(
                    _gen_key_local,
                    full_text=full_text,
                    content_blocks=content_blocks,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cc_model=cc_model,
                    mode="goose",
                )
            prompt = await deps.prepare_agent_handoff(branch, conv, cc_model, "goose",
                                                  reason=session_continuity["reason"], frozen_tail=recovering_partial)
            prompt = await deps.append_permission_feedback(prompt, branch)
            prompt = add_continuity_notice(
                prompt,
                ResumeDecision(
                    None,
                    session_continuity["reason"],
                    resume_decision.message_id,
                ),
                branch,
                "goose",
                target_model=cc_model,
            )
            prompt = deps.append_attachment_notes(prompt, goose_file_notes)
            recovery_event_prefix = ""
            if recovery.allowed:
                recovery_event_prefix = turn_recovery.claim(recovery, asyncio.current_task(), proc)
            event_stream = await _start_goose(prompt)
            await _consume_goose_stream(event_stream, recovery_event_prefix)

        # Goose v41 reports several provider failures as an ordinary assistant
        # message ending in its canonical retry footer. Remove that envelope
        # from the useful partial text and treat it as terminal evidence.
        clean_text, wrapped_error = goose_client.split_goose_terminal_failure(full_text)
        if wrapped_error:
            full_text = clean_text
            last_error = wrapped_error
            got_error = True
            last_error_stage = last_error_stage or "provider_response"
            last_error_retryable = (
                last_error_retryable
                or goose_client.is_retryable_goose_failure(wrapped_error)
            )
            for index in range(len(content_blocks) - 1, -1, -1):
                block = content_blocks[index]
                if not isinstance(block, dict) or block.get("type") != "text":
                    continue
                clean_block, block_error = goose_client.split_goose_terminal_failure(
                    block.get("text") or ""
                )
                if block_error:
                    if clean_block:
                        block["text"] = clean_block
                    else:
                        content_blocks.pop(index)
                    break

        if not full_text.strip() and not got_error:
            got_error = True
            last_error = (
                _goose_error_text(deps.cc_result_error_detail(result_info), "")
                or "Goose ended without producing a final response"
            )

        if got_error:
            error_msg = _goose_error_text(last_error, "Goose generation failed")
            if goose_client.split_goose_model(cc_model)[0] == "openrouter":
                # Preserve the original rate-limit classification for session recovery.
                display_error = await asyncio.to_thread(
                    goose_client.openrouter_rate_limit_detail,
                    error_msg, new_session_id, start_t, _time.time(),
                )
            else:
                display_error = error_msg
            had_partial = deps.cc_has_streamed_output(full_text, content_blocks)
            content = (
                deps.append_provider_failure_note(
                    full_text,
                    content_blocks,
                    "Goose",
                    display_error,
                )
                if had_partial
                else f"[Error: {display_error}]"
            )
            lifecycle = "partial_failed" if had_partial else "failed"
            gen_ms = int((_time.time() - start_t) * 1000)
            model_attestation = deps.failed_session_attestation(
                model_attestation, result_info, new_session_id, "goose", error_msg,
            )
            await db.update_message_content(
                draft_msg_id,
                content=content,
                content_blocks=json.dumps(content_blocks) if content_blocks else None,
                turn_input_tokens=input_tokens,
                turn_output_tokens=output_tokens,
                cc_session_id=new_session_id or None,
                cc_session_mode="goose",
                cc_model_used=cc_model,
                generation_ms=gen_ms,
                time_to_first_token_ms=first_token_ms,
                turn_lifecycle_state=lifecycle,
                model_attestation=json.dumps(model_attestation),
            )
            await db.set_active_branch(conv_id, draft_msg_id)
            msg = await db.get_message(draft_msg_id)
            # A turn that compacted and then failed still crossed a boundary,
            # so the marker is written before the failure is reported.
            await compaction_markers.record_goose_compaction(
                db,
                conv_id,
                session_id=new_session_id or resume_session_id or "",
                since_ts=start_t,
                assistant_message_id=draft_msg_id,
                parent_id=(msg or {}).get("parent_id"),
                deps=deps,
            )
            task = asyncio.current_task()
            if task is not None:
                task._generation_terminal_override = lifecycle
            await deps.send(conv_id, {
                "type": "error",
                "provider": "goose",
                "stage": last_error_stage or "generation",
                "requested_model": cc_model,
                "error": display_error,
                "retryable": last_error_retryable,
                "lifecycle": lifecycle,
                "message_id": draft_msg_id,
                "draft_msg_id": draft_msg_id,
                "message": dict(msg) if msg else None,
            })
            return

        gen_ms = int((_time.time() - start_t) * 1000)
        await db.update_message_content(
            draft_msg_id,
            content=full_text,
            content_blocks=json.dumps(content_blocks) if content_blocks else None,
            turn_input_tokens=input_tokens,
            turn_output_tokens=output_tokens,
            cc_session_id=new_session_id or None,
            cc_session_mode="goose",
            cc_model_used=cc_model,
            turn_lifecycle_state="completed" if recovering_partial else None,
            generation_ms=gen_ms,
            time_to_first_token_ms=first_token_ms,
        )
        await db.set_active_branch(conv_id, draft_msg_id)
        # Goose compacts its own context without emitting an event; its own
        # usage_ledger records the call. Surface a durable marker so the
        # boundary is visible in the transcript instead of only in the tree.
        _draft = await db.get_message(draft_msg_id)
        if _draft:
            await compaction_markers.record_goose_compaction(
                db,
                conv_id,
                session_id=new_session_id or resume_session_id or "",
                since_ts=start_t,
                assistant_message_id=draft_msg_id,
                parent_id=(_draft or {}).get("parent_id"),
                deps=deps,
            )
        msg = await db.get_message(draft_msg_id)
        await deps.send(conv_id, {"type": "stream_end", "message": dict(msg)})
        preview = full_text.replace("#", "").replace("*", "").strip()[:120]
        await deps.broadcast({
            "type": "branch_landed",
            "conv_id": conv_id,
            "conv_title": conv.get("title", "Conversation"),
            "message_id": draft_msg_id,
            "preview": preview,
        })

    except asyncio.CancelledError:
        if proc is not None:
            try:
                await goose_client.cancel_goose(proc)
            except Exception:
                pass
        await deps.finalize_stopped(
            conv_id,
            draft_msg_id,
            partial_text=full_text,
            content_blocks=content_blocks,
            session_id=new_session_id or resume_session_id or None,
            session_mode="goose",
            model_used=cc_model if "cc_model" in locals() else None,
            model_attestation=model_attestation,
            generation_ms=int((_time.time() - start_t) * 1000),
            time_to_first_token_ms=first_token_ms,
        )
        raise
    except Exception as exc:
        error_msg = _goose_error_text(exc)
        print(f"[Goose] Error: {error_msg}")
        saved_msg = None
        if draft_msg_id:
            had_partial = deps.cc_has_streamed_output(full_text, content_blocks)
            failed_content = (
                deps.append_provider_failure_note(
                    full_text,
                    content_blocks,
                    "Goose",
                    error_msg,
                )
                if had_partial
                else f"[Error: {error_msg}]"
            )
            lifecycle = "partial_failed" if had_partial else "failed"
            await db.update_message_content(
                draft_msg_id,
                content=failed_content,
                content_blocks=json.dumps(content_blocks) if content_blocks else None,
                cc_session_id=new_session_id or None,
                cc_session_mode="goose",
                cc_model_used=locals().get("cc_model"),
                generation_ms=int((_time.time() - start_t) * 1000),
                time_to_first_token_ms=first_token_ms,
                turn_lifecycle_state=lifecycle,
            )
            saved_msg = await db.get_message(draft_msg_id)
            task = asyncio.current_task()
            if task is not None:
                task._generation_terminal_override = lifecycle
        await deps.send(conv_id, {
            "type": "error",
            "provider": "goose",
            "stage": "launch_or_stream",
            "requested_model": locals().get("cc_model") or locals().get("requested_model"),
            "error": error_msg,
            "retryable": goose_client.is_retryable_goose_failure(error_msg),
            "lifecycle": (
                (saved_msg or {}).get("turn_lifecycle_state") if saved_msg else "failed"
            ),
            "message_id": draft_msg_id,
            "draft_msg_id": draft_msg_id,
            "message": dict(saved_msg) if saved_msg else None,
        })
    finally:
        _gen_key = getattr(asyncio.current_task(), "_gen_key", None)
        if _gen_key:
            deps.active_generations.pop(_gen_key, None)
            deps.snapshots.pop(_gen_key, None)
        if deps.active_goose_procs.get(conv_id) is proc:
            deps.active_goose_procs.pop(conv_id, None)
        if proc is not None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                try:
                    await goose_client.cancel_goose(proc)
                except Exception:
                    pass
            except Exception:
                pass
        if draft_msg_id:
            try:
                if deps.generation_providers_exited():
                    await db.unregister_active_generation(draft_msg_id)
            except Exception:
                pass
        await deps.send_idle(conv_id)
        finished_scope = f"gen:{_gen_key[2]}" if _gen_key else "manual"
        await deps.resolve_pending_permissions(
            conv_id,
            finished_scope,
            message=(
                "Loom permission request was cancelled because the owning "
                "Goose turn ended before a user decision."
            ),
        )


