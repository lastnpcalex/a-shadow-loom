"""Conversation, character, persona, and lore export/import plus file upload HTTP routes.

Main supplies the shared database and live Config instance so `config.upload_dir`
and `config.characters_dir` resolve per request, including when tests monkeypatch
`config.upload_dir`.
"""

import json
import os
from pathlib import Path
import unicodedata
import uuid

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from exo.workspace.character_loader import (
    load_character,
    load_lore_entry,
    load_persona,
    resolve_resource_path,
)


def _require_resource_path(directory: str, item_id: str) -> Path:
    try:
        return resolve_resource_path(directory, item_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _require_import_path(directory: str, raw_filename: str | None) -> tuple[str, Path]:
    name = raw_filename or ""
    if (
        not name
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or ":" in name
        or ".." in name
    ):
        raise HTTPException(400, "Invalid resource filename")
    stem = Path(name).stem
    return stem, _require_resource_path(directory, stem)

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_TEXT_EXTS = {
    ".md",
    ".txt",
    ".pdf",
    ".json",
    ".csv",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".css",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".sh",
    ".bat",
    ".ps1",
    ".log",
    ".rst",
    ".tex",
    ".r",
    ".sql",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".pptx",
    ".ppt",
}
_ALLOWED_EXTS = _IMAGE_EXTS | _TEXT_EXTS


def create_transfer_router(*, database, config) -> APIRouter:
    """Compose export/import and attachment upload routes."""
    router = APIRouter()

    # ── Export / Import ──

    @router.get("/api/conversations/{conv_id}/export")
    async def api_export_conversation(conv_id: int):
        """Export a conversation with all messages as JSON."""
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        await database.get_conversation_tree(conv_id)
        # Get full message content (tree only has preview)
        full_db = await database.get_db()
        rows = await full_db.execute_fetchall(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at",
            (conv_id,),
        )
        messages = [dict(r) for r in rows]
        export = {
            "type": "loom_conversation",
            "version": 1,
            "conversation": dict(conv),
            "messages": messages,
        }
        # Sanitize filename for HTTP header (ASCII only)
        safe_title = unicodedata.normalize(
            "NFKD", conv["title"] or "conversation"
        )
        safe_title = (
            safe_title.encode("ascii", "ignore").decode("ascii").strip()
            or "conversation"
        )
        return JSONResponse(
            export,
            headers={
                "Content-Disposition": f'attachment; filename="{safe_title}.json"'
            },
        )

    @router.post("/api/conversations/import")
    async def api_import_conversation(file: UploadFile = File(...)):
        """Import a conversation from JSON."""
        content = await file.read()
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            raise HTTPException(400, "Invalid JSON")

        if data.get("type") != "loom_conversation":
            raise HTTPException(400, "Not a Loom conversation export")

        # A marker can be newer than the reply beneath it. Validate and order
        # by ancestry before creating anything, including for older exports.
        pending = {msg["id"]: msg for msg in data.get("messages", [])}
        ordered = []
        seen = set()
        while pending:
            ready = [msg for msg in pending.values()
                     if msg.get("parent_id") is None or msg["parent_id"] in seen]
            if not ready:
                raise HTTPException(400, "Conversation has missing or cyclic message parents")
            for msg in ready:
                ordered.append(msg)
                seen.add(msg["id"])
                del pending[msg["id"]]

        conv_data = data["conversation"]
        new_conv = await database.create_conversation(
            conv_data.get("title", "Imported"),
            conv_data.get("character_id"),
            mode=conv_data.get("mode") or "weave",
        )
        # Update optional fields
        fields = {}
        for key in (
            "persona_id",
            "lore_ids",
            "style_nudge",
            "custom_scene",
            "system_only",
            "system_prompt",
        ):
            if key in conv_data:
                fields[key] = conv_data[key]
        if fields:
            await database.update_conversation_fields(new_conv["id"], **fields)

        # Import messages, mapping old IDs to new
        id_map = {}
        active_leaf = None
        active_ids = {msg["id"] for msg in ordered if msg.get("is_active")}
        active_parents = {msg.get("parent_id") for msg in ordered if msg["id"] in active_ids}
        for msg in ordered:
            new_parent = (
                id_map.get(msg.get("parent_id")) if msg.get("parent_id") else None
            )
            new_msg = await database.add_message(
                new_conv["id"],
                msg["role"],
                msg.get("content", ""),
                parent_id=new_parent,
                image_path=msg.get("image_path"),
            )
            id_map[msg["id"]] = new_msg["id"]
            if msg.get("summary"):
                await database.update_message_summary(
                    new_msg["id"], msg["summary"]
                )
            # Keep the rendered blocks and provider labels. The native session
            # id is deliberately dropped: an imported copy must never resume
            # the exporting machine's provider session.
            labels = {key: msg[key] for key in ("content_blocks", "cc_session_mode", "cc_model_used")
                      if msg.get(key)}
            if labels:
                await database.update_message_content(new_msg["id"], **labels)
            if msg["id"] in active_ids and msg["id"] not in active_parents:
                active_leaf = new_msg["id"]

        if active_leaf is not None:
            await database.set_active_branch(new_conv["id"], active_leaf)

        return await database.get_conversation(new_conv["id"])

    @router.get("/api/characters/{char_id}/export")
    async def api_export_character(char_id: str):
        """Download a character .md file."""
        filepath = _require_resource_path(config.characters_dir, char_id)
        if not filepath.is_file():
            raise HTTPException(404, "Character not found")
        return FileResponse(
            str(filepath), filename=f"{filepath.stem}.md", media_type="text/markdown"
        )

    @router.post("/api/characters/import")
    async def api_import_character(file: UploadFile = File(...)):
        """Import a character from a .md file."""
        filename, filepath = _require_import_path(config.characters_dir, file.filename)
        content = (await file.read()).decode("utf-8")
        os.makedirs(config.characters_dir, exist_ok=True)
        filepath = _require_resource_path(config.characters_dir, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        char = load_character(str(filepath), base_dir=config.characters_dir)
        return char or {"id": filename, "name": filename}

    @router.get("/api/personas/{persona_id}/export")
    async def api_export_persona(persona_id: str):
        filepath = _require_resource_path("personas", persona_id)
        if not filepath.is_file():
            raise HTTPException(404, "Persona not found")
        return FileResponse(
            str(filepath), filename=f"{filepath.stem}.md", media_type="text/markdown"
        )

    @router.post("/api/personas/import")
    async def api_import_persona(file: UploadFile = File(...)):
        filename, filepath = _require_import_path("personas", file.filename)
        content = (await file.read()).decode("utf-8")
        os.makedirs("personas", exist_ok=True)
        filepath = _require_resource_path("personas", filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        persona = load_persona(str(filepath), base_dir="personas")
        return persona or {"id": filename, "name": filename}

    @router.get("/api/lore/{lore_id}/export")
    async def api_export_lore(lore_id: str):
        filepath = _require_resource_path("lore", lore_id)
        if not filepath.is_file():
            raise HTTPException(404, "Lore not found")
        return FileResponse(
            str(filepath), filename=f"{filepath.stem}.md", media_type="text/markdown"
        )

    @router.post("/api/lore/import")
    async def api_import_lore(file: UploadFile = File(...)):
        filename, filepath = _require_import_path("lore", file.filename)
        content = (await file.read()).decode("utf-8")
        os.makedirs("lore", exist_ok=True)
        filepath = _require_resource_path("lore", filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        entry = load_lore_entry(str(filepath), base_dir="lore")
        return entry or {"id": filename, "name": filename}

    # ── File Upload ──

    @router.post("/api/upload")
    async def api_upload(file: UploadFile = File(...)):
        ext = Path(file.filename).suffix.lower()
        if ext not in _ALLOWED_EXTS:
            raise HTTPException(400, f"Unsupported file format: {ext}")

        filename = f"{uuid.uuid4().hex}{ext}"
        filepath = os.path.join(config.upload_dir, filename)

        with open(filepath, "wb") as f:
            content = await file.read()
            f.write(content)

        is_image = ext in _IMAGE_EXTS

        # For local/braid mode: also copy to project_dir so CC can read it
        # We'll determine project_dir later from the message context
        # For now, store the relative path so we can resolve it when needed
        return {
            "path": filepath,
            "url": f"/uploads/{filename}",
            "is_image": is_image,
            "original_name": file.filename,
        }

    return router
