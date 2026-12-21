"""Admin identity, instance status, acceptance and generation-list relays."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

# Re-exported: admin_server.py imports endpoint_for from this module.
from exo.web.router_support import endpoint_for


def create_status_router(
    *,
    admin_identity: Callable[[], dict],
    list_instances: Callable[[], Mapping[str, dict]],
    check_instance: Callable[[str, dict], Awaitable[dict]],
    get_instance: Callable[..., Awaitable[httpx.Response]],
    source_identity: Callable[[], Any],
    read_published_report: Callable[[], Any],
    evaluate_acceptance: Callable[[Any, Any, Any], Any],
    sync_instances: Callable[[], None] | None = None,
) -> APIRouter:
    """Compose read-only status routes; every callback is resolved per request."""
    router = APIRouter()

    @router.get("/api/admin-status")
    async def api_admin_status():
        """Serving admin identity, independent of instance health or quota probes."""
        return JSONResponse(admin_identity(), headers={"Cache-Control": "no-store"})

    @router.get("/api/status")
    async def api_status():
        if sync_instances is not None:
            sync_instances()
        items = list(list_instances().items())
        results = await asyncio.gather(
            *[check_instance(name, info) for name, info in items]
        )
        return JSONResponse({"instances": list(results), **admin_identity()})

    @router.get("/api/acceptance")
    async def api_acceptance():
        """Compare the published preflight with checkout and running Main."""
        try:
            checkout = await asyncio.to_thread(source_identity)
        except Exception:
            checkout = None
        runtime = None
        main = list_instances().get("main")
        if main:
            try:
                response = await get_instance(main["port"], "/api/build-identity", timeout=2.0)
                if response.status_code == 200:
                    payload = response.json()
                    if isinstance(payload, dict) and isinstance(payload.get("source"), dict):
                        runtime = payload["source"]
            except Exception:
                pass
        return JSONResponse(
            evaluate_acceptance(read_published_report(), checkout, runtime),
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/generations-proxy")
    async def api_generations_proxy():
        """Proxy /api/generations from whichever Loom instance is online.
        Dashboard can't call main:3000 directly due to mixed-content (HTTPS from
        HTTP admin) and cert-prompt issues."""
        for name, info in list(list_instances().items()):
            try:
                r = await get_instance(info["port"], "/api/generations", timeout=2.0)
                if r.status_code == 200:
                    return JSONResponse(r.json())
            except Exception:
                continue
        return JSONResponse([])

    return router
