"""The one token number: what this machine asked a model to compute.

A model request re-sends the whole prompt, so the work is the prompt the model
had to read plus the tokens it wrote. A cache hit changes the price, not the
request: that prompt was still submitted. Summing every request therefore gives
the real total. "The context size of the final reply" does not — a long agentic
turn makes many requests, and each one carries the whole branch again.

Each harness is counted exactly once, from the source that sees its requests:

* ``claude`` — Claude Code's own session logs, every session on this machine.
* ``codex``  — Codex's rollout logs, every session on this machine.
* ``goose``  — Goose's ``usage_ledger``: one row per model call, with cache.
* Everything else — Loom's ledger rows, because Gemini, Weave and local
  backends write no per-request log of their own.

The result is a single total with its provenance attached, never two competing
definitions: ``sources`` explains where the number came from, and ``total`` is
the number.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing

log = logging.getLogger(__name__)

NOTE = (
    "Every request re-sends the whole prompt, so this is the prompt the model "
    "had to read plus what it wrote — cache hits included, because the request "
    "still carried it."
)

# Harnesses whose request detail lives outside Loom's own ledger.
_LOG_HARNESSES = {"claude": "Claude Code", "codex": "Codex"}
# Goose rows in Loom's ledger are the last call's context, not the sum of calls.
_GOOSE = "goose"
ACCOUNTING = "machine-requests-v1"


def request_records(end: float, *, start: float = 0,
                    current_db: str | None = None) -> list[tuple]:
    """Timestamped request counters for the dashboard, chart and daily report.

    Rows are (time, provider, input, output, harness). Logged harnesses never
    also contribute their chat/child counters. Native logs do not identify the
    backend reliably, so their provider category stays the harness name.
    Only token metadata is loaded; prompts and tool output stay in the logs.

    ``start`` bounds the read for a live tail. The default zero keeps the full
    history for the scheduled dashboard snapshot.
    """
    from exo.metrics import provider_tally, usage_fleet
    from exo.providers import goose_client

    usage_fleet.provider_logs(start, end)  # bounded incremental tally refresh
    with closing(provider_tally._connect()) as conn:
        records = [(ts, harness, tin, tout, harness) for harness, ts, tin, tout in conn.execute(
            "SELECT harness, ts, input, output FROM points WHERE ts >= ? AND ts < ?",
            (start, end))
            if harness in _LOG_HARNESSES]
    goose_path = goose_client._find_goose_sessions_db()
    if goose_path:
        with closing(sqlite3.connect(f"file:{goose_path}?mode=ro", uri=True, timeout=5.0)) as conn:
            records.extend((ts, "goose", tin, tout, "goose") for ts, tin, tout in conn.execute(
                "SELECT created_timestamp, input_tokens, output_tokens FROM usage_ledger "
                "WHERE created_timestamp >= ? AND created_timestamp < ?", (start, end)))
    records.extend(_ledger_records(current_db, start, end))
    return records


def _ledger_records(current_db, start, end):
    from exo.metrics import usage_fleet
    covered = set(_LOG_HARNESSES) | {_GOOSE}
    records = []
    for source in usage_fleet.instance_sources(current_db):
        path = source["db_path"]
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3.0)
        except sqlite3.Error:
            continue  # same unavailable-instance boundary as the Fleet ledger
        with closing(conn):
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("usage_activity_footer", "usage_activity_children"):
                if table not in tables:
                    continue
                records.extend(tuple(row) for row in conn.execute(
                    f"SELECT created_at, provider, input_tokens, output_tokens, harness FROM {table} "
                    "WHERE created_at >= ? AND created_at < ?", (start, end))
                    if row[4] not in covered)
    return records


def _goose_totals(start: int, end: int) -> dict | None:
    """One row per Goose model call, from Goose's own ledger.

    Goose stores ``input_tokens`` per call alongside ``cache_read_tokens`` and
    ``cache_write_tokens``, so this is real per-request work rather than the
    size of a turn's final context.
    """
    try:
        from exo.providers import goose_client

        db_path = goose_client._find_goose_sessions_db()
    except Exception:  # pragma: no cover - provider module always present here
        return None
    if not db_path:
        return None
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)) as conn:
            row = conn.execute(
                """SELECT COUNT(*), COALESCE(SUM(input_tokens),0),
                          COALESCE(SUM(output_tokens),0), COALESCE(SUM(cache_read_tokens),0)
                   FROM usage_ledger
                   WHERE created_timestamp >= ? AND created_timestamp < ?""",
                (int(start), int(end)),
            ).fetchone()
    except sqlite3.Error as exc:
        log.debug("Goose usage ledger unreadable: %s", exc)
        return None
    if not row or not int(row[0] or 0):
        return None
    return {
        "input": int(row[1] or 0), "output": int(row[2] or 0),
        "cached": int(row[3] or 0), "cache_input": int(row[1] or 0),
        "requests": int(row[0] or 0), "cache_known": True,
    }


def _ledger_totals(current_db: str | None, start: int, end: int) -> dict[str, dict]:
    """Loom's own rows for harnesses that have no per-request log.

    Claude, Codex and Goose are excluded: their sources above already count
    every request, and adding the ledger rows would count the same work twice.
    """
    totals: dict[str, dict] = {}
    for _, _, tin, tout, harness in _ledger_records(current_db, start, end):
        slot = totals.setdefault(str(harness), {
            "input": 0, "output": 0, "cached": 0, "cache_input": 0,
            "requests": 0, "cache_known": False})
        slot["input"] += int(tin or 0)
        slot["output"] += int(tout or 0)
        slot["requests"] += 1
    return totals


def compute(kind: str = "day", *, now: float | None = None, current_db: str | None = None,
            bounds: dict | None = None, logs: dict | None = None) -> dict:
    """The total tokens this machine submitted, with per-harness provenance."""
    from exo.metrics import usage_fleet

    bounds = bounds or usage_fleet.window_bounds(kind, now)
    start, end = bounds["start"], bounds["end"]
    logs = logs if logs is not None else usage_fleet.provider_logs(start, end)

    sources: list[dict] = []
    for name, label in _LOG_HARNESSES.items():
        item = logs.get(name) or {}
        if not item.get("available"):
            continue
        cache_input = item.get("cache_input")
        if cache_input is None:
            cache_input = item.get("input") or 0
        cache_known = item.get("cache_known")
        if cache_known is None:
            cache_known = bool(item.get("cache_input") is not None
                               or item.get("cached_input"))
        sources.append({
            "name": name, "label": label, "origin": "session log",
            "input": int(item.get("input") or 0),
            "cached": int(item.get("cached_input") or 0),
            "cache_input": int(cache_input),
            "output": int(item.get("output") or 0),
            "requests": int(item.get("events") or 0),
            "cache_known": bool(cache_known),
        })

    goose = _goose_totals(start, end)
    if goose:
        sources.append({"name": "goose", "label": "Goose", "origin": "usage ledger", **goose})

    for name, bucket in _ledger_totals(current_db, start, end).items():
        if not (bucket["input"] or bucket["output"]):
            continue
        sources.append({
            "name": name, "label": {"gemini": "Antigravity", "weave": "Weave / direct API"}.get(name, name.capitalize()),
            "origin": "Loom ledger", **bucket,
        })

    sources.sort(key=lambda item: -(item["input"] + item["output"]))
    input_tokens = sum(item["input"] for item in sources)
    output_tokens = sum(item["output"] for item in sources)
    cached = sum(int(item.get("cached") or 0) for item in sources)
    cache_input = sum(
        int(item["cache_input"]) if item.get("cache_input") is not None else int(item["input"])
        for item in sources if item.get("cache_known"))
    for item in sources:
        item["total"] = item["input"] + item["output"]
        item["share"] = round(item["total"] / (input_tokens + output_tokens) * 100, 1) \
            if (input_tokens + output_tokens) else 0.0

    return {
        "window": bounds,
        "total": input_tokens + output_tokens,
        "input": input_tokens,
        "output": output_tokens,
        "cached_input": cached,
        "cache_input": cache_input,
        "cache_rate": round(cached / cache_input * 100, 1) if cache_input else None,
        "requests": sum(item["requests"] for item in sources),
        "sources": sources,
        "note": NOTE,
        "accounting": ACCOUNTING,
    }
