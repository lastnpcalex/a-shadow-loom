"""Main local model, models_config, config, OpenRouter, CC catalog and Goose diagnostics routes."""

from __future__ import annotations

import asyncio
import json
import shutil
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse, Response


def create_settings_model_router(
    *,
    config: Any,
    loom_instances: Any,
    model_registry: Any,
    model_discovery: Any,
    openrouter_client: Any,
    goose_client: Any,
    cache_is_stale_fn: Callable[[dict | None], bool],
    get_local_models_cache_fn: Callable[[], dict | None],
    get_vision_models_cache_fn: Callable[[], dict | None],
    refresh_local_models_cache_fn: Callable[[], Awaitable[Any]],
    refresh_vision_models_cache_fn: Callable[[], Awaitable[Any]],
    all_engines_cache_fresh_fn: Callable[[], bool],
    get_all_engines_cache_fn: Callable[[], dict | None],
    clear_all_engines_cache_fn: Callable[[], None],
    get_all_engines_refresh_lock_fn: Callable[[], asyncio.Lock],
    refresh_all_engines_cache_fn: Callable[[], Awaitable[dict]],
    with_openrouter_models_fn: Callable[[dict], dict],
    sync_disk_models_fn: Callable[[], dict],
    save_model_configs_fn: Callable[[dict], None],
    load_model_configs_fn: Callable[[], dict],
    kv_quant_options: list[str],
    normalized_config_dict_fn: Callable[[], dict],
    resolve_llama_server_exe_fn: Callable[[str | None, str | None], str | None],
    openrouter_model_projection_fn: Callable[[], dict],
    get_model_catalog_fn: Callable[[], Any],
    visible_cc_models_fn: Callable[..., list[dict]],
    dream_available_cached_fn: Callable[[], Awaitable[bool | None]],
    describe_image_fn: Callable[..., Awaitable[str]],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/local/models")
    async def api_local_models():
        """Active-backend-aware model list, served from cache. Use
        POST /api/local/refresh-models to force a re-fetch."""
        if cache_is_stale_fn(get_local_models_cache_fn()):
            await refresh_local_models_cache_fn()
        return get_local_models_cache_fn()

    @router.get("/api/local/vision-models")
    async def api_local_vision_models():
        """Vision-capable models from the active backend, served from cache."""
        if cache_is_stale_fn(get_vision_models_cache_fn()):
            await refresh_vision_models_cache_fn()
        return get_vision_models_cache_fn()

    @router.post("/api/local/describe-image")
    async def api_local_describe_image(payload: dict = Body(...)):
        """Describe one image with the local vision model.

        This is the agent/MCP endpoint behind the `describe_image` tool,
        not a browser control. The caller resolves the path inside its
        own workspace before asking.
        """
        image_path = str(payload.get("image_path") or "").strip()
        if not image_path:
            raise HTTPException(400, "image_path is required")
        try:
            description = await describe_image_fn(
                image_path,
                model=config.vision_model or None,
                context=(payload.get("context") or None),
            )
        except Exception as exc:
            raise HTTPException(500, f"Image description failed: {exc}") from exc
        return {"description": description}

    @router.post("/api/local/refresh-models")
    async def api_local_refresh_models():
        """Force-refresh both model caches. Wired to the 'Refresh' button in
        Settings; also called after llama-server starts/stops."""
        await refresh_local_models_cache_fn()
        await refresh_vision_models_cache_fn()
        await refresh_all_engines_cache_fn()
        return {
            "models": get_local_models_cache_fn().get("models", []),
            "vision_models": get_vision_models_cache_fn().get("models", []),
            "backend": "llama",
        }

    # ── All models list ───────────────────────────────────────────────────────
    # Returns .gguf models from disk + any live server models.
    # Used by the Braid/Weave inline dropdown.

    @router.get("/api/local/all-models")
    async def api_local_all_models():
        """Returns all local .gguf models plus live llama-server models.
        Used by the inline dropdown for model selection."""
        if all_engines_cache_fresh_fn():
            return with_openrouter_models_fn(get_all_engines_cache_fn())
        # Single-flight: hold the lock so concurrent callers serialize on one
        # refresh, then re-check freshness once inside — another caller may have
        # just refreshed the cache while we waited for the lock.
        async with get_all_engines_refresh_lock_fn():
            if all_engines_cache_fresh_fn():
                return with_openrouter_models_fn(get_all_engines_cache_fn())
            await refresh_all_engines_cache_fn()
        return with_openrouter_models_fn(get_all_engines_cache_fn())

    @router.post("/api/local/refresh-all-models")
    async def api_local_refresh_all_models():
        return await refresh_all_engines_cache_fn()

    # ── Per-model configuration ────────────────────────────────────────────────
    # models_config.json lives in the project root next to config.json.
    # Format: { "ModelName.gguf": { ctx_size, ngl, flash_attn, kv_quant, threads,
    #             batch, ubatch, mlock, extra_args } }

    @router.get("/api/models-config")
    async def api_get_models_config():
        """Return models_config.json (synced with disk)."""
        cfg = sync_disk_models_fn()
        return {"models": cfg, "kv_quant_options": kv_quant_options}

    @router.put("/api/models-config")
    async def api_update_models_config(data: dict):
        """Update all model configs. Only saves entries for models that exist on disk."""
        from exo.providers import llama_client as _lc
        disk_set = set(_lc.list_local_models())
        cfg = {}
        for name, settings in data.get("models", {}).items():
            if name in disk_set:
                cfg[name] = settings
        save_model_configs_fn(cfg)
        return {"status": "ok", "saved": len(cfg)}

    @router.get("/api/disk-models")
    async def api_get_disk_models():
        """Return list of .gguf files in the models directory."""
        from exo.providers import llama_client as _lc
        models = _lc.list_local_models()
        return {"models": models}

    @router.post("/api/update-model-ids")
    async def api_update_model_ids():
        """Update server_model_id in config by querying the running Llama Server.

        Matches the server-registered model ID to the active config model name
        and persists it in models_config.json.
        """
        import httpx
        cfg = load_model_configs_fn()
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{config.llama_host_url()}/v1/models")
                resp.raise_for_status()
                data = resp.json()
                server_models = [m["id"] for m in data.get("data", [])]
        except Exception as e:
            return {"status": "error", "message": str(e)}

        # Match server IDs to local model configs
        active = config.llama_model or ""
        active_norm = active.lower().replace("-", "").replace("_", "").replace(".", "").replace(":", "")
        for model_file in cfg:
            norm = model_file.lower().replace("-", "").replace("_", "").replace(".", "").replace(":", "")
            for srv_id in server_models:
                srv_norm = srv_id.lower().replace("-", "").replace("_", "").replace(".", "").replace(":", "")
                if norm and (norm in srv_norm or srv_norm in norm):
                    cfg[model_file]["server_model_id"] = srv_id

        save_model_configs_fn(cfg)
        return {"status": "ok", "updated": len(server_models), "config": cfg}

    @router.get("/api/config")
    async def api_get_config():
        config.load()
        return {**normalized_config_dict_fn(), "instance": loom_instances.current_instance()}

    @router.get("/api/visual-settings")
    async def api_visual_settings():
        from exo.web.visual_settings import load
        return JSONResponse(load(), headers={"Cache-Control":"no-store"})

    @router.get("/api/visual-settings/schema")
    async def api_visual_settings_schema():
        from exo.web.visual_settings import load, schema
        return JSONResponse({"values": load(), "fields": schema()},
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/appearance")
    async def api_get_appearance():
        from exo.web.appearance_settings import load
        return JSONResponse({"settings": load()}, headers={"Cache-Control": "no-store"})

    @router.put("/api/appearance")
    async def api_save_appearance(data: dict):
        from exo.web.appearance_settings import save
        try:
            value = save(data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"settings": value}

    @router.put("/api/config")
    async def api_update_config(data: dict):
        config.load()
        if loom_instances.current_instance() and "db_path" in data:
            raise HTTPException(403, "Manage this Loom's database from Admin")
        if "llama_server_exe" in data:
            incoming = str(data.get("llama_server_exe") or "").strip()
            current = resolve_llama_server_exe_fn(
                config.llama_server_exe,
                config.llama_models_dir,
            )
            incoming_is_unresolved_bare = (
                incoming.lower() in {"llama-server", "llama-server.exe"}
                and not shutil.which(incoming)
            )
            if incoming_is_unresolved_bare and current:
                data = dict(data)
                data["llama_server_exe"] = current
            else:
                resolved = resolve_llama_server_exe_fn(
                    incoming,
                    data.get("llama_models_dir") or config.llama_models_dir,
                )
                if resolved:
                    data = dict(data)
                    data["llama_server_exe"] = resolved
        try:
            config.update_from_dict(data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return normalized_config_dict_fn()

    # ── OpenRouter ──

    @router.get("/api/openrouter/secrets")
    async def api_get_openrouter_secrets():
        return {"ok": True, "status": openrouter_client.secret_status()}

    @router.post("/api/openrouter/secrets")
    async def api_post_openrouter_secrets(data: dict):
        updates = {}
        clear_names = set()
        for key, env_name in (
            ("api_key", "OPENROUTER_API_KEY"),
            ("media_api_key", "OPENROUTER_MEDIA_API_KEY"),
            ("management_key", "OPENROUTER_MANAGEMENT_KEY"),
        ):
            if key not in data:
                continue
            value = data.get(key)
            if value is None or value == "":
                clear_names.add(env_name)
            else:
                updates[env_name] = value
        result = openrouter_client.write_dotenv_secrets(
            updates=updates, clear_names=clear_names
        )
        return {
            "ok": True,
            "updated": result["updated"],
            "cleared": result["cleared"],
            "status": result["status"],
        }

    @router.get("/api/openrouter/usage")
    async def api_get_openrouter_usage():
        return await openrouter_client.usage_snapshot()

    @router.get("/api/provider-usage")
    async def api_get_provider_usage():
        from exo.providers.provider_usage import monitor
        return JSONResponse(await monitor.snapshot(), headers={"Cache-Control": "no-store"})

    @router.get("/api/model-benchmarks")
    async def api_get_model_benchmarks():
        """AA ordering and Pareto frontier, owned by the Pareto extension."""
        from exo.web.model_benchmarks import leaderboard
        return JSONResponse(await leaderboard(), headers={"Cache-Control": "no-store"})

    @router.post("/api/openrouter/provision")
    async def api_post_openrouter_provision(data: dict = None):
        data = data or {}
        key = await openrouter_client.create_limited_key(
            name=data.get("name", "EX umbra Omnia"),
            limit=data.get("limit", 12.5),
            limit_reset=data.get("limit_reset", "weekly"),
            include_byok_in_limit=data.get("include_byok_in_limit", True),
        )
        return {"ok": True, "key": key}

    # ── OpenRouter model registry editor (admin-managed) ──

    @router.get("/api/models/openrouter")
    async def api_get_openrouter_models():
        """Current merged OpenRouter model list for the admin slugs editor."""
        return openrouter_model_projection_fn()

    @router.post("/api/models/openrouter")
    async def api_post_openrouter_models(data: dict = None):
        """Replace the OpenRouter override set and removals, hot-reload the registry, refresh pickers."""
        data = data or {}
        if not isinstance(data.get("models"), list):
            raise HTTPException(status_code=400, detail="Body must contain a 'models' list.")
        try:
            model_registry.save_openrouter_overrides(data["models"], data.get("hidden"))
        except (ValueError, TypeError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        get_model_catalog_fn().refresh_registry_groups()
        clear_all_engines_cache_fn()
        return {"ok": True, **openrouter_model_projection_fn()}

    # ── Model catalog ──

    @router.get("/api/cc-models")
    async def api_cc_models():
        return visible_cc_models_fn(dream_available=await dream_available_cached_fn())

    @router.get("/api/model-registry.js")
    async def api_model_registry_script():
        """Offline bootstrap before SPA rendering; no model probes or credentials."""
        metadata = model_registry.REGISTRY.public(visible_cc_models_fn())
        data = json.dumps(metadata, ensure_ascii=True).replace("<", "\\u003c")
        return Response(
            "EXOModelRegistry.install(" + data + ");\n",
            media_type="application/javascript", headers={"Cache-Control": "no-cache"},
        )

    @router.get("/api/goose/diagnostics")
    async def api_goose_diagnostics():
        return {
            "enabled": bool(config.enable_goose),
            "default_model": config.goose_model,
            "mode": config.goose_mode,
            "builtins": config.goose_builtins,
            **goose_client.diagnostics(config.goose_exe or None),
        }

    @router.post("/api/cc-models/refresh")
    async def api_cc_models_refresh(provider: str = "all"):
        """Refresh Anthropic, Antigravity and/or Codex model options."""
        try:
            result = await model_discovery.refresh(get_model_catalog_fn(), provider)
        except model_discovery.DiscoveryError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        return {**result, "models": visible_cc_models_fn()}

    @router.get("/api/cc-models/status")
    async def api_cc_models_status():
        """Last discovery outcome per provider; absent means never refreshed."""
        return {"outcomes": get_model_catalog_fn().outcomes}

    @router.get("/api/llama/models")
    async def api_llama_models():
        """Return .gguf models from disk plus any models reported by live llama-server."""
        from exo.providers import llama_client as _lc
        disk_models = _lc.list_local_models()
        status = await _lc.health_check()
        live = status.get("models", [])
        all_m = list(disk_models)
        for m in live:
            if m not in all_m:
                all_m.append(m)
        return {"models": all_m, "live": live, "disk": disk_models}

    return router
