"""Canonical model catalog and provider discovery for Main.

``ModelCatalog`` owns the picker catalog (formerly ``server.CC_MODELS``) and
is its only writer. Each provider refresh takes a ticket when it starts. A
result is applied only if no later-started refresh for that provider has
already settled, so a slow, older discovery can never overwrite a newer one.
Every refresh records an explicit per-provider outcome:

- ``complete``: the provider's live discovery returned a list.
- ``cached``: live discovery returned nothing or failed; the local cache was used.
- ``failed``: nothing usable; the previous list is retained unchanged.
- ``skipped``: no login or a cancelled attempt; the previous list is retained.

Only discovery decides what is launchable. User curation (exo.core.model_picker)
filters and orders this catalog and never writes to it.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

import httpx

from exo.core import model_registry
from exo.core.config import config
from exo.providers import codex_client, gemini_client

PROVIDERS = ("anthropic", "gemini", "codex")


class DiscoveryError(Exception):
    """A single-provider refresh failed in a way the caller must report."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class ModelCatalog:
    def __init__(self, groups: list[dict]):
        self.groups = groups
        self._tickets = 0
        self._landed: dict[str, int] = {}
        self.outcomes: dict[str, dict] = {}
        self._codex_refreshing = 0
        self._codex_cache_baseline: list[dict] | None = None

    def begin(self) -> int:
        self._tickets += 1
        return self._tickets

    def settle(self, provider: str, ticket: int, status: str, *, detail: str = "",
               count: int = 0, apply=None) -> bool:
        """Record one provider result; False if a later refresh already settled."""
        if ticket < self._landed.get(provider, 0):
            return False
        if apply is not None:
            apply()
        # A newer failure is authoritative too: retain the current list and
        # its failure outcome instead of resurrecting an older request.
        self._landed[provider] = ticket
        self.outcomes[provider] = {"status": status, "detail": detail, "count": count,
                                   "at": time.time(), "ticket": ticket}
        return True

    def replace_group(self, prefix: str, fallback_name: str, models: list[dict]) -> None:
        for group in self.groups:
            if group["group"].startswith(prefix):
                group["models"] = models
                return
        self.groups.append({"group": fallback_name, "models": models})

    def replace_anthropic(self, auto_models: list[dict], pinned_models: list[dict]) -> None:
        new_groups: list[dict] = []
        inserted = False
        for group in self.groups:
            if group["group"].startswith("Anthropic"):
                if not inserted:
                    new_groups.append({"group": "Anthropic — Auto", "models": auto_models})
                    new_groups.append({"group": "Anthropic — Pinned", "models": pinned_models})
                    inserted = True
            else:
                new_groups.append(group)
        if not inserted:
            new_groups.insert(0, {"group": "Anthropic — Pinned", "models": pinned_models})
            new_groups.insert(0, {"group": "Anthropic — Auto", "models": auto_models})
        self.groups[:] = new_groups

    def refresh_registry_groups(self) -> None:
        """Rebuild registry-derived groups after a registry hot reload.

        Refresh the OpenRouter and Goose ACP groups from the live registry,
        preserving runtime-derived entries (Goose Dream selectors) which carry
        no registry model_id.
        """
        route_by_group = {
            "OpenRouter": "openrouter",
            "Goose ACP": "goose",
            "Goose ACP - Smart/Subagents": "goose_smart",
        }
        for group in self.groups:
            route = route_by_group.get(group.get("group", ""))
            if not route:
                continue
            fresh = {e["value"].casefold(): e for e in model_registry.REGISTRY.entries(route)}
            preserved = [m for m in group.get("models", []) if not m.get("model_id")]
            group["models"] = list(fresh.values()) + preserved


# ── Local provider caches ──

def load_local_codex_models() -> list[dict]:
    """Load Codex models from the local ~/.codex/models_cache.json file if it exists."""
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    cache_path = home / ".codex" / "models_cache.json"
    if not cache_path.exists():
        return []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        models = []
        for m in data.get("models", []):
            slug = m.get("slug")
            display_name = m.get("display_name")
            if (
                slug
                and display_name
                and m.get("visibility", "list") != "hide"
                and m.get("supported_in_api", True) is not False
            ):
                models.append({
                    "value": f"codex-{slug}",
                    "label": f"Codex ({display_name})"
                })
        return models
    except Exception as e:
        print(f"[CODEX] Failed to load local models cache: {e}")
        return []


def codex_picker_models(discovered: list[dict]) -> list[dict]:
    """Discovered selectors plus explicit catalog pins, without access claims."""
    rows = []
    seen = set()
    for row in [*discovered, *model_registry.REGISTRY.fallback("codex")]:
        identity = row["value"].casefold()
        if identity not in seen:
            rows.append(dict(row))
            seen.add(identity)
    return rows


def initial_codex_models() -> list[dict]:
    return codex_picker_models(load_local_codex_models())


def load_local_gemini_models() -> list[dict]:
    """Read cached models without blocking a request/startup on the agy CLI."""
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    cache_path = gemini_client.agy_models_cache_path()
    if not cache_path.exists():
        cache_path = home / ".gemini" / "models_cache.json"  # legacy read-only fallback
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8-sig"))
            models = gemini_client._agy_model_rows(data.get("models", []))
            if models:
                return models
        except Exception as e:
            print(f"[GEMINI] Failed to load local models cache: {e}")
    return []


def initial_gemini_models() -> list[dict]:
    return load_local_gemini_models() or model_registry.REGISTRY.fallback("gemini")


# ── Startup catalog ──
# Picker defaults are generated from the shared catalog. Discovery may replace
# native groups; runtime local/Dream entries are derived separately.

def initial_groups() -> list[dict]:
    registry = model_registry.REGISTRY
    pareto_models = [
        {"value": "claude-fable-5-2", "label": "Claude Fable 5.2 (Max in CC)", "effort": "max"},
        {"value": "codex-gpt-6.1-sol", "label": "GPT 6.1 Sol (Max)", "effort": "max"},
        {"value": "gemini:gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (Extra High)", "effort": "xhigh"},
        {"value": "codex-gpt-6.1-terra", "label": "GPT 6.1 Terra (Max)", "effort": "max"},
        {"value": "claude-haiku-5-5", "label": "Claude Haiku 5.5 (Max in CC)", "effort": "max"},
        {"value": "goose:openrouter:deepseek/deepseek-v4.1-flash-1017", "label": "DeepSeek V4.1 Flash 1017 (Max in Goose)", "effort": "max"},
        {"value": "goose:openrouter:z-ai/glm-5.3-flash", "label": "GLM 5.3 Flash (Extra High in Goose)", "effort": "xhigh"},
    ]
    return [
        {"group": "Pareto", "models": pareto_models},
        {"group": "Anthropic", "models": registry.fallback("anthropic")},
        {"group": "Antigravity (agy)", "models": initial_gemini_models()},
        {"group": "ChatGPT Codex (codex)", "models": initial_codex_models()},
        {"group": "Goose ACP", "models": registry.entries("goose") + [{
            "value": f"goose:dream:{config.dream_model}", "label": f"Goose Dream ({config.dream_model})"}]},
        {"group": "Goose ACP - Smart/Subagents", "models": registry.entries("goose_smart") + [{
            "value": f"goose:auto:dream:{config.dream_model}", "label": f"Goose Smart Dream ({config.dream_model})"}]},
        {"group": "OpenRouter", "models": registry.entries("openrouter")},
        {"group": "Umans AI", "models": registry.fallback("umans")},
        {"group": "Dream via Claude Code", "models": [{
            "value": f"dream:{config.dream_model}", "label": f"Dream Claude ({config.dream_model})"}]},
    ]


# ── Served projection ──

def runtime_goose_llama_model(auto: bool = False) -> dict | None:
    """Goose selector for the currently configured local llama-server model."""
    model = (config.llama_model or "").strip()
    if not model:
        return None
    prefix = "goose:auto:llama:" if auto else "goose:llama:"
    label_prefix = "Goose Smart Llama Server" if auto else "Goose Llama Server"
    return {
        "value": f"{prefix}{model}",
        "label": f"{label_prefix} ({Path(model).name})",
    }


def _exogoo_labeled(model: dict) -> dict:
    """Name the Claude/GPT rows Antigravity proxies as ExoGoo in the served picker.

    They sit in the Antigravity group beside Gemini and share the Anthropic and
    OpenAI model names, so the bare label reads as a native route. The catalog
    keeps the provider's own label; only the served copy changes.
    """
    label = str(model.get("label") or "")
    if not gemini_client.is_exogoo_selector(model.get("value")) or label.startswith(gemini_client.EXOGOO_LABEL_PREFIX):
        return model
    return {**model, "label": gemini_client.EXOGOO_LABEL_PREFIX + label}


def runtime_groups(catalog: ModelCatalog) -> list[dict]:
    """Return catalog groups plus runtime-derived Goose local entries.

    The catalog is mutated by remote-model refreshes and is intentionally kept
    as the base list. The local llama model can change through Settings without
    a process restart, so derive the Goose-local selector when serving.
    """
    groups: list[dict] = []
    for group in catalog.groups:
        copied = {
            "group": group.get("group", ""),
            "models": list(group.get("models", [])),
        }
        if copied["group"].startswith("ChatGPT Codex"):
            # App-server can update its cache during an ordinary agent turn.
            # Re-read that local evidence instead of retaining the startup list
            # until an explicit refresh or a host restart. No provider call.
            cached = [] if catalog._codex_refreshing else load_local_codex_models()
            # Ignore the disk snapshot observed when refresh finished (even
            # a rejected older refresh may have written it). A subsequent
            # ordinary app-server cache change remains visible without a call.
            if cached and cached != catalog._codex_cache_baseline:
                # Remember the last usable cache in the owner too. A later
                # failed refresh or incomplete cache write must retain the
                # list already offered to the user, not the startup snapshot.
                catalog.replace_group("ChatGPT Codex", "ChatGPT Codex", cached)
                catalog._codex_cache_baseline = cached
                copied["models"] = list(cached)
            copied["models"] = codex_picker_models(copied["models"])
        if copied["group"] == "Goose ACP":
            entry = runtime_goose_llama_model(auto=False)
            if entry and not any(m.get("value") == entry["value"] for m in copied["models"]):
                copied["models"].append(entry)
        elif copied["group"] == "Goose ACP - Smart/Subagents":
            entry = runtime_goose_llama_model(auto=True)
            if entry and not any(m.get("value") == entry["value"] for m in copied["models"]):
                copied["models"].append(entry)
        # Explicit native pins supplement discovery, including after refresh.
        family = ("codex" if copied["group"].startswith("ChatGPT Codex") else
                  "gemini" if copied["group"].startswith("Antigravity") else
                  "anthropic" if copied["group"].startswith("Anthropic") and "Auto" not in copied["group"] else
                  "umans" if copied["group"] == "Umans AI" else None)
        if family:
            for entry in model_registry.REGISTRY.entries(family):
                if not any(m.get("value") == entry["value"] for m in copied["models"]):
                    copied["models"].append(entry)
        if copied["group"].startswith("Antigravity"):
            copied["models"] = [_exogoo_labeled(m) for m in copied["models"]]
        copied["models"] = [{**model_registry.resolve(m.get("value")), **m} for m in copied["models"]]
        groups.append(copied)
    return groups


class DreamPickerProbe:
    """Short-TTL Dream health result so picker filtering costs minimal latency.

    ``state["ok"]`` None means "never probed" and keeps the legacy show-Dream
    behavior until the first probe runs.
    """
    TTL_SEC = 60

    def __init__(self):
        self.state: dict = {"ok": None, "checked_at": 0.0}

    async def available(self) -> bool:
        now = time.time()
        if self.state["ok"] is not None and now - self.state["checked_at"] <= self.TTL_SEC:
            return self.state["ok"]
        try:
            from exo.providers import dream_client
            status = await asyncio.wait_for(dream_client.health(config.dream_host, timeout=1.0), timeout=1.2)
        except Exception:
            status = None
        self.state["ok"] = bool(status)
        self.state["checked_at"] = now
        return self.state["ok"]


def drop_dream_entries(groups: list[dict]) -> list[dict]:
    """Remove Dream-backed picker entries and the Dream group when Dream is down."""
    dream_prefixes = ("goose:dream:", "goose:auto:dream:", "dream:")
    filtered = []
    for group in groups:
        if group.get("group", "") == "Dream via Claude Code":
            continue
        models = [m for m in group.get("models", [])
                  if not str(m.get("value", "")).lower().startswith(dream_prefixes)]
        filtered.append({**group, "models": models})
    return filtered


def visible_groups(catalog: ModelCatalog, dream_available: bool | None) -> list[dict]:
    """Catalog groups, hiding disabled compatibility providers and a down Dream."""
    from exo.web.model_benchmarks import is_pareto_disabled

    groups = runtime_groups(catalog)
    if is_pareto_disabled():
        groups = [g for g in groups if g.get("group") != "Pareto"]
    if not config.enable_goose:
        groups = [
            {**g, "models": [m for m in g.get("models", []) if not str(m.get("value", "")).lower().startswith("goose:")]}
            if g.get("group") == "Pareto" else g
            for g in groups
        ]
    if config.enable_umans_models and config.enable_goose:
        if dream_available is False:
            groups = drop_dream_entries(groups)
        return groups
    groups = [
        group
        for group in groups
        if (config.enable_umans_models or "umans" not in group.get("group", "").lower())
        and (config.enable_goose or "goose" not in group.get("group", "").lower())
    ]
    if dream_available is False:
        groups = drop_dream_entries(groups)
    return groups


# ── Anthropic discovery ──
# 1M-context support is per family+version, not per family. Subscription users
# can only enable 1M via the CLI's `[1m]` model suffix (`--betas` is
# API-key-only), and the CLI's suffix parser is independent of alias-vs-full-ID
# resolution, so `sonnet[1m]` and `claude-sonnet-4-7[1m]` both work. Sonnet
# supports 1M across our surfaced range; Opus only from 4.7 onward (Opus 4.6 has
# no 1M tier and a pinned `claude-opus-4-6[1m]` just rate-limits/fails); Haiku
# never. Aliases (`opus`, `sonnet`) resolve to the latest version, which always
# supports 1M, so the Auto group emits `[1m]` for both.
CC_ONEM_MIN_VERSION = {"fable": (5, 0), "opus": (4, 7), "sonnet": (4, 5)}

# Family display order, applied to both the Auto group and within Pinned.
CC_FAMILY_ORDER = ["fable", "opus", "sonnet", "haiku"]
CC_ALIAS_FAMILIES = {"opus", "sonnet", "haiku"}

# claude-<family>-<major>[-<minor>][-<yyyymmdd>] — minor is 1-2 digits and
# optional (e.g. `claude-opus-4-20250514` is version 4.0 with a date, NOT
# minor=20250514). The optional 8-digit date tail is anchored so it can't be
# mistaken for the minor.
CC_MODEL_ID_RE = re.compile(
    r"^claude-(fable|opus|sonnet|haiku)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$",
    re.IGNORECASE,
)


def supports_1m(family: str, version: tuple[int, int]) -> bool:
    floor = CC_ONEM_MIN_VERSION.get(family)
    return floor is not None and version >= floor


def read_oauth_token() -> str | None:
    """Read the Claude Code subscription OAuth access token from the standard
    credentials file. Returns None if missing/unreadable. The expiresAt timestamp
    is intentionally not checked — the API returns 401 if it's actually expired,
    and reading the file each call means the user can refresh their session via
    the Claude Code CLI without restarting Loom."""
    cred_path = Path.home() / ".claude" / ".credentials.json"
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return (data.get("claudeAiOauth") or {}).get("accessToken")


def build_anthropic_model_dropdowns(api_models: list[dict]) -> tuple[list[dict], list[dict], dict[str, list]]:
    # Group every returned claude-* model by family. display_name comes
    # pre-formatted ("Claude Opus 4.8"); strip the "Claude " prefix so labels
    # read "Opus 4.8" to match the compact dropdown style.
    by_family: dict[str, list[tuple[tuple[int, int], str, str]]] = {
        f: [] for f in CC_FAMILY_ORDER
    }
    for m in api_models:
        model_id = m.get("id", "")
        match = CC_MODEL_ID_RE.match(model_id)
        if not match:
            continue
        family = match.group(1).lower()
        if family not in by_family:
            continue
        version = (int(match.group(2)), int(match.group(3) or 0))
        if version < (4, 5):
            continue
        label = (m.get("display_name") or "").removeprefix("Claude ").strip()
        if not label:
            label = f"{family.capitalize()} {version[0]}.{version[1]}"
        by_family[family].append((version, model_id, label))

    if not any(by_family.values()):
        raise ValueError("Anthropic /v1/models returned no recognizable claude-* models.")

    for family in by_family:
        by_family[family].sort(key=lambda t: t[0], reverse=True)

    # Auto group — one alias entry per family with a known Claude Code alias.
    # The CLI's bundled alias map (frozen at the CLI's build time) decides which
    # concrete ID runs, so the label can't honestly name a version.
    auto_models: list[dict] = []
    for family in CC_FAMILY_ORDER:
        if not by_family[family]:
            continue
        if family not in CC_ALIAS_FAMILIES:
            continue
        cap = family.capitalize()
        auto_models.append({"value": family, "label": f"{cap} (latest)"})
        # Alias resolves to the family's latest version, which always supports 1M
        # if any version in the family does.
        if family in CC_ONEM_MIN_VERSION:
            auto_models.append({"value": f"{family}[1m]", "label": f"{cap} (latest, 1M)"})

    # Pinned group — every concrete claude-* ID, with [1m] siblings interleaved
    # per version so each release block stays together. Fable's documented API
    # ID is already 1M-context, so we do not add a synthetic suffix variant.
    pinned_models: list[dict] = []
    for family in CC_FAMILY_ORDER:
        for _ver, model_id, label in by_family[family]:
            pinned_models.append({"value": model_id, "label": label})
            if family != "fable" and supports_1m(family, _ver):
                pinned_models.append({"value": f"{model_id}[1m]", "label": f"{label} (1M)"})

    return auto_models, pinned_models, by_family


# ── Refresh orchestration ──

async def refresh(catalog: ModelCatalog, provider: str = "all") -> dict:
    """Refresh Anthropic, Antigravity and/or Codex model options.

    provider can be "all", "anthropic", "gemini", or "codex". "all" runs every
    provider concurrently and reports failures per provider. A single-provider
    request raises DiscoveryError so the route can return its status.
    """
    req_provider = (provider or "all").strip().lower()
    if req_provider not in ("all", *PROVIDERS):
        raise DiscoveryError(400, f"Unknown provider {provider!r}")
    single = req_provider != "all"
    refreshed: list[str] = []
    skipped: dict[str, str] = {}
    by_family: dict = {}

    def report(name: str, ticket: int, status: str, detail: str, http_status: int = 502):
        accepted = catalog.settle(name, ticket, status, detail=detail)
        if single:
            raise DiscoveryError(http_status, detail)
        skipped[name] = detail if accepted else "A newer refresh already settled these models"

    def land(name: str, ticket: int, status: str, count: int, apply, detail: str = ""):
        if catalog.settle(name, ticket, status, detail=detail, count=count, apply=apply):
            refreshed.append(name)
            return True
        else:
            skipped[name] = "A newer refresh already updated these models"
            return False

    async def _anthropic(ticket):
        token = read_oauth_token()
        if not token:
            report("anthropic", ticket, "skipped", (
                "No Claude Code login found (~/.claude/.credentials.json). "
                "Run `claude` once to sign in, then retry." if single else
                "No Claude Code login found (~/.claude/.credentials.json)"), 401)
            return
        headers = {
            "Authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "oauth-2025-04-20",
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://api.anthropic.com/v1/models",
                    params={"limit": 100},
                    headers=headers,
                )
        except httpx.HTTPError as e:
            report("anthropic", ticket, "failed", f"Failed to reach Anthropic /v1/models: {e}")
            return
        if resp.status_code == 401:
            report("anthropic", ticket, "failed", (
                "Anthropic rejected the login token (expired?). "
                "Run `claude` and complete sign-in again, then retry." if single else
                "Anthropic rejected the login token (expired)"), 401)
            return
        if resp.status_code != 200:
            report("anthropic", ticket, "failed", (
                f"Anthropic /v1/models returned {resp.status_code}: {resp.text[:200]}" if single else
                f"Anthropic returned {resp.status_code}"))
            return
        try:
            auto_models, pinned_models, fams = build_anthropic_model_dropdowns(resp.json().get("data", []))
        except Exception as e:
            report("anthropic", ticket, "failed", str(e))
            return
        if land("anthropic", ticket, "complete", len(auto_models) + len(pinned_models),
                lambda: catalog.replace_anthropic(auto_models, pinned_models)):
            by_family.update(fams)

    async def _native(ticket, name, discover, load_cache, prefix, fallback_name, failure):
        def validate(models):
            if not isinstance(models, list) or any(
                not isinstance(row, dict)
                or not isinstance(row.get("value"), str) or not row["value"].strip()
                or not isinstance(row.get("label"), str) or not row["label"].strip()
                for row in models
            ):
                raise ValueError(f"{fallback_name} discovery returned malformed models")

        error = ""
        try:
            models = await discover()
            if models:
                validate(models)
        except Exception as e:
            if single:
                # A single-provider refresh reports the failure; it does not
                # silently substitute the cache.
                report(name, ticket, "failed", f"{failure}: {e}")
                return
            models, error = [], str(e)
        status = "complete"
        if not models and not single:
            models = await asyncio.to_thread(load_cache)
            status = "cached"
        if not models:
            report(name, ticket, "failed", error or (
                f"{failure}; existing models were retained." if single else
                f"{fallback_name} discovery returned no models"))
            return
        validate(models)
        land(name, ticket, status, len(models),
             lambda: catalog.replace_group(prefix, fallback_name, models),
             detail="Live discovery unavailable; used the local cache" if status == "cached" else "")

    async def guarded(name, operation):
        ticket = catalog.begin()
        if name == "codex":
            catalog._codex_refreshing += 1
        try:
            await operation(ticket)
        except asyncio.CancelledError:
            catalog.settle(name, ticket, "skipped", detail="Model discovery cancelled; existing models were retained.")
            raise
        except DiscoveryError:
            raise
        except Exception as exc:
            # Login/cache/parse failures also need an explicit provider result;
            # one unexpected exception must not disappear inside gather().
            report(name, ticket, "failed", f"{name} model discovery failed: {exc}")
        finally:
            if name == "codex":
                try:
                    catalog._codex_cache_baseline = load_local_codex_models()
                except Exception:
                    # The real loader already treats unreadable caches as [].
                    # Snapshot failure cannot replace an accepted live result.
                    catalog._codex_cache_baseline = None
                catalog._codex_refreshing -= 1

    tasks = []
    if req_provider in ("all", "anthropic"):
        tasks.append(guarded("anthropic", _anthropic))
    if req_provider in ("all", "gemini"):
        tasks.append(guarded("gemini", lambda ticket: _native(
            ticket, "gemini", lambda: asyncio.to_thread(gemini_client.discover_agy_models),
            load_local_gemini_models, "Antigravity", "Antigravity",
            "Antigravity model discovery failed")))
    if req_provider in ("all", "codex"):
        tasks.append(guarded("codex", lambda ticket: _native(
            ticket, "codex", lambda: codex_client.discover_codex_models(force=True),
            load_local_codex_models, "ChatGPT Codex", "ChatGPT Codex",
            "Codex model discovery failed")))

    await asyncio.gather(*tasks)

    families = sorted(f for f, v in by_family.items() if v) if by_family else []
    return {"ok": True, "refreshed": refreshed, "skipped": skipped,
            "families": families, "outcomes": dict(catalog.outcomes)}
