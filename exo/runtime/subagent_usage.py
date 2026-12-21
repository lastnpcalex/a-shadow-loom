"""Compact provider quota attached to list_subagent_models.

The data is account-wide and cached: provider windows come from the existing
background monitor, and OpenRouter budget comes from the existing usage client.
This module never starts a model turn, reads prompts or exposes credentials.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

NOTE = (
    "Account-wide quota, shared across apps. A provider at 100% will refuse. "
    "These values are cached; the provider refreshes them in the background."
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _window(item: Any) -> dict | None:
    if not isinstance(item, dict):
        return None
    used = _number(item.get("used_percent"))
    if used is None or not 0 <= used <= 100:
        return None
    return {
        "label": str(item.get("label") or "")[:100],
        "used_percent": round(used, 1),
        "resets_at": _number(item.get("resets_at")),
        "window_minutes": _number(item.get("window_minutes")),
    }


def _providers(payload: Any) -> list[dict]:
    rows = []
    for item in (payload or {}).get("providers") or []:
        if not isinstance(item, dict):
            continue
        windows = [w for w in (_window(raw) for raw in item.get("windows") or []) if w]
        rows.append({
            "provider": item.get("provider"),
            "label": item.get("label") or item.get("provider"),
            "status": item.get("status"),
            "observed_at": _number(item.get("observed_at")),
            "windows": windows,
        })
    return rows


def _openrouter(payload: Any) -> dict:
    if not isinstance(payload, dict):
        return {"status": "unavailable", "reason": "OpenRouter usage was not returned."}
    if not payload.get("api_key_configured"):
        return {"status": "unavailable", "reason": "OpenRouter API key is not configured."}
    key = payload.get("current_key")
    if not isinstance(key, dict):
        return {"status": "unavailable",
                "reason": str(payload.get("current_key_error") or "OpenRouter key usage is unavailable.")[:200]}
    limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    used_weekly, limit_weekly = _number(key.get("usage_weekly")), _number(limits.get("weekly_limit_usd"))
    used_monthly, limit_monthly = _number(key.get("usage_monthly")), _number(limits.get("monthly_limit_usd"))
    return {
        "status": "ok",
        "daily_used_usd": _number(key.get("usage_daily")),
        "weekly_used_usd": used_weekly,
        "weekly_limit_usd": limit_weekly,
        "weekly_remaining_usd": (round(limit_weekly - used_weekly, 2)
                                 if used_weekly is not None and limit_weekly is not None else None),
        "monthly_used_usd": used_monthly,
        "monthly_limit_usd": limit_monthly,
        "monthly_remaining_usd": (round(limit_monthly - used_monthly, 2)
                                  if used_monthly is not None and limit_monthly is not None else None),
        "key_limit_usd": _number(key.get("limit")),
        "key_remaining_usd": _number(key.get("limit_remaining")),
    }


def format_snapshot(provider_payload: Any, openrouter_payload: Any, *,
                    now: float | None = None) -> dict:
    """Build the compact, credential-free usage object returned to agents."""
    providers = _providers(provider_payload)
    openrouter = _openrouter(openrouter_payload)
    warnings = []
    for provider in providers:
        for window in provider["windows"]:
            if window["used_percent"] >= 90:
                warnings.append(
                    f"{provider['label']} {window['label']} at {window['used_percent']:.1f}% used"
                )
    for label, used, limit in (
        ("OpenRouter weekly", openrouter.get("weekly_used_usd"), openrouter.get("weekly_limit_usd")),
        ("OpenRouter monthly", openrouter.get("monthly_used_usd"), openrouter.get("monthly_limit_usd")),
    ):
        if used is not None and limit and limit > 0 and (limit - used) / limit <= 0.1:
            warnings.append(f"{label} at {(used / limit) * 100:.0f}% used")
    return {
        "checked_at": now if now is not None else time.time(),
        "account_wide": True,
        "providers": providers,
        "openrouter": openrouter,
        "warnings": warnings,
        "note": NOTE,
    }


async def snapshot() -> dict:
    """Cached provider state plus a bounded OpenRouter read; never a model turn."""
    from exo.providers.provider_usage import monitor

    provider_payload = monitor.cached()
    openrouter_payload = None
    try:
        from exo.providers import openrouter_client

        openrouter_payload = await asyncio.wait_for(
            openrouter_client.usage_snapshot(), timeout=3.0)
    except Exception:
        openrouter_payload = None
    return format_snapshot(provider_payload, openrouter_payload)
