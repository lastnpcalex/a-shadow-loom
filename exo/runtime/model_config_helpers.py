"""Model cache, models_config.json, and picker catalog helpers.

Extracted from server.py. This module must not import server. server.py owns
one ``ModelCacheState``, the startup warm-up, and thin wrappers that pass its
own config, catalog, and probe objects in as keyword arguments, so monkeypatch
seams on server keep working.

Refresh helpers return the new cache dict instead of assigning state; the
server wrapper stores the result on its ``ModelCacheState``.
"""

import asyncio
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from exo.core import model_registry
from exo.core.config import config as default_config
from exo.paths import ROOT
from exo.runtime import model_discovery
from exo.runtime.model_routing import models_match

MODEL_CONFIG_PATH = Path(os.environ.get("LOOM_DATA_ROOT") or ROOT) / "models_config.json"
_KV_QUANT_OPTIONS = ["none", "K4", "K4_0", "K5", "K5_0", "K8", "K8_0"]
_ALL_ENGINES_CACHE_TTL_SEC = 10


@dataclass
class ModelCacheState:
    """Main's served model lists; ``None`` means not yet built."""
    local_models: dict | None = None
    vision_models: dict | None = None
    all_engines: dict | None = None
    # Single-flight guard for all-engines refreshes.
    all_engines_refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# Legacy ``server`` attribute -> ``ModelCacheState`` field.
MODEL_CACHE_LEGACY_ATTRIBUTES: dict[str, str] = {
    "_LOCAL_MODELS_CACHE": "local_models",
    "_VISION_MODELS_CACHE": "vision_models",
    "_ALL_ENGINES_CACHE": "all_engines",
    "_ALL_ENGINES_REFRESH_LOCK": "all_engines_refresh_lock",
}


def _conf(config):
    return default_config if config is None else config


def _llama_client(llama_client_mod):
    if llama_client_mod is not None:
        return llama_client_mod
    from exo.providers import llama_client
    return llama_client


# ── Local model list cache ────────────────────────────────────────────────


async def _refresh_local_models_cache(*, config=None, llama_client_mod=None, health_check_fn=None) -> dict:
    """Build the llama-server model cache from disk plus a health probe."""
    conf = _conf(config)
    if health_check_fn is None:
        from exo.roleplay.local_llm import health_check as health_check_fn
    status = await health_check_fn()
    lc = _llama_client(llama_client_mod)
    disk_models = lc.list_local_models()
    return {
        "backend": "llama",
        "host": conf.llama_host,
        "models": disk_models,
        "disk_models": disk_models,
        "target_model": conf.llama_model,
        "available": status.get("model_available", False),
        "fetched_at": time.time(),
    }


async def _refresh_vision_models_cache(*, config=None, llama_client_mod=None) -> dict:
    """Vision model list — same as main models (llama-server uses same model for all tasks)."""
    conf = _conf(config)
    disk_models = _llama_client(llama_client_mod).list_local_models()
    return {
        "backend": "llama",
        "host": conf.llama_host,
        "models": disk_models,
        "fetched_at": time.time(),
    }


def _cache_is_stale(cache: dict | None, *, config=None) -> bool:
    """Returns True if the cache was built against a different host than current config."""
    if not cache:
        return True
    conf = _conf(config)
    return cache.get("backend") != "llama" or cache.get("host") != conf.llama_host


# ── All models list ───────────────────────────────────────────────────────


def _all_engines_cache_fresh(cache: dict | None) -> bool:
    """True if the all-engines cache exists and is within its TTL."""
    if not cache:
        return False
    return time.time() - float(cache.get("fetched_at", 0)) <= _ALL_ENGINES_CACHE_TTL_SEC


async def _refresh_all_engines_cache(*, config=None, llama_client_mod=None, dream_client_mod=None) -> dict:
    """Scan disk for .gguf files and probe llama-server for loaded models.

    The llama-server and dream sidecar health probes run concurrently: they
    were previously sequential (await health_check() then await
    dream_client.health()), which stacked a 5s llama timeout on top of a 2s
    dream timeout. With gather they overlap, so worst case is max() not sum().
    """
    conf = _conf(config)
    lc = _llama_client(llama_client_mod)
    disk_models = lc.list_local_models()

    # Probe both backends concurrently. Each returns its own result/exception
    # so one slow/down service can't block or abort the other.
    status_task = lc.health_check()

    async def _dream_probe():
        try:
            dc = dream_client_mod
            if dc is None:
                from exo.providers import dream_client as dc
            return await dc.health(conf.dream_host, timeout=2.0)
        except Exception:
            return None

    status, dh = await asyncio.gather(status_task, _dream_probe(), return_exceptions=True)

    # health_check already returns a dict on failure (mock mode), but guard
    # anyway in case gather surfaced it as an exception object.
    if isinstance(status, Exception):
        status = {"models": [], "model_name_map": {}}

    live_models = status.get("models", [])
    model_name_map = status.get("model_name_map", {})
    model_meta = status.get("model_meta", {})
    out: list[dict] = []
    for m in disk_models:
        is_loaded = False
        server_id = model_name_map.get(m)
        if m in model_name_map and model_name_map[m] in live_models:
            is_loaded = True
        elif live_models and m == status.get("target_model"):
            is_loaded = True
            server_id = m
        configured = bool(conf.llama_model and models_match(m, conf.llama_model))
        out.append({
            "name": m,
            "backend": "llama",
            "loaded": is_loaded,
            "configured": configured,
            "server_id": server_id,
            "runtime": model_meta.get(server_id or m, {}),
        })

    for server_id in live_models:
        if any((model_name_map.get(m) == server_id) or (m == server_id) for m in disk_models):
            continue
        out.append({
            "name": server_id,
            "backend": "llama",
            "loaded": True,
            "configured": bool(conf.llama_model and models_match(server_id, conf.llama_model)),
            "server_id": server_id,
            "runtime": model_meta.get(server_id, {}),
        })

    # Append Dream Engine models from an OpenAI-compatible DiffusionGemma
    # endpoint. backend:"dream" routes direct generation through dream_client.
    # This model endpoint is independent of the retired Hermes harness.
    dream_seen: set[str] = set()
    dream_model = (getattr(conf, "dream_model", "") or "").strip()
    # Only offer Dream entries while the sidecar answers its health probe:
    # when the Dream server is down, dropdowns show no Dream models at all
    # instead of unloaded placeholders.
    dream_up = isinstance(dh, dict)
    if dream_up and dream_model:
        out.append({"name": dream_model, "backend": "dream", "loaded": False, "configured": True})
        dream_seen.add(dream_model)

    if dream_up:
        avail = dh.get("available") or []
        loaded = bool(dh.get("loaded_model"))
        for mid in avail:
            name = str(mid)
            if name in dream_seen:
                for model in out:
                    if model.get("backend") == "dream" and model.get("name") == name:
                        model["loaded"] = loaded
                continue
            out.append({"name": name, "backend": "dream", "loaded": loaded, "configured": name == dream_model})
            dream_seen.add(name)

    return {
        "models": out,
        "active_backend": "llama",
        "llama_host": conf.llama_host,
        "target_model": conf.llama_model,
        "live_models": live_models,
        "fetched_at": time.time(),
    }


def _with_openrouter_models(cache: dict, *, model_registry_mod=None) -> dict:
    """Serve cached engine models plus registry OpenRouter selectors.

    OpenRouter models are not probed like local engines; the shared registry
    (hot-reloadable from the admin Models editor) is the source of truth, so
    they are merged at response time instead of living in the TTL cache.
    """
    registry = model_registry if model_registry_mod is None else model_registry_mod
    data = dict(cache)
    data["models"] = [*cache.get("models", []), *registry.openrouter_models()]
    return data


# ── Per-model configuration ────────────────────────────────────────────────
# models_config.json lives in the project root next to config.json.
# Format: { "ModelName.gguf": { ctx_size, ngl, flash_attn, kv_quant, threads,
#             batch, ubatch, mlock, extra_args } }


def _load_model_configs(*, config_path=None) -> dict:
    path = MODEL_CONFIG_PATH if config_path is None else Path(config_path)
    if path.exists():
        try:
            with open(path, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_model_configs(cfg: dict, *, config_path=None):
    path = MODEL_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception as e:
        print(f"[SERVER] Failed to save models_config.json: {e}")


def _default_ctx(name: str) -> int:
    """Guess context size from model name. Check larger sizes first."""
    # Match patterns like "27b", "32b" etc. - largest match wins
    m = re.search(r'(\d+)b', name, re.IGNORECASE)
    if m:
        size = int(m.group(1))
        if size <= 3:
            return 200000
        if size <= 8:
            return 150000
        if size <= 14:
            return 100000
        if size <= 27:
            return 80000
        if size <= 70:
            return 40000
    return 150000


def _new_model_default(name: str) -> dict:
    return {
        "ctx_size": _default_ctx(name),
        "ngl": 999,
        "flash_attn": True,
        "kv_quant": "none",
        "threads": None,
        "batch": None,
        "ubatch": None,
        "mlock": False,
        "mmproj": None,
        "extra_args": "",
        "server_model_id": None,
    }


def _sync_disk_models(*, config_path=None, llama_client_mod=None):
    """Add new .gguf files to config with defaults. Never deletes."""
    cfg = _load_model_configs(config_path=config_path)
    disk = _llama_client(llama_client_mod).list_local_models()
    for m in disk:
        if m not in cfg:
            cfg[m] = _new_model_default(m)
    _save_model_configs(cfg, config_path=config_path)
    return cfg


async def _update_model_ids_on_startup(*, config=None, config_path=None):
    """On server startup, sync server_model_id from the running Llama Server."""
    conf = _conf(config)
    await asyncio.sleep(3)  # let Llama Server finish starting
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{conf.llama_host_url()}/v1/models")
            resp.raise_for_status()
            data = resp.json()
            server_models = [m["id"] for m in data.get("data", [])]
    except Exception as e:
        print(f"[MODEL-IDS] Could not fetch server models: {e}")
        return

    cfg = _load_model_configs(config_path=config_path)
    for model_file in cfg:
        norm = model_file.lower().replace("-", "").replace("_", "").replace(".", "").replace(":", "")
        for srv_id in server_models:
            srv_norm = srv_id.lower().replace("-", "").replace("_", "").replace(".", "").replace(":", "")
            if norm and (norm in srv_norm or srv_norm in norm):
                cfg[model_file]["server_model_id"] = srv_id

    _save_model_configs(cfg, config_path=config_path)
    for k, v in cfg.items():
        sid = v.get("server_model_id")
        if sid:
            print(f"[MODEL-IDS] {k} -> {sid}")


# ── Config ──


def _resolve_llama_server_exe_for_config(raw: str | None, models_dir: str | None, *, config=None, root=None) -> str | None:
    conf = _conf(config)
    base = ROOT if root is None else Path(root)
    raw = (raw or "").strip().strip('"')
    if not raw:
        return None
    p = Path(raw).expanduser()
    if p.is_absolute():
        return str(p) if p.is_file() else None
    found = shutil.which(raw)
    if found:
        return found

    candidates = [base / p]
    if raw.lower() in {"llama-server", "llama-server.exe"}:
        model_root = Path(models_dir or conf.llama_models_dir).expanduser()
        candidates.extend([
            model_root.parent / "bin" / "llama-server.exe",
            model_root.parent / "llama-server.exe",
            Path.home() / "OneDrive" / "Documents" / "LS" / "bin" / "llama-server.exe",
            Path.home() / "Documents" / "LS" / "bin" / "llama-server.exe",
            Path(r"C:\LlamaServer\bin\llama-server.exe"),
            Path(r"C:\LlamaServer\llama-server.exe"),
        ])
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _normalized_config_dict(*, config=None) -> dict:
    conf = _conf(config)
    data = conf.to_dict()
    resolved = _resolve_llama_server_exe_for_config(
        data.get("llama_server_exe"),
        data.get("llama_models_dir"),
        config=conf,
    )
    if resolved and resolved != data.get("llama_server_exe"):
        conf.llama_server_exe = resolved
        conf.save()
        data = conf.to_dict()
    return data


# ── OpenRouter ──


def _openrouter_model_projection(*, model_registry_mod=None) -> dict:
    """List merged OpenRouter models, plus the shipped models the user removed."""
    registry = model_registry if model_registry_mod is None else model_registry_mod
    try:
        overrides_ids = {str(m.get("id", "")).casefold() for m in registry.load_overrides()}
        removed = registry.openrouter_hidden_models()
    except ValueError:
        overrides_ids, removed = set(), []
    shipped_ids = registry.shipped_openrouter_ids()

    def entry(m):
        return {
            "id": m["id"], "label": m["label"],
            "context_length": m["context_length"],
            "handoff_threshold": m.get("handoff_threshold"),
            "aliases": m.get("aliases", []),
            "capabilities": m.get("capabilities", {}),
            "routes": m["routes"],
            "overridden": m["id"].casefold() in overrides_ids,
            "shipped": m["id"].casefold() in shipped_ids,
        }

    return {
        "models": [entry(m) for m in registry.openrouter_catalog_models()],
        "hidden": [entry(m) for m in removed],
        "overrides_active": bool(overrides_ids),
    }


# ── Model catalog ──
# exo.runtime.model_discovery owns the catalog, discovery and its outcomes.
# server.py owns the catalog and Dream probe singletons and passes them in.


def _visible_cc_models(dream_available: bool | None = None, *, model_catalog, dream_probe, model_discovery_mod=None) -> list[dict]:
    """Launchable picker groups; None uses the last cached Dream probe."""
    md = model_discovery if model_discovery_mod is None else model_discovery_mod
    if dream_available is None:
        dream_available = dream_probe.state["ok"]
    return md.visible_groups(model_catalog, dream_available)


async def _dream_available_cached(*, dream_probe) -> bool | None:
    return await dream_probe.available()


async def _canonical_picker_catalog(*, model_catalog, dream_probe, model_discovery_mod=None) -> list[dict]:
    """Launchable selectors before user curation; preferences only filter/order."""
    return _visible_cc_models(
        dream_available=await _dream_available_cached(dream_probe=dream_probe),
        model_catalog=model_catalog,
        dream_probe=dream_probe,
        model_discovery_mod=model_discovery_mod,
    )
