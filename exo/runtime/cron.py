"""Existing workspace-script interval jobs: validation, persistence and execution.

The database path is injected by Main and remains relative to its launch cwd.
This module never imports the running server or grants additional authority.
"""
import asyncio
from contextlib import closing
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

from exo.runtime.background_tasks import finish_owned

CRON_ALLOWED_SUFFIXES = {".py", ".ps1", ".js"}
CRON_MIN_INTERVAL_SECONDS = 60
CRON_DENY_PATTERNS = (
    "rm -rf",
    "remove-item -recurse",
    "remove-item -force -recurse",
    "del /s",
    "erase /s",
    "rmdir /s",
    "rd /s",
    "format ",
    "shutdown ",
    "reboot",
    "mkfs",
    "diskpart",
)

def display_time(ts: float | None) -> str | None:
    if not ts:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def validate_script(script: str, workspace: str) -> tuple[Path, str]:
    if not isinstance(script, str) or not script.strip():
        raise ValueError("script is required")
    if ("\x00" in script or not Path(script).parts
            or script.startswith(("~", "/", "\\")) or ":" in Path(script).parts[0]):
        raise ValueError("script must be a relative path inside the conversation workspace")
    rel = Path(script)
    if any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError("script path may not contain traversal segments")
    workspace_path = Path(workspace).resolve()
    target = (workspace_path / rel).resolve()
    try:
        target.relative_to(workspace_path)
    except ValueError:
        raise ValueError("script must stay inside the conversation workspace")
    if not target.is_file():
        raise ValueError("script file does not exist")
    if target.suffix.lower() not in CRON_ALLOWED_SUFFIXES:
        raise ValueError(f"script suffix must be one of {sorted(CRON_ALLOWED_SUFFIXES)}")
    try:
        text = target.read_text(encoding="utf-8", errors="ignore").lower()
    except Exception as e:
        raise ValueError(f"could not read script for safety scan: {e}")
    for pattern in CRON_DENY_PATTERNS:
        if pattern in text:
            raise ValueError(f"script contains rejected command pattern: {pattern}")
    return target, str(rel).replace("\\", "/")


def interval_from_payload(data: dict) -> int:
    seconds = data.get("every_seconds")
    try:
        if seconds is None and data.get("every_minutes") is not None:
            seconds = int(data["every_minutes"]) * 60
        if seconds is None and data.get("every_hours") is not None:
            seconds = int(data["every_hours"]) * 3600
        seconds = int(seconds)
    except Exception:
        raise ValueError("provide every_seconds, every_minutes, or every_hours")
    if seconds < CRON_MIN_INTERVAL_SECONDS:
        raise ValueError(f"interval must be at least {CRON_MIN_INTERVAL_SECONDS} seconds")
    return seconds


def command(script_path: Path) -> list[str]:
    suffix = script_path.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(script_path)]
    if suffix == ".ps1":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)]
    if suffix == ".js":
        return ["node", str(script_path)]
    raise RuntimeError(f"unsupported script suffix: {suffix}")


class CronRepository:
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.now = clock

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn


    def initialize(self) -> None:
        with closing(self.connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cron_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conv_id INTEGER NOT NULL,
                    workspace TEXT NOT NULL,
                    script TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    every_seconds INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    archived INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    archived_at REAL,
                    last_run_at REAL,
                    last_finished_at REAL,
                    next_run_at REAL NOT NULL,
                    last_status TEXT,
                    last_exit_code INTEGER,
                    last_output TEXT,
                    last_error TEXT,
                    run_count INTEGER NOT NULL DEFAULT 0,
                    skip_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cron_active_due ON cron_jobs(archived, enabled, next_run_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cron_conv ON cron_jobs(conv_id, archived)")
            conn.commit()


    def row_to_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        for key in ("created_at", "updated_at", "archived_at", "last_run_at", "last_finished_at", "next_run_at"):
            d[f"{key}_display"] = display_time(d.get(key))
        return d


    def list_jobs(self, include_archived: bool = False, conv_id: int | None = None) -> list[dict]:
        where = []
        args: list = []
        if not include_archived:
            where.append("archived = 0")
        if conv_id is not None:
            where.append("conv_id = ?")
            args.append(conv_id)
        sql = "SELECT * FROM cron_jobs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY archived ASC, enabled DESC, next_run_at ASC, id DESC"
        with closing(self.connect()) as conn:
            return [self.row_to_dict(r) for r in conn.execute(sql, args).fetchall()]


    def create_job(self, conv_id: int, workspace: str, script: str, description: str, every_seconds: int, enabled: bool) -> dict:
        now = self.now()
        next_run = now + every_seconds
        with closing(self.connect()) as conn:
            cur = conn.execute(
                """
                INSERT INTO cron_jobs
                    (conv_id, workspace, script, description, every_seconds, enabled, created_at, updated_at, next_run_at, last_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, workspace, script, description, every_seconds, 1 if enabled else 0, now, now, next_run, "created"),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self.row_to_dict(row)


    def archive_job(self, job_id: int) -> bool:
        now = self.now()
        with closing(self.connect()) as conn:
            cur = conn.execute(
                "UPDATE cron_jobs SET enabled = 0, archived = 1, archived_at = ?, updated_at = ?, last_status = ? WHERE id = ? AND archived = 0",
                (now, now, "archived", job_id),
            )
            conn.commit()
            return cur.rowcount > 0


    def set_enabled(self, job_id: int, enabled: bool) -> bool:
        now = self.now()
        with closing(self.connect()) as conn:
            cur = conn.execute(
                "UPDATE cron_jobs SET enabled = ?, updated_at = ?, last_status = ? WHERE id = ? AND archived = 0",
                (1 if enabled else 0, now, "enabled" if enabled else "disabled", job_id),
            )
            conn.commit()
            return cur.rowcount > 0


    def due_jobs(self, now: float) -> list[dict]:
        with closing(self.connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM cron_jobs WHERE archived = 0 AND enabled = 1 AND next_run_at <= ? ORDER BY next_run_at ASC",
                (now,),
            ).fetchall()
            return [self.row_to_dict(r) for r in rows]


    def update_after_run(self, job_id: int, started: float, exit_code: int | None, output: str, error: str, every_seconds: int, *, status=None) -> None:
        now = self.now()
        status = status or ("ok" if exit_code == 0 else "error")
        with closing(self.connect()) as conn:
            conn.execute(
                """
                UPDATE cron_jobs
                SET last_run_at = ?, last_finished_at = ?, next_run_at = ?, last_status = ?,
                    last_exit_code = ?, last_output = ?, last_error = ?, run_count = run_count + 1, updated_at = ?
                WHERE id = ?
                """,
                (started, now, now + every_seconds, status, exit_code, output[-4000:], error[-4000:], now, job_id),
            )
            conn.commit()


    def mark_skipped(self, job_id: int, every_seconds: int) -> None:
        now = self.now()
        with closing(self.connect()) as conn:
            conn.execute(
                "UPDATE cron_jobs SET skip_count = skip_count + 1, next_run_at = ?, "
                "last_status = CASE WHEN last_status = 'cleanup_failed' THEN last_status ELSE 'skipped_overlap' END, "
                "updated_at = ? WHERE id = ?",
                (now + every_seconds, now, job_id),
            )
            conn.commit()


class CronService:
    """Own process/overlap lifetime; persistence and application tasks are injected."""

    def __init__(self, repository, tasks):
        self.repository = repository
        self.tasks = tasks
        self.running: set[int] = set()

    async def initialize(self):
        await asyncio.to_thread(self.repository.initialize)

    async def list_jobs(self, include_archived=False, conv_id=None):
        return await asyncio.to_thread(self.repository.list_jobs, include_archived, conv_id)

    async def create_job(self, *args):
        return await asyncio.to_thread(self.repository.create_job, *args)

    async def archive_job(self, job_id):
        return await asyncio.to_thread(self.repository.archive_job, job_id)

    async def set_enabled(self, job_id, enabled):
        return await asyncio.to_thread(self.repository.set_enabled, job_id, enabled)

    @staticmethod
    def timeout(job):
        return min(max(int(job["every_seconds"]) - 5, 30), 3600)

    async def _spawn(self, script_path, workspace):
        return await asyncio.create_subprocess_exec(
            *command(script_path), cwd=workspace,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=os.environ.copy(),
            start_new_session=sys.platform != "win32",
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )

    async def _kill_tree(self, proc):
        if sys.platform == "win32":
            if proc.returncode is None:
                result = await asyncio.to_thread(
                    subprocess.run, ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if result.returncode and proc.returncode is None:
                    raise RuntimeError("cron process-tree termination failed")
        elif proc.returncode is None:
            # Only groups explicitly created by _spawn belong to this service.
            # A reaped group leader no longer proves the group ID is ours.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    async def run_job(self, job):
        job_id, interval = job["id"], int(job["every_seconds"])
        if job_id in self.running:
            await asyncio.to_thread(self.repository.mark_skipped, job_id, interval)
            return
        self.running.add(job_id)
        started = self.repository.now()
        proc = spawn = communication = None
        output, error, exit_code, cancelled = "", "", -1, False
        try:
            script_path, _ = validate_script(job["script"], job["workspace"])
            # Spawn can complete after cancellation: retain its task until the
            # resulting process has also been reaped.
            spawn = asyncio.create_task(self._spawn(script_path, job["workspace"]))
            proc = await asyncio.shield(spawn)
            communication = asyncio.create_task(proc.communicate())
            stdout, stderr = await asyncio.wait_for(asyncio.shield(communication), self.timeout(job))
            output, error = stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace")
            exit_code = proc.returncode
        except asyncio.CancelledError:
            cancelled, error = True, "cron job cancelled"
        except asyncio.TimeoutError:
            error = "cron job timed out"
        except Exception as exc:
            error = str(exc)
        finally:
            async def finish():
                nonlocal proc, error
                if proc is None and spawn is not None:
                    try:
                        proc = await spawn
                    except Exception as exc:
                        error = error or str(exc)
                try:
                    if proc is not None:
                        if communication is None or not communication.done():
                            await self._kill_tree(proc)
                        if communication is not None:
                            await asyncio.wait_for(communication, 10)
                        else:
                            await asyncio.wait_for(proc.communicate(), 10)
                except Exception as exc:
                    detail = f"{error}; process cleanup failed: {type(exc).__name__}: {exc}"
                    await asyncio.to_thread(self.repository.update_after_run,
                                           job_id, started, -1, output, detail, interval,
                                           status="cleanup_failed")
                    raise
                await asyncio.to_thread(self.repository.update_after_run,
                                       job_id, started, exit_code, output, error, interval)
                # Failure to confirm teardown keeps the claim closed rather
                # than admitting another copy while the old child may live.
                self.running.discard(job_id)

            await finish_owned(asyncio.create_task(finish(), name=f"loom:cron cleanup {job_id}"))
        if cancelled:
            raise asyncio.CancelledError

    async def scheduler_loop(self):
        while True:
            try:
                due = await asyncio.to_thread(self.repository.due_jobs, self.repository.now())
                for job in due:
                    self.tasks.spawn(self.run_job(job), f"cron job {job['id']}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[CRON] Scheduler error: {exc}")
            await asyncio.sleep(5)
