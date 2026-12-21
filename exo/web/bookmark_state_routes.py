"""Bookmarks, branch pins, notification dismissals, state cards, and backstage HTTP routes.

Main supplies the shared database and live Config instance so per-conversation
state card seeding and pin/bookmark operations retain their exact contracts.
"""

import json
import os

from fastapi import APIRouter, HTTPException

from exo.workspace.character_loader import (
    load_character,
    load_lore_entry,
    load_persona,
)


def _branch_pin_label(data: dict) -> str:
    label = data.get("label", "")
    if not isinstance(label, str):
        raise HTTPException(status_code=400, detail="label must be a string")
    label = label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="label is required")
    if len(label) > 120:
        raise HTTPException(
            status_code=400, detail="label must be 120 characters or fewer"
        )
    return label


def create_bookmark_state_router(*, database, config) -> APIRouter:
    """Compose bookmark, branch-pin, state-card, and backstage routes."""
    router = APIRouter()

    # ── Bookmarks & Notification Dismissals ──

    @router.get("/api/bookmarks")
    async def api_get_all_bookmarks():
        return await database.get_all_bookmarks()

    @router.get("/api/agent-notification-dismissals")
    async def api_agent_notification_dismissals():
        return await database.get_agent_notification_dismissals()

    @router.post("/api/agent-notification-dismissals")
    async def api_dismiss_agent_notifications(data: dict):
        keys = data.get("keys")
        conv_id = data.get("conversation_id")
        if keys is not None:
            if (
                not isinstance(keys, list)
                or len(keys) > 2048
                or any(not isinstance(key, str) or len(key) > 512 for key in keys)
            ):
                raise HTTPException(status_code=422, detail="Invalid notification keys")
            await database.dismiss_agent_notifications(keys)
        if conv_id is not None:
            if isinstance(conv_id, bool) or not isinstance(conv_id, int) or conv_id <= 0:
                raise HTTPException(status_code=422, detail="Invalid conversation_id")
            await database.dismiss_conversation_agent_notifications(conv_id)
        if keys is None and conv_id is None:
            raise HTTPException(status_code=422, detail="Invalid notification keys")
        return await database.get_agent_notification_dismissals()

    @router.get("/api/bookmarks/{bookmark_id}/message")
    async def api_bookmark_message(bookmark_id: int):
        bookmarks = await database.get_all_bookmarks()
        bookmark = next(
            (item for item in bookmarks if item["id"] == bookmark_id), None
        )
        if bookmark is None:
            raise HTTPException(status_code=404, detail="Pin not found")
        message = await database.get_message(bookmark["message_id"])
        if (
            message is None
            or message["conversation_id"] != bookmark["conversation_id"]
        ):
            raise HTTPException(status_code=404, detail="Message not found")
        return message

    @router.get("/api/conversations/{conv_id}/bookmarks")
    async def api_get_bookmarks(conv_id: int):
        return await database.get_bookmarks(conv_id)

    @router.post("/api/conversations/{conv_id}/bookmarks")
    async def api_add_bookmark(conv_id: int, data: dict):
        return await database.add_bookmark(
            conv_id,
            data["message_id"],
            data.get("branch_name", ""),
            data.get("description", ""),
        )

    @router.put("/api/bookmarks/{bookmark_id}")
    async def api_update_bookmark(bookmark_id: int, data: dict):
        return await database.update_bookmark(
            bookmark_id, data.get("description", "")
        )

    @router.delete("/api/bookmarks/{bookmark_id}")
    async def api_delete_bookmark(bookmark_id: int):
        await database.delete_bookmark(bookmark_id)
        return {"ok": True}

    # ── Branch Pins ──

    @router.get("/api/conversations/{conv_id}/branch-pins")
    async def api_get_branch_pins(conv_id: int):
        return await database.get_branch_pins(conv_id)

    @router.post("/api/conversations/{conv_id}/branch-pins")
    async def api_add_branch_pin(conv_id: int, data: dict):
        message_id = data.get("message_id")
        if not isinstance(message_id, int) or isinstance(message_id, bool):
            raise HTTPException(
                status_code=400, detail="message_id must be an integer"
            )
        pin = await database.add_branch_pin(
            conv_id, message_id, _branch_pin_label(data)
        )
        if not pin:
            raise HTTPException(
                status_code=404, detail="message not found in this conversation"
            )
        return pin

    @router.put("/api/branch-pins/{pin_id}")
    async def api_update_branch_pin(pin_id: int, data: dict):
        pin = await database.update_branch_pin(pin_id, _branch_pin_label(data))
        if not pin:
            raise HTTPException(status_code=404, detail="branch pin not found")
        return pin

    @router.delete("/api/branch-pins/{pin_id}")
    async def api_delete_branch_pin(pin_id: int):
        if not await database.delete_branch_pin(pin_id):
            raise HTTPException(status_code=404, detail="branch pin not found")
        return {"ok": True}

    # ── State Cards & Backstage ──

    @router.get("/api/state-schemas")
    async def api_get_state_schemas():
        return await database.get_state_schemas()

    @router.get("/api/conversations/{conv_id}/state")
    async def api_get_state_cards(conv_id: int, schema_id: str = None):
        return await database.get_state_cards(conv_id, schema_id)

    @router.post("/api/conversations/{conv_id}/state")
    async def api_create_state_card(conv_id: int, data: dict):
        return await database.create_state_card(
            conv_id,
            data["schema_id"],
            data["label"],
            data.get("data", {}),
            data.get("is_readonly", False),
        )

    @router.put("/api/state/{card_id}")
    async def api_update_state_card(card_id: int, data: dict):
        return await database.update_state_card(card_id, data.get("data", {}))

    @router.delete("/api/state/{card_id}")
    async def api_delete_state_card(card_id: int):
        await database.delete_state_card(card_id)
        return {"ok": True}

    # Conversation-scoped variants — used by the backstage MCP server so a
    # compromised agent can't mutate cards in other conversations by guessing ids.
    @router.put("/api/conversations/{conv_id}/state/{card_id}")
    async def api_update_scoped_state_card(
        conv_id: int, card_id: int, data: dict
    ):
        existing = (
            await database.get_state_card(card_id)
            if hasattr(database, "get_state_card")
            else None
        )
        if existing is None:
            # Fallback: fetch via the conversation list
            all_cards = await database.get_state_cards(conv_id)
            existing = next(
                (c for c in all_cards if c.get("id") == card_id), None
            )
        if not existing or existing.get("conversation_id") != conv_id:
            raise HTTPException(404, "Card not found in this conversation")
        return await database.update_state_card(card_id, data.get("data", {}))

    @router.delete("/api/conversations/{conv_id}/state/{card_id}")
    async def api_delete_scoped_state_card(conv_id: int, card_id: int):
        all_cards = await database.get_state_cards(conv_id)
        if not any(c.get("id") == card_id for c in all_cards):
            raise HTTPException(404, "Card not found in this conversation")
        await database.delete_state_card(card_id)
        return {"ok": True}

    @router.get("/api/conversations/{conv_id}/branch-state/{msg_id}")
    async def api_get_branch_state(conv_id: int, msg_id: int):
        """Get effective state for a specific branch point (base + deltas)."""
        return await database.get_branch_state(conv_id, msg_id)

    @router.post("/api/conversations/{conv_id}/backstage")
    async def api_get_or_create_backstage(conv_id: int):
        """Return the backstage conversation for this parent, creating on first call."""
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        if conv.get("backstage_parent_id"):
            raise HTTPException(
                400, "Cannot create backstage of a backstage conversation"
            )
        return await database.get_or_create_backstage(conv_id)

    @router.post("/api/conversations/{conv_id}/state/seed")
    async def api_seed_state_cards(conv_id: int):
        """Auto-seed state cards from the conversation's character, persona, and lore."""
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")

        cards_created = []

        # Seed from character — prefer Tier 1 global state cards, fallback to text extraction
        if conv.get("character_id"):
            char_id = conv["character_id"]
            global_cards = await database.get_character_state_cards(char_id)
            if global_cards:
                # Copy Tier 1 → Tier 2
                count = await database.copy_character_state_to_conversation(
                    char_id, conv_id
                )
                if count:
                    cards_created.extend(
                        await database.get_state_cards(conv_id)
                    )
            else:
                # Fallback: extract from character text
                char = load_character(
                    os.path.join(config.characters_dir, f"{char_id}.md")
                )
                if char:
                    card = await database.create_state_card(
                        conv_id,
                        "character_state",
                        char.get("name", "Character"),
                        {
                            "personality": char.get("personality", ""),
                            "appearance": "",
                            "current_mood": "",
                            "current_goal": "",
                            "physical_state": "",
                            "speech_pattern": "",
                            "relationship_to_player": "",
                            "secrets": "",
                        },
                    )
                    if card:
                        cards_created.append(card)
                    if char.get("scenario"):
                        scene = await database.create_state_card(
                            conv_id,
                            "scene_state",
                            "current",
                            {
                                "location": "",
                                "time_of_day": "",
                                "atmosphere": "",
                                "characters_present": "",
                                "recent_events": char["scenario"],
                                "tension_level": "",
                            },
                        )
                        if scene:
                            cards_created.append(scene)

        # Seed persona as persona_state card
        if conv.get("persona_id"):
            persona = load_persona(
                os.path.join("personas", f"{conv['persona_id']}.md")
            )
            if persona:
                card = await database.create_state_card(
                    conv_id,
                    "persona_state",
                    persona["name"],
                    {
                        "description": persona.get("content", ""),
                        "appearance": "",
                        "goals": "",
                    },
                )
                if card:
                    cards_created.append(card)

        # Seed from lore
        if conv.get("lore_ids"):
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
                    card = await database.create_state_card(
                        conv_id,
                        "lore",
                        entry["name"],
                        {
                            "content": entry["content"],
                        },
                        is_readonly=True,
                    )
                    if card:
                        cards_created.append(card)

        return {"seeded": len(cards_created), "cards": cards_created}

    return router
