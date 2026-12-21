"""Admin extension registry and lifecycle routes.

The registry object and per-extension locks are resolved through callables on
every request, so a rebind (or a restart-time re-import) cannot pin a stale
object, and tests can substitute a fixture registry without re-importing.
"""

import asyncio
import subprocess
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from exo.extensions.managed_extensions import ExtensionError

_ACTIONS = {
    "start": "start",
    "stop": "stop",
    "enable": "enable",
    "disable": "disable",
    "update": "update",
    "start-dashboard": "start_dashboard",
    "stop-dashboard": "stop_dashboard",
}


def create_extensions_router(
    *,
    registry: Callable[[], Any],
    lock_for: Callable[[str], Any],
) -> APIRouter:
    """Compose extension registry routes; registry and locks resolve per request."""
    router = APIRouter()

    @router.get("/api/extensions")
    async def api_extensions():
        reg = registry()
        return JSONResponse({
            "extensions": await asyncio.to_thread(reg.list),
            "examples": await asyncio.to_thread(reg.bundled_examples),
        })

    @router.post("/api/extensions/register")
    async def api_extension_register(data: dict = Body(...)):
        manifest_path = str(data.get("manifest_path") or "").strip()
        if len(manifest_path) >= 2 and manifest_path[0] == manifest_path[-1] and manifest_path[0] in ('"', "'"):
            manifest_path = manifest_path[1:-1].strip()
        if not manifest_path:
            return JSONResponse({"error": "manifest_path is required"}, status_code=400)
        try:
            result = await asyncio.to_thread(registry().register, manifest_path)
            return JSONResponse({"extension": result})
        except (ExtensionError, OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @router.delete("/api/extensions/{extension_id}")
    async def api_extension_unregister(extension_id: str):
        async with lock_for(extension_id):
            try:
                await asyncio.to_thread(registry().unregister, extension_id)
                return JSONResponse({"ok": True})
            except ExtensionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)

    @router.post("/api/extensions/{extension_id}/{action}")
    async def api_extension_action(extension_id: str, action: str):
        method_name = _ACTIONS.get(action)
        if not method_name:
            return JSONResponse({"error": "Unknown extension action"}, status_code=404)
        async with lock_for(extension_id):
            try:
                result = await asyncio.to_thread(
                    getattr(registry(), method_name), extension_id
                )
                return JSONResponse({"result": result})
            except ExtensionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            except subprocess.TimeoutExpired:
                return JSONResponse({"error": "Extension action timed out"}, status_code=504)

    return router
