"""Durable compaction markers — one shape for every harness.

A compaction boundary is the one moment where a branch silently changes what the
model can still see, so it must be visible in the transcript rather than only in
transient status text. Native boundaries, Goose's ledger and local admission
summaries share the same persistence and display path.

The marker text names no harness, so a boundary reads the same in every
conversation::

    [context compacted — 184,322 tokens]

``[CC context compactified …]`` remains the historical Claude shape; both it and
older labels such as ``(goose)`` are normalised at render time by
``renderCompactMarker`` in ``static/chat.js``.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from typing import Any

log = logging.getLogger(__name__)

MARKER_PREFIX = "[context compacted"
LEGACY_CLAUDE_PREFIX = "[CC context compactified"


def marker_text(
    harness: str,
    *,
    tokens: int | None = None,
    detail: str = "",
) -> str:
    """One compaction marker for every harness, e.g. ``[context compacted]``.

    ``tokens`` is whatever the harness reported for that moment. The harness is
    deliberately absent from the text: a boundary should look identical to the
    reader whoever produced it, and the caller records the harness in the event
    payload instead.
    """
    parts: list[str] = []
    if tokens and tokens > 0:
        parts.append(f"{int(tokens):,} tokens")
    if detail:
        parts.append(detail.strip())
    suffix = f" — {' · '.join(parts)}" if parts else ""
    return f"{MARKER_PREFIX}{suffix}]"


def is_marker(text: Any) -> bool:
    """True for a compaction boundary from any harness, old wording included."""
    value = str(text or "").lstrip()
    return value.startswith(MARKER_PREFIX) or value.startswith(LEGACY_CLAUDE_PREFIX)


def goose_compaction_calls(
    session_id: str,
    since_ts: float,
    *,
    db_path: Any = None,
) -> list[int]:
    """Token counts of Goose ledger rows marking a compaction call.

    Goose records every model call in its own ``usage_ledger`` table with an
    ``is_compaction`` flag, which is the only durable signal it emits. Read-only:
    the database belongs to Goose and is shared with other Loom instances.
    """
    if not session_id:
        return []
    if db_path is None:
        from exo.providers import goose_client

        db_path = goose_client._find_goose_sessions_db()
    if not db_path:
        return []
    try:
        with closing(
            sqlite3.connect(f"file:{str(db_path)}?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            rows = conn.execute(
                "SELECT input_tokens FROM usage_ledger "
                "WHERE session_id = ? AND is_compaction = 1 AND created_timestamp >= ? "
                "ORDER BY id",
                (session_id, int(since_ts)),
            ).fetchall()
    except sqlite3.Error as exc:
        log.debug("Goose compaction ledger unreadable for %s: %s", session_id, exc)
        return []
    return [int(row[0] or 0) for row in rows]


async def insert_marker(
    db,
    conv_id: int,
    text: str,
    *,
    parent_id: int | None,
    anchor_message_id: int | None = None,
    deps=None,
    harness: str = "",
    session_id: str | None = None,
    trigger: str = "auto",
    pre_tokens: int | None = None,
) -> dict | None:
    """Persist a compaction marker and place it before ``anchor_message_id``.

    The anchor (the assistant reply that followed the compaction) is reparented
    under the marker so the branch reads parent → marker → reply, and stays the
    active leaf.
    """
    try:
        if anchor_message_id:
            marker = await db.add_compaction_marker(conv_id, anchor_message_id, text, session_id)
        else:
            marker = await db.add_message(conv_id, "system", text, parent_id=parent_id,
                                          is_active=True, cc_session_id=session_id)
    except Exception as exc:  # a marker must never fail a completed turn
        log.debug("Could not record compaction marker for conv %s: %s", conv_id, exc)
        return None
    if not anchor_message_id:
        await db.set_active_branch(conv_id, marker["id"])
    if deps is not None:
        try:
            send = getattr(deps, "ws_send", None) or deps.send
            await send(
                conv_id,
                {
                    "type": "compact_boundary",
                    "trigger": trigger,
                    "pre_tokens": pre_tokens,
                    "marker_id": marker["id"],
                    "parent_id": marker["parent_id"],
                    "draft_msg_id": anchor_message_id,
                    "harness": harness,
                    "text": text,
                },
            )
        except Exception:
            pass
    return marker


async def record_goose_compaction(
    db,
    conv_id: int,
    *,
    session_id: str,
    since_ts: float,
    assistant_message_id: int | None,
    parent_id: int | None,
    deps=None,
) -> dict | None:
    """Surface every Goose compaction that happened during this turn.

    A turn can compact more than once, so each ledger row becomes its own
    marker rather than collapsing to the newest. Markers chain parent to child
    and the reply that followed is reparented under the last one, so the branch
    reads ``parent -> marker -> marker -> reply``.
    """
    calls = goose_compaction_calls(session_id, since_ts)
    if not calls:
        return None
    marker = None
    parent = parent_id
    for tokens in calls:
        marker = await insert_marker(
            db,
            conv_id,
            # The ledger measures the summarizer request, not the context
            # size before compaction. Do not present those as the same count.
            marker_text("goose"),
            parent_id=parent,
            anchor_message_id=assistant_message_id,
            deps=deps,
            harness="goose",
        )
        if marker is None:
            return None
        parent = marker["id"]
    return marker
