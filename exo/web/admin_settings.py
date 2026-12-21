"""Admin settings routes: visual profile, machine tuning and OpenRouter relays.

Main owns config and .env values; Admin projects the local visual profile and
forwards validated writes. Instance lookup and HTTP transports are callables
resolved per request, so a rebind or restart cannot pin a stale object.

OpenRouter budgets, base URL and price caps are machine-wide: one API key and
one account-wide spend counter serve every Loom here, while each instance
enforces them from its own config.json. Saving in Admin therefore writes Main
and then carries the same values to every other registered Loom — through the
instance's own config API when it answers, and into its config file when it is
stopped, so its next start enforces the values Admin shows. The read route
reports each instance's saved values so drift is visible instead of silent.
"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from exo.core import instance_config, subagent_order
from exo.core.instance_config import (
    LOCAL_SERVER_SETTING_KEYS,
    OPENROUTER_NUMERIC_KEYS,
    OPENROUTER_SETTING_KEYS,
    read_settings,
    same_value,
    write_settings,
)

# Re-exported so admin_server.py resolves the mounted endpoint from this module.
from exo.web.router_support import endpoint_for


# Non-secret OpenRouter config keys editable from the admin OpenRouter tab.
OPENROUTER_CONFIG_KEYS = OPENROUTER_SETTING_KEYS


def _label(name: str, info: dict) -> str:
    return str(info.get("label") or name)


def _mismatched(payload: dict, saved: dict) -> list[str]:
    """Keys whose saved value an instance did not report back."""
    return [
        key for key, value in payload.items()
        if key not in saved or not same_value(key, value, saved[key])
    ]


def drift_from_main(main_values: dict, other: dict) -> dict:
    """Values an instance does not share with Main, including values it never saved."""
    return {
        key: other.get(key) for key in OPENROUTER_CONFIG_KEYS
        if main_values.get(key) is not None
        and (key not in other or not same_value(key, main_values[key], other[key]))
    }


async def instance_openrouter_state(info: dict, *, get_instance) -> dict:
    """What one Loom would enforce now: live config when it answers, else its file."""
    port = info.get("port")
    if port and get_instance is not None:
        try:
            response = await get_instance(int(port), "/api/config")
            body = response.json() if response.status_code == 200 else None
            if isinstance(body, dict):
                return {
                    "reachable": True,
                    "settings": {
                        key: body[key]
                        for key in OPENROUTER_CONFIG_KEYS
                        if key in body
                    },
                }
        except Exception:
            pass
    try:
        return {"reachable": False, "settings": read_settings(info.get("data_root"))}
    except Exception as error:
        return {"reachable": False, "settings": {}, "error": str(error)}


async def apply_machine_settings(
    values: dict,
    *,
    instances: dict,
    put_instance: Callable[[int, str, dict], Awaitable[httpx.Response]],
) -> list[dict]:
    """Carry saved values to every registered Loom except Main.

    A Loom that answers gets its live config updated through its own API, so the
    guardrail changes immediately. A Loom that does not answer gets the values
    merged into its config.json for its next start. Anything else is reported as
    a failure instead of being skipped silently.
    """
    results: list[dict] = []
    for name, info in sorted((instances or {}).items()):
        if name in {"main", "test"}:
            continue
        entry = {
            "name": name,
            "label": _label(name, info),
            "port": info.get("port"),
        }
        port = info.get("port")
        response = None
        if port and put_instance is not None:
            try:
                response = await put_instance(int(port), "/api/config", values)
            except Exception:
                response = None
        if response is not None:
            if response.status_code != 200:
                outcome = {
                    "status": "failed",
                    "error": f"instance returned HTTP {response.status_code}",
                }
            else:
                saved = response.json() if isinstance(response.json(), dict) else {}
                missing = _mismatched(values, saved)
                outcome = (
                    {"status": "failed",
                     "error": "instance did not persist " + ", ".join(missing)}
                    if missing else {"status": "applied", "via": "instance"}
                )
            if outcome["status"] == "applied":
                results.append({**entry, **outcome})
                continue
            # The guardrail is machine-wide even when that instance cannot take
            # it now: leave the right values in its file for its own re-read and
            # its next start, while still reporting the API failure.
            try:
                write_settings(info.get("data_root"), values)
            except Exception as error:
                outcome = {**outcome, "error": f"{outcome['error']}; config file: {error}"}
            else:
                outcome = {**outcome, "via": "config-file"}
            results.append({**entry, **outcome})
            continue
        try:
            write_settings(info.get("data_root"), values)
        except Exception as error:
            results.append({**entry, "status": "failed", "error": str(error)})
        else:
            results.append({**entry, "status": "applied", "via": "config-file"})
    return results


# Original name, kept for existing callers; the helper carries any machine-wide keys.
apply_openrouter_settings = apply_machine_settings


def create_settings_router(
    *,
    get_main_instance: Callable[[], dict | None],
    get_instance: Callable[..., Awaitable[httpx.Response]],
    post_instance: Callable[..., Awaitable[httpx.Response]],
    put_instance: Callable[[int, str, dict], Awaitable[httpx.Response]],
    get_instances: Callable[[], dict] | None = None,
) -> APIRouter:
    """Compose settings routes with live Main lookup and instance transports."""
    router = APIRouter()
    # Serializes the models-config read/modify/write; one lock for this router.
    machine_settings_lock = asyncio.Lock()

    def main_port() -> int | None:
        info = get_main_instance()
        return info.get("port") if info else None

    def other_instances() -> list[tuple[str, dict]]:
        try:
            registered = dict(get_instances() or {}) if get_instances else {}
        except Exception:
            registered = {}
        return [
            (name, dict(info))
            for name, info in sorted(registered.items())
            if name not in {"main", "test"}
        ]

    @router.get("/api/visual-settings")
    async def api_visual_settings():
        from exo.web.visual_settings import load, schema
        return JSONResponse({"values":load(),"fields":schema(),"main_port":main_port()},headers={"Cache-Control":"no-store"})

    @router.post("/api/visual-settings")
    async def api_save_visual_settings(data: dict):
        from exo.web.visual_settings import save
        try:
            return {"values":save(data)}
        except ValueError as error:
            return JSONResponse({"error":str(error)},status_code=400)

    @router.get("/api/machine-settings")
    async def api_machine_settings():
        from exo.core.machine_settings import FIELDS, TUNING_FIELDS, schema
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503)
        try:
            responses = await asyncio.gather(*(get_instance(port, path) for path in
                ("/api/config", "/api/models-config", "/api/disk-models")))
            if any(response.status_code != 200 for response in responses):
                raise ValueError("Main unavailable")
            cfg, tuning, disk = (response.json() for response in responses)
            return JSONResponse({"fields": schema(FIELDS), "tuning_fields": schema(TUNING_FIELDS),
                                 "settings": {key: cfg.get(key) for key, *_ in FIELDS},
                                 "models": tuning.get("models", {}), "disk_models": disk.get("models", [])},
                                headers={"Cache-Control": "no-store"})
        except Exception:
            return JSONResponse({"error": "Main settings unavailable."}, status_code=503)

    @router.post("/api/machine-settings")
    async def api_save_machine_settings(data: dict):
        from exo.core.machine_settings import FIELDS, TUNING_FIELDS, validate
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503)
        fanned_out = None
        try:
            if set(data) == {"settings"}:
                settings = validate(data["settings"], FIELDS)
                response = await put_instance(port, "/api/config", settings)
                # One llama-server serves every Loom on this machine, so its
                # host/model/executable are carried to named Looms too; otherwise
                # their local children keep asking for a stale model.
                local_server = {key: settings[key] for key in LOCAL_SERVER_SETTING_KEYS
                                if settings.get(key)}
                if response.status_code == 200 and local_server:
                    try:
                        registered = dict(get_instances() or {}) if get_instances else {}
                    except Exception:
                        registered = {}
                    fanned_out = await apply_machine_settings(
                        local_server, instances=registered, put_instance=put_instance)
                if response.status_code == 200 and "default_permission_profile" in settings:
                    check = await get_instance(port, "/api/config")
                    saved = check.json() if check.status_code == 200 else {}
                    if "default_permission_profile" not in saved:
                        return JSONResponse({"error": "Main has not loaded default trust support. Restart Main manually, then reload settings and save again."}, status_code=409)
                    if saved["default_permission_profile"] != settings["default_permission_profile"]:
                        return JSONResponse({"error": "Default trust level was not persisted. Reload settings and retry."}, status_code=409)
            elif set(data) == {"model", "tuning"} and isinstance(data["model"], str) and data["model"]:
                tuning = validate(data["tuning"], TUNING_FIELDS)
                async with machine_settings_lock:
                    current = await get_instance(port, "/api/models-config")
                    if current.status_code != 200:
                        raise RuntimeError("Main settings unavailable")
                    models = current.json().get("models", {})
                    if data["model"] not in models:
                        raise ValueError("Choose a model available on disk")
                    models[data["model"]] = {**models[data["model"]], **tuning}
                    response = await put_instance(port, "/api/models-config", {"models": models})
            else:
                raise ValueError("Supply settings or a model and tuning")
            if response.status_code != 200:
                raise RuntimeError("Main could not save settings")
            return {"ok": True, "instances": fanned_out} if fanned_out else {"ok": True}
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except Exception:
            return JSONResponse({"error": "Main could not save settings."}, status_code=503)

    @router.get("/api/openrouter/settings")
    async def api_openrouter_settings():
        """Machine-wide OpenRouter settings, plus what every other Loom has saved."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        try:
            cfg_resp = await get_instance(port, "/api/config")
            sec_resp = await get_instance(port, "/api/openrouter/secrets")
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        cfg = cfg_resp.json() if cfg_resp.status_code == 200 and isinstance(cfg_resp.json(), dict) else {}
        secrets = {}
        if sec_resp.status_code == 200:
            body = sec_resp.json()
            if isinstance(body, dict):
                secrets = body.get("status") if isinstance(body.get("status"), dict) else {}
        settings = {k: cfg.get(k) for k in OPENROUTER_CONFIG_KEYS}
        instances = []
        for name, info in other_instances():
            state = await instance_openrouter_state(info, get_instance=get_instance)
            drift = drift_from_main(settings, state["settings"])
            instances.append({
                "name": name,
                "label": _label(name, info),
                "port": info.get("port"),
                "reachable": state["reachable"],
                "settings": state["settings"],
                "in_sync": not drift,
                "drift": drift,
                **({"error": state["error"]} if state.get("error") else {}),
            })
        return JSONResponse({
            "settings": settings,
            "secrets": secrets,
            "instances": instances,
        }, headers=headers)

    @router.post("/api/openrouter/settings")
    async def api_post_openrouter_settings(data: dict = None):
        """Save machine-wide OpenRouter values on Main and on every other Loom."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        data = data or {}
        try:
            payload = instance_config.normalize(
                {key: data[key] for key in OPENROUTER_CONFIG_KEYS if key in data}
            )
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=400, headers=headers)
        if not payload:
            return JSONResponse({"error": "No OpenRouter settings supplied."}, status_code=400, headers=headers)
        try:
            resp = await put_instance(port, "/api/config", payload)
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        if resp.status_code != 200:
            return JSONResponse({"error": f"Main EXO returned HTTP {resp.status_code}."}, status_code=502, headers=headers)
        cfg = resp.json() if isinstance(resp.json(), dict) else {}
        try:
            registered = dict(get_instances() or {}) if get_instances else {}
        except Exception:
            registered = {}
        applied = await apply_openrouter_settings(
            payload, instances=registered, put_instance=put_instance
        )
        return JSONResponse({
            "ok": True,
            "settings": {k: cfg.get(k) for k in OPENROUTER_CONFIG_KEYS},
            "main_missing": _mismatched(payload, cfg) if cfg else [],
            "instances": applied,
        })

    @router.post("/api/openrouter/secrets")
    async def api_post_openrouter_secrets_proxy(data: dict = None):
        """Store OpenRouter keys in Main's .env without echoing them back."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        data = data or {}
        payload = {}
        for field in ("api_key", "media_api_key", "management_key"):
            if data.get(field):
                payload[field] = str(data[field]).strip()
            elif data.get(f"clear_{field}") is True:
                payload[field] = ""
        if not payload:
            return JSONResponse({"error": "Paste at least one key to save."}, status_code=400, headers=headers)
        try:
            resp = await post_instance(port, "/api/openrouter/secrets", payload)
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        if resp.status_code != 200:
            return JSONResponse({"error": f"Main EXO returned HTTP {resp.status_code}."}, status_code=502, headers=headers)
        return JSONResponse({"ok": True, "secrets": (resp.json() or {}).get("status", {})})

    @router.get("/api/models/openrouter")
    async def api_get_openrouter_models():
        """Relay Main's merged OpenRouter model list for the slugs editor."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        try:
            resp = await get_instance(port, "/api/models/openrouter")
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        if resp.status_code != 200:
            return JSONResponse({"error": f"Main EXO returned HTTP {resp.status_code}."}, status_code=502, headers=headers)
        return JSONResponse(resp.json(), headers=headers)

    @router.post("/api/models/openrouter")
    async def api_post_openrouter_models_proxy(data: dict = None):
        """Relay the OpenRouter slug list and removals to Main; Main validates and hot-reloads."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        data = data or {}
        models = data.get("models")
        if not isinstance(models, list):
            return JSONResponse({"error": "Body must contain a 'models' list."}, status_code=400, headers=headers)
        # Removals are forwarded only when the editor sent them, so a plain save is unchanged.
        payload = {"models": models}
        if "hidden" in data:
            payload["hidden"] = data["hidden"]
        try:
            resp = await post_instance(port, "/api/models/openrouter", payload)
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        if resp.status_code != 200:
            detail = None
            try:
                body = resp.json()
                detail = (body or {}).get("detail")
            except Exception:
                pass
            return JSONResponse({"error": detail or f"Main EXO returned HTTP {resp.status_code}."},
                                status_code=resp.status_code if resp.status_code >= 400 else 502, headers=headers)
        return JSONResponse(resp.json(), headers=headers)


    @router.get("/api/subagent/models")
    async def api_subagent_models():
        """Main's child model catalog plus the machine-wide saved preferences."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        try:
            models_resp = await get_instance(port, "/api/agent-models")
            config_resp = await get_instance(port, "/api/config")
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        if models_resp.status_code != 200:
            return JSONResponse({"error": f"Main EXO returned HTTP {models_resp.status_code}."},
                                status_code=502, headers=headers)
        body = models_resp.json() if isinstance(models_resp.json(), dict) else {}
        saved = {key: [] for key in subagent_order.NORMALIZERS}
        if config_resp.status_code == 200:
            cfg = config_resp.json() if isinstance(config_resp.json(), dict) else {}
            for key, normalizer in subagent_order.NORMALIZERS.items():
                if key in cfg:
                    try:
                        saved[key] = normalizer(cfg[key])
                    except ValueError:
                        pass
        # Disabled entries are hidden from the normal catalog; Admin needs the
        # full catalog to show and re-enable them.
        if (saved[subagent_order.DISABLED_MODELS_KEY]
                or saved[subagent_order.DISABLED_HARNESSES_KEY]):
            try:
                full_resp = await get_instance(port, "/api/agent-models?include_disabled=1")
            except Exception:
                full_resp = None
            if full_resp is not None and full_resp.status_code == 200:
                full_body = full_resp.json()
                if isinstance(full_body, dict):
                    body = full_body
        return JSONResponse({
            **body,
            "order": saved[subagent_order.KEY],
            "disabled_models": saved[subagent_order.DISABLED_MODELS_KEY],
            "disabled_harnesses": saved[subagent_order.DISABLED_HARNESSES_KEY],
            "disfavored_harnesses": saved[subagent_order.DISFAVORED_HARNESSES_KEY],
        }, headers=headers)

    @router.put("/api/subagent/order")
    async def api_put_subagent_order(data: dict = None):
        """Save machine-wide preferences on Main and every registered Loom."""
        headers = {"Cache-Control": "no-store"}
        port = main_port()
        if not port:
            return JSONResponse({"error": "Main EXO is not configured."}, status_code=503, headers=headers)
        data = data or {}
        api_keys = {
            "order": subagent_order.KEY,
            "disabled_models": subagent_order.DISABLED_MODELS_KEY,
            "disabled_harnesses": subagent_order.DISABLED_HARNESSES_KEY,
            "disfavored_harnesses": subagent_order.DISFAVORED_HARNESSES_KEY,
        }
        try:
            payload = {subagent_order.KEY: subagent_order.normalize(data.get("order"))}
            for api_key in api_keys:
                if api_key != "order" and api_key in data:
                    config_key = api_keys[api_key]
                    payload[config_key] = subagent_order.NORMALIZERS[config_key](data[api_key])
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=400, headers=headers)

        def _matches(candidate):
            if not isinstance(candidate, dict):
                return False
            return all(list(candidate.get(key) or []) == value
                       for key, value in payload.items())

        try:
            resp = await put_instance(port, "/api/config", payload)
        except Exception:
            return JSONResponse({"error": "Main EXO is unreachable."}, status_code=503, headers=headers)
        if resp.status_code != 200:
            return JSONResponse({"error": f"Main EXO returned HTTP {resp.status_code}."},
                                status_code=502, headers=headers)
        saved = resp.json() if isinstance(resp.json(), dict) else {}
        if not _matches(saved):
            return JSONResponse({"error": "Main EXO did not persist the subagent preferences."},
                                status_code=502, headers=headers)
        results = []
        for name, info in other_instances():
            if name in {"main", "test"}:
                continue
            entry = {"name": name, "label": _label(name, info), "port": info.get("port")}
            instance_port = info.get("port")
            outcome = None
            if instance_port:
                response = None
                try:
                    response = await put_instance(int(instance_port), "/api/config", payload)
                except Exception:
                    response = None
                if response is not None:
                    if response.status_code == 200:
                        instance_saved = response.json() if isinstance(response.json(), dict) else {}
                        if _matches(instance_saved):
                            outcome = {"status": "applied", "via": "instance"}
                        else:
                            outcome = {"status": "failed",
                                       "error": "instance did not persist subagent preferences"}
                    else:
                        outcome = {"status": "failed",
                                   "error": f"instance returned HTTP {response.status_code}"}
            if outcome is None or outcome["status"] != "applied":
                try:
                    subagent_order.write_fields(info.get("data_root"), payload)
                except Exception as error:
                    detail = (outcome or {}).get("error")
                    outcome = {"status": "failed",
                               "error": f"{detail + '; ' if detail else ''}config file: {error}"}
                else:
                    outcome = {"status": "applied", "via": "config-file"}
            results.append({**entry, **outcome})
        body = {"ok": True, "order": payload[subagent_order.KEY],
                "main": {"status": "applied", "via": "instance"},
                "instances": results}
        for api_key, config_key in api_keys.items():
            if config_key in payload:
                body[api_key] = payload[config_key]
        return JSONResponse(body, headers=headers)

    return router
