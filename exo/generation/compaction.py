"""Compaction and fresh-context handoff helpers for agent generations.

Owns the Claude `/compact` handoff that precedes a switch to a non-1M target,
the background patch that stores the compact summary on its marker, the manual
checkpoint command, and the fresh-context preparation used whenever a turn
cannot resume a native session.

Server-owned state (websocket fan-out, the background task registry, the live
generation snapshots and the history prompt renderer) arrives as keyword-only
arguments, so this module never imports `server`. Database and provider
adapters default to their `exo.*` modules.
"""

import asyncio
import os
from typing import Any, Callable

from fastapi import WebSocket, WebSocketDisconnect

from exo.context.provider_contract import ResumeDecision, select_resume_session
from exo.core import database as _default_db
from exo.core import model_context
from exo.generation import compaction_markers
from exo.providers import claude_client as _default_claude_client
from exo.providers import goose_client as _default_goose_client


def _or_default(value, default):
    return default if value is None else value


async def _handoff_payload_budget(
    branch,
    model,
    harness,
    *,
    backend=None,
    build_history_prompt_fn: Callable[..., str],
    parse_image_paths_fn: Callable[[Any], list[str]],
):
    # An early compaction decision; adapters recheck their final rendered
    # payload after wrappers/attachments. Never call this for native resumes.
    from exo.context.replay_budget import assess_payload
    from exo.workspace.loom_agent_prompt import load_loom_agent_prompt
    budget = await assess_payload(
        build_history_prompt_fn(branch, None), model=model, harness=harness,
        instructions=load_loom_agent_prompt(), backend=backend,
        image_count=sum(len(parse_image_paths_fn(m.get("image_path"))) for m in branch if m.get("image_path")),
    )
    # A guessed remote limit must not trigger lossy source compaction. Codex
    # can expose a larger configured window when its app-server initializes;
    # the adapter's final admission check remains authoritative for this run.
    return None if budget.context_source.startswith("conservative") else budget


async def _patch_marker_with_summary(
    conv_id: int,
    marker_id: int,
    new_session: str,
    *,
    ws_send_fn: Callable[..., Any],
    db=None,
    claude_client=None,
):
    """Background task: once CC has flushed the post-compact transcript,
    read the summary out of the JSONL and UPDATE the marker row content.
    Emits `compact_summary_ready` so the UI can swap in the narrative text."""
    db = _or_default(db, _default_db)
    claude_client = _or_default(claude_client, _default_claude_client)
    try:
        summary = await claude_client.read_compact_summary(new_session)
        if not summary:
            return
        _dbh = await db.get_db()
        # Prepend the existing header so we keep the token count line.
        row = await _dbh.execute_fetchall(
            "SELECT content FROM messages WHERE id = ?", (marker_id,)
        )
        header = ""
        if row:
            header = (dict(row[0]).get("content") or "").split("\n", 1)[0]
        new_content = (header + "\n\n---\nPreviously:\n" + summary).strip()
        await _dbh.execute(
            "UPDATE messages SET content = ? WHERE id = ?",
            (new_content, marker_id),
        )
        await _dbh.commit()
        # The summary itself is durable message content. Never broadcast it to
        # every window in the conversation; send metadata only so a window
        # already rendering this marker can refetch its exact cursor branch.
        await ws_send_fn(
            conv_id,
            {"type": "branch_content_changed", "message_id": marker_id},
        )
    except Exception as e:
        print(f"[Handoff] Failed to patch marker {marker_id} with summary: {e}")


def _compactable_anthropic_source(
    branch: list[dict],
) -> tuple[ResumeDecision, dict | None]:
    """Return the nearest assistant only when it is a resumable Claude turn.

    Automatic handoff compaction is a Claude-native operation. In particular,
    a long Codex or Goose branch can continue in its own native session without
    replaying Loom history, so its cumulative branch size is irrelevant here.
    """
    decision = select_resume_session(branch, "claude")
    source_message = next(
        (msg for msg in branch if msg.get("id") == decision.message_id),
        None,
    )
    source_model = (source_message or {}).get("cc_model_used") or ""
    if not decision.can_resume or not model_context.is_anthropic(source_model):
        return decision, None
    return decision, source_message


async def _run_compact_handoff(
    conv_id: int,
    conv: dict,
    parent_leaf_id: int,
    target_model: str,
    cc_effort: str,
    project_dir: str,
    *,
    ws_send_fn: Callable[..., Any],
    application_tasks,
    db=None,
    claude_client=None,
) -> tuple[int | None, str | None, int | None]:
    """Execute a compact-and-handoff before switching to a non-1M target.

    Runs CC `/compact` on the most recent 1M-capable session, forks a new
    branch rooted at a compact marker under `parent_leaf_id`, and returns
    `(marker_id, new_session_id, new_parent_id)`. `new_parent_id` is the
    msg id the caller should use as `parent_id` for the pending generation —
    either the marker itself, or (when `parent_leaf_id` was a user message we
    re-parented under the marker) the unchanged user message id.
    Returns (None, None, None) on failure.
    """
    db = _or_default(db, _default_db)
    claude_client = _or_default(claude_client, _default_claude_client)
    # Compact only the nearest assistant boundary. Searching farther back for
    # an older Claude session after another harness has spoken would create a
    # summary that silently omits the intervening turn.
    branch = await db.get_branch_to_root(parent_leaf_id)
    resume_decision, source_message = _compactable_anthropic_source(branch)
    prev_model = (source_message or {}).get("cc_model_used") or ""
    if source_message is None:
        await ws_send_fn(
            conv_id,
            {
                "type": "status",
                "text": (
                    "Handoff skipped — nearest assistant boundary is not a "
                    f"compactable Anthropic session ({resume_decision.reason})"
                ),
            },
        )
        return None, None, None
    session_id = resume_decision.session_id
    compact_model = prev_model

    await ws_send_fn(
        conv_id,
        {"type": "status", "text": f"Compacting for handoff to {target_model}..."},
    )

    server_port = int(os.environ.get("LOOM_PORT", 3000))
    try:
        proc, event_stream = await claude_client.run_claude(
            prompt="/compact",
            cwd=project_dir,
            conv_id=conv_id,
            server_port=server_port,
            model=compact_model,
            requested_model=compact_model,
            effort=cc_effort,
            resume_session_id=session_id,
            fork_session=False,
            use_llama=False,
        )
    except Exception as e:
        await ws_send_fn(conv_id, {"type": "status", "text": f"Handoff launch failed: {e}"})
        return None, None, None

    # If the caller's parent is a user message (the turn we're about to
    # generate for), we re-parent it UNDER the marker so the replay-history
    # path keeps that user message visible after truncating at the marker.
    parent_row = None
    _dbh = await db.get_db()
    _prows = await _dbh.execute_fetchall(
        "SELECT id, role, parent_id FROM messages WHERE id = ?", (parent_leaf_id,)
    )
    if _prows:
        parent_row = dict(_prows[0])
    reparent_user = bool(parent_row and parent_row.get("role") == "user")
    marker_parent = parent_row.get("parent_id") if reparent_user else parent_leaf_id

    marker_id = None
    new_session = None
    pre_tokens = None
    async for evt in event_stream:
        etype = evt.get("type", "")
        if etype == "compact_boundary":
            pre_tokens = evt.get("pre_tokens")
            detail = f"{pre_tokens:,} tokens" if pre_tokens else ""
            content = compaction_markers.marker_text("claude", detail=detail)
            new_session = evt.get("session_id", "") or ""
            if new_session:
                await db.update_conversation_fields(
                    conv_id, claude_session_id=new_session
                )
            if reparent_user:
                marker = await db.add_compaction_marker(conv_id, parent_leaf_id, content, new_session or None)
            else:
                marker = await db.add_message(
                    conv_id, "system", content, parent_id=marker_parent,
                    is_active=True, cc_session_id=new_session or None,
                )
            marker_id = marker["id"]
            if reparent_user:
                await db.set_active_branch(conv_id, parent_leaf_id)
            else:
                await db.set_active_branch(conv_id, marker_id)
                marker_parent = marker_id
            await ws_send_fn(
                conv_id,
                {
                    "type": "compact_boundary",
                    "trigger": "handoff",
                    "pre_tokens": pre_tokens,
                    "marker_id": marker_id,
                    "parent_id": marker["parent_id"],
                    "draft_msg_id": parent_leaf_id if reparent_user else None,
                    "text": content,
                    "target_model": target_model,
                },
            )
        elif etype == "result":
            rs = evt.get("session_id", "")
            if rs and not new_session:
                new_session = rs
                await db.update_conversation_fields(
                    conv_id, claude_session_id=rs
                )

    if marker_id and new_session:
        application_tasks.spawn(
            _patch_marker_with_summary(
                conv_id, marker_id, new_session,
                ws_send_fn=ws_send_fn, db=db, claude_client=claude_client,
            ),
            f"compact marker summary {marker_id}",
        )
        await ws_send_fn(
            conv_id,
            {"type": "status", "text": f"Handoff complete — continuing on {target_model}"},
        )
    elif not marker_id:
        await ws_send_fn(
            conv_id,
            {"type": "status", "text": "Handoff did not produce a compact marker — continuing anyway"},
        )
    new_parent_id = parent_leaf_id if reparent_user else marker_id
    return marker_id, new_session, new_parent_id


async def _handle_compact(
    websocket: WebSocket,
    conv_id: int,
    data: dict,
    *,
    ws_send_fn: Callable[..., Any],
    ws_reply_fn: Callable[..., Any],
    workspace_modes,
    db=None,
):
    """Create a shared checkpoint, without mutating a native session or cursor.

    Called through generation admission so shutdown/cancel/serial ownership are
    identical to other agent work. Publication rechecks the requesting cursor.
    """
    db = _or_default(db, _default_db)
    parent_id = data.get("parent_id")
    thread_id = str(data.get("loom_thread_id") or "")
    envelope = {"parent_id": parent_id, "loom_thread_id": thread_id, "checkpoint_only": True}
    success = False

    async def reply(event):
        if websocket is not None:
            try:
                await ws_reply_fn(websocket, conv_id, {**event, **envelope})
                return
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass  # A browser disconnect cannot abort durable preparation.
        await ws_send_fn(conv_id, {**event, **envelope})

    try:
        conv = await db.get_conversation(conv_id)
        if not conv or conv.get("mode") not in workspace_modes:
            raise ValueError("Manual checkpoints require an agent conversation; Weave is unchanged")
        if conv.get("nrol_operator") or conv.get("backstage_parent_id"):
            raise ValueError("Specialized operator compaction is not part of this checkpoint operation")
        client_id = str(data.get("client_instance_id") or "")
        cursor = await db.get_client_loom_cursor(conv_id, client_id) if client_id else None
        parent = await db.get_message(parent_id) if parent_id is not None else None
        if not parent or parent.get("conversation_id") != conv_id:
            raise ValueError("The compaction parent is not in this conversation")
        if not cursor or not (
            cursor["thread_id"] == thread_id == parent.get("loom_thread_id")
            and cursor["leaf_message_id"] == parent_id
            and cursor["revision"] == data.get("cursor_revision")
        ):
            raise ValueError("This tab moved before compaction started; retry from the selected branch")
        # Never summarize a currently streaming/unfinished draft. A parallel
        # branch may proceed independently because activation changes no source.
        if parent.get("role") == "assistant" and (
            not str(parent.get("content") or "").strip()
            or parent.get("turn_lifecycle_state") in {"running", "preparing", "streaming"}
        ):
            raise ValueError("Wait for or interrupt the selected turn before compacting")
        from exo.context.context_runtime import manual_checkpoint

        async def status(text):
            await reply({"type": "status", "text": text})

        branch = await db.get_branch_to_root(parent_id)
        branch_ids = {message["id"] for message in branch}
        if any(row.get("draft_msg_id") in branch_ids for row in await db.list_active_generations()):
            raise ValueError("The selected branch still has an active provider; interrupt or wait before compacting")
        await status("Preparing a shared branch checkpoint...")
        checkpoint = await manual_checkpoint(branch, cursor, status=status, focus=data.get("focus") or "")
        success = True
        await status(f"Checkpoint saved for {len(checkpoint.covered_ids)} messages; next turn will use it")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        asyncio.current_task()._generation_terminal_override = "error"
        # Network exceptions may contain URLs or payload details. Keep those out
        # of browser/log output; known validation errors are deliberately safe.
        detail = str(exc) if isinstance(exc, ValueError) else (
            "Configured local checkpoint backend unavailable or failed; history and native sessions are unchanged"
        )
        await reply({"type": "error", "error": detail})
    finally:
        await reply({"type": "compact_done", "success": success})


async def _prepare_agent_handoff(
    branch,
    conv,
    model,
    harness,
    *,
    project_dir=None,
    reason="handoff",
    frozen_tail=False,
    ws_send_fn: Callable[..., Any],
    update_gen_snapshot_fn: Callable[..., Any],
    build_history_prompt_fn: Callable[..., str],
    goose_client=None,
):
    """Single fresh-context path for all ordinary agent harnesses.

    Specialized operators retain their explicit context/lockdown contract.
    Normal native resumes do not call this function.
    """
    goose_client = _or_default(goose_client, _default_goose_client)
    if conv.get("nrol_operator") or conv.get("backstage_parent_id"):
        return build_history_prompt_fn(branch, project_dir) or "(continue)"
    from exo.context.context_runtime import prepare_branch
    backend = None
    if harness == "goose":
        backend = goose_client.split_goose_model(model)[0]
    elif conv.get("_use_llama") or str(model).endswith(".gguf"):
        backend = "llama"
    elif harness == "openrouter-claude":
        backend = "openrouter"
    elif harness == "dream-claude":
        backend = "dream"

    async def status(text):
        task = asyncio.current_task()
        gen_key = getattr(task, "_gen_key", None)
        if gen_key:
            update_gen_snapshot_fn(gen_key, phase="context_preparation", status_text=text)
        await ws_send_fn(conv["id"], {"type": "generation_preparing", "text": text,
            "phase": "context_preparation",
            "parent_id": gen_key[1] if gen_key else None})

    workspace = str(project_dir or conv.get("project_dir") or ".")
    return await prepare_branch(branch, model=model, harness=harness, backend=backend,
                                reason=reason, status=status, frozen_tail=frozen_tail,
                                workspace=workspace)
