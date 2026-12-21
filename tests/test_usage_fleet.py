"""Fleet usage ledger: windows, instance databases, provider deltas, snapshots."""
from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest

from exo.metrics import provider_tally, usage_fleet, usage_snapshots


def _make_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE usage_activity_footer (
        id INTEGER PRIMARY KEY, created_at INTEGER, provider TEXT, harness TEXT,
        input_tokens INTEGER, output_tokens INTEGER)""")
    conn.execute("""CREATE TABLE usage_activity_children (
        id INTEGER PRIMARY KEY, created_at INTEGER, harness TEXT,
        input_tokens INTEGER, output_tokens INTEGER)""")
    conn.executemany("INSERT INTO usage_activity_footer VALUES (?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_window_bounds_week_runs_monday_to_sunday_and_flags_partial():
    # Wednesday 2026-11-04 12:00 local
    now = time.mktime((2026, 11, 4, 12, 0, 0, 0, 0, -1))
    week = usage_fleet.window_bounds("week", now)
    start = time.localtime(week["start"])
    assert start.tm_wday == 0, "ISO week must start on Monday"
    assert (start.tm_year, start.tm_mon, start.tm_mday) == (2026, 11, 2)
    assert week["end"] - week["start"] == 7 * 86400
    assert week["partial"] is True

    # The current day/week/month is always still running, so it is always flagged
    # partial; cutoff never runs past the window end.
    today_window = usage_fleet.window_bounds("day", now)
    assert today_window["partial"] is True
    assert today_window["cutoff"] == now < today_window["end"] and now
    assert usage_fleet.window_bounds("month", now)["partial"] is True
    assert usage_fleet.window_bounds("week", week["start"])["cutoff"] == week["start"]


def test_read_db_sums_footer_and_children_inside_the_window(tmp_path):
    db = tmp_path / "loom.db"
    _make_db(db, [
        (1, 1000, "claude", "claude", 500, 50),
        (2, 1100, "claude", "goose", 700, 70),
        (3, 9999, "claude", "claude", 1_000_000, 1),  # outside window
    ])
    result = usage_fleet._read_db(str(db), 900, 2000)
    assert result["available"] is True
    assert result["turns"] == 2
    assert result["input"] == 1200 and result["output"] == 120
    assert result["by_harness"]["claude"]["input"] == 500
    assert result["by_harness"]["goose"]["turns"] == 1


def test_read_db_survives_a_database_without_usage_tables(tmp_path):
    db = tmp_path / "empty.db"
    sqlite3.connect(db).close()
    result = usage_fleet._read_db(str(db), 0, 10)
    assert result["available"] is False and result["turns"] == 0


def test_missing_database_reports_missing_instead_of_raising(tmp_path):
    result = usage_fleet._read_db(str(tmp_path / "nope.db"), 0, 10)
    assert result["available"] is False and "missing" in result["error"]


def test_codex_points_turn_cumulative_totals_into_deltas_and_handle_reset(tmp_path):
    path = tmp_path / "rollout-x.jsonl"

    def record(stamp, total_in, total_out):
        payload = {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": total_in, "cached_input_tokens": total_in - 10,
                                  "output_tokens": total_out}}}}
        return json.dumps({"timestamp": stamp, "type": "event_msg", **payload})

    path.write_text("\n".join([
        record("2026-11-03T10:00:00Z", 100, 10),
        record("2026-11-03T10:01:00Z", 300, 30),
        record("2026-11-03T10:02:00Z", 60, 6),   # counter reset
        record("2026-11-03T10:03:00Z", 90, 9),
    ]), encoding="utf-8")

    points = usage_fleet._codex_points(str(path))
    assert [p[1] for p in points] == [100, 200, 60, 30]
    assert [p[3] for p in points] == [10, 20, 6, 3]


def test_codex_points_ignore_a_forked_threads_inherited_baseline(tmp_path):
    """A fork's first total is the parent's spend; counting it multiplied usage."""
    path = tmp_path / "rollout-fork.jsonl"
    meta = json.dumps({"timestamp": "2026-11-03T10:00:00Z", "type": "session_meta",
                       "payload": {"session_id": "child", "forked_from_id": "parent"}})

    def record(stamp, total_in, total_out):
        return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {
            "type": "token_count", "info": {"total_token_usage": {
                "input_tokens": total_in, "cached_input_tokens": total_in - 10,
                "output_tokens": total_out}}}})

    path.write_text("\n".join([
        meta,
        record("2026-11-03T10:01:00Z", 5_000_000, 500_000),   # inherited baseline
        record("2026-11-03T10:02:00Z", 5_120_000, 512_000),   # real work
        record("2026-11-03T10:03:00Z", 5_150_000, 515_000),
    ]), encoding="utf-8")

    points = usage_fleet._codex_points(str(path))
    assert [p[1] for p in points] == [120_000, 30_000]
    assert [p[3] for p in points] == [12_000, 3_000]


def test_codex_points_still_count_a_fresh_sessions_first_event(tmp_path):
    path = tmp_path / "rollout-fresh.jsonl"
    meta = json.dumps({"timestamp": "2026-11-03T10:00:00Z", "type": "session_meta",
                       "payload": {"session_id": "fresh"}})
    record = json.dumps({"timestamp": "2026-11-03T10:01:00Z", "type": "event_msg", "payload": {
        "type": "token_count", "info": {"total_token_usage": {
            "input_tokens": 100, "cached_input_tokens": 90, "output_tokens": 10}}}})
    path.write_text("\n".join([meta, record]), encoding="utf-8")

    assert [p[1] for p in usage_fleet._codex_points(str(path))] == [100]


def test_claude_points_carry_message_id_so_forks_count_once(tmp_path):
    path = tmp_path / "session.jsonl"

    def line(stamp, message_id, fresh, cached, out):
        return json.dumps({"timestamp": stamp, "type": "assistant", "message": {
            "id": message_id, "model": "claude-opus-5-5",
            "usage": {"input_tokens": fresh, "cache_read_input_tokens": cached,
                      "cache_creation_input_tokens": 0, "output_tokens": out}}})

    path.write_text("\n".join([
        line("2026-11-03T10:00:00Z", "msg_1", 5, 95, 10),
        line("2026-11-03T10:00:00Z", "msg_1", 5, 95, 10),  # same response replayed
        line("2026-11-03T10:01:00Z", "msg_2", 1, 9, 2),
    ]), encoding="utf-8")

    points = usage_fleet._claude_points(str(path))
    assert len(points) == 2
    assert {p[4] for p in points} == {"msg_1", "msg_2"}
    assert points[0][1] == 100 and points[0][2] == 95


def test_claude_points_count_only_cache_reads_as_cached(tmp_path):
    path = tmp_path / "session.jsonl"
    record = json.dumps({"timestamp": "2026-11-03T10:00:00Z", "type": "assistant", "message": {
        "id": "msg_write", "model": "claude-opus-5-5",
        "usage": {"input_tokens": 5, "cache_read_input_tokens": 95,
                  "cache_creation_input_tokens": 400, "output_tokens": 10}}})
    path.write_text(record + "\n", encoding="utf-8")

    points = usage_fleet._claude_points(str(path))
    assert points[0][1] == 500   # total prompt includes the write
    assert points[0][2] == 95    # cached input is reads only


def test_summary_reports_instances_and_never_adds_provider_logs(monkeypatch, tmp_path):
    db = tmp_path / "loom.db"
    _make_db(db, [(1, int(time.time()), "claude", "claude", 10, 1)])
    monkeypatch.setattr(usage_fleet, "provider_logs",
                        lambda start, end: {"codex": {"available": True, "sessions": 1, "input": 999,
                                                      "cached_input": 900, "output": 9, "events": 3, "root": "x"}})
    payload = usage_fleet.summary("day", current_db=str(db))
    assert payload["instances"][0]["label"] == "Main"
    assert payload["loom"]["input"] >= 10
    assert payload["account"]["input"] == 999
    assert payload["loom"]["input"] != payload["account"]["input"]


def test_snapshot_replaces_same_label_and_lists_newest_first(monkeypatch, tmp_path):
    path = tmp_path / "fleet-snapshots.json"
    monkeypatch.setattr(usage_snapshots, "_path", lambda: path)
    payload = {"window": {"label": "2026-11-02 week", "partial": True, "start": 1, "end": 2},
               "loom": {"input": 5}, "account": {"input": 9}, "instances": []}
    usage_snapshots.save("week", payload)
    payload["loom"]["input"] = 7
    usage_snapshots.save("week", payload)
    listed = usage_snapshots.listing()
    assert len(listed["week"]) == 1
    assert listed["week"][0]["loom"]["input"] == 7
    assert listed["day"] == []


def test_cumulative_harness_counts_each_conversation_once(tmp_path):
    db = tmp_path / "loom.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER)""")
    conn.execute("""CREATE TABLE usage_activity_footer (
        message_id INTEGER PRIMARY KEY, created_at INTEGER, provider TEXT, harness TEXT,
        input_tokens INTEGER, output_tokens INTEGER)""")
    conn.executemany("INSERT INTO messages VALUES (?,?)",
                     [(1, 10), (2, 10), (3, 10), (4, 20)])
    # Gemini reports session-cumulative counters: summing these three turns
    # would triple-count one conversation.
    conn.executemany("INSERT INTO usage_activity_footer VALUES (?,?,?,?,?,?)", [
        (1, 1000, "antigravity", "gemini", 6_000_000, 500_000),
        (2, 1100, "antigravity", "gemini", 7_000_000, 600_000),
        (3, 1200, "antigravity", "gemini", 7_500_000, 650_000),
        (4, 1300, "antigravity", "gemini", 2_000_000, 200_000),
    ])
    conn.commit()
    conn.close()

    result = usage_fleet._read_db(str(db), 900, 2000)
    assert result["turns"] == 4, "turn count still reflects every turn"
    assert result["input"] == 9_500_000, "two conversations contribute their final counter"
    assert result["output"] == 850_000
    assert any("gemini" in note for note in result["adjustments"])


def test_provider_tally_uses_cache_read_and_legacy_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(provider_tally, "db_path", lambda: tmp_path / "tally.db")
    conn = provider_tally._connect()
    now = time.time()
    conn.executemany(
        "INSERT INTO points (path, harness, key, ts, input, cached, output, cache_read) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("a", "claude", "old", now, 100, 50, 10, None),
            ("b", "claude", "new", now, 200, 150, 20, 150),
            ("c", "codex", "legacy", now, 300, 250, 30, None),
        ])
    conn.commit()
    conn.close()

    totals = provider_tally.totals(now - 1, now + 1)
    assert totals["claude"]["input"] == 300
    assert totals["claude"]["cached_input"] == 150
    assert totals["claude"]["cache_input"] == 200
    assert totals["codex"]["cached_input"] == 250
    assert totals["codex"]["cache_input"] == 300


def _codex_meta(session_id, forked_from=None):
    payload = {"id": session_id}
    if forked_from:
        payload["forked_from_id"] = forked_from
    return json.dumps({"timestamp": "2026-11-03T10:00:00Z", "type": "session_meta", "payload": payload})


def _codex_count(stamp, total_in, total_out):
    return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {
        "type": "token_count", "info": {"total_token_usage": {
            "input_tokens": total_in, "cached_input_tokens": total_in - 10,
            "output_tokens": total_out}}}})


def test_codex_points_skip_the_history_a_fork_replays(tmp_path):
    """A fork's file opens with the parent's whole history, stamped within
    milliseconds. Counting those events once per fork put a year of Codex use
    at 3 million requests; only what happens after the replay is new work."""
    path = tmp_path / "rollout-fork.jsonl"
    replay = [_codex_count(f"2026-11-03T10:00:00.{i:03d}Z", 1_000 * i, 100 * i) for i in range(1, 6)]
    path.write_text("\n".join([
        _codex_meta("child", forked_from="parent"),
        *replay,                                               # the parent's five requests
        _codex_count("2026-11-03T10:00:20Z", 5_400, 540),      # the fork's first real request
        _codex_count("2026-11-03T10:00:45Z", 5_900, 590),
    ]), encoding="utf-8")

    points = usage_fleet._codex_points(str(path))
    assert [p[1] for p in points] == [400, 500]
    assert [p[3] for p in points] == [40, 50]


def test_codex_points_trust_the_files_own_session_meta_not_a_replayed_ancestors(tmp_path):
    """A fork replays its ancestors' session_meta records after its own; the
    oldest ancestor has no forked_from_id, so letting the last one win marked
    54% of real forks as fresh sessions and counted the parent's whole
    cumulative total as one request."""
    path = tmp_path / "rollout-fork.jsonl"
    path.write_text("\n".join([
        _codex_meta("child", forked_from="parent"),
        _codex_meta("parent", forked_from="grandparent"),
        _codex_meta("grandparent"),
        _codex_count("2026-11-03T10:01:00Z", 5_000_000, 500_000),   # inherited baseline
        _codex_count("2026-11-03T10:02:00Z", 5_120_000, 512_000),
    ]), encoding="utf-8")

    assert [p[1] for p in usage_fleet._codex_points(str(path))] == [120_000]


def test_codex_points_count_close_requests_of_a_fresh_session(tmp_path):
    """The replay rule belongs to forks: a fresh session has no history to replay."""
    path = tmp_path / "rollout-fresh.jsonl"
    path.write_text("\n".join([
        _codex_meta("fresh"),
        _codex_count("2026-11-03T10:00:00.000Z", 100, 10),
        _codex_count("2026-11-03T10:00:00.300Z", 250, 25),
    ]), encoding="utf-8")

    assert [p[1] for p in usage_fleet._codex_points(str(path))] == [100, 150]


def test_provider_tally_stores_a_file_once_whatever_its_path_spelling(monkeypatch, tmp_path):
    """One rollout reached the tally with all-backslash separators and again with
    a forward slash in the middle; its counts were stored under both and doubled."""
    monkeypatch.setattr(provider_tally, "db_path", lambda: tmp_path / "tally.db")
    reads = []

    def loader(path):
        reads.append(path)
        return [(1_000.0, 100, 90, 10), (2_000.0, 200, 180, 20)]

    spelled = ("codex", "sessions/./rollout-a.jsonl", 5.0, 10, loader)
    plain = ("codex", "sessions/rollout-a.jsonl", 5.0, 10, loader)
    assert provider_tally.sync([spelled]) == 1
    assert provider_tally.sync([plain]) == 0, "same file, same mtime and size: nothing to read"

    grown = ("codex", "sessions/rollout-a.jsonl", 6.0, 12, loader)
    assert provider_tally.sync([grown]) == 1
    totals = provider_tally.totals(0, 10_000)
    assert totals["codex"]["events"] == 2 and totals["codex"]["input"] == 300, \
        "a re-read replaces the file's rows instead of adding a second set"

    # One call may list the same file twice (two roots, two spellings).
    twin = [("codex", "sessions/./rollout-b.jsonl", 1.0, 1, loader),
            ("codex", "sessions/rollout-b.jsonl", 1.0, 1, loader)]
    assert provider_tally.sync(twin) == 1
    assert provider_tally.totals(0, 10_000)["codex"]["events"] == 4


def test_provider_tally_repairs_old_rows_once(monkeypatch, tmp_path):
    """Rollouts from August and September are pruned: their stored rows are the
    only record, so duplicates and replayed history are removed in place."""
    monkeypatch.setattr(provider_tally, "db_path", lambda: tmp_path / "tally.db")
    provider_tally._connect().close()

    def seed(rows, files):
        conn = provider_tally._connect()
        conn.executemany(
            "INSERT INTO points (path, harness, key, ts, input, cached, output, cache_read) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.executemany("INSERT INTO files VALUES (?, ?, ?)", files)
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
        conn.close()

    def row(path, ts, harness="codex", key=None):
        return (path, harness, key, ts, 100, 90, 10, 90)

    seed(
        [row(spelling, ts) for spelling in ("x/./a.jsonl", "x/a.jsonl") for ts in (1_000.0, 2_000.0, 3_000.0)]
        + [row("b.jsonl", ts) for ts in (5_000.0, 5_000.001, 5_000.002, 5_000.003, 5_020.0, 5_045.0)]
        + [row("c.jsonl", ts) for ts in (7_000.0, 7_000.5, 7_060.0)]
        + [row("d.jsonl", ts, "claude", f"k{ts}") for ts in (9_000.0, 9_000.001)]
        # Claude rows are unique by message id: the later spelling stored nothing,
        # so the only rows live under the spelling that is not kept.
        + [row("y/./f.jsonl", ts, "claude", f"m{ts}") for ts in (100.0, 200.0)],
        [("x/./a.jsonl", 5.0, 10), ("x/a.jsonl", 6.0, 12), ("b.jsonl", 1.0, 1),
         ("c.jsonl", 1.0, 1), ("d.jsonl", 1.0, 1), ("y/./f.jsonl", 5.0, 10), ("y/f.jsonl", 6.0, 12)])

    conn = provider_tally._connect()   # first connection after the old version repairs it
    try:
        stored = {}
        for path, ts in conn.execute("SELECT path, ts FROM points ORDER BY ts"):
            stored.setdefault(path, []).append(ts)
        assert stored[os.path.normpath("x/a.jsonl")] == [1_000.0, 2_000.0, 3_000.0], "one set per file"
        assert sum(path.startswith("x") for path in stored) == 1
        assert stored[os.path.normpath("y/f.jsonl")] == [100.0, 200.0], \
            "keyed rows are moved to the surviving path, never dropped"
        assert stored["b.jsonl"] == [5_020.0, 5_045.0], "the replayed prefix is not work"
        assert stored["c.jsonl"] == [7_000.0, 7_000.5, 7_060.0], "no proof of replay, nothing removed"
        assert stored["d.jsonl"] == [9_000.0, 9_000.001], "only Codex rollouts replay"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == provider_tally.SCHEMA_VERSION
        assert {r[0] for r in conn.execute("SELECT path FROM files")} == {
            os.path.normpath("x/a.jsonl"), os.path.normpath("y/f.jsonl"), "b.jsonl", "c.jsonl", "d.jsonl"}
        conn.execute("INSERT INTO points (path, harness, key, ts, input, cached, output, cache_read) "
                     "VALUES ('e.jsonl', 'codex', NULL, 11000.0, 1, 1, 1, 1), "
                     "('e.jsonl', 'codex', NULL, 11000.001, 1, 1, 1, 1)")
        conn.commit()
    finally:
        conn.close()

    again = provider_tally._connect()
    try:
        assert again.execute("SELECT COUNT(*) FROM points WHERE path='e.jsonl'").fetchone()[0] == 2, \
            "the repair runs once per database, never on live rows"
    finally:
        again.close()
