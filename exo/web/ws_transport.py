"""WebSocket transport for the conversation socket.

Envelope delivery, explicit run subscriptions, cursor-based subscription and
the live generation snapshot. Sockets, the sequencer, the router, generation
maps and the database are owned by Main and arrive as keyword-only parameters,
so this module never imports ``server.py``.
"""
from __future__ import annotations

import asyncio
import os
import time

from fastapi import WebSocket
from starlette.websockets import WebSocketState

from exo.core import database as default_db
from exo.runtime.event_router import (
    GLOBAL_NOTIFICATION_KINDS,
    LoomEventEnvelope,
    canonical_run_id,
    content_free_notification,
)

# Per-chunk tracing used to write a line for every streamed token. That is
# useful for a deliberate transport investigation, but it turns an ordinary
# day of chatting into a multi-gigabyte server log.
_WS_TRACE = os.environ.get("LOOM_WS_TRACE") == "1"
# Token-sized events are the ones that turn an ordinary day into gigabytes.
# They remain available with LOOM_WS_TRACE=1; lifecycle and tool events keep
# their one-line records by default.
_STREAM_TRACE_TYPES = {"stream_chunk", "thinking_chunk", "tool_input_chunk", "text_delta"}


def _scrub_surrogates(obj):
    """Strip unpaired UTF-16 surrogates from strings in a JSON-serializable obj.

    CC tool inputs (especially Bash command strings chunked mid-codepoint) can
    contain lone surrogates like '\\udc90'. json.dumps + websocket.send_json
    encodes to UTF-8 which rejects them, raising UnicodeEncodeError and
    tearing down the WS handler. This recurses through dicts/lists and
    replaces bad chars with U+FFFD.
    """
    if isinstance(obj, str):
        try:
            obj.encode("utf-8")
            return obj
        except UnicodeEncodeError:
            return obj.encode("utf-8", "replace").decode("utf-8")
    if isinstance(obj, dict):
        return {k: _scrub_surrogates(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_surrogates(v) for v in obj]
    return obj


_STREAM_EVENT_TYPES = frozenset({
    "stream_chunk", "thinking_chunk", "text_delta",
    "tool_start", "tool_input_chunk", "tool_result",
    "stream_end", "stream_start", "generation_preparing", "generation_active",
    "cancelled", "interrupted",
})


def _update_gen_snapshot(
    gen_key: tuple,
    *,
    generation_snapshots: dict,
    recent_generations: dict,
    max_recent_generations: int = 128,
    application_tasks=None,
    advance_unambiguous_generation_cursors_fn=None,
    db=default_db,
    **fields,
):
    """Update the live snapshot for an active generation (called on every stream event)."""
    snap = generation_snapshots.get(gen_key)
    if snap is None:
        snap = {
            "full_text": "",
            "content_blocks": [],
            "input_tokens": 0,
            "output_tokens": 0,
            "started_at": 0,
            "draft_msg_id": None,
            "parent_id": None,
            "cc_model": "",
            "mode": "claude",
        }
        generation_snapshots[gen_key] = snap
    previous_draft_id = snap.get("draft_msg_id")
    snap.update(fields)
    if len(gen_key) >= 3:
        record_key = (int(gen_key[0]), int(gen_key[2]))
        recent = recent_generations.setdefault(record_key, {})
        recent.update(snap)
        if len(recent_generations) > max_recent_generations:
            oldest = next(iter(recent_generations))
            recent_generations.pop(oldest, None)
    if previous_draft_id is None and snap.get("draft_msg_id") is not None:
        try:
            application_tasks.spawn(
                advance_unambiguous_generation_cursors_fn(gen_key),
                "advance generation cursor",
            )
            task = asyncio.current_task()
            lease_id = getattr(task, "_generation_lease_id", None)
            if lease_id:
                application_tasks.spawn(
                    db.bind_generation_lease(
                        lease_id,
                        draft_msg_id=int(snap["draft_msg_id"]),
                        state="running",
                    ),
                    "bind generation lease",
                )
        except RuntimeError:
            pass
    return snap


async def _advance_unambiguous_generation_cursors(
    gen_key: tuple,
    *,
    active_generations: dict,
    generation_snapshots: dict,
    db=default_db,
) -> None:
    """Advance only the page that launched one unambiguous run."""
    snapshot = generation_snapshots.get(gen_key) or {}
    thread_id = snapshot.get("loom_thread_id")
    client_instance_id = snapshot.get("client_instance_id")
    draft_msg_id = snapshot.get("draft_msg_id")
    parent_id = snapshot.get("parent_id", gen_key[1])
    if not thread_id or not client_instance_id or draft_msg_id is None or parent_id is None:
        return
    client_siblings = [
        key for key, task in active_generations.items()
        if not task.done()
        and key[0] == gen_key[0]
        and str((generation_snapshots.get(key) or {}).get("loom_thread_id"))
            == str(thread_id)
        and str((generation_snapshots.get(key) or {}).get("parent_id", key[1]))
            == str(parent_id)
        and str((generation_snapshots.get(key) or {}).get("client_instance_id") or "")
            == str(client_instance_id)
    ]
    # One page asking for several sibling generations has no unique child to
    # follow. Different pages launching one sibling each remain independent.
    if len(client_siblings) != 1:
        return
    await db.advance_loom_cursor_for_generation(
        gen_key[0], thread_id, client_instance_id, parent_id, draft_msg_id
    )


async def _ws_send(
    conv_id: int,
    data: dict,
    *,
    generation_snapshots: dict,
    active_websockets: dict,
    event_router=None,
    event_sequencer=None,
    stream_state: dict | None = None,
    stream_event_types=_STREAM_EVENT_TYPES,
    scrub_surrogates_fn=_scrub_surrogates,
):
    """Normalize and route one event through the explicit subscription bus.

    The old implementation used ``_origin_ws`` as an implicit subscription and
    allowed conversation-wide delivery for events without a generation task.
    Every event now receives a typed identity envelope.  Run events have no
    delivery fallback: a socket must explicitly subscribe to that run.
    """
    task = asyncio.current_task()
    gen_key = getattr(task, "_gen_key", None)
    snapshot = generation_snapshots.get(gen_key) if gen_key else {}
    snapshot = snapshot or {}
    run_id = data.get("run_id")
    if run_id is None and gen_key:
        run_id = f"gen:{gen_key[2]}"
    tagged = dict(data)
    if gen_key:
        tagged.setdefault("gen_id", gen_key[2])
        tagged.setdefault("parent_id", snapshot.get("parent_id", gen_key[1]))
        if snapshot.get("draft_msg_id") is not None:
            tagged.setdefault("draft_msg_id", snapshot.get("draft_msg_id"))
        client_instance_id = snapshot.get("client_instance_id") or getattr(
            task, "_client_instance_id", None
        )
        if client_instance_id:
            tagged.setdefault("client_instance_id", client_instance_id)
    envelope = LoomEventEnvelope.from_payload(
        tagged,
        conversation_id=conv_id,
        loom_thread_id=(
            tagged.get("loom_thread_id") or snapshot.get("loom_thread_id")
        ),
        run_id=run_id,
        draft_id=tagged.get("draft_msg_id"),
        parent_id=tagged.get("parent_id"),
        client_instance_id=tagged.get("client_instance_id"),
        sequence=event_sequencer.next(canonical_run_id(run_id), conv_id),
    )
    data = envelope.as_dict()
    clients = active_websockets.get(conv_id, set())
    # Never derive a subscription from the task's origin socket. Launch,
    # reconnect, and explicit subscribe paths establish authorization before
    # content is emitted; absent a subscription, a run event has no recipient.
    recipients = event_router.recipients(envelope, clients)
    _t = data.get("type", "?")
    # Per-conv tracker for the /api/debug/stream-state endpoint: lets a
    # future LLM (or admin) ask "is conv N actively streaming right now?"
    # without scraping logs. Only stream-shaped events count.
    if stream_state is not None and _t in stream_event_types:
        stream_state[conv_id] = {
            "last_event_type": _t,
            "last_event_at": time.time(),
            "events_sent": stream_state.get(conv_id, {}).get("events_sent", 0) + 1,
            "clients_at_send": len(recipients) if recipients else 0,
            "connections_at_send": len(clients),
        }
    _content = data.get("content", "") or ""
    _content_bytes = len(_content.encode("utf-8", errors="replace")) if isinstance(_content, str) else 0
    if _WS_TRACE or _t not in _STREAM_TRACE_TYPES:
        print(f"[WS-TRACE] conv={conv_id} type={_t} run={envelope.run_id or '-'} seq={envelope.sequence} clients={len(recipients) if recipients else 0} connections={len(clients)} recipients={len(recipients)} bytes={_content_bytes}")
    if not recipients:
        return
    dead = []
    scrubbed = None
    for ws in list(recipients):
        try:
            await asyncio.wait_for(ws.send_json(data), timeout=5.0)
        except UnicodeEncodeError:
            # Unpaired surrogate in data — socket is fine, payload is bad.
            # Scrub once and retry; don't mark ws dead.
            if scrubbed is None:
                scrubbed = scrub_surrogates_fn(data)
            try:
                await asyncio.wait_for(ws.send_json(scrubbed), timeout=5.0)
            except Exception:
                dead.append(ws)
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)
        event_router.unregister(ws)


async def _ws_reply(
    websocket: WebSocket,
    conv_id: int,
    data: dict,
    *,
    event_sequencer=None,
    scrub_surrogates_fn=_scrub_surrogates,
) -> None:
    """Send a direct, typed conversation reply to one socket.

    Action-level errors and acknowledgements do not originate in a provider
    generation, but they still use the same wire envelope so clients never
    have to guess whether an untyped payload is a stream event.
    """
    envelope = LoomEventEnvelope.from_payload(
        data,
        conversation_id=conv_id,
        run_id=data.get("run_id") or data.get("gen_id"),
        draft_id=data.get("draft_msg_id"),
        parent_id=data.get("parent_id"),
        client_instance_id=data.get("client_instance_id"),
        scope="conversation",
        sequence=event_sequencer.next(None, conv_id),
    )
    await websocket.send_json(scrub_surrogates_fn(envelope.as_dict()))


async def _ws_broadcast_all(
    data: dict,
    *,
    active_websockets: dict,
    event_router=None,
    event_sequencer=None,
):
    """Broadcast only content-free global notifications.

    Generated text, tool output, permissions, and branch mutation events must
    use :func:`_ws_send` and an exact run subscription.  This helper is kept
    for liveness/notification signals and strips generated previews before
    delivery so a global event can never mutate an unrelated chat.
    """
    raw = dict(data or {})
    kind = str(raw.get("event_kind") or raw.get("type") or "event")
    if kind not in GLOBAL_NOTIFICATION_KINDS:
        print(f"[WS] Refusing non-notification global event: {kind}")
        return
    raw = content_free_notification(raw)
    envelope = LoomEventEnvelope.from_payload(
        raw,
        conversation_id=raw.get("conversation_id", raw.get("conv_id")),
        run_id=None,
        draft_id=None,
        parent_id=None,
        client_instance_id=None,
        sequence=event_sequencer.next(None, raw.get("conversation_id", raw.get("conv_id"))),
        scope="global",
    )
    event = envelope.as_dict()
    dead_pairs = []
    for cid, clients in list(active_websockets.items()):
        recipients = event_router.recipients(envelope, clients)
        for ws in list(recipients):
            try:
                await ws.send_json(event)
            except Exception:
                dead_pairs.append((cid, ws))
    for cid, ws in dead_pairs:
        remaining = active_websockets.get(cid)
        if remaining:
            remaining.discard(ws)
            event_router.unregister(ws)
            if not remaining:
                active_websockets.pop(cid, None)


async def _send_active_gen_state(
    websocket: WebSocket,
    conv_id: int,
    *,
    active_generations: dict,
    generation_snapshots: dict,
    event_router=None,
    event_sequencer=None,
) -> bool:
    """Send generation_active (with snapshots) or generation_idle to one ws.
    Returns True if a generation is active, False otherwise."""
    active_gen_keys = [
        k for k, t in active_generations.items() if k[0] == conv_id and not t.done()
    ]
    if not active_gen_keys:
        idle = LoomEventEnvelope.from_payload(
            {"type": "generation_idle"},
            conversation_id=conv_id,
            scope="conversation",
            sequence=event_sequencer.next(None, conv_id),
        )
        await websocket.send_json(idle.as_dict())
        return False
    snapshots = []
    subscriptions = event_router.subscriptions(websocket)
    for gk in active_gen_keys:
        snap = generation_snapshots.get(gk)
        if snap:
            snapshot = {
                "gen_id": gk[2],
                "run_id": f"gen:{gk[2]}",
                "parent_id": snap.get("parent_id"),
                "draft_msg_id": snap.get("draft_msg_id"),
                "input_tokens": snap.get("input_tokens", 0),
                "output_tokens": snap.get("output_tokens", 0),
                "started_at": snap.get("started_at", 0),
                "cc_model": snap.get("cc_model", ""),
                "model_attestation": snap.get("model_attestation"),
                "mode": snap.get("mode", "claude"),
                "client_instance_id": snap.get("client_instance_id"),
                "loom_thread_id": snap.get("loom_thread_id"),
                "phase": snap.get("phase"),
                "status_text": snap.get("status_text"),
                "preparation_ms": snap.get("preparation_ms"),
                "time_to_first_token_ms": snap.get("time_to_first_token_ms"),
            }
            # A conversation socket may learn that runs exist, but generated
            # content is a run-scoped payload.  Only an explicit subscription
            # receives the progressive draft needed for reconnect recovery.
            if snapshot["run_id"] in subscriptions:
                snapshot["full_text"] = snap.get("full_text", "")
                snapshot["content_blocks"] = snap.get("content_blocks", [])
            snapshots.append(snapshot)
    active_event = LoomEventEnvelope.from_payload(
        {"type": "generation_active", "snapshots": snapshots},
        conversation_id=conv_id,
        scope="conversation",
        sequence=event_sequencer.next(None, conv_id),
    )
    await websocket.send_json(active_event.as_dict())
    return True


async def _websocket_can_subscribe_run(
    websocket: WebSocket,
    conv_id: int,
    run_id: str | int | None,
    *,
    db=default_db,
    active_generations: dict,
    generation_snapshots: dict,
) -> bool:
    """Authorize subscriptions from durable topology, never browser focus.

    Normal generation output is visible to a page only when that page's
    server cursor is on the run's exact parent or draft in the same Loom
    thread. Child-agent activity is a separate conversation-scoped surface.
    """
    normalized = canonical_run_id(run_id)
    if not normalized:
        return False
    if normalized.startswith("agent:"):
        run = await db.get_agent_run(normalized.split(":", 1)[1])
        return bool(run and int(run.get("conversation_id")) == int(conv_id))
    if not normalized.startswith("gen:"):
        return False
    try:
        gen_id = int(normalized.split(":", 1)[1])
    except (TypeError, ValueError):
        return False
    match = None
    for key, task in active_generations.items():
        if key[0] == int(conv_id) and key[2] == gen_id and not task.done():
            match = (key, generation_snapshots.get(key) or {})
            break
    if not match:
        return False
    client_instance_id = getattr(websocket, "_client_instance_id", None)
    if not client_instance_id:
        return False
    cursor = await db.get_client_loom_cursor(conv_id, client_instance_id)
    if not cursor:
        return False
    key, snapshot = match
    thread_id = snapshot.get("loom_thread_id")
    cursor_leaf = cursor.get("leaf_message_id")
    allowed_leaf_ids = {
        str(snapshot.get("parent_id", key[1])),
        str(snapshot.get("draft_msg_id")),
    }
    if cursor_leaf is not None and str(cursor_leaf) not in allowed_leaf_ids:
        queued = await db.list_queued_generations(conv_id)
        allowed_leaf_ids.update(
            str(item.get("user_msg_id"))
            for item in queued
            if str(item.get("wait_for_draft_id"))
            == str(snapshot.get("draft_msg_id"))
        )
    return bool(
        thread_id
        and str(cursor.get("thread_id")) == str(thread_id)
        and cursor_leaf is not None
        and str(cursor_leaf) in allowed_leaf_ids
    )


async def _prune_client_generation_subscriptions(
    conv_id: int,
    client_instance_id: str | None,
    *,
    active_websockets: dict,
    event_router=None,
    websocket_can_subscribe_run_fn=None,
    subscribe_cursor_generation_fn=None,
) -> None:
    """Drop run subscriptions that no longer match a page's server cursor."""
    if not client_instance_id:
        return
    for websocket in list(active_websockets.get(conv_id, set())):
        if str(getattr(websocket, "_client_instance_id", "")) != str(
            client_instance_id
        ):
            continue
        for run_id in list(event_router.subscriptions(websocket)):
            if run_id.startswith("gen:") and not await websocket_can_subscribe_run_fn(
                websocket, conv_id, run_id
            ):
                event_router.unsubscribe(websocket, run_id)
        await subscribe_cursor_generation_fn(websocket, conv_id)


async def _subscribe_cursor_generation(
    websocket: WebSocket,
    conv_id: int,
    *,
    db=default_db,
    active_generations: dict,
    generation_snapshots: dict,
    event_router=None,
) -> str | None:
    """Subscribe a page when exactly one run occupies its exact thread leaf."""
    client_instance_id = getattr(websocket, "_client_instance_id", None)
    if not client_instance_id:
        return None
    cursor = await db.get_client_loom_cursor(conv_id, client_instance_id)
    if not cursor or cursor.get("leaf_message_id") is None:
        return None
    queued = await db.list_queued_generations(conv_id)
    candidates = []
    for key, task in active_generations.items():
        if key[0] != int(conv_id) or task.done():
            continue
        snapshot = generation_snapshots.get(key) or {}
        if str(snapshot.get("loom_thread_id") or "") != str(cursor.get("thread_id") or ""):
            continue
        allowed_leaf_ids = {
            str(snapshot.get("parent_id", key[1])),
            str(snapshot.get("draft_msg_id")),
        }
        allowed_leaf_ids.update(
            str(item.get("user_msg_id"))
            for item in queued
            if str(item.get("wait_for_draft_id"))
            == str(snapshot.get("draft_msg_id"))
        )
        if str(cursor["leaf_message_id"]) not in allowed_leaf_ids:
            continue
        candidates.append(key)
    if len(candidates) != 1:
        return None
    selected_key = candidates[0]
    selected_snapshot = generation_snapshots.get(selected_key) or {}
    if (
        selected_snapshot.get("draft_msg_id") is not None
        and str(cursor.get("leaf_message_id"))
        == str(selected_snapshot.get("parent_id", selected_key[1]))
    ):
        try:
            await db.advance_loom_cursor(
                cursor["cursor_id"],
                conversation_id=conv_id,
                client_instance_id=client_instance_id,
                thread_id=cursor["thread_id"],
                expected_leaf_id=cursor["leaf_message_id"],
                expected_revision=cursor["revision"],
                new_leaf_id=int(selected_snapshot["draft_msg_id"]),
            )
        except db.LoomCursorConflict:
            return None
    run_id = f"gen:{selected_key[2]}"
    event_router.subscribe(websocket, run_id)
    return run_id


def _find_client_websocket(conv_id: int, client_instance_id: str | None, *, active_websockets: dict):
    if not client_instance_id:
        return None
    candidates = []
    for websocket in active_websockets.get(conv_id, set()):
        if str(getattr(websocket, "_client_instance_id", "")) != str(client_instance_id):
            continue
        if any(getattr(websocket, field, WebSocketState.CONNECTED) != WebSocketState.CONNECTED
               for field in ("client_state", "application_state")):
            continue
        candidates.append(websocket)
    # Reconnect cleanup can overlap launch admission. Subscribe the current
    # connection, never an arbitrary old/closed member of the conversation set.
    return max(candidates, key=lambda ws: getattr(ws, "_loom_connected_at", 0), default=None)


async def _run_id_belongs_to_conversation(
    run_id: str | int | None,
    conv_id: int,
    *,
    db=default_db,
    active_generations: dict,
) -> bool:
    """Authorize a subscription against durable/in-memory run ownership."""
    normalized = canonical_run_id(run_id)
    if not normalized:
        return False
    if normalized.startswith("gen:"):
        try:
            gen_id = int(normalized.split(":", 1)[1])
        except (TypeError, ValueError):
            return False
        return any(
            key[0] == int(conv_id) and key[2] == gen_id and not task.done()
            for key, task in active_generations.items()
        )
    if normalized.startswith("agent:"):
        run = await db.get_agent_run(normalized.split(":", 1)[1])
        return bool(run and int(run.get("conversation_id")) == int(conv_id))
    return False
