"""Model selector routing, Dream shim launch, operator lockdown and turn attestation.

These helpers classify a Claude Code selector into a harness, refuse operator
traffic that no approved profile covers, and record the strongest model identity
evidence for a turn. This module never imports ``server``. Collaborators that
``server.py`` owns (``_ws_send``, ``_update_gen_snapshot``, ``_extension_registry``)
arrive as keyword-only overrides, so ``server`` can pass its current globals at
call time and test monkeypatches on ``server`` keep taking effect.
"""
import asyncio
import json
import os
import subprocess
import sys

import httpx
from fastapi import HTTPException

from exo.core import database as _database
from exo.core import model_registry
from exo.core.config import config
from exo.paths import ROOT
from exo.providers import goose_client
from exo.providers import openrouter_client


# The Dream shim child process is owned here; it is the only writer of this global.
_dream_shim_proc: subprocess.Popen | None = None


def _mode_for_cc_model(cc_model: str | None) -> str | None:
    route = model_registry.resolve(cc_model)
    mode = route.get("mode")
    # Weave keeps its explicit conversation-mode selection; local GGUFs launch Claude Code via llama-server.
    return mode if mode in {"claude", "gemini", "codex", "goose", "openrouter", "umans", "local"} else ("claude" if is_dream_claude_model(cc_model) else None)


def session_mode_for_cc_model(cc_model: str | None) -> str:
    """The mode Loom stores on a turn and compares when resuming.

    Narrower than the conversation mode: every Claude Code launch that keeps a
    native Claude session (Anthropic, Umans, local llama) stores ``claude``,
    while OpenRouter and Dream launches keep their own session namespaces.
    ``claude_turn`` stores exactly this value, so the pre-send continuity
    preview can ask the same resume rule the turn will run.
    """
    model = str(cc_model or "")
    mode = model_registry.resolve(model).get("mode")
    if mode in {"gemini", "codex", "goose"}:
        return mode
    if is_dream_claude_model(model):
        return "dream-claude"
    if openrouter_client.is_openrouter_model(model):
        return "openrouter-claude"
    return "claude"


def is_codex_model(model: str) -> bool:
    return model_registry.resolve(model).get("mode") == "codex"


def is_gemini_model(model: str) -> bool:
    return model_registry.resolve(model).get("mode") == "gemini"


def is_umans_model(model: str) -> bool:
    """Check if model ID is an Umans AI model (e.g. umans-coder, umans-flash)."""
    return model_registry.resolve(model).get("mode") == "umans"


def is_goose_model(model: str) -> bool:
    return goose_client.is_goose_model(model)


def _umans_disabled_detail() -> str:
    return (
        "Umans AI models are deprecated and disabled in Loom. "
        "Use the OpenRouter GLM/Kimi entries, or enable the legacy Umans "
        "compatibility switch in Settings."
    )


def _reject_disabled_umans_for_new_selection(model: str | None, *, existing_model: str | None = None):
    if not model or config.enable_umans_models or not is_umans_model(model):
        return
    if existing_model and is_umans_model(existing_model):
        return
    raise HTTPException(status_code=400, detail=_umans_disabled_detail())


def is_dream_claude_model(model: str) -> bool:
    """True for the explicit Claude Code -> Dream shim selector value."""
    if not model:
        return False
    ml = model.lower()
    if ml.startswith("dream:"):
        return True
    dream_model = (getattr(config, "dream_model", "") or "").lower()
    return bool(dream_model and ml == dream_model and "diffusiongemma" in ml)


def _dream_claude_model_id(model: str) -> str:
    if model and model.lower().startswith("dream:"):
        return model.split(":", 1)[1] or (getattr(config, "dream_model", "") or "diffusiongemma")
    return model or (getattr(config, "dream_model", "") or "diffusiongemma")


def _goose_selector_for_model(model: str | None) -> str | None:
    """Return a Goose-routed selector for models Goose can host directly."""
    raw = (model or "").strip()
    if not raw:
        return None
    if goose_client.is_goose_model(raw):
        return raw
    if openrouter_client.is_openrouter_model(raw):
        return f"goose:openrouter:{openrouter_client.model_slug(raw)}"
    if raw.lower().endswith(".gguf"):
        return f"goose:llama:{raw}"
    if is_dream_claude_model(raw):
        return f"goose:dream:{_dream_claude_model_id(raw)}"
    return None


def _dream_shim_url() -> str:
    port = os.getenv("DREAM_SHIM_PORT", "8788")
    base = os.getenv("DREAM_SHIM_BASE_URL", f"http://127.0.0.1:{port}")
    if not base.startswith(("http://", "https://")):
        base = f"http://{base}"
    return base.replace("//localhost", "//127.0.0.1").rstrip("/")


async def _ensure_dream_shim_running() -> tuple[bool, str]:
    """Start the Anthropic->Dream shim on demand.

    This is intentionally scoped to Dream-Claude launches. It does not affect
    Dream Space, Weave, Hermes, or the normal llama-server backend.
    """
    global _dream_shim_proc
    url = _dream_shim_url()
    try:
        async with httpx.AsyncClient(timeout=0.75) as client:
            r = await client.get(f"{url}/health")
            if r.status_code == 200:
                return True, url
    except Exception:
        pass

    script = ROOT / 'exo/providers/anthropic_dream_router.py'
    if not script.is_file():
        return False, f"Dream shim script not found: {script}"

    if _dream_shim_proc and _dream_shim_proc.poll() is None:
        return True, url

    try:
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        log_path = ROOT / "dream_shim.log"
        log = open(log_path, "a", encoding="utf-8")
        _dream_shim_proc = subprocess.Popen(
            [sys.executable, str(script)],
            cwd=str(ROOT),
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            **kwargs,
        )
    except Exception as e:
        return False, f"Failed to start Dream shim: {e}"

    for _ in range(30):
        await asyncio.sleep(0.2)
        try:
            async with httpx.AsyncClient(timeout=0.5) as client:
                r = await client.get(f"{url}/health")
                if r.status_code == 200:
                    return True, url
        except Exception:
            pass
    return False, f"Dream shim started but did not answer at {url}/health"


def _extension_registry():
    """Registry of user-approved workspace extensions (seam for tests)."""
    from exo.extensions.managed_extensions import ExtensionRegistry
    return ExtensionRegistry()


def _operator_profiles(*, extension_registry_fn=None) -> list[dict]:
    """Approved operator profiles, or none when the registry cannot be read."""
    registry_fn = extension_registry_fn or _extension_registry
    try:
        return registry_fn().operator_profiles()
    except Exception:
        print("[OPERATOR] Could not read operator profiles; operator mode fails closed")
        return []


def _operator_mcp_names(*, extension_registry_fn=None) -> list[str]:
    """Expected operator MCP names for the Codex diagnostics endpoint."""
    registry_fn = extension_registry_fn or _extension_registry
    if not any("codex" in p["providers"] for p in _operator_profiles(extension_registry_fn=registry_fn)):
        return []
    try:
        names = set(registry_fn().mcp_servers(scope="operator", provider="codex"))
    except Exception:
        return []
    return sorted(names | {"web-tools"})


def _operator_block_reason(
    cc_model: str, *, use_umans: bool = False, operator_profiles_fn=None
) -> str | None:
    """Refuse operator traffic that has no approved profile or lockdown port.

    Operator mode attaches only the MCP surface of an approved extension
    profile. With no profile there is nothing to attach, and a provider the
    profiles do not list runs with its default toolset (shell, file writes)
    in the operator workspace — the side-channel the lockdown exists to
    close. Both cases fail before any provider launch. "claude" covers the
    whole claude_client launch family (incl. local llama); "umans" is tracked
    separately although it launches through claude_client.
    """
    profiles = (operator_profiles_fn or _operator_profiles)()
    if not profiles:
        return (
            "Operator mode needs an approved operator extension profile, and "
            "none is registered. Register and approve an extension whose "
            "manifest declares an operator profile in Admin > Extensions."
        )
    allowed = {provider for p in profiles for provider in p["providers"]}
    provider = (
        "gemini" if is_gemini_model(cc_model)
        else "codex" if is_codex_model(cc_model)
        else "goose" if is_goose_model(cc_model)
        else "dream" if is_dream_claude_model(cc_model)
        else "umans" if use_umans or is_umans_model(cc_model)
        else "claude"
    )
    if provider in allowed:
        return None
    return (
        f"Operator mode is not enabled for provider '{provider}' by any approved "
        f"operator profile (model {cc_model!r}); pick one of: "
        f"{', '.join(sorted(allowed))}."
    )


def models_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    def norm(s: str) -> str:
        s = s.lower()
        if s.endswith(".gguf"):
            s = s[:-5]
        return "".join(c for c in s if c.isalnum())
    na = norm(a)
    nb = norm(b)
    return na == nb or na in nb or nb in na


_MODEL_ATTESTATION_SOURCE_DEFAULTS = {
    "codex_app_server_thread_response": ("Codex app-server", "harness"),
    "claude_code_system_init": ("Claude Code", "harness"),
    "anthropic_compatible_message_start": ("Claude Code", "provider_response"),
    "agy_cli_launch_arguments": ("Antigravity (agy)", "launch"),
    "antigravity_stream_init": ("Antigravity (agy)", "harness"),
    "goose_process_environment": ("Goose ACP", "launch"),
    "goose_acp_session_model_state": ("Goose ACP", "harness"),
    "hermes_acp_session_model_state": ("Hermes ACP", "harness"),
    "hermes_acp_set_model_ack": ("Hermes ACP", "harness"),
    "openrouter_request_accepted": ("OpenRouter API", "launch"),
    "openrouter_request_configuration": ("OpenRouter API", "launch"),
    "openrouter_stream_chunk": ("OpenRouter API", "provider_response"),
    "openrouter_completion_response": ("OpenRouter API", "provider_response"),
    "dream_request_configuration": ("Dream", "launch"),
    "llama_server_request_configuration": ("Llama Server", "launch"),
}


def requested_turn_model_attestation(model: str, harness: str, **metadata) -> dict:
    """Capture a turn's selected route before launch; this is not runtime proof."""
    return {
        **metadata,
        "status": "requested",
        "harness": harness,
        "requested_model": model,
        "source": "loom_ui_selection",
        "verification_level": "selection",
    }


def _normalize_turn_model_attestation(attestation: dict) -> dict:
    """Fill schema fields omitted by attestations from older live adapters."""
    normalized = dict(attestation)
    defaults = _MODEL_ATTESTATION_SOURCE_DEFAULTS.get(normalized.get("source"))
    if defaults:
        if not normalized.get("harness"):
            normalized["harness"] = defaults[0]
        if not normalized.get("verification_level"):
            normalized["verification_level"] = defaults[1]
    if not normalized.get("harness"):
        normalized["harness"] = "Unknown harness"
    if not normalized.get("verification_level"):
        normalized["verification_level"] = (
            "harness" if normalized.get("status") == "verified" else "selection"
        )
    return normalized


def _attach_preparation_provenance(attestation: dict, task=None) -> dict:
    """Attach every preparatory inference to the visible turn identity.

    A provider attestation proves only the user-facing generation.  It must not
    turn the whole turn green while a hidden preparation call used a different
    or unverified model.  Accepted preparation calls already contain the
    destination route and provider-attested model; preserve that chain here and
    fail the aggregate status closed when it disagrees with the selected model.
    """
    candidate = dict(attestation)
    task = task or asyncio.current_task()
    trace = getattr(task, "_context_trace", None) if task else None
    raw_calls = (
        trace.get("preparation_attempts") or trace.get("preparation_calls")
        if isinstance(trace, dict) else None
    )
    if not isinstance(raw_calls, list) or not raw_calls:
        return candidate

    selected = (
        candidate.get("requested_model")
        or candidate.get("launch_model")
        or candidate.get("effective_model")
    )
    preparation = []
    chain_verified = True
    for index, raw in enumerate(raw_calls, 1):
        if not isinstance(raw, dict):
            chain_verified = False
            continue
        route = raw.get("route") if isinstance(raw.get("route"), dict) else {}
        route_model = route.get("model")
        attested_model = raw.get("attested_model")
        accepted = raw.get("accepted") is True
        matches = bool(
            selected and route_model and attested_model
            and models_match(str(selected), str(route_model))
            and models_match(str(route_model), str(attested_model))
        )
        chain_verified = chain_verified and accepted and matches
        preparation.append({
            "phase": "context_preparation",
            "call": index,
            "harness": route.get("harness"),
            "requested_model": route_model,
            "effective_model": attested_model,
            "backend": route.get("backend"),
            "status": "verified" if accepted and matches else "unverified",
        })

    candidate["preparation"] = {
        "call_count": len(raw_calls),
        "operation_id": trace.get("operation_id") if isinstance(trace, dict) else None,
        "status": "verified" if chain_verified and len(preparation) == len(raw_calls) else "unverified",
        "calls": preparation,
    }
    if not chain_verified or len(preparation) != len(raw_calls):
        candidate["status"] = "unverified"
        candidate["identity_warning"] = (
            "One or more context-preparation calls were not verified as the selected destination model"
        )
    return candidate


async def _record_turn_model_attestation(
    conv_id: int,
    draft_msg_id: int,
    parent_id: int | None,
    attestation: dict | None,
    gen_key=None,
    *,
    db=None,
    ws_send_fn=None,
    update_gen_snapshot_fn=None,
) -> dict | None:
    """Persist and broadcast the strongest model identity evidence for a turn.

    The database write is authoritative. ``update_gen_snapshot_fn`` and
    ``ws_send_fn`` are live-delivery hooks: when omitted, the snapshot update
    and the WebSocket broadcast are skipped, and the persisted attestation is
    still returned for the next reload.
    """
    if not isinstance(attestation, dict):
        return None
    database = _database if db is None else db
    candidate = _attach_preparation_provenance(
        _normalize_turn_model_attestation(attestation)
    )
    payload_budget = getattr(asyncio.current_task(), "_replay_budget", None)
    if payload_budget:
        candidate["payload_budget"] = payload_budget
    context_plan = getattr(asyncio.current_task(), "_context_plan", None)
    if context_plan:
        candidate["context_plan"] = context_plan
    existing = None
    message = await database.get_message(draft_msg_id)
    if message and message.get("model_attestation"):
        try:
            existing = _normalize_turn_model_attestation(
                json.loads(message["model_attestation"])
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            existing = None
    if isinstance(existing, dict):
        existing_status = existing.get("status")
        candidate_status = candidate.get("status")
        weak_statuses = {"requested", "configured", "unverified"}
        if existing_status in {"verified", "mismatch"} and candidate_status in weak_statuses:
            return existing
        if (
            existing_status == "verified"
            and candidate_status == "verified"
            and existing.get("verification_level") == "provider_response"
            and candidate.get("verification_level") != "provider_response"
        ):
            return existing

    await database.update_message_content(
        draft_msg_id,
        model_attestation=json.dumps(candidate, separators=(",", ":")),
    )
    if gen_key and update_gen_snapshot_fn is not None:
        update_gen_snapshot_fn(gen_key, model_attestation=candidate)
    if ws_send_fn is not None:
        await ws_send_fn(
            conv_id,
            {
                "type": "model_attestation",
                "draft_msg_id": draft_msg_id,
                "parent_id": parent_id,
                "attestation": candidate,
            },
        )
    return candidate


def _model_attestation_status_text(attestation: dict) -> str:
    status = attestation.get("status") or "unverified"
    harness = attestation.get("harness") or "agent harness"
    effective = attestation.get("effective_model") or attestation.get("launch_model") or "unknown"
    provider = attestation.get("model_provider") or "unknown provider"
    if status == "verified":
        return f"Verified by {harness}: {effective} via {provider}"
    if status == "mismatch":
        return f"Model mismatch in {harness}: runtime reported {effective}"
    if status == "configured":
        return f"Configured {harness}: {effective}; effective model not exposed by runtime"
    return f"Unverified {harness} model identity"
