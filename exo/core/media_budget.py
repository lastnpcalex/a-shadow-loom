"""Machine-wide, key-fingerprinted media liabilities; no API keys are stored.

Reservations hold budget while a job is in flight or has an unknown charge
(`submission_unknown` or missing actual cost). Once a job settles with a known
actual cost, OpenRouter's live `/key` counters already reflect that spend, so
only `reserved` rows count toward outstanding liabilities.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import hashlib
from pathlib import Path
import sqlite3
import time

from exo.core.exo_state import state_path
from exo.core.media_contract import MediaError, money


class MediaBudget:
    def __init__(self, path=None):
        self.path = path

    @contextmanager
    def connection(self):
        path = self.path or state_path("media", "liabilities.db")
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()
            if not mode or str(mode[0]).lower() != "wal":
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower():
                        raise
                    # Another connection is switching the same database to WAL;
                    # the mode is persistent, so the next connection sees it.
            conn.execute("CREATE TABLE IF NOT EXISTS liabilities (job_id TEXT PRIMARY KEY, key_hash TEXT NOT NULL,"
                         " amount TEXT NOT NULL, actual TEXT, status TEXT NOT NULL, at REAL NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS reconciliations (job_id TEXT NOT NULL, evidence TEXT NOT NULL, at REAL NOT NULL)")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def reserve(self, job_id, key, amount, available):
        amount = money(amount, "reservation")
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with self.connection() as conn:
            existing = conn.execute("SELECT key_hash,amount FROM liabilities WHERE job_id=?", (job_id,)).fetchone()
            if existing:
                if existing != (key_hash, str(amount)):
                    raise MediaError("budget_exceeded", "Reservation identity conflict", status=409)
                return
            outstanding = sum((Decimal(r[0]) for r in conn.execute(
                "SELECT amount FROM liabilities WHERE key_hash=? AND status='reserved'", (key_hash,))), Decimal(0))
            if available is None or outstanding + amount >= Decimal(available):
                raise MediaError("budget_exceeded", "Available budget cannot cover media liabilities", status=409)
            conn.execute("INSERT INTO liabilities VALUES (?,?,?,NULL,'reserved',?)",
                         (job_id, key_hash, str(amount), time.time()))

    def settle(self, job_id, actual=None, *, not_submitted=False):
        with self.connection() as conn:
            row = conn.execute("SELECT status FROM liabilities WHERE job_id=?", (job_id,)).fetchone()
            if not row or row[0] != "reserved":
                return
            if actual is not None:
                actual = str(money(actual, "actual_cost_usd"))
                conn.execute("UPDATE liabilities SET amount=?,actual=?,status='settled' WHERE job_id=?", (actual, actual, job_id))
            elif not_submitted:
                conn.execute("UPDATE liabilities SET amount='0',status='reconciled' WHERE job_id=?", (job_id,))
            # Unknown actual liability deliberately stays reserved.

    def release_rejected(self, job_id, *, http_status=400):
        status = 400 if http_status is None else int(http_status)
        with self.connection() as conn:
            released = conn.execute(
                "UPDATE liabilities SET amount='0',status='reconciled' WHERE job_id=? AND status='reserved'",
                (job_id,))
            if released.rowcount:
                conn.execute("INSERT INTO reconciliations VALUES (?,?,?)",
                             (job_id, f"OpenRouter rejected the media submission with HTTP {status}", time.time()))

    def outstanding(self, key):
        """Read active/unconfirmed reservations for a key without taking a write lock."""
        path = Path(self.path) if self.path else state_path("media", "liabilities.db")
        if not path.exists():
            return "0"
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            try:
                rows = conn.execute(
                    "SELECT amount FROM liabilities WHERE key_hash=? AND status='reserved'",
                    (hashlib.sha256(key.encode()).hexdigest(),)).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc):
                    return "0"  # No ledger table yet.
                raise
        finally:
            conn.close()
        return str(sum((Decimal(row[0]) for row in rows), Decimal(0)))

    def reconcile(self, job_id, evidence):
        if not isinstance(evidence, str) or not 1 <= len(evidence.strip()) <= 2000:
            raise MediaError("invalid_request", "Reconciliation requires a bounded evidence note")
        with self.connection() as conn:
            if not conn.execute("SELECT 1 FROM liabilities WHERE job_id=?", (job_id,)).fetchone():
                raise MediaError("invalid_request", "Reservation unavailable", status=404)
            conn.execute("UPDATE liabilities SET status='reconciled' WHERE job_id=?", (job_id,))
            conn.execute("INSERT INTO reconciliations VALUES (?,?,?)", (job_id, evidence, time.time()))
