"""Character, persona, lore and global character-state HTTP routes.

File formats stay owned by character_loader; state cards use the shared database
module. The supplied config remains live so directory setting changes take effect
without rebuilding the router. Relative persona/lore paths retain their existing
working-directory semantics.
"""

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

from exo.core import database as db
from exo.core.config import Config
from exo.workspace.character_loader import (
    load_all_characters, load_character, save_character, delete_character,
    load_all_personas, save_persona, delete_persona,
    load_all_lore, save_lore, delete_lore,
    resolve_resource_path,
)


def _require_resource_path(directory: str, item_id: str) -> Path:
    try:
        return resolve_resource_path(directory, item_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def create_resource_router(*, config: Config) -> APIRouter:
    """Compose resource routes without importing the running Main entry point."""
    router = APIRouter()

    @router.get("/api/characters")
    async def api_characters():
        chars = load_all_characters(config.characters_dir)
        return chars


    @router.post("/api/characters")
    async def api_create_character(data: dict):
        if not data.get("name", "").strip():
            raise HTTPException(400, "Character name is required")
        try:
            char = save_character(config.characters_dir, data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not char:
            raise HTTPException(500, "Failed to save character")
        return char


    @router.put("/api/characters/{char_id}")
    async def api_update_character(char_id: str, data: dict):
        _require_resource_path(config.characters_dir, char_id)
        if not data.get("name", "").strip():
            raise HTTPException(400, "Character name is required")
        payload = {**data, "id": char_id}
        try:
            char = save_character(config.characters_dir, payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not char:
            raise HTTPException(500, "Failed to save character")
        return char


    @router.delete("/api/characters/{char_id}")
    async def api_delete_character(char_id: str):
        try:
            deleted = delete_character(config.characters_dir, char_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Character not found")
        return {"ok": True}


    # ── Character State Cards (Tier 1) ──


    @router.get("/api/characters/{char_id}/state")
    async def api_get_character_state(char_id: str):
        _require_resource_path(config.characters_dir, char_id)
        return await db.get_character_state_cards(char_id)


    @router.post("/api/characters/{char_id}/state")
    async def api_create_character_state(char_id: str, data: dict):
        _require_resource_path(config.characters_dir, char_id)
        return await db.create_character_state_card(
            char_id,
            data["schema_id"],
            data["label"],
            data.get("data", {}),
            data.get("is_readonly", False),
        )


    @router.put("/api/character-state/{card_id}")
    async def api_update_character_state(card_id: int, data: dict):
        return await db.update_character_state_card(card_id, data.get("data", {}))


    @router.delete("/api/character-state/{card_id}")
    async def api_delete_character_state(card_id: int):
        await db.delete_character_state_card(card_id)
        return {"ok": True}


    @router.post("/api/characters/{char_id}/duplicate")
    async def api_duplicate_character(char_id: str):
        """Duplicate a character and its global state cards."""
        filepath = _require_resource_path(config.characters_dir, char_id)
        char = load_character(str(filepath), base_dir=config.characters_dir)
        if not char:
            raise HTTPException(404, "Character not found")
        # Generate unique ID
        base_name = char["name"] + " Copy"
        new_data = {**char, "name": base_name, "id": None}  # id=None → auto-slug
        try:
            new_char = save_character(config.characters_dir, new_data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not new_char:
            raise HTTPException(500, "Failed to duplicate character")
        # Copy global state cards
        old_cards = await db.get_character_state_cards(char_id)
        for card in old_cards:
            card_data = (
                json.loads(card["data"]) if isinstance(card["data"], str) else card["data"]
            )
            await db.create_character_state_card(
                new_char["id"],
                card["schema_id"],
                card["label"],
                card_data,
                card.get("is_readonly", False),
            )
        return new_char


    # ── Personas ──


    @router.get("/api/personas")
    async def api_personas():
        return load_all_personas("personas")


    @router.post("/api/personas")
    async def api_create_persona(data: dict):
        if not data.get("name", "").strip():
            raise HTTPException(400, "Persona name is required")
        try:
            persona = save_persona("personas", data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not persona:
            raise HTTPException(500, "Failed to save persona")
        return persona


    @router.put("/api/personas/{persona_id}")
    async def api_update_persona(persona_id: str, data: dict):
        _require_resource_path("personas", persona_id)
        if not data.get("name", "").strip():
            raise HTTPException(400, "Persona name is required")
        payload = {**data, "id": persona_id}
        try:
            persona = save_persona("personas", payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not persona:
            raise HTTPException(500, "Failed to save persona")
        return persona


    @router.delete("/api/personas/{persona_id}")
    async def api_delete_persona(persona_id: str):
        try:
            deleted = delete_persona("personas", persona_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Persona not found")
        return {"ok": True}


    # ── Lore ──


    @router.get("/api/lore")
    async def api_lore():
        return load_all_lore("lore")


    @router.post("/api/lore")
    async def api_create_lore(data: dict):
        if not data.get("name", "").strip():
            raise HTTPException(400, "Lore entry name is required")
        try:
            entry = save_lore("lore", data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not entry:
            raise HTTPException(500, "Failed to save lore entry")
        return entry


    @router.put("/api/lore/{lore_id}")
    async def api_update_lore(lore_id: str, data: dict):
        _require_resource_path("lore", lore_id)
        if not data.get("name", "").strip():
            raise HTTPException(400, "Lore entry name is required")
        payload = {**data, "id": lore_id}
        try:
            entry = save_lore("lore", payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not entry:
            raise HTTPException(500, "Failed to save lore entry")
        return entry


    @router.delete("/api/lore/{lore_id}")
    async def api_delete_lore(lore_id: str):
        try:
            deleted = delete_lore("lore", lore_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Lore entry not found")
        return {"ok": True}


    return router
