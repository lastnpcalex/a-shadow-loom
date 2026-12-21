"""Fleet token accounting for every Loom one Admin controls.

``summary()`` answers one question — how many tokens did this machine ask a
model to compute — and keeps the evidence that produced it:

* ``compute`` — the total plus the per-harness sources it came from. Every
  request's prompt (cache hits included) plus every request's output, counted
  once per harness: Claude Code and Codex from their own logs, Goose from its
  per-call usage ledger, everything else from Loom's rows.
* ``instances`` — which Loom saved how many replies. Attribution only; those
  numbers are not added to the total.

Provider logs are indexed once into a small SQLite tally (``provider_tally``)
so a window never re-reads tens of gigabytes of transcripts, and their history
survives pruning. Windows are local calendar day, ISO week (Mon-Sun), month and
year; an unfinished window is flagged ``partial``.
"""
from __future__ import annotations

import glob
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from exo.metrics import provider_tally

_CACHE_LOCK = threading.Lock()
_PROVIDER_CACHE: dict[str, tuple[float, int, list[tuple[float, int, int, int]]]] = {}
_PROVIDER_CACHE_MAX_FILES = 4000

# Gemini/antigravity reports *session* cumulative counters, not per-turn deltas:
# three consecutive turns in one conversation read 6.32M, 7.35M, 7.68M. Adding
# those rows as if they were independent turns inflates a day several-fold, so
# for these harnesses a conversation contributes its final counter once.
_CUMULATIVE_HARNESSES = frozenset({"gemini"})


# ── windows ────────────────────────────────────────────────────────────────

def _local_midnight(ts: float) -> int:
    st = time.localtime(ts)
    return int(time.mktime((st.tm_year, st.tm_mon, st.tm_mday, 0, 0, 0, 0, 0, -1)))


def window_bounds(kind: str, now: float | None = None) -> dict:
    """Calendar bounds for ``day``, ``week`` (Mon-Sun), ``month`` or ``year``."""
    now = time.time() if now is None else float(now)
    today = _local_midnight(now)
    weekday = time.localtime(today).tm_wday
    if kind == "day":
        start, label = today, time.strftime("%Y-%m-%d", time.localtime(today))
        end = today + 86400
    elif kind == "week":
        start = today - weekday * 86400
        end = start + 7 * 86400
        label = f"{time.strftime('%Y-%m-%d', time.localtime(start))} week"
    elif kind == "month":
        st = time.localtime(today)
        start = int(time.mktime((st.tm_year, st.tm_mon, 1, 0, 0, 0, 0, 0, -1)))
        end = int(time.mktime((st.tm_year + (st.tm_mon == 12), st.tm_mon % 12 + 1, 1, 0, 0, 0, 0, 0, -1)))
        label = time.strftime("%Y-%m", time.localtime(start))
    elif kind == "year":
        st = time.localtime(today)
        start = int(time.mktime((st.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)))
        end = int(time.mktime((st.tm_year + 1, 1, 1, 0, 0, 0, 0, 0, -1)))
        label = str(st.tm_year)
    else:
        raise ValueError(f"Unknown window {kind!r}")
    partial = now < end
    return {
        "kind": kind, "label": label, "start": start, "end": end,
        "cutoff": min(now, end), "partial": partial,
        "days_total": round((end - start) / 86400, 2),
        "days_elapsed": round(max(0.0, now - start) / 86400, 2),
    }


# ── instances ──────────────────────────────────────────────────────────────

def _config_db_path(data_root: str | None) -> str | None:
    if not data_root:
        return None
    candidate = Path(data_root) / "config.json"
    try:
        value = json.loads(candidate.read_text(encoding="utf-8")).get("db_path")
    except (OSError, ValueError):
        return None
    return value if isinstance(value, str) and value else None


def current_db_path() -> str | None:
    """This checkout's own instance database (``LOOM_DB`` or its config.json)."""
    from exo.paths import ROOT
    override = os.environ.get("LOOM_DB")
    if override:
        return override
    return _config_db_path(str(ROOT))


def instance_sources(current_db: str | None = None) -> list[dict]:
    """Every database this Admin controls: the live one plus each registered Loom."""
    from exo.web import loom_instances

    sources: list[dict] = []
    if current_db:
        sources.append({"label": "Main", "port": None, "db_path": current_db, "registered": True})
    try:
        registry = loom_instances.read_registry()
    except (OSError, ValueError):
        registry = {}
    for info in registry.values():
        db = _config_db_path(info.get("data_root"))
        if not db:
            continue
        if any(Path(db) == Path(s["db_path"]) for s in sources):
            continue
        sources.append({
            "label": str(info.get("label") or "Loom"), "port": info.get("port"),
            "db_path": db, "registered": True,
        })
    return sources


def _cumulative_totals(conn: sqlite3.Connection, table: str, start: int, end: int) -> dict:
    """Conversation totals for harnesses whose counters are session-cumulative.

    Each conversation contributes its largest observed counter once, so N turns
    of one long session count as that session rather than N times its size.
    """
    out: dict[str, tuple[int, int, int]] = {}
    try:
        message_ids = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='messages'").fetchone()[0]
        for harness in _CUMULATIVE_HARNESSES:
            if message_ids:
                rows = conn.execute(
                    f"""SELECT COALESCE(m.conversation_id, f.message_id) conv, COUNT(*) n,
                               MAX(COALESCE(f.input_tokens,0)) tin,
                               MAX(COALESCE(f.output_tokens,0)) tout
                        FROM {table} f LEFT JOIN messages m ON m.id = f.message_id
                        WHERE f.created_at >= ? AND f.created_at < ? AND f.harness = ?
                        GROUP BY 1""", (start, end, harness)).fetchall()
            else:
                rows = conn.execute(
                    f"""SELECT message_id conv, 1 n, MAX(COALESCE(input_tokens,0)) tin,
                               MAX(COALESCE(output_tokens,0)) tout
                        FROM {table} WHERE created_at >= ? AND created_at < ? AND harness = ?
                        GROUP BY 1""", (start, end, harness)).fetchall()
            if rows:
                out[harness] = (sum(int(r[1] or 0) for r in rows),
                                sum(int(r[2] or 0) for r in rows),
                                sum(int(r[3] or 0) for r in rows))
    except sqlite3.Error:
        return {}
    return out


def _read_db(path: str, start: int, end: int) -> dict:
    result = {"turns": 0, "input": 0, "output": 0, "nulls": 0, "by_harness": {}, "available": False}
    if not path or not os.path.exists(path):
        result["error"] = "database missing"
        return result
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    except sqlite3.Error as exc:
        result["error"] = f"unopenable: {exc}"[:120]
        return result
    try:
        for table in ("usage_activity_footer", "usage_activity_children"):
            try:
                rows = conn.execute(
                    f"""SELECT COALESCE(harness,'unlabeled') h, COUNT(*) n,
                               COALESCE(SUM(input_tokens),0) tin,
                               COALESCE(SUM(output_tokens),0) tout,
                               SUM(input_tokens IS NULL AND output_tokens IS NULL) nulls
                        FROM {table} WHERE created_at >= ? AND created_at < ?
                        GROUP BY 1""", (start, end)).fetchall()
            except sqlite3.OperationalError:
                continue  # instance has not created this table yet
            result["available"] = True
            collapse = _cumulative_totals(conn, table, start, end) if table == "usage_activity_footer" else {}
            for harness, n, tin, tout, nulls in rows:
                name = str(harness)
                turns, input_tokens, output_tokens = int(n or 0), int(tin or 0), int(tout or 0)
                if name in collapse:
                    turns, input_tokens, output_tokens = collapse[name]
                    result.setdefault("adjustments", []).append(
                        f"{name}: {turns} turns summed as conversation totals "
                        f"({int(tin or 0):,} → {input_tokens:,} input)")
                bucket = result["by_harness"].setdefault(name, {"turns": 0, "input": 0, "output": 0})
                bucket["turns"] += turns
                bucket["input"] += input_tokens
                bucket["output"] += output_tokens
                result["turns"] += turns
                result["input"] += input_tokens
                result["output"] += output_tokens
                result["nulls"] += int(nulls or 0)
        return result
    except sqlite3.Error as exc:
        result["error"] = f"unreadable: {exc}"[:120]
        return result
    finally:
        conn.close()


# ── provider logs ──────────────────────────────────────────────────────────

def _parse_timestamp(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        from datetime import datetime
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _codex_points(path: str) -> list[tuple[float, int, int, int]]:
    """Cumulative totals become per-event deltas, attributed to event time.

    A forked thread begins with its parent's history replayed into the new
    file: every old ``token_count`` is written again, within milliseconds of the
    file's creation, carrying the parent's running totals. None of that is new
    work. Counting the first total again multiplied one day's Codex usage by
    roughly seven; counting the rest of the replay turned a year into three
    million requests. Loom's own branch forks set ``forked_from_id`` in the
    file's *first* ``session_meta`` (later ones are the replayed ancestors, and
    the oldest has no ``forked_from_id``). A fork therefore starts from the last
    replayed total — the events before the first gap of ``REPLAY_GAP`` — while a
    fresh session still counts from zero.
    """
    points: list[tuple[float, int, int, int]] = []
    previous = (0, 0, 0)
    seen_meta = False
    replaying = False
    last_stamp = None
    try:
        with open(path, encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if '"session_meta"' in line:
                    if seen_meta:
                        continue  # a replayed ancestor, not this file's own
                    seen_meta = True
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if record.get("type") == "session_meta":
                        replaying = bool((record.get("payload") or {}).get("forked_from_id"))
                    continue
                if '"token_count"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                info = (record.get("payload") or {}).get("info") or {}
                usage = info.get("total_token_usage") or {}
                if not usage:
                    continue
                stamp = _parse_timestamp(record.get("timestamp"))
                if stamp is None:
                    continue
                current = (
                    int(usage.get("input_tokens") or 0),
                    int(usage.get("cached_input_tokens") or 0),
                    int(usage.get("output_tokens") or 0),
                )
                if replaying:
                    # The file's first event, and every event stamped right after
                    # the previous one, is the parent's history: a baseline only.
                    if last_stamp is None or stamp - last_stamp < provider_tally.REPLAY_GAP:
                        previous, last_stamp = current, stamp
                        continue
                    replaying = False
                last_stamp = stamp
                if any(cur < prev for cur, prev in zip(current, previous)):
                    previous = (0, 0, 0)  # counter reset: new baseline, not negative usage
                delta = tuple(cur - prev for cur, prev in zip(current, previous))
                if any(delta):
                    points.append((stamp, delta[0], delta[1], delta[2]))
                previous = current
    except OSError:
        return []
    return points



def _claude_points(path: str) -> list[tuple]:
    """One point per API response; the message id travels with it so that forks
    replaying the same response across separate session files count once."""
    points: list[tuple] = []
    seen: set[str] = set()
    try:
        with open(path, encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if '"usage"' not in line or '"assistant"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                message = record.get("message") or {}
                usage = message.get("usage") or {}
                if not usage or message.get("model") == "<synthetic>":
                    continue
                key = str(message.get("id") or "")
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                stamp = _parse_timestamp(record.get("timestamp"))
                if stamp is None:
                    continue
                fresh = int(usage.get("input_tokens") or 0)
                read = int(usage.get("cache_read_input_tokens") or 0)
                write = int(usage.get("cache_creation_input_tokens") or 0)
                # A cache write is a miss, not a hit. Only reads are cached input.
                points.append((stamp, fresh + read + write, read,
                               int(usage.get("output_tokens") or 0), key))
    except OSError:
        return []
    return points



def provider_logs(start: int, end: int) -> dict:
    """Metered tokens from the CLIs' own logs, machine-wide, inside the window.

    Each file is read once and its counts kept in a small SQLite tally, so a
    window never re-reads tens of gigabytes of transcripts and a pruned log
    keeps contributing its history.
    """
    home = Path(os.path.expanduser("~"))
    horizon = start - 86400  # a session running just before the window can still emit into it
    roots = (
        ("codex", home / ".codex" / "sessions", "rollout-*.jsonl", _codex_points),
        ("claude", home / ".claude" / "projects", "*.jsonl", _claude_points),
    )
    entries = []
    for harness, root, pattern, loader in roots:
        for path in glob.glob(str(root / "**" / pattern), recursive=True):
            try:
                stat = os.stat(path)
            except OSError:
                continue
            if stat.st_mtime < horizon:
                continue
            entries.append((harness, path, stat.st_mtime, stat.st_size, loader))
    provider_tally.sync(entries, limit=200)
    found = provider_tally.totals(start, end)
    empty = {"available": False, "input": 0, "cached_input": 0,
             "cache_input": 0, "cache_known": False, "output": 0, "events": 0}
    return {harness: found.get(harness, dict(empty)) for harness, *_ in roots}


def summary(kind: str = "day", *, now: float | None = None, current_db: str | None = None,
            include_providers: bool = True) -> dict:
    bounds = window_bounds(kind, now)
    start, end = bounds["start"], bounds["end"]
    instances = []
    totals = {"turns": 0, "input": 0, "output": 0}
    by_harness: dict[str, dict] = {}
    for source in instance_sources(current_db):
        rows = _read_db(source["db_path"], start, end)
        entry = {
            "label": source["label"], "port": source["port"], "db_path": source["db_path"],
            "available": rows["available"], "error": rows.get("error"),
            "turns": rows["turns"], "input": rows["input"], "output": rows["output"],
            "nulls": rows["nulls"], "by_harness": rows["by_harness"],
            "adjustments": rows.get("adjustments") or [],
        }
        instances.append(entry)
        if rows["available"]:
            for key in totals:
                totals[key] += rows[key]
            for harness, bucket in rows["by_harness"].items():
                merged = by_harness.setdefault(harness, {"turns": 0, "input": 0, "output": 0})
                for key in merged:
                    merged[key] += bucket[key]
    payload = {
        "window": bounds,
        "instances": instances,
        "loom": {**totals, "by_harness": dict(sorted(by_harness.items(),
                                                     key=lambda kv: -kv[1]["input"]))},
        "generated_at": time.time(),
    }
    if include_providers:
        payload["providers"] = provider_logs(start, end)
        payload["account"] = {
            "input": sum(p["input"] for p in payload["providers"].values()),
            "cached_input": sum(p["cached_input"] for p in payload["providers"].values()),
            "cache_input": sum(p.get("cache_input", 0) for p in payload["providers"].values()),
            "output": sum(p["output"] for p in payload["providers"].values()),
        }
    if include_providers:
        # The single token number: every request this machine submitted, counted
        # once per harness, with the provenance that produced it.
        from exo.metrics import usage_compute

        try:
            payload["compute"] = usage_compute.compute(
                kind, now=now, current_db=current_db, bounds=bounds,
                logs=payload["providers"])
        except Exception as exc:  # the ledger must never take the panel down
            payload["compute"] = {"error": str(exc)[:200]}
    return payload
