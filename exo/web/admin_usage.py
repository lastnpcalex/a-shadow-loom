"""Admin usage relays backed by Main's existing transports and monitors."""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse


_PROVIDER_USAGE_PROXY_TIMEOUT = 25.0


def create_router(
    *,
    get_main_instance: Callable[[], dict | None],
    get_instance: Callable[..., Awaitable[httpx.Response]],
    post_instance: Callable[[int, str], Awaitable[httpx.Response]],
    put_instance: Callable[[int, str, dict], Awaitable[httpx.Response]],
) -> APIRouter:
    """Compose usage routes with live Main lookup and narrow relay callbacks."""
    router = APIRouter()

    @router.get("/api/openrouter/usage")
    async def api_openrouter_usage():
        """Monitor Main's configured key and loaded budgets without exposing secrets."""
        headers = {"Cache-Control": "no-store"}
        info = get_main_instance()
        if not info:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        try:
            response = await get_instance(info["port"], "/api/openrouter/usage", timeout=12.0)
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable; OpenRouter usage is unavailable."},
                                status_code=503, headers=headers)
        if response.status_code != 200:
            return JSONResponse({"error": f"Main EXO usage endpoint returned HTTP {response.status_code}."},
                                status_code=502, headers=headers)
        try:
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("api_key_configured"), bool):
                raise ValueError("Invalid usage snapshot")
        except (ValueError, TypeError):
            return JSONResponse({"error": "Main EXO returned an invalid usage snapshot."},
                                status_code=502, headers=headers)

        def numbers(source, fields):
            source = source if isinstance(source, dict) else {}
            result = {}
            for field in fields:
                value = source.get(field)
                result[field] = (value if isinstance(value, (int, float)) and not isinstance(value, bool)
                                 and math.isfinite(value) else None)
            return result

        def project_key(key):
            projected = numbers(key, (
                "usage", "usage_daily", "usage_weekly", "usage_monthly", "limit", "limit_remaining",
                "byok_usage_daily", "byok_usage_weekly", "byok_usage_monthly"))
            reset = key.get("limit_reset")
            projected["limit_reset"] = reset if reset in (None, "daily", "weekly", "monthly") else "unknown"
            projected["include_byok_in_limit"] = key.get("include_byok_in_limit") is True
            return projected

        # Explicit projection: no key labels/previews, user IDs, secrets, or raw errors.
        payload = {
            "instance": "main", "fetched_at": time.time(),
            "api_key_configured": data["api_key_configured"],
            "media_key_configured": data.get("media_key_configured") is True,
            "management_key_configured": data.get("management_key_configured") is True,
            "limits": numbers(data.get("limits"), ("weekly_limit_usd", "monthly_limit_usd")),
            "media_limits": (numbers(data.get("media_limits"), ("weekly_limit_usd", "monthly_limit_usd"))
                             if isinstance(data.get("media_limits"), dict) else None),
            "current_key": None, "media_key": None, "account": None, "warnings": [],
        }
        key = data.get("current_key")
        if data["api_key_configured"] and isinstance(key, dict) and not data.get("current_key_error"):
            payload["current_key"] = project_key(key)
        elif data["api_key_configured"]:
            payload["warnings"].append("OpenRouter key usage is unavailable. Check the key in the admin OpenRouter tab.")
        media_key = data.get("media_key")
        if payload["media_key_configured"] and isinstance(media_key, dict) and not data.get("media_key_error"):
            payload["media_key"] = project_key(media_key)
        elif payload["media_key_configured"]:
            payload["warnings"].append("OpenRouter media key usage is unavailable. Check the media key in the admin OpenRouter tab.")
        if isinstance(data.get("account"), dict) and not data.get("account_error"):
            payload["account"] = numbers(data["account"], ("total_credits", "total_usage"))
        elif payload["management_key_configured"]:
            payload["warnings"].append("OpenRouter account credits are unavailable.")
        return JSONResponse(payload, headers=headers)


    @router.get("/api/provider-usage")
    async def api_provider_usage():
        """Use Main's single cached monitor so browser tabs do not multiply probes."""
        headers = {"Cache-Control": "no-store"}
        info = get_main_instance()
        if info:
            try:
                # Bound both scheme attempts together, below the browser's 30s
                # deadline. Per-request httpx timeouts alone do not bound fallback.
                async with asyncio.timeout(_PROVIDER_USAGE_PROXY_TIMEOUT):
                    response = await get_instance(info["port"], "/api/provider-usage",
                                                   timeout=_PROVIDER_USAGE_PROXY_TIMEOUT)
                data = response.json()
                if response.status_code == 200 and isinstance(data, dict) and isinstance(data.get("providers"), list):
                    return JSONResponse(data, headers=headers)
            except Exception:
                pass
        return JSONResponse({"error": "Main EXO quota monitor is unavailable."}, status_code=503, headers=headers)


    # ── Usage & Activity dashboard (proxied to Main EXO) ──

    @router.get("/api/usage/activity")
    async def api_usage_activity(request: Request):
        """Read-only token telemetry aggregated by Main from its message store."""
        headers = {"Cache-Control": "no-store"}
        info = get_main_instance()
        if info:
            try:
                path = "/api/usage/activity"
                if request.url.query:
                    path += f"?{request.url.query}"
                async with asyncio.timeout(_PROVIDER_USAGE_PROXY_TIMEOUT):
                    response = await get_instance(info["port"], path,
                                                   timeout=_PROVIDER_USAGE_PROXY_TIMEOUT)
                data = response.json()
                if response.status_code == 200 and isinstance(data, dict) and "periods" in data:
                    return JSONResponse(data, headers=headers)
            except Exception:
                pass
        return JSONResponse({"error": "Main EXO usage aggregation is unavailable."}, status_code=503, headers=headers)


    @router.post("/api/usage/snapshots/yesterday")
    async def api_usage_yesterday():
        return await _usage_write_proxy("/api/usage/snapshots/yesterday")

    # ── Fleet ledger: every Loom this Admin controls + the providers' own logs ──
    # Read straight from each instance database and the CLIs' session logs, so it
    # covers work Admin's Main instance never ran. Deliberately separate from the
    # Main-only relays above: those answer "what did Main record", these answer
    # "what did this machine spend".

    @router.get("/api/usage/fleet")
    async def api_usage_fleet(window: str = "day"):
        from exo.metrics import usage_fleet

        if window not in {"day", "week", "month", "year"}:
            return JSONResponse({"error": "window must be day, week, month or year"}, status_code=400,
                                headers={"Cache-Control": "no-store"})
        try:
            payload = await asyncio.to_thread(
                usage_fleet.summary, window, current_db=usage_fleet.current_db_path())
        except Exception as exc:  # a broken instance must not take the panel down
            return JSONResponse({"error": f"fleet usage unavailable: {exc}"[:200]}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.get("/api/usage/fleet/snapshots")
    async def api_usage_fleet_snapshots():
        from exo.metrics import usage_snapshots

        return JSONResponse(await asyncio.to_thread(usage_snapshots.listing),
                            headers={"Cache-Control": "no-store"})

    @router.post("/api/usage/fleet/snapshots/{kind}")
    async def api_usage_fleet_snapshot(kind: str):
        from exo.metrics import usage_fleet, usage_snapshots

        if kind not in {"day", "week", "month", "year"}:
            return JSONResponse({"error": "kind must be day, week, month or year"}, status_code=400,
                                headers={"Cache-Control": "no-store"})
        try:
            payload = await asyncio.to_thread(
                usage_fleet.summary, kind, current_db=usage_fleet.current_db_path())
            record = await asyncio.to_thread(usage_snapshots.save, kind, payload)
        except Exception as exc:
            return JSONResponse({"error": f"snapshot failed: {exc}"[:200]}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        return JSONResponse(record, headers={"Cache-Control": "no-store"})



    @router.get("/api/usage/chart")
    async def api_usage_chart(request: Request):
        info = get_main_instance()
        if info:
            try:
                async with asyncio.timeout(_PROVIDER_USAGE_PROXY_TIMEOUT):
                    response = await get_instance(info['port'], '/api/usage/chart?' + urlencode(request.query_params),
                                                   timeout=_PROVIDER_USAGE_PROXY_TIMEOUT)
                return JSONResponse(response.json(),status_code=response.status_code,
                                    headers={'Cache-Control':'no-store'})
            except Exception:
                pass
        return JSONResponse({'error':'Main EXO usage chart is unavailable.'},status_code=503)


    @router.put("/api/usage/settings")
    async def api_usage_settings(data: dict):
        return await _usage_write_proxy("/api/usage/settings", data)


    async def _usage_write_proxy(path: str, data: dict | None = None):
        info = get_main_instance()
        if info:
            try:
                async with asyncio.timeout(_PROVIDER_USAGE_PROXY_TIMEOUT):
                    response = await (put_instance(info['port'], path, data) if data is not None
                                      else post_instance(info['port'], path))
                return JSONResponse(response.json(), status_code=response.status_code,
                                    headers={"Cache-Control": "no-store"})
            except Exception:
                pass
        return JSONResponse({"error": "Main EXO usage reports are unavailable."}, status_code=503)

    return router
