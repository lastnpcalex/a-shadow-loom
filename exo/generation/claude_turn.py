"""Claude turn: the Claude Code agent generation, its stream and its teardown.

The turn owns the provider session, streaming, tool/permission traffic and
persistence. Draft lifecycle, websocket fan-out, permission routing, provider
tracking and the running-turn registry belong to Main and arrive as callbacks,
so this module holds no Loom state of its own.
"""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, MutableMapping

from exo.context import turn_recovery
from exo.context.provider_contract import ResumeDecision
from exo.context.provider_contract import add_continuity_notice
from exo.context.provider_contract import context_exhausted
from exo.context.provider_contract import format_turn_boundary_items
from exo.context.provider_contract import resume_rejected
from exo.context.provider_contract import select_resume_session
from exo.core import database as db
from exo.permissions import permission_policy
from exo.runtime.model_routing import requested_turn_model_attestation
from exo.runtime.model_routing import session_mode_for_cc_model
from exo.core import model_context
from exo.generation import compaction_markers
from exo.core.config import config
from exo.providers import claude_client
from exo.providers import codex_client
from exo.providers import gemini_client
from exo.providers import llama_client
from exo.providers import openrouter_client
from exo.roleplay.local_llm import describe_image
from exo.runtime import coordination
from exo.web import loom_instances
from exo.workspace.canvas_workspace import add_canvas_notice
from pathlib import Path
import asyncio
import json
import os
import time as _time


async def _emit_plan_ready_if_review_required(
    deps: "TurnDeps", conv_id: int, conv: dict, evt: dict
) -> None:
    """Broadcast plan-review notices only when the conversation profile requires plan review."""
    latest_conv = await db.get_conversation(conv_id) or conv
    profile = permission_policy.profile_from_value(
        (latest_conv or {}).get("permission_profile")
    )
    if profile is permission_policy.PermissionProfile.TRUST_REVIEW:
        return
    await deps.ws_send(
        conv_id,
        {
            "type": "plan_ready",
            "plan": evt.get("plan", ""),
            "plan_file": evt.get("plan_file", ""),
            "tool_id": evt.get("tool_id", ""),
        },
    )
    conv_title = (latest_conv or conv).get("title", "Conversation")
    await deps.ws_broadcast_all(
        {
            "type": "plan_landed",
            "conv_id": conv_id,
            "conv_title": conv_title,
            "plan_file": evt.get("plan_file", ""),
        }
    )


def _attachment_header(file_notes: list[str], *, native_input: bool, agy_images: bool) -> str:
    """Choose the attachment note for the provider's actual image transport."""
    if native_input and agy_images:
        return (
            "[Supported images are included with this message as image input. "
            "For any remaining image paths listed below, use the `describe_image` "
            "tool from the `loom-image-tools` MCP server before answering. Do not "
            "read image files as text and do not search the workspace for other copies.]"
        )
    if agy_images:
        return (
            "[Attached image files. Use the `describe_image` tool from the "
            "`loom-image-tools` MCP server on each path below before answering. "
            "Do not read image files as text and do not search the workspace "
            "for other copies.]"
        )
    if native_input:
        return (
            "[Attached images are included with this message as image input; "
            "do not search the filesystem for them.]"
        )
    if any(note.startswith("[Image") for note in file_notes):
        return (
            "[Attached files \u2014 image descriptions already provided, do NOT "
            "read image files.]"
        )
    return f"[User attached {len(file_notes)} file(s). See attached_files/ for the files.]"


def _partition_gemini_image_attachments(
    image_files: list[tuple[str, Path]],
    *,
    force_describe: bool = False,
) -> tuple[list[str], list[str], bool]:
    """Split copied images into inline AGY paths and describe_image file notes."""
    if force_describe:
        return [], [f"attached_files/{Path(dest).name}" for _, dest in image_files], bool(image_files)
    native_candidates = [
        str(Path(dest).resolve()) for _, dest in image_files
        if Path(dest).suffix.lower() in gemini_client.NATIVE_IMAGE_EXTS
    ]
    gemini_image_paths, overflow = gemini_client.split_inline_image_budget(native_candidates)
    inline_set = {os.path.normcase(p) for p in gemini_image_paths}
    notes: list[str] = []
    needs_describe = bool(overflow)
    for _, dest in image_files:
        ext = Path(dest).suffix.lower()
        resolved = str(Path(dest).resolve())
        if ext not in gemini_client.NATIVE_IMAGE_EXTS or os.path.normcase(resolved) not in inline_set:
            notes.append(f"attached_files/{dest.name}")
            needs_describe = True
        else:
            notes.append(f"{dest.name} (in attached_files/)")
    return gemini_image_paths, notes, needs_describe


def _copy_and_route_user_attachments(
    img_paths: list[str],
    project_dir: str | Path,
    *,
    image_exts: set[str],
    use_llama: bool,
    is_codex: bool,
    is_gemini: bool,
    native_claude_images: bool,
    force_gemini_describe: bool = False,
) -> dict[str, Any]:
    """Copy latest user attachments into attached_files/ and partition native image inputs."""
    import shutil

    file_notes: list[str] = []
    image_files: list[tuple[str, Path]] = []
    for ip in img_paths:
        src = Path(ip).resolve()
        file_ext = src.suffix.lower()
        attached_files_dir = Path(project_dir) / "attached_files"
        attached_files_dir.mkdir(exist_ok=True)
        dest = attached_files_dir / src.name
        copied = False
        try:
            shutil.copy2(str(src), str(dest))
            copied = True
        except Exception as e:
            print(f"[UPLOAD] Failed to copy file {src.name} to attached_files/: {e}")
        if file_ext in image_exts and copied:
            image_files.append((src.name, dest))
        if use_llama:
            if file_ext not in image_exts:
                file_notes.append(f"{src.name} (in attached_files/)")
        elif is_gemini and file_ext in image_exts and copied:
            pass  # Partitioned below with AGY inline media budget awareness.
        else:
            file_notes.append(f"{src.name} (in attached_files/)" if copied else str(src).replace("\\", "/"))

    codex_image_paths: list[str] = []
    gemini_image_paths: list[str] = []
    native_image_paths: list[str] = []
    agy_needs_describe = False
    if is_codex:
        codex_image_paths = [
            str(Path(dest).resolve()) for _, dest in image_files
            if Path(dest).suffix.lower() in codex_client.NATIVE_IMAGE_EXTS
        ]
    elif is_gemini:
        gemini_image_paths, gemini_notes, agy_needs_describe = _partition_gemini_image_attachments(
            image_files, force_describe=force_gemini_describe,
        )
        file_notes.extend(gemini_notes)
    elif native_claude_images:
        native_image_paths = [
            str(Path(dest).resolve()) for _, dest in image_files
            if Path(dest).suffix.lower() in claude_client.NATIVE_IMAGE_EXTS
        ]
    return {
        "file_notes": file_notes,
        "image_files": image_files,
        "codex_image_paths": codex_image_paths,
        "gemini_image_paths": gemini_image_paths,
        "native_image_paths": native_image_paths,
        "agy_needs_describe": agy_needs_describe,
    }


def _append_tool_input_delta(
    content_blocks: list[dict],
    current_block: dict | None,
    evt: dict,
) -> None:
    """Attach tool_input_delta JSON to its matching tool_use block."""
    tool_id = str(evt.get("tool_id") or "")
    chunk = evt.get("json", "")
    if tool_id:
        for block in reversed(content_blocks):
            if block.get("type") == "tool_use" and block.get("tool_id") == tool_id:
                block["input"] += chunk
                return
        return
    if current_block and current_block.get("type") == "tool_use":
        current_block["input"] += chunk


async def _maybe_notify_canvas_updated(
    deps: "TurnDeps",
    conv_id: int,
    content_blocks: list[dict],
    tool_id: str,
    canvas_enabled: bool,
    *,
    is_error: bool = False,
) -> None:
    if not canvas_enabled or is_error:
        return
    matched_block = None
    for block in reversed(content_blocks):
        if block.get("type") == "tool_use" and block.get("tool_id") == tool_id:
            matched_block = block
            break
    if matched_block and matched_block.get("name") in ("Write", "Edit", "MultiEdit"):
        tool_input_str = matched_block.get("input", "")
        if "canvas/" in tool_input_str or "canvas\\" in tool_input_str:
            await deps.ws_send(conv_id, {"type": "canvas_updated"})


def _extract_turn_boundary(proc, result_info: dict | None) -> dict | None:
    boundary = (result_info or {}).get("turn_boundary")
    if isinstance(boundary, dict):
        return boundary
    proc_boundary = getattr(proc, "_loom_turn_boundary", None)
    return proc_boundary if isinstance(proc_boundary, dict) else None


def _generation_metadata_json(proc, result_info: dict | None) -> str | None:
    boundary = _extract_turn_boundary(proc, result_info)
    if boundary is None:
        return None
    return json.dumps({"turn_boundary": boundary}, separators=(",", ":"))


@dataclass(frozen=True)
class TurnDeps:
    """What the Claude turn needs from the running server."""

    IMAGE_EXTS: set
    active_claude_procs: MutableMapping
    active_generations: MutableMapping
    append_cc_interrupt_note: Callable[..., Any]
    application_tasks: Any
    auto_approve_permissions: MutableMapping
    build_claude_history_prompt: Callable[..., Any]
    cc_has_streamed_output: Callable[..., Any]
    cc_result_error_detail: Callable[..., Any]
    cc_should_adopt_result_text: Callable[..., Any]
    create_generation_draft: Callable[..., Any]
    detect_model_fallback: Callable[..., Any]
    dream_claude_model_id: Callable[..., Any]
    ensure_dream_shim_running: Callable[..., Any]
    failed_session_attestation: Callable[..., Any]
    finalize_user_stopped_generation: Callable[..., Any]
    format_rate_limit_note: Callable[..., Any]
    format_synthetic_error_note: Callable[..., Any]
    generation_providers_exited: Callable[..., Any]
    generation_snapshots: MutableMapping
    local_replay_region: Callable[..., Any]
    mark_generation_timing: Callable[..., Any]
    operator_block_reason: Callable[..., Any]
    parse_image_paths: Callable[..., Any]
    patch_marker_with_summary: Callable[..., Any]
    prepare_agent_handoff: Callable[..., Any]
    recheck_completed_codex_boundary: Callable[..., Any]
    record_turn_model_attestation: Callable[..., Any]
    resolve_pending_permissions_for_scope: Callable[..., Any]
    send_generation_idle_if_quiescent: Callable[..., Any]
    teardown_child_provider: Callable[..., Any]
    track_generation_provider: Callable[..., Any]
    truthy_setting: Callable[..., Any]
    turn_error_text: Callable[..., Any]
    update_gen_snapshot: Callable[..., Any]
    ws_broadcast_all: Callable[..., Any]
    ws_send: Callable[..., Any]
    handle_cc_permission: Callable[..., Any]
    is_codex_model: Callable[..., Any]
    is_dream_claude_model: Callable[..., Any]
    is_gemini_model: Callable[..., Any]
    is_umans_model: Callable[..., Any]


async def run_claude_generation(
    websocket, conv_id: int, conv: dict, data: dict, *, deps: TurnDeps
):
    """Handle Claude Code CLI generation with session resume support."""
    if asyncio.current_task() is not None:
        asyncio.current_task()._context_plan = None
        asyncio.current_task()._context_replay_region = ""
    print(f"[CC-GEN] Entered: conv_id={conv_id}, action={data.get('action')}, parent_id={data.get('parent_id')}, cc_model={data.get('cc_model')}, _use_llama={conv.get('_use_llama')}")
    proc = None
    is_gemini = False
    is_codex = False
    draft_msg_id = None
    full_text = ""
    content_blocks: list[dict] = []
    new_session_id = ""
    resume_session_id = None
    cc_session_mode = ""
    actual_model = ""
    cc_model = ""
    model_attestation = None
    _gen_start_t = _time.time()
    first_token_ms = None
    try:
        action = data.get("action")
        parent_id = data.get("parent_id")
        _describe_msg_id = None

        if parent_id is None:
            raise ValueError("Claude generation requires an explicit parent message")

        project_dir = conv.get("project_dir") or "."
        loom_instances.require_workspace(project_dir)
        loom_instances.require_mode(conv.get("mode"))
        canvas_enabled = bool(conv.get("canvas_enabled"))
        if project_dir != "." and not os.path.isdir(project_dir):
            await deps.ws_send(
                conv_id,
                {
                    "type": "error",
                    "error": f"Working directory not found: {project_dir}",
                },
            )
            return
        # For local mode, _handle_local_generation already set cc_model and
        # _use_llama on the conv dict — don't let the frontend override it.
        # For claude mode, prefer the client's current UI state over stale DB.
        if conv.get("_use_llama"):
            cc_model = conv.get("cc_model") or "sonnet"
        else:
            cc_model = data.get("cc_model") or conv.get("cc_model") or "sonnet"
        cc_effort = data.get("cc_effort") or conv.get("cc_effort") or "high"
        cc_permission_mode = (
            data.get("cc_permission_mode")
            or conv.get("cc_permission_mode")
            or "default"
        )
        # Persist the exact generation settings together. This closes the race
        # where a send can outrun the dropdown's independent PUT request.
        generation_settings = {}
        if data.get("cc_model") and data["cc_model"] != conv.get("cc_model"):
            generation_settings["cc_model"] = cc_model
        if data.get("cc_effort") and data["cc_effort"] != conv.get("cc_effort"):
            generation_settings["cc_effort"] = cc_effort
        if (
            data.get("cc_permission_mode")
            and data["cc_permission_mode"] != conv.get("cc_permission_mode")
        ):
            generation_settings["cc_permission_mode"] = cc_permission_mode
        if generation_settings and not deps.truthy_setting(conv.get("parallel_agents_enabled")):
            await db.update_conversation_fields(conv_id, **generation_settings)

        # Identify provider based on model name. Accepts aliases (sonnet/opus/
        # haiku), pinned full IDs (claude-opus-4-6), and `[1m]` suffix variants.
        is_anthropic = model_context.is_anthropic(cc_model)
        is_gemini = deps.is_gemini_model(cc_model)
        is_codex = deps.is_codex_model(cc_model)
        is_dream = deps.is_dream_claude_model(cc_model)
        is_openrouter = openrouter_client.is_openrouter_model(cc_model)
        # .gguf models go through Claude Code with ANTHROPIC_BASE_URL pointed
        # at the local llama-server (which speaks /v1/messages natively on :11434).
        is_llama = cc_model.endswith(".gguf")
        # Umans AI models: remote Anthropic-compatible endpoint.
        is_umans = deps.is_umans_model(cc_model)
        # Only use llama when explicitly flagged (local mode) or when model is a .gguf.
        # The _use_llama flag is set by _handle_local_generation on a shallow copy.
        use_llama = conv.get("_use_llama", False) or is_llama
        # Use umans when explicitly flagged or when model is umans-*.
        use_umans = conv.get("_use_umans", False) or is_umans
        # Use Dream when explicitly selected from the Claude Code model picker.
        use_dream = is_dream
        use_openrouter = is_openrouter
        # Belt-and-suspenders: NEVER route Anthropic/Gemini/Codex through llama/umans/openrouter
        if is_anthropic or is_gemini or is_codex:
            use_llama = False
            use_umans = False
            use_dream = False
            use_openrouter = False
        # Mutually exclusive: don't route through both at once
        if use_umans or use_dream or use_openrouter:
            use_llama = False
        if use_dream:
            use_umans = False
        if use_openrouter:
            use_umans = False
            use_dream = False
        provider_model = (
            deps.dream_claude_model_id(cc_model)
            if use_dream
            else openrouter_client.model_slug(cc_model) if use_openrouter else cc_model
        )
        local_vision = bool(use_llama and llama_client.model_supports_vision(cc_model))
        # Claude, Umans, OpenRouter and vision-capable local models accept
        # native image blocks. Dream and text-only local models do not;
        # agy uses its describe_image tool instead.
        native_claude_images = bool(
            not is_gemini and not is_codex and not use_dream
            and (not use_llama or local_vision)
        )
        cc_session_mode = session_mode_for_cc_model(cc_model)
        print(f"[CC] Model routing: cc_model={cc_model!r} provider_model={provider_model!r} is_anthropic={is_anthropic} is_gemini={is_gemini} is_codex={is_codex} is_dream={is_dream} is_openrouter={is_openrouter} is_llama={is_llama} use_llama={use_llama} is_umans={is_umans} use_umans={use_umans} use_dream={use_dream} use_openrouter={use_openrouter} conv._use_llama={conv.get('_use_llama')} conv.mode={conv.get('mode')}")

        target_mode = "gemini" if is_gemini else ("codex" if is_codex else ("openrouter" if use_openrouter else ("umans" if use_umans else ("local" if use_llama else ("dream-claude" if use_dream else "claude")))))

        # Operator conversations only launch on providers with a ported
        # lockdown — the model picker can otherwise route a locked-down conv
        # to a client that knows nothing about nrol_operator.
        if conv.get("nrol_operator"):
            blocked = deps.operator_block_reason(cc_model, use_umans=use_umans)
            if blocked:
                await deps.ws_send(conv_id, {"type": "error", "error": blocked})
                return

        if conv.get("mode") != target_mode:
            print(f"[CC] Updating conversation {conv_id} mode from {conv.get('mode')} to {target_mode}")
            await db.update_conversation_fields(conv_id, mode=target_mode)
            conv["mode"] = target_mode

        # --- Session resume logic ---
        # Every turn uses --resume + --fork-session. Each assistant message
        # gets its own immutable session snapshot. This means branches, edits,
        # regenerates, and linear continuations all use the same operation.
        # If no ancestor session exists (first message), fall through to
        # full history rebuild.
        resume_session_id = None
        fork_session = True  # always fork — every turn creates a new snapshot
        use_resume = False
        resume_reason = "no_prior_session"
        continuity_decision = ResumeDecision(None, "no_assistant_session")
        branch = []

        if parent_id:
            branch = await db.get_branch_to_root(parent_id)

        if parent_id and branch:
            resume_decision = select_resume_session(branch, cc_session_mode, target_model=cc_model)
            if is_codex:
                resume_decision = await deps.recheck_completed_codex_boundary(
                    branch, resume_decision, cc_model, project_dir,
                )
            if not conv.get("nrol_operator") and not conv.get("backstage_parent_id"):
                from exo.context.context_runtime import respect_manual_boundary
                resume_decision = await respect_manual_boundary(branch, resume_decision)
            continuity_decision = resume_decision
            resume_session_id = resume_decision.session_id
            resume_reason = resume_decision.reason
            if not resume_session_id:
                print(
                    f"[CC] Native session rebuild: reason={resume_decision.reason} "
                    f"boundary_msg={resume_decision.message_id} target={cc_session_mode}"
                )

        if resume_session_id:
            use_resume = True
            print(f"[CC] Session resume: id={resume_session_id} fork={fork_session}")

            # agy-operator turns launch fresh-conv (no --conversation, by
            # design — fresh tool registry per turn, see gemini_client.py:622).
            # So agy has NO server-side memory to lean on: the one-line
            # latest-user-message short-circuit below is correct for codex
            # (stateful thread/fork) and claude (stateful --resume) but
            # AMNESIAC for agy — the one-line prompt lands on a process with
            # zero conversation history. Force the full-history-rebuild path
            # so agy gets prior turns as text. resume_session_id/use_resume
            # stay set so the client override (gemini_client.py:489) still
            # fires and logs. See [[agy-operator-turn2-no-response]].
            if is_gemini and conv.get("nrol_operator"):
                print(f"[CC] agy-operator turn: rebuilding full history as text "
                      f"(fresh-conv launch has no resume memory)")
                if parent_id:
                    branch = await db.get_branch_to_root(parent_id)
                prompt = deps.build_claude_history_prompt(branch, project_dir) or "(continue)"
            else:
                # When resuming, we only need the latest user message — CC has the rest
                # Find the last user message in the branch
                latest_user_content = ""
                if branch:
                    for msg in reversed(branch):
                        if msg["role"] == "user":
                            latest_user_content = msg["content"]
                            break

                prompt = latest_user_content or "(continue)"
        else:
            # No session resume — build full history from branch
            print(f"[CC] No session resume, building full history from branch, parent_id={parent_id}, is_gemini={is_gemini}")
            if parent_id:
                branch = await db.get_branch_to_root(parent_id)
                print(f"[CC] Retrieved branch with {len(branch)} messages")
                prompt = await deps.prepare_agent_handoff(branch, conv, cc_model, cc_session_mode,
                                                      project_dir=project_dir)
                if not prompt:
                    if is_gemini or is_codex:
                        print(f"[CC] WARNING: Empty prompt from branch for Gemini/Codex!")
                        prompt = "(continue)"
                    else:
                        await deps.ws_send(
                            conv_id, {"type": "error", "error": "No message to send to Claude"}
                        )
                        return
            else:
                print(f"[CC] No parent_id, no branch to retrieve")
                prompt = "(continue)"

        if not conv.get("nrol_operator") and not conv.get("backstage_parent_id"):
            if use_resume:
                from exo.context.context_runtime import renew_native_retrieval
                prompt = await renew_native_retrieval(prompt, branch)
            prompt = add_continuity_notice(
                prompt,
                continuity_decision,
                branch,
                cc_session_mode,
                target_model=cc_model,
            )

        session_continuity = {
            "status": "forked" if use_resume else "rebuilt",
            "reason": resume_reason,
            "source_session_id": resume_session_id if use_resume else None,
        }

        # Retrieve describe context from DB (vision model only, never sent to chat model)
        _describe_context = None
        if branch:
            for msg in reversed(branch):
                if msg["role"] == "user":
                    _describe_context = msg.get("describe_context")
                    break

        # Attach images if present on the latest user message
        # (runs for both session-resume and fresh-session paths)
        codex_image_paths: list[str] = []
        native_image_paths: list[str] = []
        gemini_image_paths: list[str] = []
        if branch:
            last_user_msg = None
            for msg in reversed(branch):
                if msg["role"] == "user":
                    last_user_msg = msg
                    break
            if last_user_msg and last_user_msg.get("image_path"):
                img_paths = deps.parse_image_paths(last_user_msg["image_path"])
                routed = _copy_and_route_user_attachments(
                    img_paths,
                    project_dir,
                    image_exts=deps.IMAGE_EXTS,
                    use_llama=use_llama,
                    is_codex=is_codex,
                    is_gemini=is_gemini,
                    native_claude_images=native_claude_images,
                )
                file_notes = routed["file_notes"]
                image_files = routed["image_files"]
                codex_image_paths = routed["codex_image_paths"]
                gemini_image_paths = routed["gemini_image_paths"]
                native_image_paths = routed["native_image_paths"]
                agy_needs_describe = routed["agy_needs_describe"]

                   # Step 2: Describe images (local mode only) — runs ONCE for all images
                desc_map: dict[str, str] = {}
                print(f"[DESCRIBE] check — use_llama={use_llama}, use_umans={use_umans}, image_files={len(image_files)}, cc_model={cc_model}")
                if not (use_llama and image_files) or local_vision:
                    print(f"[DESCRIBE] Skipping: use_llama={use_llama}, local_vision={local_vision}, image_files={len(image_files)}")
                if use_llama and image_files and not local_vision:
                    # Pre-flight image describe is for text-only local models.
                    # Claude/Umans/OpenRouter and vision-capable local models
                    # receive native image blocks; agy uses the describe_image
                    # tool instead.
                    _describe_model = config.vision_model or config.llama_model
                    print(f"[DESCRIBE] Running describe for {len(image_files)} image(s), model={_describe_model}")
                    await deps.ws_send(conv_id, {
                        "type": "describe_start",
                        "parent_msg_id": last_user_msg["id"],
                        "image_count": len(image_files),
                        "model": _describe_model,
                        "started_at": _time.time()
                    })
                    _describe_start = _time.time()
                    for orig_name, attached_path in image_files:
                        try:
                            await deps.ws_send(conv_id, {"type": "status", "text": f"Describing image {orig_name}..."})
                            desc = await asyncio.wait_for(describe_image(str(attached_path), model=config.vision_model or None, context=_describe_context), timeout=120)
                            file_notes.append(f"[Image: {desc}]")
                            desc_map[orig_name] = desc
                        except asyncio.TimeoutError:
                            print(f"[DESCRIBE] Timed out describing {orig_name} (120s)")
                        except Exception as e:
                            print(f"[DESCRIBE] Failed to describe image {orig_name}: {e}")
                    _describe_elapsed = (_time.time() - _describe_start) * 1000
                    await deps.ws_send(conv_id, {
                        "type": "describe_done",
                        "parent_msg_id": last_user_msg["id"],
                        "descriptions": desc_map,
                        "model": _describe_model,
                        "elapsed_ms": _describe_elapsed
                    })

                # Step 3: Persist descriptions and create describe message
                if desc_map:
                    try:
                        await db.update_message_image_alt(
                            last_user_msg["id"], json.dumps(desc_map)
                        )
                        await deps.ws_send(conv_id, {
                            "type": "image_describe",
                            "message_id": last_user_msg["id"],
                            "descriptions": desc_map,
                            "model": _describe_model,
                        })
                    except Exception as e:
                        print(f"[DESCRIBE] Failed to persist/emit descriptions: {e}")

                    _describe_content = f"[Image description — {_describe_model}]\n\n" + "\n\n".join(desc_map.values())
                    _describe_msg = await db.add_message(
                        conv_id, "system", _describe_content,
                        parent_id=last_user_msg["id"]
                    )
                    _describe_msg_id = _describe_msg["id"]

                if file_notes or native_image_paths or gemini_image_paths or (is_gemini and image_files):
                    files_str = "\n".join(f"  • {note}" for note in file_notes)
                    _hdr = _attachment_header(
                        file_notes,
                        native_input=bool(codex_image_paths or native_image_paths or gemini_image_paths),
                        agy_images=bool(is_gemini and agy_needs_describe),
                    )
                    prompt += f"\n\n{_hdr}" + (f"\n{files_str}" if files_str else "")
        deps.mark_generation_timing("context_prepared")
        # Create a newly authorized draft for this exact generation. Never
        # revive an old empty assistant child: it belongs to an earlier run
        # and cannot prove ownership of this provider lane.
        _draft_parent = _describe_msg_id or parent_id
        draft_msg = await deps.create_generation_draft(conv_id, conv, _draft_parent)
        draft_msg_id = draft_msg["id"]
        await db.update_message_content(draft_msg_id, cc_model_used=cc_model)
        await db.set_active_branch(conv_id, draft_msg_id)

        # Initialize live snapshot for this generation (survives WS disconnects)

        _gen_key_local = getattr(asyncio.current_task(), "_gen_key", None)
        model_attestation = await deps.record_turn_model_attestation(
            conv_id, draft_msg_id, parent_id,
            requested_turn_model_attestation(
                cc_model, "Antigravity (agy)" if is_gemini else
                "Codex app-server" if is_codex else "Claude Code",
                session_continuity=session_continuity["status"],
                session_continuity_reason=session_continuity["reason"],
            ), _gen_key_local,
        )
        if _gen_key_local:
            deps.update_gen_snapshot(
                _gen_key_local,
                full_text="",
                content_blocks=[],
                input_tokens=0,
                output_tokens=0,
                started_at=_time.time(),
                draft_msg_id=draft_msg_id,
                parent_id=parent_id,
                cc_model=cc_model,
                mode="gemini" if is_gemini else ("codex" if is_codex else ("openrouter" if use_openrouter else ("umans" if use_umans else ("local" if use_llama else ("dream-claude" if use_dream else "claude"))))),
            )

        # Let the client know we're launching
        if is_gemini:
            launch_label = f"Launching agy ({cc_model})..."
        elif is_codex:
            launch_label = f"Launching Codex ({cc_model})..."
        elif use_umans:
            launch_label = f"Launching {cc_model} via Umans..."
        elif use_openrouter:
            launch_label = f"Launching {provider_model} via OpenRouter..."
        elif use_dream:
            launch_label = f"Launching {provider_model} via Dream shim..."
        elif use_llama:
            launch_label = f"Launching {cc_model} via Llama Server..."
        else:
            launch_label = f"Launching Claude Code ({cc_model})..."
        if use_resume:
            launch_label += " (forking native session)"
        elif resume_reason in {"no_prior_session", "no_assistant_session"}:
            # A branch's first turn starts a session; it does not rebuild one.
            pass
        else:
            launch_label += f" (rebuilding history: {resume_reason})"
        await deps.ws_send(
            conv_id, {"type": "status", "text": launch_label, "parent_id": parent_id}
        )
        await deps.ws_send(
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
        # Mirror the FE's _streamStartTime so the persisted generation_ms
        # matches what the user saw as the live timer.
        _gen_start_t = _time.time()

        # Initialize accumulation vars before try so error handlers can reference them
        full_text = ""
        content_blocks = []
        new_session_id = ""
        actual_model = ""

        # Launch CC — with resume if available, with fallback on failure
        prompt = add_canvas_notice(prompt, conv)
        try:
            if use_dream:
                ok, info = await deps.ensure_dream_shim_running()
                if not ok:
                    raise RuntimeError(info)
                await deps.ws_send(
                    conv_id,
                    {"type": "status", "text": f"Dream shim ready at {info}", "parent_id": parent_id},
                )
            if is_gemini:
                proc, event_stream = await gemini_client.run_gemini(
                    prompt,
                    project_dir,
                    conv_id=conv_id,
                    server_port=config.port,
                    model=cc_model,
                    effort=cc_effort,
                    permission_mode=cc_permission_mode,
                    resume_session_id=resume_session_id if use_resume else None,
                    fork_session=fork_session,
                    backstage_parent_id=conv.get("backstage_parent_id"),
                    nrol_operator=bool(conv.get("nrol_operator")),
                    is_first_turn=not use_resume,
                    image_paths=gemini_image_paths,
                )
            elif is_codex:
                proc, event_stream = await codex_client.run_codex(
                    prompt,
                    project_dir,
                    conv_id=conv_id,
                    server_port=config.port,
                    model=cc_model,
                    effort=cc_effort,
                    permission_mode=cc_permission_mode,
                    resume_session_id=resume_session_id if use_resume else None,
                    fork_session=fork_session,
                    backstage_parent_id=conv.get("backstage_parent_id"),
                    nrol_operator=bool(conv.get("nrol_operator")),
                    permission_request_handler=deps.handle_cc_permission,
                    image_paths=codex_image_paths,
                )
            else:
                proc, event_stream = await claude_client.run_claude(
                    prompt,
                    project_dir,
                    conv_id=conv_id,
                    server_port=config.port,
                    model=provider_model,
                    requested_model=cc_model,
                    context_replay_history=deps.local_replay_region(branch) if use_llama else "",
                    effort=cc_effort,
                    permission_mode=cc_permission_mode,
                    resume_session_id=resume_session_id if use_resume else None,
                    fork_session=fork_session,
                    use_llama=use_llama,
                    use_umans=use_umans,
                    use_dream=use_dream,
                    use_openrouter=use_openrouter,
                    backstage_parent_id=conv.get("backstage_parent_id"),
                    nrol_operator=bool(conv.get("nrol_operator")),
                    image_paths=native_image_paths,
                )
        except Exception as e:
            if use_resume and (resume_rejected(e) or context_exhausted(e)):
                # Fallback: retry without --resume (session may be stale/deleted)
                print(f"[CC] Resume failed ({e}), falling back to full history")
                await deps.ws_send(conv_id, {"type": "status", "text": "Session resume failed — rebuilding from history..."})
                branch = await db.get_branch_to_root(parent_id) if parent_id else []
                prompt = await deps.prepare_agent_handoff(branch, conv, cc_model, cc_session_mode,
                                                      project_dir=project_dir, reason="native_resume_launch_failed")
                prompt = add_continuity_notice(
                    prompt,
                    ResumeDecision(
                        None,
                        "native_resume_launch_failed",
                        continuity_decision.message_id,
                    ),
                    branch,
                    cc_session_mode,
                    target_model=cc_model,
                )
                prompt = add_canvas_notice(prompt, conv)
                if is_gemini:
                    proc, event_stream = await gemini_client.run_gemini(
                        prompt,
                        project_dir,
                        conv_id=conv_id,
                        server_port=config.port,
                        model=cc_model,
                        effort=cc_effort,
                        permission_mode=cc_permission_mode,
                        backstage_parent_id=conv.get("backstage_parent_id"),
                        nrol_operator=bool(conv.get("nrol_operator")),
                        image_paths=gemini_image_paths,
                    )
                elif is_codex:
                    proc, event_stream = await codex_client.run_codex(
                        prompt,
                        project_dir,
                        conv_id=conv_id,
                        server_port=config.port,
                        model=cc_model,
                        effort=cc_effort,
                        permission_mode=cc_permission_mode,
                        nrol_operator=bool(conv.get("nrol_operator")),
                        permission_request_handler=deps.handle_cc_permission,
                        image_paths=codex_image_paths,
                    )
                else:
                    proc, event_stream = await claude_client.run_claude(
                        prompt,
                        project_dir,
                        conv_id=conv_id,
                        server_port=config.port,
                        model=provider_model,
                        requested_model=cc_model,
                        context_replay_history=deps.local_replay_region(branch) if use_llama else "",
                        effort=cc_effort,
                        permission_mode=cc_permission_mode,
                        use_llama=use_llama,
                        use_umans=use_umans,
                        use_dream=use_dream,
                        use_openrouter=use_openrouter,
                        backstage_parent_id=conv.get("backstage_parent_id"),
                        nrol_operator=bool(conv.get("nrol_operator")),
                        image_paths=native_image_paths,
                    )
                use_resume = False
                session_continuity = {
                    "status": "rebuilt",
                    "reason": "native_resume_launch_failed",
                    "source_session_id": resume_session_id,
                }
            else:
                raise

        # Claude, Codex and AGY spawn before returning; native setup continues in the stream.
        deps.mark_generation_timing("provider_spawned")
        deps.active_claude_procs[conv_id] = proc
        deps.track_generation_provider(proc)

        # Persist the generation so server-restart can reap or (phase 2) rescue.
        # session_id is filled in later when CC emits session_info.
        try:
            await db.register_active_generation(
                draft_msg_id=draft_msg_id,
                conv_id=conv_id,
                pid=proc.pid,
                project_dir=project_dir,
                mode="openrouter" if use_openrouter else ("umans" if use_umans else ("local" if use_llama else ("dream-claude" if use_dream else ("gemini" if is_gemini else ("codex" if is_codex else "claude"))))),
            )
        except Exception as e:
            print(f"[GEN] Failed to register active generation: {e}")

        full_text = ""
        content_blocks = []
        current_block = None
        result_info = {}
        new_session_id = ""
        actual_model = ""  # what CC actually ran (may differ from cc_model if CC fell back)
        first_token_ms: int | None = None
        total_input_tokens = 0
        total_output_tokens = 0
        got_error = False
        rate_limit_data: dict | None = None
        synthetic_error: dict | None = None

        async def _record_model_attestation(evt: dict) -> None:
            """Persist and broadcast provider-returned model identity evidence."""
            nonlocal model_attestation
            attestation = evt.get("model_attestation")
            if not isinstance(attestation, dict):
                return
            attestation = {
                **attestation,
                "session_continuity": session_continuity["status"],
                "session_continuity_reason": session_continuity["reason"],
                "source_session_id": session_continuity.get("source_session_id"),
            }
            recorded = await deps.record_turn_model_attestation(
                conv_id,
                draft_msg_id,
                parent_id,
                attestation,
                _gen_key_local,
            )
            if recorded is None:
                return
            model_attestation = recorded
            # The typed `model_attestation` event (broadcast by
            # deps.record_turn_model_attestation) updates the header chip next to
            # the role label. Do NOT also broadcast this as a `status` text:
            # that paints the "Verified by ..." sentence into the footer
            # beneath the looming animation, which no other provider does.

        async def _report_initial_wait(evt: dict) -> None:
            """Show observed startup progress, without calling it model output.

            Claude can spend minutes on Max effort before streaming a thinking
            summary. Init and response headers are useful progress, but neither
            establishes the first output or proves the model is thinking.
            """
            if is_codex or is_gemini or first_token_ms is not None:
                return
            source = (evt.get("model_attestation") or {}).get("source")
            stage = {
                "claude_code_system_init": "Claude Code initialized",
                "anthropic_compatible_message_start": "Provider response started",
            }.get(source)
            if stage is None:
                return
            text = f"{stage} · {cc_effort.capitalize()} effort · waiting for model output…"
            if _gen_key_local:
                deps.update_gen_snapshot(_gen_key_local, status_text=text)
            await deps.ws_send(conv_id, {"type": "status", "text": text, "parent_id": parent_id})

        async def _record_first_provider_output(event_type: str) -> None:
            """Persist the user's actual wait to the first model-originated event."""
            nonlocal first_token_ms
            if first_token_ms is not None or event_type not in {
                "text_delta", "thinking_delta", "tool_start"
            }:
                return
            deps.mark_generation_timing("first_provider_event")
            first_token_ms = int((_time.time() - _gen_start_t) * 1000)
            await db.update_message_content(
                draft_msg_id, time_to_first_token_ms=first_token_ms
            )
            if _gen_key_local:
                deps.update_gen_snapshot(
                    _gen_key_local, time_to_first_token_ms=first_token_ms
                )
            await deps.ws_send(
                conv_id,
                {"type": "first_token", "elapsed_ms": first_token_ms},
            )

        async def _record_compaction(evt):
            nonlocal new_session_id
            harness = evt.get("harness") or ("codex" if is_codex else "claude")
            compact_session = evt.get("session_id") or ""
            if compact_session:
                new_session_id = compact_session
                if not is_codex:
                    await db.update_conversation_fields(conv_id, claude_session_id=compact_session)
            marker = await compaction_markers.insert_marker(
                db, conv_id, compaction_markers.marker_text(harness, tokens=evt.get("pre_tokens")),
                parent_id=parent_id, anchor_message_id=draft_msg_id, deps=deps,
                harness=harness, session_id=compact_session or None,
                trigger=evt.get("trigger", "auto"), pre_tokens=evt.get("pre_tokens"),
            )
            if marker and compact_session and harness == "claude":
                deps.application_tasks.spawn(
                    deps.patch_marker_with_summary(conv_id, marker["id"], compact_session),
                    f"compact marker summary {marker['id']}",
                )

        async for evt in turn_recovery.events(event_stream):
            etype = evt["type"]
            await _record_first_provider_output(etype)

            if etype == "session_info":
                new_session_id = evt.get("session_id", "") or new_session_id
                reported_model = evt.get("model", "")
                if reported_model and evt.get("model_confirmed", True):
                    actual_model = reported_model
                await _record_model_attestation(evt)
                await _report_initial_wait(evt)
                # Patch session_id onto the tracking row for future rescue support
                try:
                    await db.update_active_generation_session(draft_msg_id, new_session_id)
                except Exception:
                    pass

            elif etype == "codex_launch_info":
                if _gen_key_local:
                    deps.update_gen_snapshot(
                        _gen_key_local,
                        codex_launch_info=evt,
                        cc_model=evt.get("model", cc_model),
                    )
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "status",
                        "text": (
                            f"Codex request: model={evt.get('model')} "
                            f"(fallback disabled), approval={evt.get('approval_policy')}, "
                            f"sandbox={evt.get('sandbox')}, cwd={evt.get('cwd')}"
                        ),
                    },
                )

            elif etype == "status":
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "status",
                        "text": evt.get("text", ""),
                        "parent_id": parent_id,
                    },
                )

            elif etype == "text_delta":
                full_text += evt["text"]
                if current_block and current_block["type"] == "text":
                    current_block["text"] += evt["text"]
                else:
                    current_block = {"type": "text", "text": evt["text"]}
                    content_blocks.append(current_block)
                await deps.ws_send(
                    conv_id, {"type": "stream_chunk", "content": evt["text"]}
                )

            elif etype == "tool_start":
                current_block = {
                    "type": "tool_use",
                    "name": evt["name"],
                    "tool_id": evt.get("tool_id", ""),
                    "input": "",
                    "result": "",
                }
                content_blocks.append(current_block)
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "tool_start",
                        "name": evt["name"],
                        "tool_id": evt.get("tool_id", ""),
                    },
                )

            elif etype == "tool_input_delta":
                _append_tool_input_delta(content_blocks, current_block, evt)
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "tool_input_chunk",
                        "content": evt["json"],
                        "tool_id": evt.get("tool_id", ""),
                    },
                )

            elif etype == "ask_user_question":
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "ask_user_question",
                        "questions": evt.get("questions", []),
                        "tool_id": evt.get("tool_id", ""),
                    },
                )

            elif etype == "plan_ready":
                await _emit_plan_ready_if_review_required(deps, conv_id, conv, evt)

            elif etype == "tool_result":
                result_content = evt.get("content", "")
                tool_id = evt.get("tool_id", "")
                # Tool observations are not chat attachment selections.
                image_url = None
                for block in reversed(content_blocks):
                    if block["type"] == "tool_use" and block.get("tool_id") == tool_id:
                        block["result"] = result_content
                        block["outcome_recorded"] = evt.get("outcome_recorded", True) is True
                        block["is_error"] = bool(evt.get("is_error"))
                        if image_url:
                            block["image_url"] = image_url
                        break
                current_block = None
                tool_result_msg = {
                    "type": "tool_result",
                    "content": result_content,
                    "tool_id": tool_id,
                }
                if image_url:
                    tool_result_msg["image_url"] = image_url
                if evt.get("is_error"):
                    tool_result_msg["is_error"] = True
                await deps.ws_send(conv_id, tool_result_msg)
                # Progressive save: update draft with accumulated content_blocks
                await db.update_message_content(
                    draft_msg_id,
                    content=full_text,
                    content_blocks=json.dumps(content_blocks),
                )
                # Notify frontend if a canvas file was written
                await _maybe_notify_canvas_updated(
                    deps, conv_id, content_blocks, tool_id, canvas_enabled,
                    is_error=bool(evt.get("is_error")),
                )

            elif etype == "thinking_delta":
                if current_block and current_block["type"] == "thinking":
                    current_block["text"] += evt["text"]
                else:
                    current_block = {"type": "thinking", "text": evt["text"]}
                    content_blocks.append(current_block)
                await deps.ws_send(
                    conv_id, {"type": "thinking_chunk", "content": evt["text"]}
                )

            elif etype == "usage":
                # Each API call within a turn carries the full cached prefix in
                # input_tokens, so summing double-counts across tool-call cycles.
                # Track the LAST value (= final context size at end of turn);
                # output_tokens IS per-call delta so summing is correct there.
                total_input_tokens = evt.get("input_tokens", 0)
                total_output_tokens += evt.get("output_tokens", 0)
                await db.update_message_content(draft_msg_id, turn_input_tokens=total_input_tokens,
                                                turn_output_tokens=total_output_tokens)
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "usage",
                        "input_tokens": total_input_tokens,
                        "output_tokens": total_output_tokens,
                    },
                )

            elif etype == "compact_boundary":
                await _record_compaction(evt)

            elif etype == "api_retry":
                attempt = evt.get("attempt", 1)
                max_retries = evt.get("max_retries", 5)
                delay_ms = evt.get("retry_delay_ms", 0)
                error = evt.get("error", "unknown")
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "status",
                        "text": f"API retry {attempt}/{max_retries} ({error}) — retrying in {delay_ms // 1000}s...",
                    },
                )

            elif etype == "auto_continue":
                rnd = evt.get("round", 1)
                suffix = f" (round {rnd})" if rnd > 1 else ""
                await deps.ws_send(
                    conv_id,
                    {"type": "status", "text": f"Continuing long response{suffix}…"},
                )

            elif etype == "cc_raw_event":
                # Forward unknown events to UI for debugging
                raw_data = evt.get("data", {})
                raw_type = evt.get("event_type", "")
                print(
                    f"[CC] Unknown event type={raw_type}: {json.dumps(raw_data, default=str)[:300]}"
                )
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "cc_debug_event",
                        "event_type": raw_type,
                        "data": raw_data,
                    },
                )

            elif etype == "rate_limit":
                rate_limit_data = evt.get("data") or {}
                print(
                    f"[CC] rate_limit_event: {json.dumps(rate_limit_data, default=str)[:500]}"
                )
                await deps.ws_send(
                    conv_id,
                    {"type": "rate_limit_info", "data": rate_limit_data},
                )

            elif etype == "cc_synthetic_error":
                synthetic_error = {
                    "error": evt.get("error", ""),
                    "status": evt.get("status"),
                }
                print(f"[CC] synthetic error: {synthetic_error}")
                await deps.ws_send(
                    conv_id,
                    {"type": "cc_synthetic_error", **synthetic_error},
                )

            elif etype == "error":
                got_error = True
                result_info = {
                    **result_info,
                    "is_error": True,
                    "error": evt.get("message") or evt.get("error") or "Provider error",
                    "launch_failed": bool(evt.get("launch_failed")),
                    "resume_failed": bool(evt.get("resume_failed")),
                }
            elif etype == "result":
                result_info = evt
                got_error = coordination.result_failed(
                    got_error, is_codex and evt.get("terminal_confirmed") is True,
                    bool(evt.get("is_error")),
                )
                # Use result text as fallback if no text came from assistant events
                # Don't adopt error text as full_text — it would block the retry fallback
                if not full_text and deps.cc_should_adopt_result_text(evt):
                    full_text = evt["result_text"]
                    content_blocks.append({"type": "text", "text": full_text})

            # Keep live snapshot in sync (reconnecting clients read this)
            if _gen_key_local:
                deps.update_gen_snapshot(
                    _gen_key_local,
                    full_text=full_text,
                    content_blocks=content_blocks,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                )

        if deps.active_claude_procs.get(conv_id) is proc:
            deps.active_claude_procs.pop(conv_id, None)

        # If --resume failed, retry with full history fallback. Some local
        # backends can also accept a resumed session and exit 0 while producing
        # an empty content block; treat that as a poisoned/stale resume too.
        # Context exhaustion can recover at a recorded tool boundary. Other
        # resume failures still require an empty attempt; never replay unknown
        # tool effects or treat arbitrary tool text as terminal evidence.
        empty_resume = (
            use_resume
            and not got_error
            and not full_text.strip()
            and not content_blocks
            and bool(result_info)
        )
        recovery = turn_recovery.decide(deps.cc_result_error_detail(result_info) if got_error or result_info.get("is_error") else "", content_blocks,
            attempts=getattr(asyncio.current_task(), "_context_recovery_attempts", 0),
            enabled=not (conv.get("nrol_operator") or conv.get("backstage_parent_id")))
        recovering_partial = recovery.allowed and deps.cc_has_streamed_output(full_text, content_blocks)
        if recovery.reason == "unresolved_tool_outcome":
            result_info["error"] = deps.cc_result_error_detail(result_info) + " Automatic recovery paused: a tool outcome is unresolved or reported an error. Retained evidence requires reconciliation before repeating actions."
        launch_failed = bool(result_info.get("launch_failed"))
        safe_resume_failure = (
            use_resume
            and not deps.cc_has_streamed_output(full_text, content_blocks)
            and (
                launch_failed
                or resume_rejected(deps.cc_result_error_detail(result_info))
                or empty_resume
            )
        )
        if recovery.allowed or safe_resume_failure:
            session_continuity = {
                "status": "rebuilt",
                "reason": (
                    recovery.reason if recovery.allowed else
                    (
                        "native_resume_empty_response" if empty_resume else
                        (
                            "native_resume_launch_failed" if launch_failed else
                            "native_resume_runtime_error"
                        )
                    )
                ),
                "source_session_id": (new_session_id or resume_session_id) if recovery.allowed else resume_session_id,
            }
            error_detail = result_info.get("result_text", "") or result_info.get("error", "")
            if empty_resume:
                print("[CC] Resume returned empty response, retrying with full history")
                status_text = "Session returned no response — retrying with full history..."
            elif launch_failed:
                print(f"[CC] Resume launch failed, retrying with full history: {error_detail[:200]}")
                status_text = "Session resume failed — retrying with full history..."
            else:
                print(f"[CC] Resume returned error, retrying with full history: {error_detail[:200]}")
                status_text = "Session error — retrying with full history..."
            if recovering_partial:
                status_text = "Context exhausted — preserving recorded outcomes and preparing continuation..."
            await deps.ws_send(conv_id, {"type": "status", "text": status_text})
            await deps.teardown_child_provider(proc, "gemini" if is_gemini else "codex" if is_codex else "claude")
            if recovering_partial:
                await db.update_message_content(draft_msg_id, content=full_text, content_blocks=json.dumps(content_blocks),
                    cc_session_id=new_session_id or None, cc_session_mode=cc_session_mode, cc_model_used=cc_model,
                    turn_lifecycle_state="partial_failed")
            branch = await db.get_branch_to_root(draft_msg_id if recovering_partial else parent_id) if parent_id else []
            fallback_prompt = await deps.prepare_agent_handoff(branch, conv, cc_model, cc_session_mode,
                                                           project_dir=project_dir,
                                                           reason=session_continuity["reason"], frozen_tail=recovering_partial)
            fallback_prompt = add_continuity_notice(
                fallback_prompt,
                ResumeDecision(
                    None,
                    session_continuity["reason"],
                    continuity_decision.message_id,
                ),
                branch,
                cc_session_mode,
                target_model=cc_model,
            )
            # Re-attach images
            codex_image_paths: list[str] = []
            native_image_paths: list[str] = []
            gemini_image_paths: list[str] = []
            if branch and not recovering_partial:
                last_user_msg = None
                for msg in reversed(branch):
                    if msg["role"] == "user":
                        last_user_msg = msg
                        break
                if last_user_msg and last_user_msg.get("image_path"):
                    img_paths = deps.parse_image_paths(last_user_msg["image_path"])
                    _describe_msg_id = None
                    routed = _copy_and_route_user_attachments(
                        img_paths,
                        project_dir,
                        image_exts=deps.IMAGE_EXTS,
                        use_llama=use_llama,
                        is_codex=is_codex,
                        is_gemini=is_gemini,
                        native_claude_images=native_claude_images,
                        force_gemini_describe=bool(
                            is_gemini and not use_resume and gemini_client.is_inline_media_budget_error(error_detail)
                        ),
                    )
                    file_notes = routed["file_notes"]
                    image_files = routed["image_files"]
                    codex_image_paths = routed["codex_image_paths"]
                    gemini_image_paths = routed["gemini_image_paths"]
                    native_image_paths = routed["native_image_paths"]
                    agy_needs_describe = routed["agy_needs_describe"]

                    # Step 2: Describe images (runs ONCE)
                    desc_map: dict[str, str] = {}
                    if use_llama and image_files and not local_vision:
                        # Text-only local models get a describe pre-flight.
                        # Native-capable routes use stream-json image blocks;
                        # agy uses the describe_image tool.
                        _describe_model = config.vision_model or config.llama_model
                        await deps.ws_send(conv_id, {
                            "type": "describe_start",
                            "parent_msg_id": last_user_msg["id"],
                            "image_count": len(image_files),
                            "model": _describe_model,
                            "started_at": _time.time()
                        })
                        _describe_start = _time.time()
                        for orig_name, attached_path in image_files:
                            try:
                                await deps.ws_send(conv_id, {"type": "status", "text": f"Describing image {orig_name}..."})
                                desc = await asyncio.wait_for(describe_image(str(attached_path), model=config.vision_model or None, context=_describe_context), timeout=120)
                                file_notes.append(f"[Image: {desc}]")
                                desc_map[orig_name] = desc
                            except asyncio.TimeoutError:
                                print(f"[DESCRIBE] Timed out describing {orig_name} (120s)")
                            except Exception as e:
                                print(f"[DESCRIBE] Failed to describe image {orig_name}: {e}")
                        _describe_elapsed = (_time.time() - _describe_start) * 1000
                        await deps.ws_send(conv_id, {
                            "type": "describe_done",
                            "parent_msg_id": last_user_msg["id"],
                            "descriptions": desc_map,
                            "model": _describe_model,
                            "elapsed_ms": _describe_elapsed
                        })

                    # Step 3: Persist
                    if desc_map:
                        try:
                            await db.update_message_image_alt(
                                last_user_msg["id"], json.dumps(desc_map)
                            )
                            await deps.ws_send(conv_id, {
                                "type": "image_describe",
                                "message_id": last_user_msg["id"],
                                "descriptions": desc_map,
                                "model": _describe_model,
                            })
                        except Exception as e:
                            print(f"[DESCRIBE] Failed to persist/emit descriptions: {e}")

                        if not _describe_msg_id:
                            _describe_content = f"[Image description — {_describe_model}]\n\n" + "\n\n".join(desc_map.values())
                            _describe_msg = await db.add_message(
                                conv_id, "system", _describe_content,
                                parent_id=last_user_msg["id"]
                            )
                            _describe_msg_id = _describe_msg["id"]
                            if draft_msg_id:
                                _db = await db.get_db()
                                await _db.execute(
                                    "UPDATE messages SET parent_id = ? WHERE id = ?",
                                    (_describe_msg_id, draft_msg_id),
                                )
                                await _db.commit()

                    if file_notes or native_image_paths or gemini_image_paths or (is_gemini and image_files):
                        files_str = "\n".join(f"  • {note}" for note in file_notes)
                        _hdr = _attachment_header(
                            file_notes,
                            native_input=bool(codex_image_paths or native_image_paths or gemini_image_paths),
                            agy_images=bool(is_gemini and agy_needs_describe),
                        )
                        fallback_prompt += f"\n\n{_hdr}" + (f"\n{files_str}" if files_str else "")

            fallback_prompt = add_canvas_notice(fallback_prompt, conv)
            recovery_event_prefix = ""
            if recovery.allowed:
                recovery_event_prefix = turn_recovery.claim(recovery, asyncio.current_task(), proc)
            if is_gemini:
                proc, event_stream = await gemini_client.run_gemini(
                    fallback_prompt,
                    project_dir,
                    conv_id=conv_id,
                    server_port=config.port,
                    model=cc_model,
                    effort=cc_effort,
                    permission_mode=cc_permission_mode,
                    backstage_parent_id=conv.get("backstage_parent_id"),
                    nrol_operator=bool(conv.get("nrol_operator")),
                    image_paths=gemini_image_paths,
                )
            elif is_codex:
                proc, event_stream = await codex_client.run_codex(
                    fallback_prompt,
                    project_dir,
                    image_paths=codex_image_paths,
                    conv_id=conv_id,
                    server_port=config.port,
                    model=cc_model,
                    effort=cc_effort,
                    permission_mode=cc_permission_mode,
                    backstage_parent_id=conv.get("backstage_parent_id"),
                    nrol_operator=bool(conv.get("nrol_operator")),
                    permission_request_handler=deps.handle_cc_permission,
                )
            else:
                proc, event_stream = await claude_client.run_claude(
                    fallback_prompt,
                    project_dir,
                    conv_id=conv_id,
                    server_port=config.port,
                    model=provider_model,
                    requested_model=cc_model,
                    context_replay_history=deps.local_replay_region(branch) if use_llama else "",
                    effort=cc_effort,
                    permission_mode=cc_permission_mode,
                    use_llama=use_llama,
                    use_umans=use_umans,
                    use_dream=use_dream,
                    use_openrouter=use_openrouter,
                    backstage_parent_id=conv.get("backstage_parent_id"),
                    nrol_operator=bool(conv.get("nrol_operator")),
                    image_paths=native_image_paths,
                )
            deps.active_claude_procs[conv_id] = proc
            deps.track_generation_provider(proc)

            if not recovering_partial:
                full_text = ""
                content_blocks = []
            actual_model = ""
            current_block = None
            result_info = {}
            got_error = False
            new_session_id = ""
            if not recovering_partial:
                total_input_tokens = 0
                total_output_tokens = 0

            async for evt in turn_recovery.events(event_stream):
                evt = turn_recovery.namespace_event(evt, recovery_event_prefix)
                etype = evt["type"]
                await _record_first_provider_output(etype)
                if etype == "session_info":
                    new_session_id = evt.get("session_id", "") or new_session_id
                    model_name = evt.get("model", cc_model)
                    if model_name and evt.get("model_confirmed", True):
                        actual_model = model_name
                    await _record_model_attestation(evt)
                    if not is_codex and not is_gemini:
                        await _report_initial_wait(evt)
                    else:
                        await deps.ws_send(
                            conv_id,
                            {
                                "type": "status",
                                "text": f"Connected — {model_name} is thinking...",
                                "parent_id": parent_id,
                            },
                        )
                elif etype == "codex_launch_info":
                    await deps.ws_send(
                        conv_id,
                        {
                            "type": "status",
                            "text": (
                                f"Codex request: model={evt.get('model')} "
                                f"(fallback disabled), approval={evt.get('approval_policy')}, "
                                f"sandbox={evt.get('sandbox')}, cwd={evt.get('cwd')}"
                            ),
                        },
                    )
                elif etype == "status":
                    await deps.ws_send(
                        conv_id,
                        {
                            "type": "status",
                            "text": evt.get("text", ""),
                            "parent_id": parent_id,
                        },
                    )
                elif etype == "compact_boundary":
                    await _record_compaction(evt)
                elif etype == "text_delta":
                    full_text += evt["text"]
                    if current_block and current_block["type"] == "text":
                        current_block["text"] += evt["text"]
                    else:
                        current_block = {"type": "text", "text": evt["text"]}
                        content_blocks.append(current_block)
                    await deps.ws_send(
                        conv_id, {"type": "stream_chunk", "content": evt["text"]}
                    )
                elif etype == "tool_start":
                    current_block = {
                        "type": "tool_use",
                        "name": evt["name"],
                        "tool_id": evt.get("tool_id", ""),
                        "input": "",
                        "result": "",
                    }
                    content_blocks.append(current_block)
                    await deps.ws_send(
                        conv_id,
                        {
                            "type": "tool_start",
                            "name": evt["name"],
                            "tool_id": evt.get("tool_id", ""),
                        },
                    )
                elif etype == "tool_input_delta":
                    _append_tool_input_delta(content_blocks, current_block, evt)
                    await deps.ws_send(
                        conv_id,
                        {
                            "type": "tool_input_chunk",
                            "content": evt["json"],
                            "tool_id": evt.get("tool_id", ""),
                        },
                    )
                elif etype == "ask_user_question":
                    await deps.ws_send(
                        conv_id,
                        {
                            "type": "ask_user_question",
                            "questions": evt.get("questions", []),
                            "tool_id": evt.get("tool_id", ""),
                        },
                    )
                elif etype == "plan_ready":
                    await _emit_plan_ready_if_review_required(deps, conv_id, conv, evt)
                elif etype == "tool_result":
                    result_content = evt.get("content", "")
                    tool_id = evt.get("tool_id", "")
                    # Find the matching tool_use block to get tool name + input
                    matched_block = None
                    for block in reversed(content_blocks):
                        if (
                            block["type"] == "tool_use"
                            and block.get("tool_id") == tool_id
                        ):
                            block["result"] = result_content
                            block["outcome_recorded"] = evt.get("outcome_recorded", True) is True
                            block["is_error"] = bool(evt.get("is_error"))
                            matched_block = block
                            break
                    current_block = None

                    # Tool inputs/results are evidence, not attachment intent.
                    image_url = None

                    tool_result_msg = {
                        "type": "tool_result",
                        "content": result_content,
                        "tool_id": tool_id,
                    }
                    if evt.get("is_error"):
                        tool_result_msg["is_error"] = True
                    if image_url:
                        tool_result_msg["image_url"] = image_url
                        if matched_block:
                            matched_block["image_url"] = image_url
                    await deps.ws_send(conv_id, tool_result_msg)
                    # Progressive save
                    await db.update_message_content(
                        draft_msg_id,
                        content=full_text,
                        content_blocks=json.dumps(content_blocks),
                    )
                    await _maybe_notify_canvas_updated(
                        deps, conv_id, content_blocks, tool_id, canvas_enabled,
                        is_error=bool(evt.get("is_error")),
                    )
                elif etype == "thinking_delta":
                    if current_block and current_block["type"] == "thinking":
                        current_block["text"] += evt["text"]
                    else:
                        current_block = {"type": "thinking", "text": evt["text"]}
                        content_blocks.append(current_block)
                    await deps.ws_send(
                        conv_id, {"type": "thinking_chunk", "content": evt["text"]}
                    )
                elif etype == "usage":
                    # See the primary CC handler above — track LAST input,
                    # SUM output. Each API call within a turn carries the full
                    # cached prefix so summing input double-counts.
                    total_input_tokens = evt.get("input_tokens", 0)
                    total_output_tokens += evt.get("output_tokens", 0)
                    await db.update_message_content(draft_msg_id, turn_input_tokens=total_input_tokens,
                                                    turn_output_tokens=total_output_tokens)
                    await deps.ws_send(
                        conv_id,
                        {
                            "type": "usage",
                            "input_tokens": total_input_tokens,
                            "output_tokens": total_output_tokens,
                        },
                    )
                elif etype == "rate_limit":
                    rate_limit_data = evt.get("data") or {}
                    print(
                        f"[CC] rate_limit_event (retry): {json.dumps(rate_limit_data, default=str)[:500]}"
                    )
                    await deps.ws_send(
                        conv_id,
                        {"type": "rate_limit_info", "data": rate_limit_data},
                    )
                elif etype == "cc_synthetic_error":
                    synthetic_error = {
                        "error": evt.get("error", ""),
                        "status": evt.get("status"),
                    }
                    print(f"[CC] synthetic error (retry): {synthetic_error}")
                    await deps.ws_send(
                        conv_id,
                        {"type": "cc_synthetic_error", **synthetic_error},
                    )
                elif etype == "error":
                    got_error = True
                    result_info = {**result_info, "is_error": True, "error": evt.get("message") or evt.get("error") or "Provider error"}
                elif etype == "result":
                    result_info = evt
                    got_error = coordination.result_failed(
                        got_error, is_codex and evt.get("terminal_confirmed") is True,
                        bool(evt.get("is_error")),
                    )
                    if not full_text and deps.cc_should_adopt_result_text(evt):
                        full_text = evt["result_text"]
                        content_blocks.append({"type": "text", "text": full_text})

                # Keep live snapshot in sync (fallback retry loop)
                if _gen_key_local:
                    deps.update_gen_snapshot(
                        _gen_key_local,
                        full_text=full_text,
                        content_blocks=content_blocks,
                        input_tokens=total_input_tokens,
                        output_tokens=total_output_tokens,
                    )

            if deps.active_claude_procs.get(conv_id) is proc:
                deps.active_claude_procs.pop(conv_id, None)

        # If CC produced no output at all, mark draft as error (don't delete)
        if not deps.cc_has_streamed_output(full_text, content_blocks):
            provider_name = (
                "Antigravity (agy)"
                if is_gemini
                else ("ChatGPT Codex" if is_codex else ("Umans" if use_umans else ("Llama Server" if use_llama else "Claude Code")))
            )
            error_msg = deps.cc_result_error_detail(result_info)
            if not error_msg:
                if rate_limit_data:
                    info = rate_limit_data.get("rate_limit_info", {})
                    limit_type = info.get("rateLimitType") or rate_limit_data.get("rateLimitType") or "rate cap"
                    resets_at = info.get("resetsAt") or rate_limit_data.get("resetsAt")
                    if resets_at:
                        try:
                            import time
                            reset_time_str = time.ctime(float(resets_at))
                            error_msg = f"{provider_name} rate limit reached ({limit_type} limit) — resets at {reset_time_str}"
                        except Exception:
                            error_msg = f"{provider_name} rate limit reached ({limit_type} limit)"
                    else:
                        error_msg = f"{provider_name} rate limit reached ({limit_type} limit)"
                else:
                    error_msg = f"{provider_name} exited with no response"

            if use_llama and not rate_limit_data:
                error_msg += f" — check that llama-server is running with '{cc_model}'"
            if use_umans and not rate_limit_data:
                error_msg += f" — check that UMANS_API_KEY is set"
            content = f"[Error: {error_msg}]"
            if rate_limit_data:
                content += deps.format_rate_limit_note(rate_limit_data)
            failed_session = result_info.get("session_id") or new_session_id or None
            model_attestation = deps.failed_session_attestation(
                model_attestation, result_info, failed_session, cc_session_mode, error_msg,
            )
            asyncio.current_task()._generation_terminal_override = "failed"
            await db.update_message_content(
                draft_msg_id, content=content, cc_session_id=failed_session,
                cc_session_mode=cc_session_mode, cc_model_used=cc_model,
                turn_lifecycle_state="failed", model_attestation=json.dumps(model_attestation),
                generation_metadata=_generation_metadata_json(proc, result_info),
            )
            await deps.ws_send(conv_id, {"type": "error", "error": error_msg})
            await deps.ws_send(
                conv_id,
                {"type": "stream_end", "message": await db.get_message(draft_msg_id)},
            )
            return

        # Partial output: agent died mid-turn (hook timeout, crash, etc.)
        # Save whatever text/tools streamed before death so the user isn't
        # left with a blank message — they can read what happened and retry.
        failed_turn = got_error or result_info.get("is_error") or not result_info or not full_text.strip()
        if failed_turn and deps.cc_has_streamed_output(full_text, content_blocks):
            full_text = deps.append_cc_interrupt_note(full_text, content_blocks, result_info)

        # CC streamed an error response (e.g. "You've hit your org's monthly
        # usage limit") as assistant text. Augment the saved draft so the user
        # knows the wording came from CC, not the API, and may be wrong about
        # the window. Prefer synthetic_error metadata (the 429 path); fall back
        # to rate_limit_event data (the proactive-warning path).
        if result_info.get("is_error") and full_text and "[Loom note:" not in full_text:
            note = ""
            if synthetic_error:
                note = deps.format_synthetic_error_note(synthetic_error)
            elif rate_limit_data:
                note = deps.format_rate_limit_note(rate_limit_data)
            if note:
                full_text = full_text.rstrip() + note
                if content_blocks and content_blocks[-1].get("type") == "text":
                    content_blocks[-1]["text"] = (
                        content_blocks[-1]["text"].rstrip() + note
                    )
                await db.update_message_content(
                    draft_msg_id,
                    content=full_text,
                    content_blocks=json.dumps(content_blocks),
                )

        # Extract cost info
        cost_usd = result_info.get("cost_usd", 0)
        output_tokens = total_output_tokens
        # Final context size at end of turn — see the streaming usage handler
        # above for why we don't sum input_tokens across API calls.
        input_tokens = total_input_tokens
        new_session_id = result_info.get("session_id", "") or new_session_id
        duration_ms = result_info.get("duration_ms", 0)
        if failed_turn:
            model_attestation = deps.failed_session_attestation(
                model_attestation, result_info, new_session_id, cc_session_mode,
                deps.cc_result_error_detail(result_info) or ("rate limit" if rate_limit_data else ""),
            )
            asyncio.current_task()._generation_terminal_override = "partial_failed"
            await db.update_message_content(draft_msg_id, turn_lifecycle_state="partial_failed")

        # Record what CC actually ran (from session_info), not just what we asked
        # for. If CC silently downgraded (usage cap, availability), surface it.
        resolved_model = actual_model or cc_model
        if use_llama:
            model_used_field = f"{cc_model}@llama-server"
        elif use_dream:
            model_used_field = f"{provider_model}@dream-shim"
        elif use_openrouter:
            model_used_field = f"openrouter:{provider_model}"
        else:
            model_used_field = resolved_model

        if is_gemini and actual_model:
            expected_model = gemini_client._loom_model_to_agy(cc_model, cc_effort)
            if expected_model.casefold() != actual_model.casefold():
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "error",
                        "provider": "antigravity",
                        "stage": "model_confirmation",
                        "requested_model": cc_model,
                        "expected_model": expected_model,
                        "actual_model": actual_model,
                        "error": (
                            f"Antigravity model mismatch: requested '{cc_model}' "
                            f"(launch id '{expected_model}'), but agy reported '{actual_model}'"
                        ),
                    },
                )

        fallback_note = deps.detect_model_fallback(cc_model, actual_model)
        if fallback_note:
            await deps.ws_send(
                conv_id,
                {
                    "type": "warning",
                    "text": f"{fallback_note} — this branch is now on {actual_model}. Further turns may auto-compact sooner.",
                    "requested_model": cc_model,
                    "actual_model": actual_model,
                },
            )

        # Finalize the draft message with full content
        _gen_ms = int((_time.time() - _gen_start_t) * 1000)
        turn_boundary = _extract_turn_boundary(proc, result_info)
        generation_meta_json = _generation_metadata_json(proc, result_info)
        await db.update_message_content(
            draft_msg_id,
            content=full_text,
            content_blocks=json.dumps(content_blocks),
            turn_cost_usd=cost_usd,
            turn_input_tokens=input_tokens,
            turn_output_tokens=output_tokens,
            cc_session_id=new_session_id or None,
            cc_session_mode=cc_session_mode,
            cc_model_used=model_used_field,
            turn_lifecycle_state="completed" if recovering_partial and not failed_turn else None,
            model_attestation=(
                json.dumps(model_attestation, separators=(",", ":"))
                if model_attestation else None
            ),
            generation_metadata=generation_meta_json,
            generation_ms=_gen_ms,
            time_to_first_token_ms=first_token_ms,
        )
        msg = await db.get_message(draft_msg_id)
        if not msg:
            print(
                f"[GEN] Draft {draft_msg_id} missing at finalize; "
                "creating recovery assistant message"
            )
            recovered = await db.add_message(
                conv_id,
                "assistant",
                full_text,
                parent_id=_describe_msg_id or parent_id,
                content_blocks=json.dumps(content_blocks),
                turn_cost_usd=cost_usd,
                turn_input_tokens=input_tokens,
                turn_output_tokens=output_tokens,
                cc_session_id=new_session_id or None,
            )
            draft_msg_id = recovered["id"]
            await db.update_message_content(
                draft_msg_id,
                cc_session_mode=cc_session_mode,
                cc_model_used=model_used_field,
                model_attestation=(
                    json.dumps(model_attestation, separators=(",", ":"))
                    if model_attestation else None
                ),
                generation_metadata=generation_meta_json,
                generation_ms=_gen_ms,
            )
            await db.set_active_branch(conv_id, draft_msg_id)
            msg = await db.get_message(draft_msg_id)

        if not failed_turn and isinstance(turn_boundary, dict) and turn_boundary.get("interrupted_background_work"):
            items = format_turn_boundary_items(turn_boundary.get("killed_tasks") or [])
            suffix = f": {items}" if items else ""
            await deps.ws_send(
                conv_id,
                {
                    "type": "warning",
                    "text": f"Turn ended with active background work that Loom terminated{suffix}",
                },
            )

        # Update conversation with session_id and cumulative cost
        old_cost = conv.get("total_cost_usd") or 0
        await db.update_conversation_fields(
            conv_id,
            claude_session_id=new_session_id,
            total_cost_usd=old_cost + cost_usd,
        )

        cost_info = {
            "cost_usd": cost_usd,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "duration_ms": duration_ms,
        }

        end_msg = {
            "type": "stream_end",
            "message": dict(msg),
            "cost": cost_info,
        }
        if failed_turn:
            await deps.ws_send(conv_id, {"type": "error", "error": deps.cc_result_error_detail(result_info) or "Provider exited before completing the turn", "turn_lifecycle_state": "partial_failed"})
        await deps.ws_send(conv_id, end_msg)
        # Notify all connected clients (cross-conversation bell)
        conv_title = conv.get("title", "Conversation")
        preview = (full_text or "").replace("#", "").replace("*", "").strip()[:120]
        await deps.ws_broadcast_all(
            {
                "type": "branch_landed",
                "conv_id": conv_id,
                "conv_title": conv_title,
                "message_id": draft_msg_id,
                "preview": preview,
            }
        )

    except asyncio.CancelledError:
        if deps.active_claude_procs.get(conv_id) is proc:
            deps.active_claude_procs.pop(conv_id, None)
        if proc:
            try:
                if is_gemini:
                    await gemini_client.cancel_gemini(proc)
                elif is_codex:
                    await codex_client.cancel_codex(proc)
                else:
                    await claude_client.cancel_claude(proc)
            except Exception:
                pass
        await deps.finalize_user_stopped_generation(
            conv_id,
            draft_msg_id,
            partial_text=full_text,
            content_blocks=content_blocks,
            session_id=new_session_id or resume_session_id or None,
            session_mode=cc_session_mode,
            model_used=(actual_model or cc_model) if (actual_model or cc_model) else None,
            model_attestation=model_attestation,
            generation_ms=int((_time.time() - _gen_start_t) * 1000),
            time_to_first_token_ms=first_token_ms,
        )
        raise
    except Exception as e:
        if deps.active_claude_procs.get(conv_id) is proc:
            deps.active_claude_procs.pop(conv_id, None)
        print(f"[GEN] Claude generation error conv={conv_id}: {e}")
        # Stop the owned provider before attempting any more persistence. A
        # failed draft save must not leave an autonomous CLI modifying files
        # after its consumer has returned and the browser shows a failed turn.
        if proc and getattr(proc, "returncode", None) is None:
            try:
                cancel = (gemini_client.cancel_gemini if is_gemini else
                          codex_client.cancel_codex if is_codex else claude_client.cancel_claude)
                await cancel(proc)
            except Exception as teardown_error:
                print(f"[GEN] Provider cleanup failed conv={conv_id}: {teardown_error}")
        import traceback

        traceback.print_exc()
        if draft_msg_id:
            lifecycle = "partial_failed" if deps.cc_has_streamed_output(full_text, content_blocks) else "failed"
            asyncio.current_task()._generation_terminal_override = lifecycle
            await db.update_message_content(draft_msg_id, turn_lifecycle_state=lifecycle)
        # Save accumulated work to draft so it's not lost
        if draft_msg_id and (full_text or content_blocks):
            await db.update_message_content(
                draft_msg_id,
                content=full_text or "[Generation interrupted]",
                content_blocks=json.dumps(content_blocks) if content_blocks else None,
                cc_session_id=new_session_id or resume_session_id or None,
                cc_session_mode=cc_session_mode,
                cc_model_used=(actual_model or cc_model) if (actual_model or cc_model) else None,
                model_attestation=(
                    json.dumps(model_attestation, separators=(",", ":"))
                    if model_attestation else None
                ),
                generation_ms=int((_time.time() - _gen_start_t) * 1000),
                time_to_first_token_ms=first_token_ms,
            )
            print(f"[GEN] Saved partial draft {draft_msg_id} on error")
        elif draft_msg_id:
            await db.update_message_content(
                draft_msg_id,
                content=f"[Error: {deps.turn_error_text(e)}]",
                cc_session_id=new_session_id or resume_session_id or None,
                cc_session_mode=cc_session_mode,
                cc_model_used=(actual_model or cc_model) if (actual_model or cc_model) else None,
                model_attestation=(
                    json.dumps(model_attestation, separators=(",", ":"))
                    if model_attestation else None
                ),
                generation_ms=int((_time.time() - _gen_start_t) * 1000),
                time_to_first_token_ms=first_token_ms,
            )
        await deps.ws_send(conv_id, {"type": "error", "error": deps.turn_error_text(e)})
    finally:
        _gen_key = getattr(asyncio.current_task(), "_gen_key", None)
        if _gen_key:
            deps.active_generations.pop(_gen_key, None)
            deps.generation_snapshots.pop(_gen_key, None)
            deps.auto_approve_permissions.pop((conv_id, f"gen:{_gen_key[2]}"), None)
        await deps.send_generation_idle_if_quiescent(conv_id)
        # Drop tracking only after owned processes acknowledge exit. A terminal
        # result by itself is not proof that there is nothing left to reap.
        try:
            if 'draft_msg_id' in locals() and draft_msg_id and deps.generation_providers_exited():
                await db.unregister_active_generation(draft_msg_id)
        except Exception:
            pass
        # Clean up only this generation's pending permissions. A sibling agent
        # in the same conversation may still be waiting for its own decision.
        finished_scope = f"gen:{_gen_key[2]}" if _gen_key else "manual"
        await deps.resolve_pending_permissions_for_scope(
            conv_id,
            finished_scope,
            message=(
                "Loom permission request was cancelled because the owning "
                "Claude-compatible agent turn ended before a user decision."
            ),
        )


