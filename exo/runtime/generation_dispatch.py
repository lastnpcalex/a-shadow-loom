"""Generation launch admission, task entry and durable queue dispatch.

A turn reaches a provider through three steps that must agree with each other
and with SQLite: reserve the durable lane, create the asyncio task, and only
then let the queue advance.  These routines were the admission core of
``server.py``; they live here so the ordering rules (lease before task, queue
only after an acknowledged provider exit) are readable in one place.

Main still owns the process-wide state: the generation sequence counter, the
admission lock, the queue-dispatch lock, the task and snapshot registries, and
every helper that can reach a provider.  They arrive through ``DispatchDeps``
on each call, so a name monkeypatched on Main is the name that runs here.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, MutableMapping

from fastapi import HTTPException, WebSocket

from exo.core import model_registry
from exo.runtime import coordination
from exo.runtime.generation_timing import bind_task_timing


class GenerationLaneOccupied(RuntimeError):
    """A non-parallel conversation already owns its durable provider lane."""


@dataclass(frozen=True)
class DispatchDeps:
    """Everything the launch and dispatch routines borrow from Main."""

    # Process-wide state, owned by Main.
    db: Any
    active_generations: MutableMapping
    generation_snapshots: MutableMapping
    application_tasks: Any
    event_router: Any
    generation_admission_lock: Any
    dispatch_lock: Any
    agent_workspace_modes: Any

    # Launch admission.
    next_generation_seq: Callable[[], int]
    mode_for_cc_model: Callable[..., Any]
    new_generation_timing: Callable[..., Any]
    generation_task_entry: Callable[..., Any]
    update_gen_snapshot: Callable[..., Any]
    find_client_websocket: Callable[..., Any]
    launch_generation_task_admitted: Callable[..., Any]
    launch_generation_task: Callable[..., Any]

    # Turn execution and its terminal bookkeeping.
    handle_compact: Callable[..., Any]
    handle_generation_with_workspace_safety: Callable[..., Any]
    create_generation_draft: Callable[..., Any]
    advance_unambiguous_generation_cursors: Callable[..., Any]
    finish_deferred_generation_teardown: Callable[..., Any]
    generation_providers_exited: Callable[..., Any]
    generation_stop_disposition: Callable[..., Any]
    mark_generation_timing: Callable[..., Any]
    send_generation_idle_if_quiescent: Callable[..., Any]
    ws_send: Callable[..., Any]

    # Durable queue.
    dispatch_ready_queued_generations: Callable[..., Any]
    active_generation_snapshots_for_conv: Callable[..., Any]
    provider_lane_occupied: Callable[..., Any]
    truthy_setting: Callable[..., Any]


async def run_generation_task_entry(
    websocket: WebSocket | None,
    conv_id: int,
    payload: dict,
    lease_id: str | None,
    *,
    deps: DispatchDeps,
) -> None:
    asyncio.current_task()._coordination_entered = True
    bind_task_timing(getattr(asyncio.current_task(), "_generation_timing", None))
    deps.mark_generation_timing("task_started")
    terminal_state = "completed"
    try:
        if payload.get("action") == "compact":
            await deps.handle_compact(websocket, conv_id, payload)
        else:
            await deps.handle_generation_with_workspace_safety(websocket, conv_id, payload)
    except asyncio.CancelledError:
        terminal_state = deps.generation_stop_disposition()
        raise
    except Exception as exc:
        terminal_state = "error"
        task = asyncio.current_task()
        if payload.get("action") != "compact" and not getattr(task, "_draft_msg_id", None):
            # Admission already succeeded. Persist a terminal receipt even if
            # preparation failed before the adapter could create its draft.
            error_text = f"Turn failed before provider launch: {type(exc).__name__}: {exc}"
            try:
                conv = await deps.db.get_conversation(conv_id)
                draft = await deps.create_generation_draft(conv_id, conv, payload["parent_id"])
                await deps.db.update_message_content(
                    draft["id"], content=f"[Error: {error_text}]",
                    turn_lifecycle_state="failed",
                )
                gen_key = getattr(task, "_gen_key", None)
                if gen_key:
                    deps.update_gen_snapshot(gen_key, draft_msg_id=draft["id"])
                    await deps.advance_unambiguous_generation_cursors(gen_key)
                await deps.ws_send(conv_id, {
                    "type": "error", "error": error_text,
                    "parent_id": payload["parent_id"], "message_id": draft["id"],
                    "message": await deps.db.get_message(draft["id"]),
                })
            except Exception as receipt_error:
                print(f"[GEN] Could not persist launch failure for conv={conv_id}: {receipt_error!r}")
                await deps.ws_send(conv_id, {
                    "type": "error", "error": error_text,
                    "parent_id": payload.get("parent_id"),
                })
        raise
    finally:
        task = asyncio.current_task()
        draft_msg_id = getattr(task, "_draft_msg_id", None) if task else None
        terminal_override = (
            getattr(task, "_generation_terminal_override", None) if task else None
        )
        if terminal_state == "completed" and terminal_override:
            terminal_state = str(terminal_override)
        # Several provider adapters turn their own terminal failure into a
        # durable assistant marker instead of re-raising it.  That is useful
        # for the tree, but it must never make a queued successor look like a
        # successful continuation. Derive the lease outcome from the final
        # persisted turn as well as the Python task outcome.
        if terminal_state == "completed" and draft_msg_id is not None:
            final_draft = await deps.db.get_message(draft_msg_id)
            lifecycle = str(
                (final_draft or {}).get("turn_lifecycle_state") or ""
            ).lower()
            final_text = str((final_draft or {}).get("content") or "").lstrip()
            if lifecycle in {"cancelled", "interrupted", "failed", "partial_failed"}:
                terminal_state = lifecycle
            elif final_text.startswith("[Error:"):
                terminal_state = "error"
            elif final_text.startswith("[Turn interrupted"):
                terminal_state = "interrupted"

        exited = deps.generation_providers_exited(task)
        if exited:
            deps.mark_generation_timing("provider_exit_acknowledged", task=task)
        release_effect, queue_effect = coordination.finish_effects(
            terminal_state, exited=exited, leased=bool(lease_id)
        )
        if not exited:
            print(f"[GEN] Retaining lease {lease_id}: provider exit not acknowledged")
            deps.application_tasks.spawn(
                deps.finish_deferred_generation_teardown(
                    task, conv_id, draft_msg_id, lease_id, terminal_state
                ),
                f"generation teardown {conv_id}:{draft_msg_id}",
                allow_during_shutdown=True,
            )
        if (terminal_state != "completed" or not exited) and draft_msg_id is not None:
            paused = await deps.db.pause_queued_generations(
                conv_id, wait_for_draft_id=int(draft_msg_id)
            )
            if paused:
                await deps.ws_send(
                    conv_id,
                    {
                        "type": "queue_changed",
                        "queued": True,
                        "status": "paused",
                        "wait_for_draft_id": int(draft_msg_id),
                    },
                )
        # Adapter cleanup is responsible for its subprocess tree; the reducer
        # additionally refuses release without owned-process exit acknowledgement.
        # Until release, SQLite's partial unique index keeps the lane closed.
        if release_effect == "release_lease":
            if await deps.db.release_generation_lease(lease_id, terminal_state):
                deps.mark_generation_timing("lease_released", task=task)
        if exited and draft_msg_id is not None:
            await deps.db.unregister_active_generation(draft_msg_id)
        # Queue dispatch happens only after the durable lease records a
        # successful predecessor.  Cancel, interrupt, provider error, crash,
        # and process teardown all leave dependent work visibly paused.
        if queue_effect == "launch_queued":
            deps.application_tasks.spawn(
                deps.dispatch_ready_queued_generations(conv_id),
                f"queue dispatch {conv_id}",
            )


async def run_launch_generation_task(
    websocket: WebSocket | None,
    conv_id: int,
    data: dict,
    client_instance_id: str | None = None,
    *,
    preacquired_lease_id: str | None = None,
    deps: DispatchDeps,
) -> tuple[tuple[int, int | None, int], asyncio.Task]:
    """Serialize launch admission against Loom shutdown."""
    async with deps.generation_admission_lock:
        if deps.application_tasks.stopping:
            if preacquired_lease_id:
                await deps.db.release_generation_lease(
                    preacquired_lease_id, "shutdown"
                )
            raise HTTPException(
                status_code=503,
                detail="Loom is shutting down; this generation was not launched",
            )
        return await deps.launch_generation_task_admitted(
            websocket,
            conv_id,
            data,
            client_instance_id,
            preacquired_lease_id=preacquired_lease_id,
        )


async def run_launch_generation_task_admitted(
    websocket: WebSocket | None,
    conv_id: int,
    data: dict,
    client_instance_id: str | None = None,
    *,
    preacquired_lease_id: str | None = None,
    deps: DispatchDeps,
) -> tuple[tuple[int, int | None, int], asyncio.Task]:
    """Atomically reserve and create one generation task.

    For non-parallel agent conversations the SQLite lease is acquired before
    an asyncio task, assistant draft, workspace snapshot, or provider process
    can start. Every launch path calls this helper.
    """
    parent_id = data.get("parent_id")
    seq = deps.next_generation_seq()
    gen_key = (conv_id, parent_id, seq)
    timing = deps.new_generation_timing(conv_id, parent_id, seq, data.get("loom_thread_id"))
    conv = await deps.db.get_conversation(conv_id)
    launch_mode = deps.mode_for_cc_model(data.get("cc_model")) or (
        conv.get("mode") if conv else None
    )
    if reason := model_registry.retirement_reason(
        (conv or {}).get("mode"), data.get("cc_model") or (conv or {}).get("cc_model")
    ):
        if preacquired_lease_id:
            await deps.db.release_generation_lease(preacquired_lease_id, "error")
        raise HTTPException(410, reason)
    serial_lane = bool(
        conv
        and launch_mode in deps.agent_workspace_modes
        and not deps.truthy_setting(conv.get("parallel_agents_enabled"))
    )
    lease_id = preacquired_lease_id
    if serial_lane and not lease_id:
        lease_id = uuid.uuid4().hex
        acquired = await deps.db.try_acquire_generation_lease(
            conv_id,
            lease_id,
            run_id=f"gen:{seq}",
            user_msg_id=parent_id,
            draft_parent_id=parent_id,
            client_instance_id=client_instance_id,
        )
        if not acquired:
            raise GenerationLaneOccupied(
                f"Conversation {conv_id} already has a provider generation lease"
            )
    elif lease_id:
        bound = await deps.db.bind_generation_lease(
            lease_id,
            run_id=f"gen:{seq}",
            user_msg_id=parent_id,
            draft_parent_id=parent_id,
            state="launching",
        )
        if not bound:
            raise GenerationLaneOccupied(
                f"Generation lease {lease_id} is no longer active"
            )
    payload = dict(data)
    payload["_gen_id"] = seq
    if client_instance_id:
        payload["client_instance_id"] = client_instance_id
    if timing is not None:
        timing.mark("launch_admitted")
    try:
        task = asyncio.create_task(
            deps.generation_task_entry(websocket, conv_id, payload, lease_id)
        )
    except Exception:
        if lease_id:
            await deps.db.release_generation_lease(lease_id, "launch_failed")
        raise
    task._gen_key = gen_key
    task._client_instance_id = client_instance_id
    task._generation_lease_id = lease_id
    task._generation_timing = timing
    deps.active_generations[gen_key] = task
    if websocket is not None:
        deps.event_router.register(websocket, conv_id)
        deps.event_router.subscribe(websocket, f"gen:{gen_key[2]}")
    effective_cc_model = data.get("cc_model") or (conv.get("cc_model") if conv else None)
    deps.update_gen_snapshot(
        gen_key,
        parent_id=parent_id,
        client_instance_id=client_instance_id,
        loom_thread_id=data.get("loom_thread_id"),
        cc_model=effective_cc_model,
        harness=launch_mode,
        phase="scheduled",
        status_text="Preparing turn…",
        started_at=time.time(),
    )

    # Provider handlers normally remove their own registry/snapshot entries.
    # A cancellation during the pre-provider recovery snapshot never enters a
    # provider handler, so clean that early-exit path up here as well.
    def _forget_finished(done_task: asyncio.Task) -> None:
        if deps.active_generations.get(gen_key) is done_task:
            deps.active_generations.pop(gen_key, None)
            deps.generation_snapshots.pop(gen_key, None)
        if deps.generation_providers_exited(done_task):
            deps.application_tasks.spawn(
                deps.send_generation_idle_if_quiescent(conv_id),
                f"generation idle {conv_id}",
                allow_during_shutdown=True,
            )
        # A task cancelled before its coroutine first executes cannot reach
        # the task entry's finally. Never override a finalizer which
        # retained its lease because provider teardown was not acknowledged.
        if lease_id and not getattr(done_task, "_coordination_entered", False):
            try:
                deps.application_tasks.spawn(
                    deps.db.release_generation_lease(
                        lease_id,
                        (
                            deps.generation_stop_disposition(done_task)
                            if done_task.cancelled() else "launch_failed"
                        ),
                    ),
                    "generation lease release",
                    allow_during_shutdown=True,
                )
            except RuntimeError:
                pass

    task.add_done_callback(_forget_finished)
    return gen_key, task


async def run_dispatch_ready_queued_generations(
    conv_id: int | None = None,
    *,
    deps: DispatchDeps,
):
    """Launch durable continuations whose prerequisite draft has finished."""
    async with deps.dispatch_lock:
        queued = await deps.db.list_queued_generations(conv_id, include_launching=False)
        for item in queued:
            item_conv_id = int(item["conv_id"])
            wait_for_draft_id = int(item["wait_for_draft_id"])

            # The prerequisite's durable lease is the authority for whether
            # this is a continuation after success or work that must wait for
            # human review.  Volatile task/PID registries can disappear on an
            # adapter EOF or restart and are never sufficient to jump a queue.
            barrier_lease = await deps.db.get_generation_lease_for_draft(
                wait_for_draft_id
            )
            if barrier_lease:
                decision = coordination.queue_effect(
                    held=barrier_lease.get("released_at") is None,
                    outcome=str(barrier_lease.get("terminal_state") or ""),
                    paused=item.get("status") == "paused",
                    authorized=deps.truthy_setting(item.get("resume_authorized")),
                )
                if decision == "none":
                    continue
                if decision == "pause_queue":
                    paused = await deps.db.pause_queued_generations(
                        item_conv_id, wait_for_draft_id=wait_for_draft_id
                    )
                    if paused:
                        await deps.ws_send(
                            item_conv_id,
                            {
                                "type": "queue_changed",
                                "queued": True,
                                "status": "paused",
                                "wait_for_draft_id": wait_for_draft_id,
                            },
                        )
                    continue
            else:
                # Compatibility for queues created before durable leases were
                # introduced.  A clearly stopped/failed predecessor is still
                # fail-closed; only an ordinary persisted answer may proceed.
                barrier = await deps.db.get_message(wait_for_draft_id)
                lifecycle = str(
                    (barrier or {}).get("turn_lifecycle_state") or ""
                ).lower()
                barrier_text = str((barrier or {}).get("content") or "").lstrip()
                failed_legacy_barrier = (
                    lifecycle in {"cancelled", "interrupted", "failed", "partial_failed"}
                    or barrier_text.startswith("[Error:")
                    or barrier_text.startswith("[Turn interrupted")
                )
                if (
                    failed_legacy_barrier
                    and not deps.truthy_setting(item.get("resume_authorized"))
                ):
                    paused = await deps.db.pause_queued_generations(
                        item_conv_id, wait_for_draft_id=wait_for_draft_id
                    )
                    if paused:
                        await deps.ws_send(
                            item_conv_id,
                            {
                                "type": "queue_changed",
                                "queued": True,
                                "status": "paused",
                                "wait_for_draft_id": wait_for_draft_id,
                            },
                        )
                    continue

            snapshots = deps.active_generation_snapshots_for_conv(item_conv_id)
            active_draft_ids = {
                str(snap.get("draft_msg_id"))
                for snap in snapshots
                if snap.get("draft_msg_id") is not None
            }
            if str(item["wait_for_draft_id"]) in active_draft_ids:
                continue

            # A non-parallel agent conversation still has a one-process lane.
            # If another branch became active first, keep this continuation in
            # the queue instead of cancelling or stealing that generation.
            conv = await deps.db.get_conversation(item_conv_id)
            if reason := model_registry.retirement_reason(
                (conv or {}).get("mode"), (item.get("settings") or {}).get("cc_model") or (conv or {}).get("cc_model")
            ):
                await deps.db.pause_queued_generations(item_conv_id, wait_for_draft_id=wait_for_draft_id)
                await deps.ws_send(item_conv_id, {"type": "queue_changed", "queued": True,
                    "status": "paused", "user_msg_id": item["user_msg_id"], "reason": reason})
                continue
            parallel_enabled = bool(
                conv and deps.truthy_setting(conv.get("parallel_agents_enabled"))
            )
            if not parallel_enabled and await deps.provider_lane_occupied(item_conv_id):
                continue
            if any(
                str(snap.get("parent_id")) == str(item["user_msg_id"])
                for snap in snapshots
            ):
                await deps.db.delete_queued_generation(item["user_msg_id"])
                continue
            queue_lease_id = None
            serial_lane = bool(
                conv
                and conv.get("mode") in deps.agent_workspace_modes
                and not parallel_enabled
            )
            if serial_lane:
                queue_lease_id = uuid.uuid4().hex
                acquired = await deps.db.try_acquire_generation_lease(
                    item_conv_id,
                    queue_lease_id,
                    user_msg_id=int(item["user_msg_id"]),
                    draft_parent_id=int(item["user_msg_id"]),
                    client_instance_id=item.get("client_instance_id"),
                )
                if not acquired:
                    continue
            if not await deps.db.claim_queued_generation(item["user_msg_id"]):
                if queue_lease_id:
                    await deps.db.release_generation_lease(
                        queue_lease_id, "claim_lost"
                    )
                continue

            try:
                websocket = deps.find_client_websocket(
                    item_conv_id, item.get("client_instance_id")
                )
                settings = dict(item.get("settings") or {})
                settings.update(
                    {
                        "action": "generate",
                        "parent_id": item["user_msg_id"],
                        "client_instance_id": item.get("client_instance_id"),
                        "loom_thread_id": item.get("loom_thread_id"),
                    }
                )
                count = max(1, min(5, int(item.get("generation_count") or 1)))
                if not conv or conv.get("mode") != "weave":
                    count = 1
                launched = []
                for _ in range(count):
                    gen_key, _task = await deps.launch_generation_task(
                        websocket,
                        item_conv_id,
                        settings,
                        item.get("client_instance_id"),
                        preacquired_lease_id=queue_lease_id,
                    )
                    queue_lease_id = None
                    launched.append(gen_key[2])
                await deps.db.delete_queued_generation(item["user_msg_id"])
                await deps.ws_send(
                    item_conv_id,
                    {
                        "type": "queue_started",
                        "user_msg_id": item["user_msg_id"],
                        "wait_for_draft_id": item["wait_for_draft_id"],
                        "gen_ids": launched,
                        "client_instance_id": item.get("client_instance_id"),
                    },
                )
            except Exception as exc:
                print(
                    f"[QUEUE] Failed to launch queued message {item['user_msg_id']}: {exc!r}"
                )
                if queue_lease_id:
                    await deps.db.release_generation_lease(
                        queue_lease_id, "launch_failed"
                    )
                await deps.db.release_queued_generation(item["user_msg_id"])
