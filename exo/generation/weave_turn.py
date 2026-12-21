"""Weave (local llama) turn: original single-pass generation."""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, MutableMapping

from exo.context.context_manager import get_context_for_generation
from exo.core import database as db
from exo.core.config import config
from exo.generation import compaction_markers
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
    active_generations: MutableMapping
    snapshots: MutableMapping
    stream_chat: Callable[..., Any]
    minimal_ooda_enabled: Callable[..., Awaitable[None]]
    minimal_weave_system_prompt: Callable[..., Awaitable[None]]
    truthy_setting: Callable[..., Awaitable[None]]


async def run_weave_generation(
    websocket, conv_id: int, conv: dict, data: dict, *, deps: TurnDeps
):
    """Handle Weave (local llama) generation — original logic."""
    draft_msg_id = None
    full_response = ""
    first_response_ms = None
    try:
        action = data.get("action")
        parent_id = data.get("parent_id")
        print(
            f"[GEN] _handle_weave_generation called: action={action} parent_id={parent_id} conv_id={conv_id}"
        )
        print(f"[GEN] conv={conv}")

        if parent_id is None:
            raise ValueError("Weave generation requires an explicit parent message")
        system_only = bool(conv) and deps.truthy_setting(conv.get("system_only"))
        character = None
        if (not system_only) and conv and conv.get("character_id"):
            char_path = os.path.join(
                config.characters_dir, f"{conv['character_id']}.md"
            )
            print(
                f"[GEN] Loading character from: {char_path} (exists={os.path.exists(char_path)})"
            )
            character = load_character(char_path)
            print(
                f"[GEN] Character loaded: name={character.get('name') if character else 'NONE'}, personality_len={len(character.get('personality','')) if character else 0}, scenario_len={len(character.get('scenario','')) if character else 0}"
            )
        else:
            print(
                f"[GEN] No character_id on conv! character_id={conv.get('character_id') if conv else 'NO CONV'} system_only={system_only}"
            )

        # Get style nudge from conversation settings (user-selected, not rotating)
        style_nudge_name = "Natural" if system_only else (conv.get("style_nudge", "Natural") if conv else "Natural")
        nudge_index = 0
        for i, nudge in enumerate(STYLE_NUDGES):
            if nudge["name"] == style_nudge_name:
                nudge_index = i
                break

        # Load persona if set
        persona = None
        if (not system_only) and conv and conv.get("persona_id"):
            persona_path = os.path.join("personas", f"{conv['persona_id']}.md")
            persona = load_persona(persona_path)
            print(
                f"[GEN] Persona: id={conv['persona_id']} path={persona_path} loaded={'yes' if persona else 'NO'}"
            )
        else:
            print(f"[GEN] No persona_id set on conversation")

        # Load lore entries if set
        lore_entries = []
        if (not system_only) and conv and conv.get("lore_ids"):
            import json as _json

            try:
                lore_ids = (
                    _json.loads(conv["lore_ids"])
                    if isinstance(conv["lore_ids"], str)
                    else conv["lore_ids"]
                )
            except (ValueError, TypeError):
                lore_ids = []
            for lid in lore_ids:
                entry = load_lore_entry(os.path.join("lore", f"{lid}.md"))
                if entry:
                    lore_entries.append(entry)

        # Get context (with potential compactification)
        # For regenerate, truncate context to parent_id so we don't include
        # the old response we're regenerating
        context = await get_context_for_generation(conv_id, character, leaf_id=parent_id)
        if action == "regenerate" and parent_id is not None:
            context["verbatim_messages"] = [
                m for m in context["verbatim_messages"] if m["id"] <= parent_id
            ]

        # Run repetition analysis on recent assistant messages
        # Build system prompt (use custom scene if set)
        custom_scene = None if system_only else (conv.get("custom_scene") if conv else None)
        if system_only:
            system_prompt = deps.minimal_weave_system_prompt(conv)
        else:
            system_prompt = build_system_prompt(
                character=character,
                style_nudge_index=nudge_index,
                scenario_override=custom_scene,
            )

        # Assemble full prompt (persona + lore injected as user turn)
        from exo.roleplay import weave_settings
        from exo.roleplay import weave_runtime
        from exo.roleplay import weave_store
        local_settings = weave_settings.resolve(conv, data.get("weave_settings"))
        if not system_only:
            local_settings = weave_settings.with_derived_cast(local_settings, character, persona)
        _explicit_rp = weave_settings.validate(conv.get("weave_settings") or {})
        explicit = set(_explicit_rp) | set(weave_settings.validate(data.get("weave_settings") or {}))
        writing_contract = weave_settings.writing_contract(
            local_settings, character=character, persona=persona, minimal=system_only, explicit=explicit)
        if writing_contract:
            system_prompt += "\n\n" + writing_contract
        example_msgs = [] if system_only else (character.get("example_messages", []) if character else [])
        messages = assemble_prompt(
            system_prompt=system_prompt,
            example_messages=example_msgs,
            summary=context.get("summary"),
            conversation_messages=context["verbatim_messages"],
            persona=persona,
            lore_entries=lore_entries,
        )

        # Debug: log assembled prompt
        print(f"[GEN] System prompt length: {len(system_prompt)}")
        print(f"[GEN] System prompt preview: {system_prompt[:300]}...")
        print(f"[GEN] Total messages in prompt: {len(messages)}")
        print(
            f"[GEN] Context verbatim_messages count: {len(context['verbatim_messages'])}"
        )
        for i, m in enumerate(messages):
            print(f"[GEN]   msg[{i}] role={m['role']} len={len(m['content'])}")

        # Send context info — use actual assembled prompt token count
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

        # Stream the response
        weave_model = conv.get("local_model") or config.llama_model or ""
        await db.update_message_content(draft_msg_id, cc_model_used=weave_model)
        print(
            f"[GEN] Starting generation for conv={conv_id} parent={parent_id} model={config.llama_model}"
        )
        await deps.send(
            conv_id,
            {
                "type": "stream_start",
                "parent_id": parent_id,
                "draft_msg_id": draft_msg_id,
                "local_model": weave_model,
            },
        )

        # Initialize live snapshot for Weave generation
        import time as _time
        _weave_start_t = _time.time()

        _gen_key_local = getattr(asyncio.current_task(), "_gen_key", None)
        if _gen_key_local:
            deps.update_snapshot(
                _gen_key_local,
                full_text="",
                content_blocks=[],
                started_at=_time.time(),
                draft_msg_id=draft_msg_id,
                parent_id=parent_id,
                cc_model=weave_model or "",
                mode="weave",
            )

        from exo.providers import llama_client as _llama_client
        await deps.record_attestation(
            conv_id,
            draft_msg_id,
            parent_id,
            _llama_client.configured_completion_attestation(weave_model),
            _gen_key_local,
        )

        full_response = ""
        _thinking_buffer = ""
        content_blocks: list[dict] = []
        current_block: dict | None = None
        total_input_tokens = 0
        total_output_tokens = 0
        weave_model = weave_model or None
        weave_max_tokens = int(getattr(config, "weave_max_tokens", None) or getattr(config, "max_tokens", 2048) or 2048)
        local_run = None
        if not (_llama_client._is_dream_model(weave_model) or _llama_client.openrouter_client.is_openrouter_model(weave_model)):
            local_run = weave_runtime.WeaveRun(
                conv, context["verbatim_messages"], messages, data.get("weave_settings"),
                world=bool(not system_only and deps.truthy_setting(conv.get("ooda_enabled"))),
                cast=local_settings.get("cast"))
            local_events = local_run.events()
        else:
            if conv.get("weave_settings") not in (None, "{}", "") or data.get("weave_settings"):
                raise ValueError("New Weave controls require llama-server; reset overrides for this backend")
            local_events = deps.stream_chat(messages, model=weave_model, max_tokens=weave_max_tokens)
        async for item in local_events:
            if isinstance(item, dict):
                if item.get("type") == "model_attestation":
                    await deps.record_attestation(
                        conv_id,
                        draft_msg_id,
                        parent_id,
                        item.get("model_attestation"),
                        _gen_key_local,
                    )
                elif item.get("type") == "compact_boundary":
                    await compaction_markers.insert_marker(
                        db, conv_id, compaction_markers.marker_text("weave"),
                        parent_id=parent_id, anchor_message_id=draft_msg_id,
                        deps=deps, harness="weave",
                    )
                elif item.get("type") == "thinking_delta":
                    if item.get("text"):
                        first_response_ms = await deps.record_first_response(
                            conv_id, draft_msg_id, _gen_key_local, _weave_start_t, first_response_ms,
                        )
                    _thinking_buffer += item["text"]
                    if current_block and current_block.get("type") == "thinking":
                        current_block["text"] += item["text"]
                    else:
                        current_block = {"type": "thinking", "text": item["text"]}
                        content_blocks.append(current_block)
                    await deps.send(
                        conv_id, {"type": "thinking_chunk", "content": item["text"]}
                    )
                    if _gen_key_local:
                        deps.update_snapshot(
                            _gen_key_local,
                            full_text=full_response,
                            content_blocks=content_blocks,
                            input_tokens=total_input_tokens,
                            output_tokens=total_output_tokens,
                        )
                else:
                    # thinking_start, thinking_end, usage — forward as-is
                    if item.get("type") == "usage":
                        total_input_tokens = int(item.get("input_tokens") or total_input_tokens or 0)
                        total_output_tokens = int(item.get("output_tokens") or total_output_tokens or 0)
                        await db.update_message_content(draft_msg_id, turn_input_tokens=total_input_tokens,
                                                        turn_output_tokens=total_output_tokens)
                    await deps.send(conv_id, item)
                continue
            if item:
                first_response_ms = await deps.record_first_response(
                    conv_id, draft_msg_id, _gen_key_local, _weave_start_t, first_response_ms,
                )
            full_response += item
            if current_block and current_block.get("type") == "text":
                current_block["text"] += item
            else:
                current_block = {"type": "text", "text": item}
                content_blocks.append(current_block)
            await deps.send(
                conv_id,
                {
                    "type": "stream_chunk",
                    "content": item,
                },
            )
            # Keep live snapshot in sync
            if _gen_key_local:
                deps.update_snapshot(
                    _gen_key_local,
                    full_text=full_response,
                    content_blocks=content_blocks,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                )

        # Strip thinking blocks from models that include tags in their content field
        # (qwen3 uses <think>.../», DeepSeek/llama.cpp uses <think>...</think>)
        import re as _re

        cleaned = _re.sub(r"<think>[\s\S]*?</think>\s*", "", full_response)
        cleaned = _re.sub(r"<think>[\s\S]*?</think>\s*", "", cleaned).strip()
        if cleaned:
            full_response = cleaned

        # If response is empty, send error instead of saving empty message
        if not full_response.strip() and content_blocks:
            full_response = "[No visible response]"
            if current_block and current_block.get("type") == "text":
                current_block["text"] += full_response
            else:
                content_blocks.append({"type": "text", "text": full_response})

        if not full_response.strip():
            print(
                f"[WARN] Empty response. Raw length={len(full_response)} Cleaned length={len(cleaned)}"
            )
            if draft_msg_id:
                await db.delete_branch(draft_msg_id)
            await deps.send(
                conv_id,
                {
                    "type": "error",
                    "error": "Model returned an empty response — try again",
                },
            )
            return

        # Update draft with final content
        _weave_gen_ms = int((_time.time() - _weave_start_t) * 1000)
        final_fields = dict(content_blocks=json.dumps(content_blocks) if content_blocks else None,
                            turn_input_tokens=total_input_tokens, turn_output_tokens=total_output_tokens,
                            cc_model_used=weave_model, generation_ms=_weave_gen_ms)
        if local_run and local_run.world_enabled:
            await local_run.assert_current()
            await weave_store.finalize(local_run.snapshot, local_run.world["revision"], draft_msg_id,
                                       full_response, local_run.pending, local_run.settings,
                                       local_run.metadata, **final_fields)
        elif local_run:
            await local_run.assert_current()
            await db.update_message_content(draft_msg_id, content=full_response,
                                            generation_metadata=json.dumps(local_run.metadata), **final_fields)
        else:
            await db.update_message_content(draft_msg_id, content=full_response, **final_fields)
        await db.set_active_branch(conv_id, draft_msg_id)
        msg = await db.get_message(draft_msg_id)
        await deps.send(
            conv_id,
            {
                "type": "stream_end",
                "message": dict(msg),
            },
        )
        conv_title = conv.get("title", "Conversation")
        preview = (full_response or "").replace("#", "").replace("*", "").strip()[:120]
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
            partial_text=full_response,
            content_blocks=locals().get("content_blocks"),
            model_used=locals().get("weave_model"),
            generation_ms=int(
                (_time.time() - locals().get("_weave_start_t", _time.time())) * 1000
            ),
        )
        raise
    except Exception as e:
        # Save partial content or clean up empty draft
        if draft_msg_id and full_response.strip():
            _weave_partial_ms = int((_time.time() - _weave_start_t) * 1000)
            await db.update_message_content(draft_msg_id, content=full_response, generation_ms=_weave_partial_ms)
        elif draft_msg_id:
            await db.delete_branch(draft_msg_id)
        print(f"[GEN] Weave generation error conv={conv_id}: {e}")
        await deps.send(conv_id, {"type": "error", "error": str(e)})
    finally:
        _gen_key = getattr(asyncio.current_task(), "_gen_key", None)
        if _gen_key:
            deps.active_generations.pop(_gen_key, None)
            deps.snapshots.pop(_gen_key, None)
        await deps.send_idle(conv_id)


