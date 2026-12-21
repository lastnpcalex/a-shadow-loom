"""A small database of what the provider CLIs spent, so their logs are optional.

Claude Code and Codex each write a transcript per session, and Loom derives
token counts from those transcripts. Those transcripts are tens of gigabytes —
one Codex rollout can pass 200 MB because every tool result is written out in
full — so re-reading them for each window is not workable, and deleting them
would erase the history with them.

This module reads each file once, stores the counts it extracts, and answers
windows from SQLite:

* a file whose mtime and size have not changed is never read again;
* a pruned or rotated file keeps its rows, so the totals survive the deletion;
* Claude's message id is kept as a key, so a forked session replaying the same
  response still counts once, across files and across restarts;
* ``cache_read`` is separate from the legacy ``cached`` value. Rows written
  before that split stay NULL and are left out of cache rates, not guessed;
* a file has one key however its path is spelled. A backslash path and the same
  path with a forward slash in the middle once stored one rollout twice;
* a forked Codex rollout opens by replaying its parent's history. Those events
  are not new work, so they are never stored (see ``REPLAY_GAP``).
"""
from __future__ import annotations

import itertools
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

log = logging.getLogger(__name__)

# A forked Codex rollout opens with its parent's whole history replayed, every
# old token_count stamped within milliseconds of the file's creation. Measured
# over every surviving rollout: replayed events sit at most ~50 ms apart, the
# first real request follows 1.6 s or more later, and outside a replay no two
# events of one thread were ever closer than 100 ms.
REPLAY_GAP = 1.0         # a gap this long ends the replayed prefix
REPLAY_PROOF_GAP = 0.1   # a gap this short proves a stored prefix is a replay
SCHEMA_VERSION = 1       # PRAGMA user_version once _repair has run

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS files (
        path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS points (
        path TEXT NOT NULL, harness TEXT NOT NULL, key TEXT,
        ts REAL NOT NULL, input INTEGER NOT NULL,
        cached INTEGER NOT NULL, output INTEGER NOT NULL,
        cache_read INTEGER)""",
    "CREATE INDEX IF NOT EXISTS idx_points_window ON points(harness, ts)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_points_key ON points(key) WHERE key IS NOT NULL",
)


def db_path() -> Path:
    from exo.core.exo_state import state_path

    return Path(state_path("usage", "provider-tally.db"))


def identity(path: str) -> str:
    """The same file under any spelling: separators, dot segments and case."""
    return os.path.normcase(os.path.normpath(path))


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    for statement in _SCHEMA:
        conn.execute(statement)
    # Older tallies predate cache_read. Keep it nullable: rows whose log
    # is gone cannot be split back into reads and writes.
    columns = {row[1] for row in conn.execute("PRAGMA table_info(points)")}
    if "cache_read" not in columns:
        conn.execute("ALTER TABLE points ADD COLUMN cache_read INTEGER")
    conn.commit()
    _repair(conn)
    return conn


def _repair(conn: sqlite3.Connection) -> None:
    """Fix rows stored before paths were canonical and replays were skipped.

    Runs once per database (``PRAGMA user_version``). Pruned rollouts can no
    longer be read again, so their stored rows are the only record: they are
    repaired in place rather than rebuilt from the logs.
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
            conn.rollback()  # another process repaired it while we waited for the lock
            return
        merged = _merge_spellings(conn)
        replayed = _drop_replayed_prefixes(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        log.warning("Provider tally repair failed and will be retried: %s", exc)
        return
    if merged or replayed:
        log.info("Provider tally repaired: dropped %d duplicate-spelling and %d replayed rows",
                 merged, replayed)


def _merge_spellings(conn: sqlite3.Connection) -> int:
    """Keep one set of rows per file; returns how many duplicate rows went.

    Only keyless rows (Codex) were ever duplicated by a second spelling. Keyed
    rows (Claude, unique by message id) were stored once, under whichever
    spelling arrived first, so they move to the surviving path instead.
    """
    seen: dict[str, dict[str, tuple[float, int]]] = {}
    for path, mtime, size in conn.execute("SELECT path, mtime, size FROM files"):
        seen.setdefault(identity(path), {})[path] = (float(mtime), int(size))
    for (path,) in conn.execute("SELECT DISTINCT path FROM points"):
        seen.setdefault(identity(path), {}).setdefault(path, (0.0, 0))
    drop: list[tuple[str, str]] = []
    rename: list[tuple[str, str]] = []
    for names in seen.values():
        # The newest read of the file wins; a tie goes to the normalised spelling.
        keeper = max(names, key=lambda name: (*names[name], name == os.path.normpath(name)))
        drop.extend((name, keeper) for name in names if name != keeper)
        if keeper != os.path.normpath(keeper):
            rename.append((keeper, os.path.normpath(keeper)))
    removed = 0
    if drop:
        conn.execute("CREATE TEMP TABLE _tally_drop (path TEXT PRIMARY KEY, keeper TEXT NOT NULL)")
        conn.executemany("INSERT INTO _tally_drop VALUES (?, ?)", drop)
        conn.execute(
            "UPDATE points SET path = (SELECT keeper FROM _tally_drop WHERE _tally_drop.path = points.path) "
            "WHERE key IS NOT NULL AND path IN (SELECT path FROM _tally_drop)")
        removed = conn.execute(
            "DELETE FROM points WHERE path IN (SELECT path FROM _tally_drop)").rowcount
        conn.execute("DELETE FROM files WHERE path IN (SELECT path FROM _tally_drop)")
        conn.execute("DROP TABLE _tally_drop")
    if rename:
        conn.execute("CREATE TEMP TABLE _tally_rename (old TEXT PRIMARY KEY, new TEXT NOT NULL)")
        conn.executemany("INSERT INTO _tally_rename VALUES (?, ?)", rename)
        for table in ("points", "files"):
            conn.execute(
                f"UPDATE {table} SET path = (SELECT new FROM _tally_rename WHERE old = {table}.path) "
                "WHERE path IN (SELECT old FROM _tally_rename)")
        conn.execute("DROP TABLE _tally_rename")
    return removed


def _drop_replayed_prefixes(conn: sqlite3.Connection) -> int:
    """Delete the history a forked Codex rollout replayed; returns the row count.

    A stored rollout does not say whether it was a fork, so a leading run of
    events is removed only when it proves itself: every gap inside it is under
    ``REPLAY_GAP`` and at least one is under ``REPLAY_PROOF_GAP``.
    """
    doomed: list[tuple[int]] = []
    rows = conn.execute("SELECT rowid, path, ts FROM points WHERE harness='codex' "
                        "ORDER BY path, ts, rowid")
    for _, group in itertools.groupby(rows, key=lambda row: row[1]):
        leading: list[int] = []
        proven, previous = False, None
        for rowid, _path, ts in group:
            if previous is not None:
                if ts - previous >= REPLAY_GAP:
                    break
                proven = proven or ts - previous < REPLAY_PROOF_GAP
            leading.append(rowid)
            previous = ts
        if proven:
            doomed.extend((rowid,) for rowid in leading)
    conn.executemany("DELETE FROM points WHERE rowid=?", doomed)
    return len(doomed)


def sync(entries, limit: int | None = None) -> int:
    """Store the counts for every file whose mtime or size changed.

    ``entries`` yields ``(harness, path, mtime, size, loader)``; ``loader``
    returns the point tuples ``(timestamp, input, cache_read, output[, key])``.
    The path may be spelled any way: a file is recognised by ``identity`` and
    its rows are replaced under the spelling the tally already holds.
    ``limit`` bounds how many changed files are read in one call, newest
    first, so a wide window makes progress instead of hanging on a backlog.
    Returns how many files were actually read.
    """
    read = 0
    try:
        with closing(_connect()) as conn:
            known = {identity(path): (path, mtime, size) for path, mtime, size
                     in conn.execute("SELECT path, mtime, size FROM files")}
        pending, listed = [], set()
        for entry in entries:
            key = identity(entry[1])
            if key in listed:
                continue  # the same file listed under two spellings
            listed.add(key)
            stored = known.get(key)
            if stored is None or stored[1:] != (float(entry[2]), int(entry[3])):
                pending.append(entry)
        if limit is not None:
            pending.sort(key=lambda entry: -entry[2])
            pending = pending[:limit]
        with closing(_connect()) as conn:
            for harness, path, mtime, size, loader in pending:
                stored = known.get(identity(path))
                key_path = stored[0] if stored else os.path.normpath(path)
                try:
                    points = loader(path)
                except Exception as exc:  # one unreadable file must not stop the rest
                    log.debug("Could not tally %s: %s", path, exc)
                    continue
                with conn:
                    conn.execute("DELETE FROM points WHERE path=?", (key_path,))
                    conn.executemany(
                        """INSERT OR IGNORE INTO points
                               (path, harness, key, ts, input, cached, output, cache_read)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        [(key_path, harness, (point[4] if len(point) > 4 else None),
                          float(point[0]), int(point[1]), int(point[2]), int(point[3]),
                          int(point[2]))
                         for point in points])
                    conn.execute("INSERT OR REPLACE INTO files(path, mtime, size) VALUES (?, ?, ?)",
                                 (key_path, float(mtime), int(size)))
                read += 1
    except sqlite3.Error as exc:
        log.debug("Provider tally unavailable: %s", exc)
        return read
    return read


def totals(start: int, end: int) -> dict:
    """Per-harness totals inside the window, in the shape the fleet card expects."""
    out: dict[str, dict] = {}
    try:
        with closing(_connect()) as conn:
            rows = conn.execute(
                """SELECT harness, COUNT(*), COALESCE(SUM(input),0),
                          COALESCE(SUM(CASE WHEN cache_read IS NOT NULL
                                            THEN cache_read
                                            WHEN harness IN ('codex','goose')
                                            THEN cached ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN cache_read IS NOT NULL
                                            THEN input
                                            WHEN harness IN ('codex','goose')
                                            THEN input ELSE 0 END),0),
                          COALESCE(SUM(output),0)
                   FROM points WHERE ts >= ? AND ts < ? GROUP BY harness""",
                (float(start), float(end))).fetchall()
    except sqlite3.Error as exc:
        log.debug("Provider tally unreadable: %s", exc)
        rows = []
    for harness, events, input_tokens, cached, cache_input, output in rows:
        out.setdefault(harness, {
            "available": bool(events), "input": 0, "cached_input": 0,
            "cache_input": 0, "cache_known": False, "output": 0, "events": 0,
        })
        item = out[harness]
        item["input"] += int(input_tokens)
        item["cached_input"] += int(cached)
        item["cache_input"] += int(cache_input)
        item["cache_known"] = item["cache_input"] > 0
        item["output"] += int(output)
        item["events"] += int(events)
    return out


def status() -> dict:
    """How much has been indexed, for an honest progress line in the panel."""
    try:
        with closing(_connect()) as conn:
            files, oldest, newest = conn.execute(
                "SELECT COUNT(*), MIN(mtime), MAX(mtime) FROM files").fetchone()
            points = conn.execute("SELECT COUNT(*) FROM points").fetchone()[0]
    except sqlite3.Error:
        return {"files": 0, "points": 0}
    return {
        "files": int(files or 0), "points": int(points or 0),
        "oldest": float(oldest or 0), "newest": float(newest or 0),
        "bytes": os.path.getsize(db_path()) if db_path().exists() else 0,
    }
