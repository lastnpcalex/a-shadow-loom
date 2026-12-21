"""Workspace-scoped extension listing and gentle lifecycle routes for Main.

Exposes only extensions whose ``workspace_root`` overlaps the conversation's
``project_dir``. Registration and unregistration remain Admin-only human
approval steps.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from exo.extensions.managed_extensions import ExtensionError

_ACTIONS = {
    "start": "start",
    "stop": "stop",
    "restart": "restart",
    "update": "update",
    "start-dashboard": "start_dashboard",
    "stop-dashboard": "stop_dashboard",
    "restart-dashboard": "restart_dashboard",
}


def _extension_status_code(exc: ExtensionError) -> int:
    msg = str(exc).lower()
    if "not registered" in msg:
        return 404
    if "not associated with this workspace" in msg:
        return 403
    return 409


def create_workspace_extensions_router(
    *,
    database: Any,
    registry: Callable[[], Any],
    lock_for: Callable[[str], Any],
) -> APIRouter:
    """Compose workspace-scoped extension routes over Main's database and registry."""
    router = APIRouter()

    async def _conversation_workspace(conv_id: int) -> str:
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        project_dir = str(conv.get("project_dir") or "").strip()
        if not project_dir:
            raise HTTPException(400, "No working directory selected")
        return project_dir

    @router.get("/api/conversations/{conv_id}/extensions")
    async def api_workspace_extensions(conv_id: int):
        project_dir = await _conversation_workspace(conv_id)
        items = await asyncio.to_thread(registry().list_for_workspace, project_dir)
        return JSONResponse({"extensions": items}, headers={"Cache-Control": "no-store"})

    @router.get("/api/conversations/{conv_id}/extensions/{extension_id}/logs")
    async def api_workspace_extension_logs(
        conv_id: int,
        extension_id: str,
        component: str = "main",
        lines: int = 120,
    ):
        project_dir = await _conversation_workspace(conv_id)

        def _read():
            reg = registry()
            reg.require_for_workspace(extension_id, project_dir)
            return reg.read_logs(extension_id, component=component, lines=lines)

        try:
            result = await asyncio.to_thread(_read)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except ExtensionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=_extension_status_code(exc))

    @router.post("/api/conversations/{conv_id}/extensions/{extension_id}/{action}")
    async def api_workspace_extension_action(conv_id: int, extension_id: str, action: str):
        method_name = _ACTIONS.get(action)
        if not method_name:
            return JSONResponse({"error": "Unknown extension action"}, status_code=404)
        project_dir = await _conversation_workspace(conv_id)

        def _run():
            reg = registry()
            reg.require_for_workspace(extension_id, project_dir)
            result = getattr(reg, method_name)(extension_id)
            if action == "update":
                return {**result, "extension": reg.describe(extension_id)}
            return result

        async with lock_for(extension_id):
            try:
                result = await asyncio.to_thread(_run)
                return JSONResponse({"result": result})
            except ExtensionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=_extension_status_code(exc))
            except subprocess.TimeoutExpired:
                return JSONResponse({"error": "Extension action timed out"}, status_code=504)

    return router
