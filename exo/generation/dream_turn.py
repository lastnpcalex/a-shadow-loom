"""Dream Engine one-shot completion turn.

The turn owns its own streaming, persistence and teardown; the draft lifecycle,
websocket fan-out and running-turn registry belong to Main and arrive as
callbacks, so this module holds no Loom state of its own.
"""

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, MutableMapping

from exo.core.config import config
from exo.core import database as db


@dataclass(frozen=True)
class DreamTurnDeps:
    """What the Dream turn needs from the running server."""

    build_history_prompt: Callable[[list, str], Any]
    append_permission_feedback: Callable[..., Awaitable[str]]
    create_draft: Callable[..., Awaitable[dict]]
    send: Callable[..., Awaitable[None]]
    broadcast: Callable[..., Awaitable[None]]
    finalize_stopped: Callable[..., Awaitable[None]]
    send_idle: Callable[..., Awaitable[None]]
    active_generations: MutableMapping
    snapshots: MutableMapping


async def run_dream_completion(websocket, conv_id: int, conv: dict, data: dict, *, deps: DreamTurnDeps):
    """One-shot diffusion completion: no agent loop, no tools, no session."""
    from exo.providers import dream_client as _dc

    draft_msg_id = None
    full_text = ""
    content_blocks: list[dict] = []
    start_t = time.time()
    try:
        parent_id = data.get("parent_id")
        if parent_id is None:
            raise ValueError("Dream generation requires an explicit parent message")

        project_dir = conv.get("project_dir") or "."
        branch = await db.get_branch_to_root(parent_id) if parent_id else []
        prompt = deps.build_history_prompt(branch, project_dir) or "(continue)"
        prompt = await deps.append_permission_feedback(prompt, branch)
        model = conv.get("local_model") or config.dream_model or None

        draft_msg = await deps.create_draft(conv_id, conv, parent_id)
        draft_msg_id = draft_msg["id"]
        await deps.send(conv_id, {"type": "stream_start", "parent_id": parent_id,
                                  "draft_msg_id": draft_msg_id,
                                  "local_model": model})
        await deps.send(conv_id, {"type": "status", "text": "Dream Engine generating (canvas denoising)..."})

        res = await _dc.dream_chat_sync(
            [{"role": "user", "content": prompt}],
            model=model,
            host=config.dream_host,
            max_tokens=data.get("max_tokens") or config.max_tokens,
        )
        reasoning = res.get("reasoning_content") or ""
        if reasoning:
            content_blocks.append({"type": "thinking", "text": reasoning})
            await deps.send(conv_id, {"type": "thinking_chunk", "content": reasoning})

        content = res.get("content") or ""
        if content:
            full_text = content
            content_blocks.append({"type": "text", "text": content})
            await deps.send(conv_id, {"type": "text_delta", "draft_msg_id": draft_msg_id,
                                      "delta": content})

        usage = res.get("usage") or {}
        in_tok = usage.get("prompt_tokens", 0)
        out_tok = usage.get("completion_tokens", 0)
        if in_tok or out_tok:
            await deps.send(conv_id, {"type": "usage",
                                      "input_tokens": in_tok, "output_tokens": out_tok})
            await deps.send(conv_id, {"type": "context_info",
                                      "total_tokens": in_tok + out_tok})

        if not full_text.strip() and not content_blocks:
            if draft_msg_id:
                await db.delete_branch(draft_msg_id)
            await deps.send(conv_id, {"type": "error",
                                      "error": "Dream returned an empty response - try again"})
            return

        gen_ms = int((time.time() - start_t) * 1000)
        await db.update_message_content(
            draft_msg_id, content=full_text,
            content_blocks=json.dumps(content_blocks) if content_blocks else None,
            cc_session_id=None,
            cc_model_used=f"dream:{model}" if model else "dream:default",
            generation_ms=gen_ms,
        )
        await db.set_active_branch(conv_id, draft_msg_id)
        msg = await db.get_message(draft_msg_id)
        await deps.send(conv_id, {"type": "stream_end", "message": dict(msg)})
        preview = full_text.replace("#", "").replace("*", "").strip()[:120]
        await deps.broadcast({"type": "branch_landed", "conv_id": conv_id,
                              "conv_title": conv.get("title", "Conversation"),
                              "message_id": draft_msg_id, "preview": preview})

    except asyncio.CancelledError:
        await deps.finalize_stopped(
            conv_id,
            draft_msg_id,
            partial_text=full_text,
            content_blocks=content_blocks,
            model_used=f"dream:{model}" if "model" in locals() and model else "dream:default",
            generation_ms=int((time.time() - start_t) * 1000),
        )
        raise
    except Exception as e:
        if draft_msg_id and (full_text.strip() or content_blocks):
            try:
                await db.update_message_content(
                    draft_msg_id,
                    content=full_text,
                    content_blocks=json.dumps(content_blocks) if content_blocks else None,
                )
            except Exception:
                pass
        elif draft_msg_id:
            await db.delete_branch(draft_msg_id)
        print(f"[Dream] completion error conv={conv_id}: {e}")
        await deps.send(conv_id, {"type": "error", "error": str(e)})
    finally:
        gen_key = getattr(asyncio.current_task(), "_gen_key", None)
        if gen_key:
            deps.active_generations.pop(gen_key, None)
            deps.snapshots.pop(gen_key, None)
        await deps.send_idle(conv_id)
