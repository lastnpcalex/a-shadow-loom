"""Artificial Analysis ordering for the model pickers, proxied from the Pareto extension.

The Pareto Frontier extension (`ExoHome/pareto-frontier`) owns the benchmark
numbers and the frontier analysis: AA Intelligence Index, traffic-weighted
OpenRouter price and each model's frontier/dent/dominated status. It listens on
its own port, so Main proxies it here — the browser must never need that port,
and a remote Loom over Tailscale cannot reach it anyway.

The extension need not be running to *show* the list. The last good answer is
persisted under the state root, so a restart with the extension stopped still
offers the numbers (marked stale); the extension is required only to refresh
them. With no live answer and nothing remembered, this route answers
`available: false` instead of an error.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from exo.core.exo_state import state_path

EXTENSION_ID = "exo.pareto-frontier"
DEFAULT_BASE_URL = "http://127.0.0.1:8775"
CACHE_SECONDS = 60.0
CACHE_FILE = ("model-benchmarks", "leaderboard.json")
TIMEOUT = httpx.Timeout(3.0, connect=0.75)

_cache: dict[str, Any] | None = None
_cached_at = 0.0

EFFORT_SUFFIXES = ("minimal", "low", "medium", "high", "xhigh", "max")


def _extensions_dir() -> Path:
    override = os.environ.get("LOOM_EXTENSIONS_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return state_path("extensions")


def is_pareto_disabled() -> bool:
    try:
        registry = json.loads((_extensions_dir() / "registry.json").read_text(encoding="utf-8"))
        disabled = registry.get("disabled") or []
        return EXTENSION_ID in disabled if isinstance(disabled, list) else False
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def _extension_base_url() -> str:
    """Prefer the registered manifest, so a port change flows through."""
    try:
        registry = json.loads((_extensions_dir() / "registry.json").read_text(encoding="utf-8"))
        manifest_path = (registry.get("extensions") or {}).get(EXTENSION_ID)
        if manifest_path:
            manifest = json.loads(Path(str(manifest_path)).read_text(encoding="utf-8"))
            for key in ("dashboard", "health"):
                url = (manifest.get(key) or {}).get("url") or ""
                parts = urlsplit(url)
                if parts.scheme in {"http", "https"} and parts.netloc:
                    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return DEFAULT_BASE_URL


def _split_row(row: dict) -> dict:
    """Expose the effort a row was measured at, so the picker can match on it."""
    identifier = str(row.get("id") or "")
    variant = "fallback" if identifier.endswith("-fb") else "standard"
    stem = identifier[:-3] if variant == "fallback" else identifier
    effort = ""
    for suffix in EFFORT_SUFFIXES:
        if stem.endswith("-" + suffix):
            effort = suffix
            stem = stem[: -len(suffix) - 1]
            break
    return {
        "id": identifier,
        "name": row.get("name") or identifier,
        "aa": row.get("aa"),
        "cost": row.get("cost"),
        "status": row.get("status") or "dominated",
        "base": stem,
        "effort": effort,
        "variant": variant,
    }


_PARETO_STATUSES = ("frontier", "dent")


def bench_key(value: Any) -> str:
    """One key for catalog selectors and leaderboard ids; mirrors `_benchKey()` in static/app.js.

    `gemini:gemini-4-argon-high`, `codex-gpt-6.1-sol` and
    `goose:openrouter:deepseek/deepseek-v4.1-flash-1017` meet `gemini-4-argon-high`,
    `gpt-6.1-sol` and `deepseek-v4.1-flash-1017`.
    """
    key = str(value or "").lower().replace("[1m]", "")
    key = key.split(":")[-1].split("/")[-1]
    if key.startswith("codex-"):
        key = key[len("codex-"):]
    key = re.sub(r"-+", "-", re.sub(r"[._]", "-", key))
    return key.strip("-")


def split_effort(key: str) -> tuple[str, str]:
    """`gemini-4-argon-medium` -> (`gemini-4-argon`, `medium`); no suffix -> (key, "")."""
    for suffix in EFFORT_SUFFIXES:
        if key.endswith("-" + suffix):
            return key[: -len(suffix) - 1], suffix
    return key, ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def board_rows(board: dict | None) -> list[dict]:
    """Leaderboard rows in the `_split_row` shape, from either the proxy or a legacy `models` list."""
    rows: list[dict] = []
    for raw in list((board or {}).get("rows") or []) + list((board or {}).get("models") or []):
        if not isinstance(raw, dict):
            continue
        identifier = raw.get("id") or raw.get("model") or raw.get("name")
        if not identifier:
            continue
        row = _split_row({**raw, "id": str(identifier)})
        # Rows already split by the proxy keep the base/effort it measured.
        if raw.get("base"):
            row["base"] = str(raw["base"])
            row["effort"] = str(raw.get("effort") or "")
        if raw.get("variant") in {"fallback", "standard"}:
            row["variant"] = raw["variant"]
        rows.append(row)
    return rows


def _row_rank(row: dict) -> tuple:
    """Best row for one model: measured standard beats `-fb`, frontier beats off-frontier, then AA."""
    return (
        row.get("variant") != "fallback",
        row.get("status") == "frontier",
        _number(row.get("aa")) or 0.0,
        -(_number(row.get("cost")) or 0.0),
    )


class BenchmarkIndex:
    """Selector -> leaderboard row matching shared by the swarm selector and its tests.

    An explicit effort (selector suffix or catalog `effort`) only matches a row
    measured at that effort, or a row that carries no effort dimension at all, so
    an unmeasured `-medium` never inherits a `-high` score. Without an effort the
    best measured row of the model wins. Bare Claude family aliases (`opus`,
    `sonnet[1m]`, ...) resolve to the newest `claude-<family>-<major>-<minor>`
    present in the leaderboard, so no generation is named here.
    """

    def __init__(self, rows: list[dict]):
        self.rows = [row for row in rows if isinstance(row, dict)]
        self._by_effort: dict[tuple[str, str], dict] = {}
        self._by_id: dict[str, dict] = {}
        for row in self.rows:
            base = bench_key(row.get("base") or row.get("id"))
            effort = str(row.get("effort") or "")
            slot = (base, effort)
            prior = self._by_effort.get(slot)
            if prior is None or _row_rank(row) > _row_rank(prior):
                self._by_effort[slot] = row
            self._by_id.setdefault(bench_key(row.get("id")), row)
        self._efforts_by_base: dict[str, list[dict]] = {}
        for (base, _effort), row in self._by_effort.items():
            self._efforts_by_base.setdefault(base, []).append(row)
        measured = [_number(row.get("aa")) for row in self.rows]
        self.top_aa: float | None = max((aa for aa in measured if aa is not None), default=None)

    def __bool__(self) -> bool:
        return bool(self.rows)

    def resolve_alias(self, base: str) -> str:
        """`opus` -> newest `claude-opus-X-Y` base on the board; anything else unchanged."""
        if base in self._efforts_by_base or not re.fullmatch(r"[a-z]+", base or ""):
            return base
        pattern = re.compile(rf"^claude-{re.escape(base)}-(\d+)(?:-(\d+))?$")
        newest: tuple[tuple[int, int], str] | None = None
        for candidate in self._efforts_by_base:
            found = pattern.match(candidate)
            if found:
                version = (int(found.group(1)), int(found.group(2) or 0))
                if newest is None or version > newest[0]:
                    newest = (version, candidate)
        return newest[1] if newest else base

    def match(self, selector: str, effort: str | None = None) -> dict | None:
        key = bench_key(selector)
        if not key:
            return None
        base, suffix = split_effort(key)
        wanted = suffix or str(effort or "").strip().lower()
        if wanted not in EFFORT_SUFFIXES:
            wanted = ""
        base = self.resolve_alias(base)
        if wanted:
            exact = self._by_effort.get((base, wanted)) or self._by_effort.get((base, ""))
            if exact is not None:
                return exact
            # An id that merely ends like an effort (rare) still matches exactly.
            return self._by_id.get(key) if not suffix else None
        candidates = self._efforts_by_base.get(base) or []
        if candidates:
            return max(candidates, key=_row_rank)
        return self._by_id.get(key)


def pareto_status(row: dict | None) -> str:
    """`frontier`/`dent` from the board; any other measured row is `dominated`."""
    if not row:
        return "unranked"
    status = str(row.get("status") or "").lower()
    return status if status in _PARETO_STATUSES else "dominated"


def _fetch() -> dict:
    response = httpx.get(f"{_extension_base_url()}/api/leaderboard", timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    rows = [_split_row(row) for row in payload.get("rows") or []]
    return {
        "available": True,
        "index_version": payload.get("index_version"),
        "cost_basis": payload.get("cost_basis"),
        "cost_header": payload.get("cost_header"),
        "rows": rows,
        "reference": payload.get("reference") or [],
    }


def _cache_path() -> Path:
    return state_path(*CACHE_FILE)


def _read_disk_cache() -> dict[str, Any]:
    """Last good list persisted by an earlier process; empty when absent."""
    try:
        payload = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = payload.get("rows") if isinstance(payload, dict) else None
    return payload if isinstance(rows, list) and rows else {}


def _write_disk_cache(payload: dict[str, Any]) -> None:
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({**payload, "cached_at": time.time()}),
                   encoding="utf-8")
    os.replace(tmp, path)


async def leaderboard() -> dict:
    """Leaderboard; never raises, and never requires the extension to be up.

    A live answer wins and is remembered on disk. Otherwise the last good answer
    is served marked stale, so a Loom restart with the extension stopped still
    lists the scores instead of erasing them.
    """
    global _cache, _cached_at
    if is_pareto_disabled():
        return {"available": False, "disabled": True,
                "reason": "Pareto Frontier extension is disabled", "rows": []}
    if _cache is not None and time.monotonic() - _cached_at < CACHE_SECONDS:
        return _cache
    import asyncio

    try:
        fresh = await asyncio.to_thread(_fetch)
    except Exception as exc:  # extension stopped, slow, or its data is broken
        remembered = (_cache if _cache and _cache.get("rows")
                      else await asyncio.to_thread(_read_disk_cache))
        if remembered and remembered.get("rows"):
            _cache = {**remembered, "available": True, "stale": True,
                      "reason": str(exc)[:200]}
        else:
            _cache = {"available": False, "reason": str(exc)[:200], "rows": []}
        # Retry the extension on the normal cadence, not on every request.
        _cached_at = time.monotonic()
        return _cache

    if not fresh.get("rows"):
        # An empty answer must not erase a good list the picker can still use.
        remembered = (_cache if _cache and _cache.get("rows")
                      else await asyncio.to_thread(_read_disk_cache))
        if remembered and remembered.get("rows"):
            _cache = {**remembered, "available": True, "stale": True,
                      "reason": "extension returned no rows"}
            _cached_at = time.monotonic()
            return _cache

    _cache = fresh
    _cached_at = time.monotonic()
    if fresh.get("rows"):
        try:
            await asyncio.to_thread(_write_disk_cache, fresh)
        except OSError:
            pass  # a failed cache write must not blank the response
    return _cache


def reset_cache() -> None:
    global _cache, _cached_at
    _cache = None
    _cached_at = 0.0
