"""The conversation socket's message loop.

One browser page talks to Loom over ``/ws/chat/{conv_id}``.  After the endpoint
in ``server.py`` has accepted the socket, registered it for this conversation
and replayed the queue/permission state, this loop reads one JSON message at a
time and routes it: heartbeat, snapshot request, cancel/interrupt, run
subscription, permission answer, compact, and generate.

The loop owns no state of its own.  Sockets, routers, pending permissions and
the launch routine are Main's, and arrive through ``WsChatDeps`` per call, so a
name replaced on ``server`` is still the name that runs here.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, MutableMapping

from fastapi import HTTPException, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from exo.runtime.event_router import LoomEventEnvelope, canonical_run_id
from exo.runtime.generation_dispatch import GenerationLaneOccupied


@dataclass(frozen=True)
class WsChatDeps:
    """Everything the socket loop borrows from Main."""

    # State.
    db: Any
    active_generations: MutableMapping
    active_websockets: MutableMapping
    event_router: Any
    event_sequencer: Any
    pending_hook_permissions: MutableMapping

    # Routing helpers.
    answer_pending_permission: Callable[..., Any]
    child_permission_response_authorized: Callable[..., Any]
    find_client_websocket: Callable[..., Any]
    launch_generation_task: Callable[..., Any]
    permission_socket_can_recover: Callable[..., Any]
    probe_followed_generation: Callable[..., Any]
    send_active_gen_state: Callable[..., Any]
    send_pending_permissions_to_socket: Callable[..., Any]
    stop_active_generations: Callable[..., Any]
    truthy_setting: Callable[..., Any]
    websocket_can_subscribe_run: Callable[..., Any]
    ws_reply: Callable[..., Any]


async def run_ws_chat(
    websocket: WebSocket,
    conv_id: int,
    websocket_client_instance_id: str | None,
    *,
    deps: WsChatDeps,
):
    # Tell the client whether a generation is running — include live snapshot if available
    queued_items = await deps.db.list_queued_generations(conv_id)
    page_cursor = (
        await deps.db.get_client_loom_cursor(conv_id, websocket_client_instance_id)
        if websocket_client_instance_id else None
    )
    if page_cursor:
        queued_items = [
            item for item in queued_items
            if str(item.get("loom_thread_id") or "")
            == str(page_cursor.get("thread_id") or "")
        ]
    else:
        queued_items = []
    queue_event = LoomEventEnvelope.from_payload(
        {"type": "queue_state", "items": queued_items},
        conversation_id=conv_id,
        scope="conversation",
        sequence=deps.event_sequencer.next(None, conv_id),
    )
    await websocket.send_json(queue_event.as_dict())
    has_active = await deps.send_active_gen_state(websocket, conv_id)
    # Replay only this conversation's permissions and only for runs this
    # socket explicitly owns.  Never replay the process-wide pending map.
    await deps.send_pending_permissions_to_socket(websocket, conv_id)
    # Global notices carry identity only. Approval payloads and authority stay
    # on the owning page (or explicit Admin supervision), including Trusted.
    # A durable row with no live in-process request is unreachable: the answer
    # path and /api/notification-permissions both read the live map, so the
    # notice would advertise an approval nobody can resolve (a stale row from a
    # restarted generation used to reappear on every connect).
    for notice in await deps.db.get_permission_notices():
        pending = deps.pending_hook_permissions.get(notice["request_id"])
        if pending is None or pending.get("response") is not None:
            continue
        await websocket.send_json({"type": "permission_notice", "scope": "global",
                                   **notice, "status": "pending"})

    def discard_socket():
        """Remove transport state exactly once, even if the peer vanished."""
        clients = deps.active_websockets.get(conv_id)
        if clients is not None:
            clients.discard(websocket)
            if not clients:
                deps.active_websockets.pop(conv_id, None)
        deps.event_router.unregister(websocket)

    def peer_disconnected(exc: Exception) -> bool:
        text = str(exc).lower()
        return "not connected" in text or "disconnect" in text or "closed" in text

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            action = data.get("action")

            if action == "ping":
                # Reply so the client's heartbeat worker sees inbound activity
                # and doesn't force-reconnect (which would trigger loadMessages
                # and wipe any in-progress textarea edit).
                try:
                    pong = LoomEventEnvelope.from_payload(
                        {"type": "pong"}, conversation_id=conv_id,
                        scope="conversation",
                        sequence=deps.event_sequencer.next(None, conv_id),
                    )
                    await websocket.send_json(pong.as_dict())
                    await deps.probe_followed_generation(websocket, conv_id, data)
                    # The old page's disconnect can finish after initial replay.
                    # Retry undelivered prompts under the same exact-draft gate.
                    await deps.send_pending_permissions_to_socket(websocket, conv_id, only_new=True)
                except Exception:
                    pass
                continue

            if action == "request_snapshot":
                # Client noticed its streaming UI is detached/missing while a
                # generation is still running — re-emit current state so it can
                # rebuild without a full page refresh.
                try:
                    await deps.send_active_gen_state(websocket, conv_id)
                    await deps.probe_followed_generation(websocket, conv_id, data)
                    await deps.send_pending_permissions_to_socket(websocket, conv_id)
                except Exception as e:
                    print(f"[WS] request_snapshot failed for conv={conv_id}: {e!r}")
                continue

            if action in {"cancel", "interrupt"}:
                # New clients identify the visible generation. Legacy clients
                # omit both selectors and retain the old cancel-all behavior.
                outcome = await deps.stop_active_generations(
                    conv_id, action,
                    gen_id=data.get("gen_id"),
                    draft_msg_id=data.get("draft_msg_id"),
                )
                if outcome["status"] == "not_active":
                    await deps.ws_reply(
                        websocket,
                        conv_id,
                        {
                            "type": "error",
                            "error": "The selected generation is no longer active",
                            "gen_id": data.get("gen_id"),
                            "draft_msg_id": data.get("draft_msg_id"),
                        },
                    )
                continue

            if action == "subscribe_run":
                run_id = canonical_run_id(data.get("run_id") or data.get("gen_id"))
                allowed = bool(
                    run_id
                    and await deps.websocket_can_subscribe_run(websocket, conv_id, run_id)
                    and deps.event_router.subscribe(websocket, run_id)
                )
                subscription = LoomEventEnvelope.from_payload(
                    {"type": "run_subscription", "run_id": run_id,
                     "subscribed": allowed},
                    conversation_id=conv_id, run_id=run_id,
                    scope="conversation",
                    sequence=deps.event_sequencer.next(None, conv_id),
                )
                await websocket.send_json(subscription.as_dict())
                if allowed:
                    await deps.send_pending_permissions_to_socket(websocket, conv_id)
                continue

            if action == "unsubscribe_run":
                run_id = canonical_run_id(data.get("run_id") or data.get("gen_id"))
                removed = bool(run_id and deps.event_router.unsubscribe(websocket, run_id))
                subscription = LoomEventEnvelope.from_payload(
                    {"type": "run_subscription", "run_id": run_id,
                     "subscribed": False, "removed": removed},
                    conversation_id=conv_id, run_id=run_id,
                    scope="conversation",
                    sequence=deps.event_sequencer.next(None, conv_id),
                )
                await websocket.send_json(subscription.as_dict())
                continue

            if action == "permission_response":
                request_id = data.get("request_id", "")
                # Resolve the hook-based pending permission
                pending = deps.pending_hook_permissions.get(request_id)
                if pending and pending.get("response") is None:
                    if int(pending.get("conv_id") or conv_id) != conv_id:
                        continue
                    origin = str(pending.get("client_instance_id") or "")
                    page = str(getattr(websocket, "_client_instance_id", "") or "")
                    if origin and origin != page:
                        if deps.find_client_websocket(conv_id, origin) is not None or not await deps.permission_socket_can_recover(
                            websocket, conv_id, pending.get("run_id"), pending.get("draft_msg_id")
                        ):
                            continue
                    if str(pending.get("permission_scope") or "").startswith("agent:"):
                        if not await deps.child_permission_response_authorized(websocket, conv_id, pending):
                            continue
                        # Another observer may have answered during validation.
                        if pending.get("response") is not None:
                            continue
                    await deps.answer_pending_permission(request_id, data, websocket=websocket)
                continue

            if action == "compact":
                try:
                    await deps.launch_generation_task(
                        websocket, conv_id, data, websocket_client_instance_id)
                except (GenerationLaneOccupied, HTTPException) as exc:
                    await deps.ws_reply(websocket, conv_id, {
                        "type": "error", "error": getattr(exc, "detail", str(exc)),
                    })
                continue

            print(f"[WS] Received action={action} for conv={conv_id}")
            if action in ("generate", "regenerate"):
                parent_id = data.get("parent_id")
                client_instance_id = (
                    data.get("client_instance_id") or websocket_client_instance_id
                )
                if client_instance_id:
                    data["client_instance_id"] = client_instance_id

                # A generation is bound to the persisted message/thread it
                # extends. Browser focus, active flags, and socket origin are
                # never valid topology inputs.
                if parent_id is None:
                    await deps.ws_reply(
                        websocket,
                        conv_id,
                        {
                            "type": "error",
                            "error": "A generation requires an explicit persisted parent message",
                        },
                    )
                    continue
                generation_parent = await deps.db.get_message(parent_id)
                if not generation_parent or int(
                    generation_parent.get("conversation_id") or 0
                ) != int(conv_id):
                    await deps.ws_reply(
                        websocket,
                        conv_id,
                        {
                            "type": "error",
                            "error": "The generation parent does not belong to this conversation",
                        },
                    )
                    continue
                generation_thread_id = generation_parent.get("loom_thread_id")
                if not generation_thread_id:
                    await deps.ws_reply(
                        websocket,
                        conv_id,
                        {
                            "type": "error",
                            "error": "The generation parent has no Loom thread identity",
                        },
                    )
                    continue
                requested_thread_id = data.get("loom_thread_id")
                if requested_thread_id and str(requested_thread_id) != str(
                    generation_thread_id
                ):
                    await deps.ws_reply(
                        websocket,
                        conv_id,
                        {
                            "type": "error",
                            "error": "The generation target changed threads before launch",
                        },
                    )
                    continue
                if client_instance_id:
                    launch_cursor = await deps.db.get_client_loom_cursor(
                        conv_id, client_instance_id
                    )
                    if not launch_cursor or not (
                        str(launch_cursor.get("thread_id")) == str(generation_thread_id)
                        and str(launch_cursor.get("leaf_message_id")) == str(parent_id)
                    ):
                        await deps.ws_reply(
                            websocket,
                            conv_id,
                            {
                                "type": "error",
                                "error": "This tab moved before the generation launched; no run was started",
                            },
                        )
                        continue
                data["loom_thread_id"] = generation_thread_id

                # Check conversation mode to decide parallel policy
                conv = await deps.db.get_conversation(conv_id)
                mode = conv.get("mode", "weave") if conv else "weave"
                # CLI-agent subprocess modes — Claude Code (claude), Braid (local,
                # = CC via llama-server), and Hermes (hermes acp). All three drive a
                # single subprocess per conversation, so parallel generations on
                # different branches would race the same child. (Including "local"
                # here fixes a latent Braid bug — it was previously treated like
                # Weave/OODA and allowed to spawn parallel CC subprocesses.)
                is_subprocess_agent = mode in (
                    "claude", "local",
                    "gemini", "codex", "goose", "umans", "openrouter",
                )
                parallel_same_checkout = bool(
                    conv and deps.truthy_setting(conv.get("parallel_agents_enabled"))
                )

                if parallel_same_checkout and action == "generate" and "parent_id" not in data:
                    await deps.ws_reply(
                        websocket,
                        conv_id,
                        {
                            "type": "error",
                            "error": "parent_id is required when parallel agents are enabled so Loom cannot launch on the wrong branch",
                        },
                    )
                    continue

                if is_subprocess_agent and not parallel_same_checkout:
                    # Only one agent generation per conversation
                    cc_busy = any(
                        k[0] == conv_id and not t.done()
                        for k, t in deps.active_generations.items()
                    )
                    if cc_busy:
                        # A socket is transport, not run ownership. Use the
                        # immutable launch client id for duplicate suppression;
                        # reconnecting or focusing another socket cannot adopt
                        # or cancel the run.
                        old_key = next(
                            k
                            for k, t in deps.active_generations.items()
                            if k[0] == conv_id and not t.done()
                        )
                        old_task = deps.active_generations[old_key]
                        same_launch_client = bool(
                            client_instance_id
                            and str(getattr(old_task, "_client_instance_id", ""))
                            == str(client_instance_id)
                        )
                        if same_launch_client:
                            if action == "generate" and (
                                parent_id is None or parent_id == old_key[1]
                            ):
                                await deps.send_active_gen_state(websocket, conv_id)
                                continue
                        # A send/regenerate request is never an implicit cancel.
                        # Releasing the task entry before provider teardown let a
                        # second Codex process enter a non-parallel lane while the
                        # first process was still editing the checkout.  Only the
                        # explicit cancel action may stop a run, and its handler
                        # keeps the lane occupied until provider cleanup finishes.
                        await deps.ws_reply(
                            websocket,
                            conv_id,
                            {
                                "type": "error",
                                "error": (
                                    "An agent generation is already running in this "
                                    "conversation. Queue a continuation or cancel the "
                                    "active run explicitly before launching another."
                                ),
                            },
                        )
                        continue
                elif action == "regenerate":
                    # Regenerate: cancel any existing gen on same parent
                    for k in [
                        k
                        for k in deps.active_generations
                        if k[0] == conv_id
                        and k[1] == parent_id
                        and not deps.active_generations[k].done()
                    ]:
                        deps.active_generations.pop(k).cancel()

                # Weave/OODA generate: allow parallel, even on same parent.
                # Durable queued continuations enter through this same helper.
                generation_count = max(
                    1, min(5, int(data.get("generation_count") or 1))
                )
                if mode != "weave":
                    generation_count = 1
                for _ in range(generation_count):
                    try:
                        await deps.launch_generation_task(
                            websocket, conv_id, data, client_instance_id
                        )
                    except GenerationLaneOccupied:
                        await deps.ws_reply(
                            websocket,
                            conv_id,
                            {
                                "type": "error",
                                "error": (
                                    "This conversation's provider lane is already "
                                    "occupied; the second launch was not started."
                                ),
                            },
                        )
                        break

    except WebSocketDisconnect:
        print(f"[WS] Client disconnected conv={conv_id}")
        # Remove this websocket but do NOT cancel active generation — let it
        # finish and save.
    except RuntimeError as exc:
        # Starlette raises this when the peer closed between accept() and the
        # first receive. It is a disconnect, not an application failure; a
        # reply would only raise again and print a second traceback.
        if peer_disconnected(exc):
            print(f"[WS] Client left before the socket loop was ready conv={conv_id}")
        else:
            print(f"[WS] Error conv={conv_id}: {exc}")
    except Exception as exc:
        print(f"[WS] Error conv={conv_id}: {exc}")
        try:
            if (websocket.client_state == WebSocketState.CONNECTED
                    and websocket.application_state == WebSocketState.CONNECTED):
                await deps.ws_reply(websocket, conv_id, {"type": "error", "error": str(exc)})
        except Exception:
            # The peer may disappear while the error reply is in flight.
            pass
    finally:
        discard_socket()
