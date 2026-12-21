"""OODA-enhanced Weave turn: one structured pass plus repair fallback."""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, MutableMapping

from exo.context.context_manager import get_context_for_generation
from exo.core import database as db
from exo.core.config import config
from exo.generation import compaction_markers
from exo.roleplay.ooda_harness import build_ooda_system_prompt
from exo.roleplay.ooda_harness import execute_ooda_reads
from exo.roleplay.ooda_harness import extract_post_ooda_prose
from exo.roleplay.ooda_harness import parse_ooda_block
from exo.roleplay.ooda_harness import repair_ooda_block
from exo.roleplay.prompt_engine import STYLE_NUDGES
from exo.roleplay.prompt_engine import assemble_prompt
from exo.roleplay.prompt_engine import build_system_prompt
from exo.roleplay.prompt_engine import get_style_nudge
from exo.workspace.character_loader import load_character
from exo.workspace.character_loader import load_lore_entry
from exo.workspace.character_loader import load_persona
import asyncio
import json
import os
import time as _time


@dataclass(frozen=True)
class TurnDeps:
    """What this turn needs from the running server."""

    send: Callable[..., Awaitable[None]]
    broadcast: Callable[..., Awaitable[None]]
    create_draft: Callable[..., Awaitable[None]]
    finalize_stopped: Callable[..., Awaitable[None]]
    send_idle: Callable[..., Awaitable[None]]
    update_snapshot: Callable[..., Awaitable[None]]
    record_first_response: Callable[..., Awaitable[None]]
    record_attestation: Callable[..., Awaitable[None]]
    sync_chat: Callable[..., Awaitable[Any]]
    active_generations: MutableMapping
    snapshots: MutableMapping


async def run_ooda_generation(
    websocket, conv_id: int, conv: dict, data: dict, *, deps: TurnDeps
):
    """Handle OODA-enhanced Weave generation — single-pass with repair fallback."""
    import re as _re

    draft_msg_id = None
    final_prose = ""
    first_response_ms = None
    try:
        action = data.get("action")
        parent_id = data.get("parent_id")
        print(
            f"[OODA] Starting ooda_generation conv={conv_id} action={action} parent={parent_id}"
        )

        if parent_id is None:
            raise ValueError("OODA generation requires an explicit parent message")

        # ── Setup (same as weave) ──
        character = None
        if conv and conv.get("character_id"):
            char_path = os.path.join(
                config.characters_dir, f"{conv['character_id']}.md"
            )
            character = load_character(char_path)

        style_nudge_name = conv.get("style_nudge", "Natural") if conv else "Natural"
        nudge_index = 0
        for i, nudge in enumerate(STYLE_NUDGES):
            if nudge["name"] == style_nudge_name:
                nudge_index = i
                break

        persona = None
        if conv and conv.get("persona_id"):
            persona = load_persona(os.path.join("personas", f"{conv['persona_id']}.md"))

        lore_entries = []
        if conv and conv.get("lore_ids"):
            try:
                lore_ids = (
                    json.loads(conv["lore_ids"])
                    if isinstance(conv["lore_ids"], str)
                    else conv["lore_ids"]
                )
            except (ValueError, TypeError):
                lore_ids = []
            for lid in lore_ids:
                entry = load_lore_entry(os.path.join("lore", f"{lid}.md"))
                if entry:
                    lore_entries.append(entry)

        context = await get_context_for_generation(conv_id, character, leaf_id=parent_id)
        if action == "regenerate" and parent_id is not None:
            context["verbatim_messages"] = [
                m for m in context["verbatim_messages"] if m["id"] <= parent_id
            ]

        custom_scene = conv.get("custom_scene") if conv else None
        base_system = build_system_prompt(
            character=character,
            style_nudge_index=nudge_index,
            scenario_override=custom_scene,
        )

        # ── OODA enhancement: build system prompt with branch-aware state ──
        if parent_id:
            state_cards = await db.get_branch_state(conv_id, parent_id)
        else:
            state_cards = await db.get_state_cards(conv_id)
        global_cards = (
            await db.get_character_state_cards(conv.get("character_id", ""))
            if conv.get("character_id")
            else []
        )
        ooda_system = build_ooda_system_prompt(
            base_system, state_cards, global_cards=global_cards
        )

        example_msgs = character.get("example_messages", []) if character else []
        messages = assemble_prompt(
            system_prompt=ooda_system,
            example_messages=example_msgs,
            summary=context.get("summary"),
            conversation_messages=context["verbatim_messages"],
            persona=persona,
            lore_entries=lore_entries,
        )

        actual_tokens = sum(len(m["content"]) // 3 for m in messages)
        active_nudge = get_style_nudge(nudge_index)
        context_payload = {
            "type": "context_info",
            "total_tokens": actual_tokens,
            "was_compactified": context["was_compactified"],
            "style_nudge": active_nudge["name"],
            "parent_id": parent_id,
        }
        if context["was_compactified"]:
            context_payload["total_messages"] = context.get("total_messages")
            context_payload["verbatim_count"] = context.get("verbatim_count")
            context_payload["summarized_count"] = context.get("summarized_count")
            context_payload["summary_text"] = context.get("summary")
            # Auto-branch: insert a system marker at the compaction point
            marker = await compaction_markers.insert_marker(
                db, conv_id, compaction_markers.marker_text("weave"),
                parent_id=parent_id, deps=deps, harness="weave",
            )
            parent_id = marker["id"]
            context_payload["compaction_marker_id"] = marker["id"]
        await deps.send(conv_id, context_payload)

        # Create draft message in DB so it appears as ghost node on tree.
        draft_msg = await deps.create_draft(conv_id, conv, parent_id)
        draft_msg_id = draft_msg["id"]
        weave_model = conv.get("local_model") or config.llama_model or ""
        await db.update_message_content(draft_msg_id, cc_model_used=weave_model)
        _gen_key_local = getattr(asyncio.current_task(), "_gen_key", None)
        if _gen_key_local:
            deps.update_snapshot(
                _gen_key_local,
                full_text="",
                content_blocks=[],
                started_at=_time.time(),
                draft_msg_id=draft_msg_id,
                parent_id=parent_id,
                cc_model=weave_model,
                mode="weave-ooda",
            )

        from exo.providers.llama_client import configured_completion_attestation
        model_attestation = await deps.record_attestation(
            conv_id, draft_msg_id, parent_id,
            configured_completion_attestation(weave_model), _gen_key_local,
        )
        print(
            f"[OODA] System prompt: {len(ooda_system)} chars, {len(messages)} messages, {len(state_cards)} state cards"
        )
        await deps.send(
            conv_id,
            {
                "type": "stream_start",
                "parent_id": parent_id,
                "draft_msg_id": draft_msg_id,
                "local_model": weave_model,
                "model_attestation": model_attestation,
            },
        )
        _ooda_start_t = _time.time()

        # ── OODA pass (single-shot: model emits <ooda> block + prose together) ──
        print(f"[OODA] Generating OODA block + prose...")
        await deps.send(
            conv_id,
            {
                "type": "status",
                "text": "OODA: Observing and orienting...",
                "parent_id": parent_id,
            },
        )
        weave_model = weave_model or None
        ooda_max_tokens = int(getattr(config, "weave_max_tokens", None) or getattr(config, "max_tokens", 2048) or 2048)
        raw_pass1, usage_pass1 = await deps.sync_chat(
            messages,
            max_tokens=ooda_max_tokens,
            think=False,
            model=weave_model,
            return_usage=True,
        )
        if raw_pass1:
            # Non-streaming OODA can measure response arrival, not internal TTFT.
            first_response_ms = await deps.record_first_response(
                conv_id, draft_msg_id, _gen_key_local, _ooda_start_t, first_response_ms,
            )
        await deps.record_attestation(
            conv_id,
            draft_msg_id,
            parent_id,
            (usage_pass1 or {}).get("model_attestation"),
            _gen_key_local,
        )
        # Check if cancelled during the sync call
        if asyncio.current_task().cancelled():
            raise asyncio.CancelledError()
        cleaned_pass1 = _re.sub(r"<think>[\s\S]*?</think>", "", raw_pass1)
        cleaned_pass1 = _re.sub(r"<think>[\s\S]*?</think>\s*", "", cleaned_pass1).strip()
        print(f"[OODA] Generation done: {len(cleaned_pass1)} chars")
        print(f"[OODA] Raw OODA output:\n{cleaned_pass1[:1500]}")

        # Parse OODA block
        ooda = parse_ooda_block(cleaned_pass1)
        if ooda is None:
            # Fallback stage 1: regex-repair truncated/loose OODA tags so
            # state deltas aren't lost when the model omits </ooda> or emits
            # <update_state/> tags with no <ooda> wrapper.
            ooda = repair_ooda_block(cleaned_pass1)
            if ooda:
                print("[OODA] parse failed, repair_ooda_block recovered partial block")
                await deps.send(
                    conv_id,
                    {"type": "status",
                     "text": "OODA: recovered partial block (repair)",
                     "parent_id": parent_id},
                )

        if ooda:
            # Emit OODA steps as tool blocks for visibility
            if ooda["observe"]:
                tool_id = f"ooda-observe-{conv_id}"
                await deps.send(
                    conv_id,
                    {
                        "type": "tool_start",
                        "name": "OODA: Observe",
                        "tool_id": tool_id,
                        "ooda": True,
                    },
                )
                await deps.send(
                    conv_id,
                    {
                        "type": "tool_result",
                        "content": ooda["observe"],
                        "tool_id": tool_id,
                    },
                )
            if ooda["orient"]:
                tool_id = f"ooda-orient-{conv_id}"
                await deps.send(
                    conv_id,
                    {
                        "type": "tool_start",
                        "name": "OODA: Orient",
                        "tool_id": tool_id,
                        "ooda": True,
                    },
                )
                await deps.send(
                    conv_id,
                    {
                        "type": "tool_result",
                        "content": ooda["orient"],
                        "tool_id": tool_id,
                    },
                )
            if ooda["decide"]:
                tool_id = f"ooda-decide-{conv_id}"
                await deps.send(
                    conv_id,
                    {
                        "type": "tool_start",
                        "name": "OODA: Decide",
                        "tool_id": tool_id,
                        "ooda": True,
                    },
                )
                await deps.send(
                    conv_id,
                    {
                        "type": "tool_result",
                        "content": ooda["decide"],
                        "tool_id": tool_id,
                    },
                )

            resolved = await execute_ooda_reads(conv_id, ooda["reads"])
            print(
                f"[OODA] Resolved {len(resolved)} reads, applying {len(ooda['updates'])} updates, {len(ooda['creates'])} creates"
            )

            # State updates saved as branch deltas only (Tier 3) — base cards stay pristine
            # Notify client of the effective state change for this branch
            if ooda["updates"] or ooda["creates"]:
                await deps.send(
                    conv_id, {"type": "state_update", "updates": ooda["updates"]}
                )

        # ── Extract prose (single-pass: prose comes after </ooda> tag) ──
        final_prose = ""
        if ooda:
            final_prose = extract_post_ooda_prose(cleaned_pass1)
        if not final_prose:
            # No OODA block or no prose after it — use the whole output
            final_prose = cleaned_pass1
            # Strip closed ooda blocks
            final_prose = _re.sub(r"<ooda>[\s\S]*?</ooda>\s*", "", final_prose).strip()
            # Strip truncated/unclosed ooda blocks (model ran out of tokens)
            final_prose = _re.sub(r"<ooda>[\s\S]*$", "", final_prose).strip()

        # ── Fallback stage 2: second model pass when repair failed AND no prose ──
        # This is the only path that costs an extra model call. It fires when the
        # first pass produced neither a parseable OODA block nor any usable
        # prose — the rare total-malfunction case (e.g. model refused the OODA
        # format entirely). Keeps the common case single-pass.
        if not final_prose.strip() and not ooda:
            print("[OODA] Pass 1 produced no OODA block and no prose — running repair pass")
            await deps.send(
                conv_id,
                {"type": "status",
                 "text": "OODA: re-prompting (malformed output)...",
                 "parent_id": parent_id},
            )
            repair_messages = list(messages) + [{
                "role": "user",
                "content": (
                    "Your previous output did not contain a valid <ooda>...</ooda> block. "
                    "Emit a complete <ooda> block with <observe>, <orient>, <decide>, and any "
                    "<read_state>/<update_state>/<create_state> tags, followed by 1-3 "
                    "paragraphs of in-character prose. Do not include any other commentary."
                ),
            }]
            raw_pass2, usage_pass2 = await deps.sync_chat(
                repair_messages,
                max_tokens=ooda_max_tokens,
                think=False,
                model=weave_model,
                return_usage=True,
            )
            if raw_pass2:
                first_response_ms = await deps.record_first_response(
                    conv_id, draft_msg_id, _gen_key_local, _ooda_start_t, first_response_ms,
                )
            await deps.record_attestation(
                conv_id,
                draft_msg_id,
                parent_id,
                (usage_pass2 or {}).get("model_attestation"),
                _gen_key_local,
            )
            if asyncio.current_task().cancelled():
                raise asyncio.CancelledError()
            cleaned_pass2 = _re.sub(r"<think>[\s\S]*?</think>", "", raw_pass2)
            cleaned_pass2 = _re.sub(r"<think>[\s\S]*?</think>\s*", "", cleaned_pass2).strip()
            ooda2 = parse_ooda_block(cleaned_pass2)
            if ooda2 is None:
                ooda2 = repair_ooda_block(cleaned_pass2)
            if ooda2:
                ooda = ooda2
                resolved2 = await execute_ooda_reads(conv_id, ooda["reads"])
                print(
                    f"[OODA] Repair pass recovered: {len(resolved2)} reads, "
                    f"{len(ooda['updates'])} updates, {len(ooda['creates'])} creates"
                )
                if ooda["updates"] or ooda["creates"]:
                    await deps.send(
                        conv_id, {"type": "state_update", "updates": ooda["updates"]}
                    )
            final_prose = extract_post_ooda_prose(cleaned_pass2) if ooda else ""
            if not final_prose:
                final_prose = cleaned_pass2
                final_prose = _re.sub(r"<ooda>[\s\S]*?</ooda>\s*", "", final_prose).strip()
                final_prose = _re.sub(r"<ooda>[\s\S]*$", "", final_prose).strip()

        ooda_input_tokens = int((usage_pass1 or {}).get("input_tokens") or 0)
        ooda_output_tokens = int((usage_pass1 or {}).get("output_tokens") or 0)
        if "usage_pass2" in locals():
            ooda_input_tokens += int((usage_pass2 or {}).get("input_tokens") or 0)
            ooda_output_tokens += int((usage_pass2 or {}).get("output_tokens") or 0)
        if ooda_input_tokens or ooda_output_tokens:
            await deps.send(
                conv_id,
                {
                    "type": "usage",
                    "input_tokens": ooda_input_tokens,
                    "output_tokens": ooda_output_tokens,
                },
            )

        # Stream prose to client
        for i in range(0, len(final_prose), 8):
            await deps.send(
                conv_id, {"type": "stream_chunk", "content": final_prose[i : i + 8]}
            )

        if not final_prose.strip():
            if ooda:
                # OODA analysis succeeded but no prose — save analysis summary as content
                summary_parts = []
                if ooda.get("observe"):
                    summary_parts.append(f"*{ooda['observe'][:200]}*")
                if ooda.get("orient"):
                    summary_parts.append(f"*{ooda['orient'][:200]}*")
                final_prose = (
                    "\n\n".join(summary_parts)
                    if summary_parts
                    else "[OODA analysis completed but no prose generated — try regenerating]"
                )
                for i in range(0, len(final_prose), 8):
                    await deps.send(
                        conv_id,
                        {"type": "stream_chunk", "content": final_prose[i : i + 8]},
                    )
            else:
                if draft_msg_id:
                    await db.delete_branch(draft_msg_id)
                await deps.send(
                    conv_id,
                    {
                        "type": "error",
                        "error": "Model returned an empty response — try regenerating",
                    },
                )
                return

        # Update draft with final content
        _ooda_gen_ms = int((_time.time() - _ooda_start_t) * 1000)
        await db.update_message_content(
            draft_msg_id,
            content=final_prose,
            turn_input_tokens=ooda_input_tokens,
            turn_output_tokens=ooda_output_tokens,
            cc_model_used=weave_model,
            generation_ms=_ooda_gen_ms,
        )
        await db.set_active_branch(conv_id, draft_msg_id)
        msg = await db.get_message(draft_msg_id)
        # Save branch-level state deltas (Tier 3)
        if ooda and ooda.get("updates"):
            await db.save_state_deltas(draft_msg_id, ooda["updates"])
        await deps.send(conv_id, {"type": "stream_end", "message": dict(msg)})
        conv_title = conv.get("title", "Conversation")
        preview = (final_prose or "").replace("#", "").replace("*", "").strip()[:120]
        await deps.broadcast(
            {
                "type": "branch_landed",
                "conv_id": conv_id,
                "conv_title": conv_title,
                "message_id": draft_msg_id,
                "preview": preview,
            }
        )

    except asyncio.CancelledError:
        await deps.finalize_stopped(
            conv_id,
            draft_msg_id,
            partial_text=final_prose,
            model_used=locals().get("weave_model"),
            generation_ms=int(
                (_time.time() - locals().get("_ooda_start_t", _time.time())) * 1000
            ),
        )
        raise
    except Exception as e:
        if draft_msg_id and final_prose and final_prose.strip():
            await db.update_message_content(draft_msg_id, content=final_prose)
        elif draft_msg_id:
            await db.delete_branch(draft_msg_id)
        print(f"[OODA] Generation error conv={conv_id}: {e}")
        import traceback

        traceback.print_exc()
        await deps.send(conv_id, {"type": "error", "error": str(e)})
    finally:
        _gen_key = getattr(asyncio.current_task(), "_gen_key", None)
        if _gen_key:
            deps.active_generations.pop(_gen_key, None)
            deps.snapshots.pop(_gen_key, None)
        await deps.send_idle(conv_id)


