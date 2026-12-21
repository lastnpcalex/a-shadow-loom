"""Admin supervision and instance-relay routes.

Every dependency is a callable resolved per request: instances can be rebound,
the supervision scheme cache is owned by admin_server.py (fixtures replace it),
and the instance transports stay injectable so tests can substitute them.
"""

import asyncio
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from exo.web import loom_auth
from exo.web.router_support import endpoint_for


def create_supervision_router(
    *,
    instances: Callable[[], Mapping[str, dict]],
    schemes: Callable[[], dict[str, str]],
    get_instance: Callable[..., Any],
    put_instance: Callable[..., Any],
    delete_instance: Callable[..., Any],
) -> APIRouter:
    """Compose supervision snapshots, instance-scoped actions and cron relays."""
    router = APIRouter()

    async def _snapshot(name: str, info: dict) -> dict:
        return await supervision_snapshot(name, info, schemes=schemes, get_instance=get_instance)


    def _browser_authorized(request: Request) -> bool:
        # Same privilege boundary as the admin's other controls, with an explicit
        # non-simple header and Origin validation to reject cross-site submissions.
        origin = request.headers.get("origin")
        return (request.headers.get("x-loom-admin") == "1"
                and (not origin or origin.rstrip("/") == str(request.base_url).rstrip("/")))

    async def _action(instance: str, path: str, request: Request, payload: dict | None = None,
                      *, timeout: float = 10.0):
        if not _browser_authorized(request):
            return JSONResponse({"detail": "Same-origin admin action required"}, status_code=403)
        info = instances().get(instance)
        if not info:
            return JSONResponse({"detail": "Unknown instance"}, status_code=404)
        cache = schemes()
        if instance not in cache:
            snapshot = await _snapshot(instance, info)
            if not snapshot["available"]:
                return JSONResponse({"detail": snapshot["error"]}, status_code=503)
            cache = schemes()
        try:
            # Exactly one POST, to the explicitly selected instance. Never try a
            # second owner or replay a mutation following an ambiguous timeout.
            scheme = cache[instance]
            async with httpx.AsyncClient(timeout=timeout, verify=False) as client:  # pqc-allow: loopback self-signed local relay
                response = await client.post(f"{scheme}://127.0.0.1:{info['port']}{path}",
                                             json=payload, headers=loom_auth.relay_headers())
            return JSONResponse(response.json(), status_code=response.status_code)
        except (httpx.HTTPError, ValueError):
            return JSONResponse({"detail": "Instance response unavailable; refresh to check whether the action completed."},
                                status_code=502)

    @router.get("/api/supervision")
    async def api_supervision():
        items = await asyncio.gather(*[_snapshot(name, info) for name, info in instances().items()])
        return JSONResponse({"instances": items}, headers={"Cache-Control": "no-store"})

    @router.post("/api/supervision/{instance}/permissions/{request_id}")
    async def api_supervision_permission(instance: str, request_id: str, request: Request,
                                         payload: dict = Body(...)):
        return await _action(instance, f"/api/admin/permissions/{quote(request_id, safe='')}", request, payload)

    @router.post("/api/supervision/{instance}/generations/{draft_id}/kill")
    async def api_supervision_kill(instance: str, draft_id: int, request: Request):
        # Main allows 12s graceful teardown + 8s PID exit + 4s task drain.
        # Include relay/DB overhead; a timeout is ambiguous and is never replayed.
        return await _action(instance, f"/api/generations/{draft_id}/kill", request, timeout=35.0)

    @router.post("/api/supervision/{instance}/agent-runs/{run_id}/{action}")
    async def api_supervision_child_action(instance: str, run_id: str, action: str, request: Request,
                                           payload: dict | None = Body(None)):
        if not _browser_authorized(request):
            return JSONResponse({"detail": "Same-origin admin action required"}, status_code=403)
        if action not in ("cancel", "resume"):
            return JSONResponse({"detail": f"Invalid action: {action}"}, status_code=400)
        return await _action(
            instance,
            f"/api/admin/agent-runs/{quote(run_id.removeprefix('agent:'), safe='')}/{action}",
            request,
            payload if payload is not None else {},
            timeout=35.0 if action == "cancel" else 10.0,
        )

    @router.post("/api/generations-proxy/{draft_msg_id}/kill")
    async def api_generations_kill_proxy(draft_msg_id: int):
        """Retired: database-local draft IDs cannot identify a server instance."""
        return JSONResponse({"detail": "Instance identity is required. Use the admin Activity tab "
                             "or /api/supervision/{instance}/generations/{draft_id}/kill."},
                            status_code=410)

    @router.get("/api/cron-help-proxy")
    async def api_cron_help_proxy():
        for name, info in instances().items():
            try:
                r = await get_instance(info["port"], "/api/cron/help")
                if r.status_code == 200:
                    return JSONResponse(r.json())
            except Exception:
                continue
        return JSONResponse({"error": "no instance reachable"}, status_code=502)

    @router.get("/api/cron-proxy")
    async def api_cron_proxy(include_archived: bool = False):
        suffix = "true" if include_archived else "false"
        for name, info in instances().items():
            try:
                r = await get_instance(info["port"], f"/api/cron/jobs?include_archived={suffix}")
                if r.status_code == 200:
                    return JSONResponse(r.json())
            except Exception:
                continue
        return JSONResponse([])

    @router.put("/api/cron-proxy/{job_id}")
    async def api_cron_update_proxy(job_id: int, payload: dict = Body(...)):
        for name, info in instances().items():
            try:
                r = await put_instance(info["port"], f"/api/cron/jobs/{job_id}", payload)
                if r.status_code in (200, 201):
                    return JSONResponse(r.json())
            except Exception:
                continue
        return JSONResponse({"error": "no instance reachable"}, status_code=502)

    @router.delete("/api/cron-proxy/{job_id}")
    async def api_cron_archive_proxy(job_id: int):
        for name, info in instances().items():
            try:
                r = await delete_instance(info["port"], f"/api/cron/jobs/{job_id}")
                if r.status_code == 200:
                    return JSONResponse(r.json())
            except Exception:
                continue
        return JSONResponse({"error": "no instance reachable"}, status_code=502)

    return router

async def supervision_snapshot(
    name: str, info: dict, *,
    schemes: Callable[[], dict[str, str]],
    get_instance: Callable[..., Any],
) -> dict:
    cache = schemes()
    preferred = cache.get(name, "https")
    for scheme in (preferred, "http" if preferred == "https" else "https"):
        try:
            async with httpx.AsyncClient(timeout=2.0, verify=False) as client:  # pqc-allow: loopback self-signed local relay
                response = await client.get(
                    f"{scheme}://127.0.0.1:{info['port']}/api/admin/supervision",
                    headers=loom_auth.relay_headers())
            if response.status_code != 200:
                return {"instance": name, "available": False,
                        "error": f"Supervision unavailable (HTTP {response.status_code}); instance may need updated server code."}
            data = response.json()
            if (not isinstance(data, dict) or not isinstance(data.get("generations"), list)
                    or not isinstance(data.get("permissions"), list)):
                raise ValueError("Invalid supervision response")
            cache[name] = scheme
            return {"instance": name, "label": info.get("label", name), "port": info["port"],
                    "scheme": scheme, "available": True,
                    "generations": data["generations"], "permissions": data["permissions"],
                    # Missing history from an older main is not an empty inbox.
                    "landed": data.get("landed"), "landed_limit": data.get("landed_limit"),
                    "child_history": data.get("child_history")}
        except (httpx.HTTPError, ValueError):
            continue
    cache.pop(name, None)
    return {"instance": name, "available": False,
            "error": "Instance unreachable or supervision response invalid"}
