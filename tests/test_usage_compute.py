"""The single token number: every request, cache or not, counted once per harness."""
import sqlite3

from exo.metrics import usage_compute


def _instance_db(path, rows):
    conn = sqlite3.connect(str(path))
    conn.execute("""CREATE TABLE usage_activity_footer (
        message_id INTEGER PRIMARY KEY, created_at REAL NOT NULL,
        provider TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
        harness TEXT NOT NULL DEFAULT 'unlabeled')""")
    conn.executemany(
        "INSERT INTO usage_activity_footer VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


def _logs():
    return {
        "claude": {"available": True, "input": 1_000, "cached_input": 900,
                   "output": 100, "events": 4},
        "codex": {"available": True, "input": 2_000, "cached_input": 1_500,
                  "output": 200, "events": 3},
    }


def test_ledger_rows_for_logged_harnesses_are_not_counted_twice(tmp_path, monkeypatch):
    import time
    now_ts = time.time()
    db = tmp_path / "loom.db"
    _instance_db(db, [
        # Claude/Codex already come from their own logs.
        (1, now_ts - 40, "claude", 200_000, 500, "claude"),
        (2, now_ts - 30, "codex", 300_000, 700, "codex"),
        # Goose has its own ledger; counting the Loom row would double it.
        (3, now_ts - 20, "goose", 150_000, 400, "goose"),
        # Gemini writes no CLI log, so the Loom row is the source.
        (4, now_ts - 10, "gemini", 5_000, 50, "gemini"),
    ])
    monkeypatch.setattr(usage_compute, "_goose_totals",
                        lambda start, end: {"input": 7_000, "output": 300,
                                            "cached": 6_000, "requests": 9,
                                            "cache_known": True})
    monkeypatch.setattr(usage_compute, "compute", usage_compute.compute)
    from exo.metrics import usage_fleet
    monkeypatch.setattr(usage_fleet, "instance_sources",
                        lambda current_db=None: [{"label": "Main", "port": None,
                                                  "db_path": str(db), "registered": True}])

    result = usage_compute.compute("day", current_db=str(db), logs=_logs())

    names = {source["name"]: source for source in result["sources"]}
    assert set(names) == {"claude", "codex", "goose", "gemini"}
    assert names["gemini"]["input"] == 5_000
    assert result["input"] == 1_000 + 2_000 + 7_000 + 5_000
    assert result["output"] == 100 + 200 + 300 + 50
    assert result["total"] == result["input"] + result["output"]
    assert result["requests"] == 4 + 3 + 9 + 1
    # Cache rate is over the input that actually reports cache, not all input.
    assert result["cache_input"] == 1_000 + 2_000 + 7_000
    assert result["cache_rate"] == round((900 + 1_500 + 6_000) / 10_000 * 100, 1)


def test_cache_rate_uses_only_input_that_reports_cache(monkeypatch, tmp_path):
    db = tmp_path / "loom.db"
    _instance_db(db, [])
    monkeypatch.setattr(usage_compute, "_goose_totals", lambda start, end: None)
    from exo.metrics import usage_fleet
    monkeypatch.setattr(usage_fleet, "instance_sources",
                        lambda current_db=None: [])
    logs = {
        "claude": {"available": True, "input": 1_000, "cached_input": 500,
                   "cache_input": 800, "output": 100, "events": 4, "cache_known": True},
        "codex": {"available": True, "input": 2_000, "cached_input": 1_500,
                  "cache_input": 2_000, "output": 200, "events": 3, "cache_known": True},
    }
    result = usage_compute.compute("day", current_db=str(db), logs=logs)
    assert result["cache_input"] == 2_800
    assert result["cache_rate"] == round((500 + 1_500) / 2_800 * 100, 1)


def test_year_window_is_the_calendar_year():
    from exo.metrics import usage_fleet
    import time as _time

    bounds = usage_fleet.window_bounds("year", now=_time.mktime((2026, 6, 1, 12, 0, 0, 0, 0, -1)))
    assert bounds["label"] == "2026"
    assert _time.localtime(bounds["start"]).tm_mon == 1
    assert _time.localtime(bounds["end"]).tm_year == 2027
