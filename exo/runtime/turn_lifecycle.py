"""Turn lifecycle: lane occupancy, stop/cancel/interrupt, queue targets and drafts.

Extracted from ``server.py``. These routines decide whether a conversation's
serial provider lane is still owned, how a Stop request maps onto live tasks,
how a continuation resolves its queue target, and how a provider draft is
created under its generation lease.

Main still owns the process-wide registries (``active_generations``,
``generation_snapshots``), the live socket layer and the permission bridge.
They arrive as keyword-only parameters on each call, with the same call
shapes the original helpers used. When a collaborator is omitted, socket
delivery is a no-op and in-memory registries are treated as empty, so the
durable database (lease and run rows) is the only evidence consulted. Callers
that need live behavior must inject it.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import nullcontext
from functools import partial

from fastapi import HTTPException

from exo.core import database as default_db
from exo.runtime.child_launch import _AGENT_WORKSPACE_MODES, _truthy_setting
from exo.runtime.event_router import canonical_run_id, LoomEventEnvelope
from exo.runtime.generation_dispatch import GenerationLaneOccupied
from exo.runtime.generation_timing import GenerationTiming, mark_current
from exo.runtime.process_reconcile import _pid_alive


def _noop(*_args, **_kwargs) -> None:
    """Default for a synchronous collaborator that is not injected."""
    return None


async def _async_noop(*_args, **_kwargs) -> None:
    """Default for an asynchronous collaborator that is not injected."""
    return None


def _no_active_snapshots(conv_id: int) -> list[dict]:
    """Default when no in-memory snapshot registry is injected."""
    return []


def _has_active_generation_for_conv(conv_id: int, *, active_generations: dict) -> bool:
    return any(
        k[0] == conv_id and not task.done()
        for k, task in active_generations.items()
    )


async def _provider_lane_occupied(
    conv_id: int,
    *,
    db=default_db,
    active_generations: dict,
    pid_alive_fn=_pid_alive,
) -> bool:
    """Return whether SQLite still owns the serial provider lane.

    Task and PID state remain defensive evidence for legacy/in-flight rows,
    but neither can grant admission. New runs acquire the database lease
    atomically before an asyncio task or provider process exists.
    """
    try:
        if await db.get_live_generation_lease(conv_id):
            return True
    except Exception as exc:
        print(f"[GEN] Could not verify generation lease for conv={conv_id}: {exc!r}")
        return True
    if _has_active_generation_for_conv(conv_id, active_generations=active_generations):
        return True
    try:
        rows = await db.list_active_generations()
    except Exception as exc:
        print(f"[GEN] Could not verify provider lane for conv={conv_id}: {exc!r}")
        return True
    return any(
        int(row.get("conv_id")) == int(conv_id)
        and bool(row.get("pid"))
        and pid_alive_fn(int(row["pid"]))
        for row in rows
    )


async def _single_lane_queue_barrier_draft_id(
    conv_id: int,
    *,
    db=default_db,
    active_generations: dict,
    generation_snapshots: dict,
    pid_alive_fn=_pid_alive,
) -> int | None:
    """Return the one durable draft currently occupying a serial lane.

    This is execution ordering only; it must never become the new message's
    topology parent unless the send is an actual continuation of that draft.
    A missing or ambiguous draft fails closed so Loom never guesses which run
    a queued launch should follow.
    """
    draft_ids: set[int] = set()
    try:
        lease = await db.get_live_generation_lease(conv_id)
    except Exception as exc:
        print(f"[GEN] Could not resolve generation lease for conv={conv_id}: {exc!r}")
        return None
    if lease and lease.get("draft_msg_id") is not None:
        draft_ids.add(int(lease["draft_msg_id"]))
    for key, task in active_generations.items():
        if key[0] != int(conv_id) or task.done():
            continue
        snapshot = generation_snapshots.get(key) or {}
        draft_id = snapshot.get("draft_msg_id")
        if draft_id is not None:
            draft_ids.add(int(draft_id))
    try:
        rows = await db.list_active_generations()
    except Exception as exc:
        print(f"[GEN] Could not resolve queue barrier for conv={conv_id}: {exc!r}")
        return None
    for row in rows:
        if int(row.get("conv_id")) != int(conv_id):
            continue
        pid = row.get("pid")
        if pid and pid_alive_fn(int(pid)):
            draft_ids.add(int(row["draft_msg_id"]))
    if len(draft_ids) != 1:
        return None
    return next(iter(draft_ids))


async def _pause_serial_queue_for_cancel(
    conv_id: int,
    *,
    draft_msg_id: int | None = None,
    db=default_db,
    truthy_setting_fn=_truthy_setting,
    ws_send_fn=None,
) -> int:
    """Make cancel/kill a durable stop boundary before touching the task."""
    ws_send = ws_send_fn or _async_noop
    lease = await db.get_live_generation_lease(conv_id)
    if (
        lease
        and lease.get("draft_msg_id") is not None
        and draft_msg_id is not None
        and int(lease["draft_msg_id"]) != int(draft_msg_id)
    ):
        # A stale admin row must not pause or release a newer exact run.
        return 0
    if lease:
        await db.mark_generation_lease_cancelling(lease["lease_id"])
    conv = await db.get_conversation(conv_id)
    parallel_enabled = bool(
        conv and truthy_setting_fn(conv.get("parallel_agents_enabled"))
    )
    # A serial cancellation pauses the whole lane. In an explicitly parallel
    # conversation, only continuations dependent on this exact draft pause.
    paused = await db.pause_queued_generations(
        conv_id,
        wait_for_draft_id=(draft_msg_id if parallel_enabled else None),
    )
    if paused:
        await ws_send(
            conv_id,
            {
                "type": "queue_changed",
                "queued": True,
                "status": "paused",
                "wait_for_draft_id": draft_msg_id,
            },
        )
    return paused


def _active_generation_keys_for_cancel(
    conv_id: int,
    gen_id: int | str | None = None,
    draft_msg_id: int | str | None = None,
    *,
    active_generations: dict,
    generation_snapshots: dict,
) -> list[tuple[int, int | None, int]]:
    """Resolve a cancel request to one generation, or all for legacy clients."""
    selected = []
    gen_text = str(gen_id) if gen_id is not None else None
    draft_text = str(draft_msg_id) if draft_msg_id is not None else None
    scoped = gen_text is not None or draft_text is not None
    for key, task in active_generations.items():
        if key[0] != conv_id or task.done():
            continue
        snapshot = generation_snapshots.get(key) or {}
        if gen_text is not None and str(key[2]) != gen_text:
            continue
        if draft_text is not None and str(snapshot.get("draft_msg_id")) != draft_text:
            continue
        selected.append(key)
    if scoped:
        return selected
    return [
        key for key, task in active_generations.items()
        if key[0] == conv_id and not task.done()
    ]


def _generation_stop_disposition(task: asyncio.Task | None = None) -> str:
    """Return the user-requested stop meaning for the current generation."""
    task = task or asyncio.current_task()
    disposition = getattr(task, "_stop_disposition", "cancel") if task else "cancel"
    return "interrupt" if disposition == "interrupt" else "cancel"


def _request_generation_stop(task: asyncio.Task, disposition: str) -> None:
    """Annotate the exact task before injecting CancelledError into it."""
    task._stop_disposition = (
        "interrupt" if disposition == "interrupt" else "cancel"
    )
    task.cancel()


async def _stop_active_generations(
    conv_id: int,
    action: str,
    *,
    gen_id: int | str | None = None,
    draft_msg_id: int | str | None = None,
    active_generations: dict,
    generation_snapshots: dict,
    active_generation_keys_for_cancel_fn=None,
    pause_serial_queue_for_cancel_fn=None,
    request_generation_stop_fn=_request_generation_stop,
    resolve_pending_permissions_for_scope_fn=None,
    ws_send_fn=None,
) -> dict:
    """Stop the selected generation(s) and report whether teardown finished.

    Shared by the WebSocket cancel/interrupt action and the HTTP fallback used
    while a mobile socket is down. Stopping an inactive run is not an error:
    ``not_active`` lets a retried or late Stop settle without touching a newer
    run. ``stopping`` means provider teardown has not confirmed exit yet and
    the lane stays registered.
    """
    ws_send = ws_send_fn or _async_noop
    if active_generation_keys_for_cancel_fn is None:
        active_generation_keys_for_cancel_fn = partial(
            _active_generation_keys_for_cancel,
            active_generations=active_generations,
            generation_snapshots=generation_snapshots,
        )
    if pause_serial_queue_for_cancel_fn is None:
        pause_serial_queue_for_cancel_fn = partial(
            _pause_serial_queue_for_cancel,
            ws_send_fn=ws_send_fn,
        )
    resolve_permissions = resolve_pending_permissions_for_scope_fn or _async_noop
    # New clients identify the visible generation. Legacy clients
    # omit both selectors and retain the old cancel-all behavior.
    cancelled_keys = active_generation_keys_for_cancel_fn(
        conv_id, gen_id=gen_id, draft_msg_id=draft_msg_id,
    )
    if not cancelled_keys:
        return {"status": "not_active", "gen_ids": []}
    cancelled_snapshots = {
        key: dict(generation_snapshots.get(key) or {})
        for key in cancelled_keys
    }
    selected_draft_id = draft_msg_id
    if selected_draft_id is None and len(cancelled_keys) == 1:
        selected_draft_id = (
            cancelled_snapshots.get(cancelled_keys[0]) or {}
        ).get("draft_msg_id")
    await pause_serial_queue_for_cancel_fn(
        conv_id,
        draft_msg_id=(
            int(selected_draft_id)
            if selected_draft_id is not None else None
        ),
    )
    cancelled_tasks = []
    cancelled_task_by_key = {}
    for key in cancelled_keys:
        task = active_generations.get(key)
        if task:
            # A retry or second tab must join teardown already underway. A
            # second CancelledError could land inside provider-exit or draft
            # finalization, and must not rewrite cancel vs interrupt.
            if getattr(task, "_stop_disposition", None) is None:
                request_generation_stop_fn(task, action)
            cancelled_tasks.append(task)
            cancelled_task_by_key[key] = task
    # Wake exact pending approvals as lifecycle cancellations.
    # A generation stop is not a user denial of each tool request.
    for key in cancelled_keys:
        await resolve_permissions(
            conv_id,
            f"gen:{key[2]}",
            message=(
                "Loom permission request was cancelled because the owning "
                f"agent turn was {action}ed before a user decision."
            ),
        )
    # Keep this lane registered until provider teardown actually finishes.
    # Provider handlers remove their own snapshots only after exit.
    if cancelled_tasks:
        try:
            done, _pending = await asyncio.wait(
                cancelled_tasks,
                timeout=8.0,
            )
            if done:
                await asyncio.gather(*done, return_exceptions=True)
        except asyncio.TimeoutError:
            pass  # still registered; queue remains blocked
    # Send one scoped event per stopped generation. The task's
    # own CancelledError handler may also emit this; the client
    # filters/idempotently clears only the stream it owns.
    for key in cancelled_keys:
        task = active_generations.get(key) or cancelled_task_by_key.get(key)
        if task is not None and not task.done():
            continue
        if task is not None and getattr(task, "_stop_event_sent", False):
            continue
        snapshot = cancelled_snapshots.get(key) or {}
        event_type = (
            "interrupted" if action == "interrupt" else "cancelled"
        )
        await ws_send(
            conv_id,
            {
                "type": event_type,
                "disposition": action,
                "gen_id": key[2],
                "parent_id": snapshot.get("parent_id", key[1]),
                "draft_msg_id": snapshot.get("draft_msg_id"),
                "client_instance_id": snapshot.get("client_instance_id"),
            },
        )
    pending = [
        key for key in cancelled_keys
        if (active_generations.get(key) is not None
            and not active_generations[key].done())
    ]
    return {
        "status": "stopping" if pending else "stopped",
        "gen_ids": [key[2] for key in cancelled_keys],
    }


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
    db=default_db,
    generation_stop_disposition_fn=_generation_stop_disposition,
    ws_send_fn=None,
) -> dict | None:
    """Persist the invariant difference between Cancel and Interrupt.

    Cancel retains the topology node but destroys partial provider context.
    Interrupt retains partial text/tools and native-session ownership so a
    later message can continue deliberately from that stopped turn.
    """
    ws_send = ws_send_fn or _async_noop
    if not draft_msg_id:
        return None
    disposition = generation_stop_disposition_fn()
    if disposition == "interrupt":
        text = partial_text if str(partial_text or "").strip() else "[Turn interrupted before response]"
        serialized_blocks = None
        if content_blocks:
            serialized_blocks = (
                content_blocks
                if isinstance(content_blocks, str)
                else json.dumps(content_blocks)
            )
        serialized_attestation = None
        if model_attestation:
            serialized_attestation = (
                model_attestation
                if isinstance(model_attestation, str)
                else json.dumps(model_attestation, separators=(",", ":"))
            )
        await db.update_message_content(
            draft_msg_id,
            content=text,
            content_blocks=serialized_blocks,
            cc_session_id=session_id,
            cc_session_mode=session_mode,
            cc_model_used=model_used,
            model_attestation=serialized_attestation,
            generation_ms=generation_ms,
            time_to_first_token_ms=time_to_first_token_ms,
            turn_lifecycle_state="interrupted",
        )
    else:
        await db.discard_message_partial_context(
            draft_msg_id,
            generation_ms=generation_ms,
            time_to_first_token_ms=time_to_first_token_ms,
        )
    message = await db.get_message(draft_msg_id)
    event_type = "interrupted" if disposition == "interrupt" else "cancelled"
    await ws_send(
        conv_id,
        {
            "type": event_type,
            "disposition": disposition,
            "message": dict(message) if message else None,
            "draft_msg_id": draft_msg_id,
        },
    )
    task = asyncio.current_task()
    if task is not None:
        task._stop_event_sent = True
    return message


async def _send_generation_idle_if_quiescent(
    conv_id: int,
    *,
    provider_lane_occupied_fn=None,
    ws_send_fn=None,
):
    ws_send = ws_send_fn or _async_noop
    if provider_lane_occupied_fn is None:
        provider_lane_occupied_fn = partial(
            _provider_lane_occupied,
            active_generations={},
        )
    if not await provider_lane_occupied_fn(conv_id):
        await ws_send(conv_id, {"type": "generation_idle"})


async def _probe_followed_generation(
    websocket,
    conv_id: int,
    data: dict,
    *,
    db=default_db,
    active_generations: dict,
    generation_snapshots: dict,
    event_router=None,
    event_sequencer=None,
    websocket_can_subscribe_run_fn=None,
    send_active_gen_state_fn=None,
):
    """Recover a missed terminal event for exactly one page's followed draft.

    A healthy heartbeat does not prove that stream_end arrived. Do not infer
    completion from silence, a sibling run, or an empty in-memory registry.
    Only a persisted terminal row may replace the followed stream.
    """
    run_id = canonical_run_id(data.get("run_id"))
    try:
        draft_id = int(data.get("draft_msg_id"))
        gen_id = int(run_id[4:]) if run_id and run_id.startswith("gen:") else None
    except (ValueError, TypeError):
        return
    if gen_id is None:
        return
    for key, task in list(active_generations.items()):
        snap = generation_snapshots.get(key) or {}
        active_draft_id = snap.get("draft_msg_id") or getattr(task, "_draft_msg_id", None)
        if key[0] != conv_id or str(active_draft_id) != str(draft_id) or task.done():
            continue
        # Generation counters may be reused after a host restart. The durable
        # draft ID must agree as well; never attach a different run.
        # Without an injected router or authorizer, no subscription is granted.
        if (run_id == f"gen:{key[2]}" and event_router is not None
                and run_id not in event_router.subscriptions(websocket)):
            if (websocket_can_subscribe_run_fn is not None
                    and await websocket_can_subscribe_run_fn(websocket, conv_id, run_id)):
                event_router.subscribe(websocket, run_id)
                if send_active_gen_state_fn is not None:
                    await send_active_gen_state_fn(websocket, conv_id)
        return
    message = await db.get_message(draft_id)
    if not message or message.get("conversation_id") != conv_id or message.get("role") != "assistant":
        return
    lifecycle = message.get("turn_lifecycle_state")
    if lifecycle not in {"completed", "cancelled", "interrupted", "failed", "partial_failed"}:
        # Legacy completed rows do not have an explicit lifecycle stamp.
        if message.get("generation_ms") is None:
            return
    cursor = await db.get_client_loom_cursor(conv_id, getattr(websocket, "_client_instance_id", ""))
    if not cursor:
        return
    # A queued continuation may be the cursor leaf; its followed draft is an
    # ancestor. Read-only ancestry validation never advances that cursor.
    ancestor_ids = await db.get_message_ancestor_ids(conv_id, cursor["leaf_message_id"]) if cursor.get("leaf_message_id") else set()
    if draft_id not in ancestor_ids:
        return
    if event_sequencer is None:
        # The replayed terminal must carry a run sequence; without one, send nothing.
        return
    event = LoomEventEnvelope.from_payload(
        {"type": "generation_terminal", "message": dict(message), "gen_id": gen_id},
        conversation_id=conv_id, run_id=run_id, draft_id=draft_id,
        parent_id=message.get("parent_id"), loom_thread_id=cursor.get("thread_id"),
        scope="run", sequence=event_sequencer.next(run_id, conv_id),
    )
    await websocket.send_json(event.as_dict())


def _new_generation_timing(conv_id, parent_id, generation_id, thread_id):
    # No paths, prompts, models, exception text or tool payloads enter this sink.
    try:
        return GenerationTiming({
            "instance_id": os.environ.get("LOOM_INSTANCE_ID") or "port:" + os.environ.get("LOOM_PORT", "3000"),
            "conversation_id": conv_id, "parent_id": parent_id,
            "run_id": f"gen:{generation_id}", "loom_thread_id": thread_id,
        }, sink=lambda record: print("[GENERATION-TIMING] " + json.dumps(record), flush=True))
    except (ValueError, TypeError):
        # An unsupported diagnostic identifier must never block admission.
        return None


def _mark_generation_timing(stage, *, task=None):
    if task is None:
        # In-run marks use the run's binding, which helper tasks inherit.
        mark_current(stage)
        return
    # Teardown callbacks run outside the run's context and name it explicitly.
    timing = getattr(task, "_generation_timing", None)
    if timing is not None:
        timing.mark(stage)


async def _generation_timed_await(stage, operation):
    timing = getattr(asyncio.current_task(), "_generation_timing", None)
    with timing.span(stage) if timing is not None else nullcontext():
        return await operation


async def _record_first_response(
    conv_id,
    draft_id,
    gen_key,
    started_at,
    first_ms,
    *,
    db=default_db,
    mark_generation_timing_fn=_mark_generation_timing,
    update_gen_snapshot_fn=None,
    ws_send_fn=None,
):
    """Persist first observable provider output, including local reasoning."""
    if first_ms is not None:
        return first_ms
    ws_send = ws_send_fn or _async_noop
    update_gen_snapshot = update_gen_snapshot_fn or _noop
    mark_generation_timing_fn("first_provider_event")
    first_ms = max(0, int((time.time() - started_at) * 1000))
    await db.update_message_content(draft_id, time_to_first_token_ms=first_ms)
    if gen_key:
        update_gen_snapshot(gen_key, time_to_first_token_ms=first_ms)
    await ws_send(conv_id, {"type": "first_token", "elapsed_ms": first_ms})
    return first_ms


def _active_generation_snapshots_for_conv(
    conv_id: int,
    *,
    active_generations: dict,
    generation_snapshots: dict,
) -> list[dict]:
    snapshots = []
    for key, task in active_generations.items():
        if key[0] != conv_id or task.done():
            continue
        snapshot = dict(generation_snapshots.get(key) or {})
        snapshot.setdefault("parent_id", key[1])
        snapshot.setdefault("gen_id", key[2])
        snapshots.append(snapshot)
    return snapshots


async def _resolve_queue_target(
    conv_id: int,
    anchor_id: int | None,
    explicit_draft_id: int | str | None = None,
    *,
    db=default_db,
    active_generation_snapshots_for_conv_fn=None,
) -> int | None:
    """Resolve continuation intent against live branch state.

    The request's anchor is authoritative. We only queue when that anchor is
    the active draft itself or the parent of exactly one active draft. Focus,
    the database-wide active flag, and another tab's stream are irrelevant.
    """
    snapshot_fn = active_generation_snapshots_for_conv_fn or _no_active_snapshots
    snapshots = list(snapshot_fn(conv_id))
    # Queue topology and lane serialization must consult the same durable
    # owner. A missing streaming snapshot is not evidence the draft vanished.
    lease = await db.get_live_generation_lease(conv_id)
    durable_ids = set()
    if lease and lease.get("draft_msg_id") is not None:
        durable_ids.add(int(lease["draft_msg_id"]))
    # Parallel runs have no exclusive conversation lease, but still have
    # durable run rows. Resolve only children of this request's exact anchor.
    durable_ids.update(int(run["draft_msg_id"]) for run in await db.list_active_generations()
                       if run.get("conv_id") == conv_id)
    for draft_id in durable_ids:
        durable_draft = await db.get_message(draft_id)
        if (durable_draft and durable_draft.get("conversation_id") == conv_id
                and durable_draft.get("role") == "assistant"):
            if not any(str(snap.get("draft_msg_id")) == str(durable_draft["id"]) for snap in snapshots):
                snapshots.append({"draft_msg_id": durable_draft["id"],
                                  "parent_id": durable_draft.get("parent_id")})
    if explicit_draft_id is not None:
        # Preserve the exact queue parent even if its terminal event raced
        # this POST. The scheduler separately checks terminal success before
        # launching; disappearance from the live registry cannot make siblings.
        try:
            draft_id = int(explicit_draft_id)
        except (TypeError, ValueError):
            raise HTTPException(400, "queue_after_draft_id must be a message ID")
        draft = await db.get_message(draft_id)
        if not draft or draft.get("conversation_id") != conv_id or draft.get("role") != "assistant":
            raise HTTPException(400, "queue_after_draft_id is not an assistant draft in this conversation")
        if anchor_id is not None and str(anchor_id) not in {
            str(draft["id"]), str(draft.get("parent_id"))
        }:
            raise HTTPException(409, "The queued continuation target does not match this tab's branch anchor")
        return draft["id"]

    exact_drafts = [
        snap for snap in snapshots
        if snap.get("draft_msg_id") is not None
        and str(snap.get("draft_msg_id")) == str(anchor_id)
    ]
    if len(exact_drafts) == 1:
        return int(exact_drafts[0]["draft_msg_id"])

    child_drafts = [
        snap for snap in snapshots
        if snap.get("draft_msg_id") is not None
        and str(snap.get("parent_id")) == str(anchor_id)
    ]
    if len(child_drafts) > 1:
        raise HTTPException(
            409,
            "More than one generation is active below this branch anchor; select the exact draft to continue it",
        )
    if child_drafts:
        return int(child_drafts[0]["draft_msg_id"])
    if any(
        snap.get("draft_msg_id") is None
        and str(snap.get("parent_id")) == str(anchor_id)
        for snap in snapshots
    ):
        raise HTTPException(
            409,
            "The running reply has not created its durable draft yet; retry this continuation in a moment",
        )
    return None


async def _create_generation_draft(
    conv_id: int,
    conv: dict,
    parent_id: int,
    *,
    db=default_db,
    agent_workspace_modes=_AGENT_WORKSPACE_MODES,
    truthy_setting_fn=_truthy_setting,
) -> dict:
    """Create one provider draft with auditable serial-lane authorization.

    Browser sockets, active-branch state, and in-memory task registries are
    deliberately irrelevant here.  In a non-parallel agent conversation the
    exact asyncio task must own the exact live SQLite lease, and the inserted
    message records that lease ID.  The database trigger rejects every other
    empty assistant-draft insert.
    """
    task = asyncio.current_task()
    gen_key = getattr(task, "_gen_key", None) if task else None
    lease_id = getattr(task, "_generation_lease_id", None) if task else None

    def _lease_rejected(detail: str) -> GenerationLaneOccupied:
        if task is not None:
            task._generation_terminal_override = "lease_rejected"
        return GenerationLaneOccupied(detail)

    serial_lane = bool(
        conv
        and conv.get("mode") in agent_workspace_modes
        and not truthy_setting_fn(conv.get("parallel_agents_enabled"))
    )
    if serial_lane and not lease_id:
        raise _lease_rejected(
            "A non-parallel provider draft cannot be created without its generation lease"
        )
    if lease_id:
        lease = await db.get_generation_lease(lease_id)
        expected_run_id = f"gen:{gen_key[2]}" if gen_key else None
        if not lease or not (
            int(lease.get("conv_id")) == int(conv_id)
            and lease.get("released_at") is None
            and lease.get("state") in {"launching", "running"}
            and (expected_run_id is None or str(lease.get("run_id")) == expected_run_id)
        ):
            raise _lease_rejected(
                "The generation lease no longer authorizes this provider draft"
            )
        if not await db.bind_generation_lease(
            lease_id,
            draft_parent_id=int(parent_id),
            state="launching",
        ):
            raise _lease_rejected(
                "The generation lease could not authorize this draft parent"
            )
    draft = await db.add_message(
        conv_id,
        "assistant",
        "",
        parent_id=parent_id,
        generation_lease_id=lease_id,
    )
    if lease_id and not await db.bind_generation_lease(
        lease_id,
        draft_parent_id=int(parent_id),
        draft_msg_id=int(draft["id"]),
        state="running",
    ):
        await db.delete_branch(draft["id"])
        raise _lease_rejected(
            "The generation lease ended before its provider draft was bound"
        )
    if task is not None:
        task._draft_msg_id = int(draft["id"])
    return draft


def _track_generation_provider(proc) -> None:
    """Retain owned subprocess handles even after adapter registries are cleared."""
    task = asyncio.current_task()
    if task is not None and proc is not None:
        handles = getattr(task, "_coordination_processes", None)
        if handles is None:
            handles = task._coordination_processes = []
        if not any(handle is proc for handle in handles):
            handles.append(proc)


def _generation_providers_exited(task=None) -> bool:
    task = task if task is not None else asyncio.current_task()
    # Adapter return is the drain boundary for HTTP-only providers. CLI adapters
    # additionally need acknowledgement from every process they launched (also
    # retries). Descendant-tree teardown remains an adapter integration contract.
    return all(getattr(proc, "returncode", None) is not None
               for proc in getattr(task, "_coordination_processes", ()))


async def _finish_deferred_generation_teardown(
    task,
    conv_id,
    draft_msg_id,
    lease_id,
    terminal_state,
    *,
    db=default_db,
    generation_providers_exited_fn=_generation_providers_exited,
    mark_generation_timing_fn=_mark_generation_timing,
    send_generation_idle_if_quiescent_fn=None,
):
    """Keep durable ownership until every adapter process acknowledges exit."""
    send_idle = send_generation_idle_if_quiescent_fn or _send_generation_idle_if_quiescent
    processes = getattr(task, "_coordination_processes", ())
    await asyncio.gather(*(proc.wait() for proc in processes))
    if not generation_providers_exited_fn(task):
        return
    mark_generation_timing_fn("provider_exit_acknowledged", task=task)
    if draft_msg_id is not None:
        await db.unregister_active_generation(draft_msg_id)
    if lease_id:
        if await db.release_generation_lease(lease_id, terminal_state):
            mark_generation_timing_fn("lease_released", task=task)
    await send_idle(conv_id)
