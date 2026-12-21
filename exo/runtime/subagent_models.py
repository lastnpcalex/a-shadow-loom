"""Which model names a child agent may actually be launched with.

The picker catalog is the live source: shipped catalog, provider discovery and
user curation. The static registry only classifies selectors, and a rule match
("gpt-4o looks like Codex") is not evidence that a harness accepts the name -
that distinction is what let children be launched with retired or invented
models and fail seconds later.

A harness with no visible group is left unvalidated rather than falsely refused,
and a catalog failure never blocks a spawn: unknown is not the same as invalid.
"""
from difflib import get_close_matches
import re

from exo.core import model_registry

# Picker group name prefix -> child harness. Order matters: longest first.
GROUP_HARNESSES = (
    ("Goose ACP", "goose"),
    ("ChatGPT Codex", "codex"),
    ("Antigravity", "gemini"),
    ("Anthropic", "claude"),
    ("OpenRouter", "openrouter"),
    ("Umans", "umans"),
    ("Dream", "dream-claude"),
    ("Local", "local"),
    ("Llama", "local"),
)

HARNESS_ALIASES = {"cc": "claude", "agy": "gemini", "antigravity": "gemini",
                   "dream_claude": "dream-claude"}

HARNESS_PREFIXES = {
    "codex": "codex-",
    "gemini": "gemini:",
    "openrouter": "openrouter:",
}

# Harnesses whose model names come from somewhere other than the picker catalog.
UNVALIDATED_HARNESSES = {"", "local"}

# Every list_subagent_models reply carries this. The catalog is curated
# newest-first and an agent's memory is not: a model it recalls from training is
# often retired, and the "familiar" older sibling of a current model is not
# reliably cheaper. Guidance is returned rather than assumed.
GUIDANCE = (
    "Listed in the user's saved order (first = recommended); without a saved "
    "order, newest-first from Loom's live catalog. Use the recommended (first) "
    "name unless the task needs something else. Never launch a model from memory, "
    "and never pick an older generation of the same family to save money: it is "
    "not reliably cheaper, and it is how children end up on retired models. "
    "Check the usage block before choosing: a provider at 100% will refuse. For "
    "bounded review or diagnosis, prefer a small current model over the frontier one."
)


def normalize(harness: str) -> str:
    key = str(harness or "").strip().lower()
    return HARNESS_ALIASES.get(key, key)


def _harness_for(group_name: str) -> str:
    for prefix, harness in GROUP_HARNESSES:
        if group_name.startswith(prefix):
            return harness
    return ""


def catalog(groups) -> dict[str, list[str]]:
    """Map each harness to its launchable selector values, in picker order."""
    by_harness: dict[str, list[str]] = {}
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        harness = _harness_for(str(group.get("group") or ""))
        for item in group.get("models") or []:
            if not isinstance(item, dict):
                continue
            value = str(item.get("value") or "").strip()
            if not value:
                continue
            values = by_harness.setdefault(harness, [])
            if value not in values:
                values.append(value)
    return by_harness


def apply_order(models: list[str], order: list[str] | None) -> list[str]:
    """Put saved selectors first, in the user's order; keep the rest stable.

    The order is presentation only. A selector that is not in this harness's
    list is ignored, and a model the user has not ordered stays in catalog
    order after the ordered entries.
    """
    if not order:
        return list(models)
    rank = {value: index for index, value in enumerate(order)}
    indexed = list(enumerate(models))
    indexed.sort(key=lambda pair: (rank.get(pair[1], len(rank)), pair[0]))
    return [value for _, value in indexed]


def check(harness: str, model: str, by_harness: dict[str, list[str]]) -> str | None:
    """Return why ``model`` cannot launch as ``harness``, or None when usable.

    A name is usable when the picker offers it for any harness (a conversation
    may route an OpenRouter selector through the claude harness) or when the
    static registry knows it as a concrete catalog model. Rule-only matches are
    not enough: those are family guesses, not launchable names.
    """
    value = str(model or "").strip()
    key = normalize(harness)
    if not value or key in UNVALIDATED_HARNESSES:
        return None
    known = {candidate for values in by_harness.values() for candidate in values}
    if not known:
        return None  # No live list to judge against.
    prefix = HARNESS_PREFIXES.get(key)
    if value in known or (prefix and f"{prefix}{value}" in by_harness.get(key, ())):
        return None
    entry = model_registry.REGISTRY.resolve(value)
    if entry.get("model_id"):
        return None  # Historical catalog slug or alias; keep it launchable.
    if model_registry.retirement_reason(key, value):
        return model_registry.retirement_reason(key, value)
    candidates = by_harness.get(key) or sorted(known)
    # Curated order is newest-first, so reap similarity matches in catalog order:
    # ranking by string distance alone surfaced stale-but-similar names.
    position = {name: index for index, name in enumerate(candidates)}
    matches = get_close_matches(value, candidates, n=4, cutoff=0.35)
    suggestions = (sorted(matches, key=lambda name: position.get(name, len(position)))
                   if matches else candidates[:5])
    return (f"{value!r} is not a current {key} model, so the child was not launched. "
            f"Nearest current names: {', '.join(suggestions)}. "
            "Call list_subagent_models for every launchable name.")


def preference_refusal(harness: str, model: str, *,
                       disabled_harnesses=(), disabled_models=()) -> str | None:
    """Return why Admin preferences forbid launching this child, or None.

    Disabled harnesses and disabled model selectors are hidden from
    ``list_subagent_models`` and must not be launched by explicit name either.
    """
    key = normalize(harness)
    disabled_h = {normalize(name) for name in disabled_harnesses or () if normalize(name)}
    if key and key in disabled_h:
        return (f"Harness {key!r} is disabled for subagent launches in Admin. "
                "Call list_subagent_models for enabled harnesses.")
    value = str(model or "").strip()
    if not value:
        return None
    disabled = {str(item).strip() for item in disabled_models or () if str(item).strip()}
    if not disabled:
        return None
    prefix = HARNESS_PREFIXES.get(key)
    candidates = {value}
    if prefix:
        candidates.add(f"{prefix}{value}")
    if candidates & disabled:
        return (f"{value!r} is disabled for subagent launches in Admin. "
                "Call list_subagent_models for enabled models.")
    return None


_PROVIDER_TO_HARNESS = {
    "claude": "claude",
    "claude_code": "claude",
    "codex": "codex",
    "codex_app_server": "codex",
    "antigravity": "gemini",
    "gemini": "gemini",
    "agy": "gemini",
}

_EXOGOO_SELECTOR_RE = re.compile(r"^gemini:(?:claude|gpt)", re.IGNORECASE)


def _is_exogoo_selector(selector: str) -> bool:
    return bool(_EXOGOO_SELECTOR_RE.match(str(selector or "").strip()))


def _antigravity_exhausted_pools(prov: dict) -> set[str]:
    """Return exhausted Antigravity quota pools: {'all'} or a subset of {'gemini', 'exogoo'}."""
    pools_seen: set[str] = set()
    exhausted: set[str] = set()
    for window in prov.get("windows") or []:
        if not isinstance(window, dict):
            continue
        label = str(window.get("label") or window.get("window") or "").lower()
        if "claude" in label or "gpt" in label:
            pool = "exogoo"
        elif "gemini" in label:
            pool = "gemini"
        else:
            pool = "generic"
        pools_seen.add(pool)
        used = window.get("used_percent")
        if isinstance(used, (int, float)) and not isinstance(used, bool) and float(used) >= 100.0:
            exhausted.add(pool)
    if not exhausted:
        return set()
    if "generic" in exhausted:
        return {"all"}
    if ("gemini" in pools_seen and "exogoo" in pools_seen and {"gemini", "exogoo"} <= exhausted) or (
        len(pools_seen) == 1 and exhausted == pools_seen
    ):
        return {"all"}
    return exhausted


def _antigravity_excluded_subpools(usage: dict | None) -> set[str]:
    if not isinstance(usage, dict):
        return set()
    if usage.get("error") or (
        usage.get("status") == "unavailable"
        and "providers" not in usage
        and "openrouter" not in usage
    ):
        return set()
    pools: set[str] = set()
    for prov in usage.get("providers") or []:
        if not isinstance(prov, dict):
            continue
        harness = _PROVIDER_TO_HARNESS.get(str(prov.get("provider") or "").strip().lower())
        if harness == "gemini" and str(prov.get("status") or "").strip().lower() != "unavailable":
            pools |= _antigravity_exhausted_pools(prov)
    return pools


def _filter_pool_models(harness: str, models: list[str], usage: dict | None) -> list[str]:
    if harness != "gemini":
        return list(models)
    pools = _antigravity_excluded_subpools(usage)
    if not pools:
        return list(models)
    if "all" in pools:
        return []
    out = list(models)
    if "exogoo" in pools:
        out = [m for m in out if not _is_exogoo_selector(m)]
    if "gemini" in pools:
        out = [m for m in out if _is_exogoo_selector(m)]
    return out


def unusable_harnesses(usage: dict | None) -> dict[str, str]:
    """Return {harness: reason} for harnesses reported unavailable or exhausted."""
    if not isinstance(usage, dict):
        return {}
    if usage.get("error") or (
        usage.get("status") == "unavailable"
        and "providers" not in usage
        and "openrouter" not in usage
    ):
        return {}

    excluded: dict[str, str] = {}
    for prov in usage.get("providers") or []:
        if not isinstance(prov, dict):
            continue
        harness = _PROVIDER_TO_HARNESS.get(str(prov.get("provider") or "").strip().lower())
        if not harness:
            continue
        status = str(prov.get("status") or "").strip().lower()
        if status == "unavailable":
            excluded[harness] = "unavailable"
            continue
        if harness == "gemini":
            if "all" in _antigravity_exhausted_pools(prov):
                excluded[harness] = "exhausted"
            continue
        for window in prov.get("windows") or []:
            if not isinstance(window, dict):
                continue
            used = window.get("used_percent")
            if isinstance(used, (int, float)) and not isinstance(used, bool) and float(used) >= 100.0:
                excluded[harness] = "exhausted"
                break

    or_info = usage.get("openrouter")
    if isinstance(or_info, dict):
        or_status = str(or_info.get("status") or "").strip().lower()
        if or_status == "unavailable":
            excluded["openrouter"] = "unavailable"
        elif or_status == "ok":
            for key in ("key_remaining_usd", "weekly_remaining_usd", "monthly_remaining_usd", "remaining_usd"):
                rem = or_info.get(key)
                if isinstance(rem, (int, float)) and not isinstance(rem, bool) and float(rem) <= 0.01:
                    excluded["openrouter"] = "exhausted"
                    break

    return excluded


def _ordered_names(names, disfavored: set[str]) -> list[str]:
    favored = [name for name in names if name not in disfavored]
    demoted = [name for name in names if name in disfavored]
    return favored + demoted


def describe(by_harness: dict[str, list[str]], harness: str = "",
             order: list[str] | None = None, *,
             usage: dict | None = None,
             disabled_models: list[str] | None = None,
             disabled_harnesses: list[str] | None = None,
             disfavored_harnesses: list[str] | None = None,
             include_disabled: bool = False) -> dict:
    """Shape the catalog for the list_subagent_models tool and /api/agent-models.

    The recommended entry is the first listed name. A saved user order wins;
    otherwise the catalog order (curated newest-first) is used, so the default
    is the current catalog choice rather than whatever an agent remembers.
    Disabled models and harnesses are omitted (and refused at launch); disfavored
    harnesses stay usable but sort after favored ones. ``include_disabled`` is
    for Admin: it returns the full catalog plus the preference lists so disabled
    entries can be shown and re-enabled.
    Guidance travels with the names because the caller cannot be assumed to
    know Loom's ordering rule. When ``usage`` is supplied, harnesses reported
    unavailable or exhausted are excluded from recommendations and listings.
    """
    ordered = {name: apply_order(values, order) for name, values in by_harness.items()}
    excluded = unusable_harnesses(usage)
    active = {}
    for name, values in ordered.items():
        if name in excluded:
            continue
        kept = _filter_pool_models(name, values, usage)
        if name == "gemini" and values and not kept:
            excluded["gemini"] = "exhausted"
            continue
        active[name] = kept

    disabled_m = {str(value).strip() for value in (disabled_models or ()) if str(value).strip()}
    disabled_h = {normalize(name) for name in (disabled_harnesses or ()) if normalize(name)}
    disfavored = {normalize(name) for name in (disfavored_harnesses or ()) if normalize(name)}

    if include_disabled:
        shown = {name: list(values) for name, values in ordered.items()}
        recommended = {}
        for name, values in active.items():
            if name in disabled_h:
                continue
            enabled = [value for value in values if value not in disabled_m]
            if enabled:
                recommended[name] = enabled[0]
    else:
        shown = {}
        for name, values in active.items():
            if name in disabled_h:
                excluded.setdefault(name, "disabled")
                continue
            kept = [value for value in values if value not in disabled_m]
            if values and not kept:
                excluded.setdefault(name, "disabled")
                continue
            shown[name] = kept
        recommended = {name: values[0] for name, values in shown.items() if values}

    guidance = GUIDANCE
    demoted_shown = [name for name in shown if name in disfavored]
    if demoted_shown:
        guidance = (f"{GUIDANCE} Disfavored harnesses (still usable, sorted after "
                    f"favored ones): {', '.join(demoted_shown)}.")

    key = normalize(harness)
    if key:
        if include_disabled:
            models = list(ordered.get(key, []))
            if key in excluded:
                models = []
            enabled = [value for value in active.get(key, []) if value not in disabled_m]
            best = enabled[0] if enabled and key not in disabled_h else None
        else:
            models = [] if key in excluded else list(shown.get(key, []))
            best = models[0] if models else None
        guidance = GUIDANCE
        if key in disfavored and key not in excluded:
            guidance = (f"{GUIDANCE} This harness is disfavored in Admin (still "
                        "usable, lower priority than favored harnesses).")
        payload = {"harness": key, "models": models,
                   "recommended": best,
                   "guidance": guidance}
        if key in excluded:
            payload["excluded_reason"] = excluded[key]
        if key in disfavored:
            payload["disfavored"] = True
        return payload

    sorted_names = _ordered_names(list(shown), disfavored)
    payload = {"harnesses": {name: shown[name] for name in sorted_names},
               "recommended": {name: recommended[name] for name in sorted_names
                               if name in recommended},
               "guidance": guidance}
    if include_disabled:
        payload["disabled_models"] = list(disabled_models or [])
        payload["disabled_harnesses"] = sorted(disabled_h)
        payload["disfavored_harnesses"] = sorted(disfavored)
    if excluded:
        payload["excluded_harnesses"] = excluded
    return payload
