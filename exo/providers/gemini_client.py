"""Antigravity (agy) ACP subprocess wrapper.

Runs `agy acp --stdio --dangerously-skip-permissions` over JSON-RPC 2.0 on
stdin/stdout, pairing ACP streaming and per-session `mcpServers` with Loom's
`PreToolUse` hook permission boundary.
"""

from exo.paths import ROOT


import asyncio
import base64
from collections import deque
import json
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from exo.workspace.loom_agent_prompt import prepend_loom_agent_context

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from cc_permission_hook import (  # noqa: E402
    agy_async_tool_reason,
    clean_arg_val,
    normalize_tool_args,
    normalize_tool_name,
    role_lockdown_reason,
    unwrap_call_mcp_tool,
)
from exo.permissions.acp_permissions import remember_tool_call, update_remembered_tool_call

NATIVE_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
# Antigravity (agy) enforces a 24 MiB (25,165,824 byte) per-request inline media limit.
AGY_INLINE_MEDIA_LIMIT_BYTES = 24 * 1024 * 1024
# Leave headroom for base64 expansion (~4/3) and ACP JSON framing when budgeting from raw files.
AGY_INLINE_IMAGE_BUDGET_BYTES = 20 * 1024 * 1024


def is_inline_media_budget_error(error: Any) -> bool:
    """Return True when AGY failed due to its per-request inline media limit."""
    text = str(error or "").casefold()
    return any(
        marker in text
        for marker in (
            "request inline media budget exceeded",
            "mediaresolve: request inline media budget exceeded",
            "request media exceeds limit",
        )
    )


def split_inline_image_budget(
    image_paths: list[str | Path],
    *,
    max_b64_bytes: int | None = None,
) -> tuple[list[str], list[str]]:
    """Partition native AGY images into inline-admissible paths and describe_image fallbacks."""
    limit = AGY_INLINE_IMAGE_BUDGET_BYTES if max_b64_bytes is None else max_b64_bytes
    included: list[str] = []
    overflow: list[str] = []
    used = 0
    for raw_path in image_paths or []:
        path = Path(raw_path)
        try:
            size = path.stat().st_size
        except OSError:
            overflow.append(str(raw_path))
            continue
        b64_len = ((size + 2) // 3) * 4
        if used + b64_len <= limit:
            included.append(str(raw_path))
            used += b64_len
        else:
            overflow.append(str(raw_path))
    return included, overflow

log = logging.getLogger(__name__)

# Use the standard Loom blocking hook
_HOOK_SCRIPT = str(ROOT / "cc_permission_hook.py")

# Queues are keyed by the exact conversation/run scope.  The old conversation
# only key made a second Antigravity turn overwrite the first turn's tool
# notifications, which then looked like stream hijacking in the browser.
_active_queues: dict[str | int, asyncio.Queue] = {}
_hook_activity_ts: dict[str | int, float] = {}


def _scope_key(conv_id: int | str | None, permission_scope: str | None = None) -> str | int:
    try:
        cid = int(conv_id or 0)
    except (TypeError, ValueError):
        cid = 0
    scope = str(permission_scope or "").strip()
    return f"{cid}:{scope}" if scope else cid


def active_queue(conv_id: int, permission_scope: str | None = None):
    """Return the queue for one exact run, with a legacy single-run fallback."""
    scope = str(permission_scope or "").strip()
    if scope:
        return _active_queues.get(f"{int(conv_id)}:{scope}")
    return _active_queues.get(int(conv_id))


def record_hook_activity(conv_id: int | str | None, permission_scope: str | None = None) -> None:
    """Record live PreToolUse/PostToolUse hook progress for an active agy run."""
    key = _scope_key(conv_id, permission_scope)
    now = time.time()
    if key in _active_queues:
        _hook_activity_ts[key] = now
    try:
        cid = int(conv_id or 0)
    except (TypeError, ValueError):
        cid = 0
    if isinstance(key, str) and _active_queues.get(cid) is _active_queues.get(key) and key in _active_queues:
        _hook_activity_ts[cid] = now
    elif not permission_scope and cid in _active_queues:
        _hook_activity_ts[cid] = now


def _last_hook_activity_ts(queue_key: str | int, conv_id: int, queue_scope: str) -> float:
    ts = _hook_activity_ts.get(queue_key, 0.0)
    if not queue_scope:
        ts = max(ts, _hook_activity_ts.get(int(conv_id), 0.0))
    return ts


def _is_gemini_permission_pending(conv_id: int, permission_scope: str = "") -> bool:
    """Return True while Loom has an active hooked permission wait for this run."""
    try:
        from exo.permissions import cc_hook
        return cc_hook.has_active_permission(conv_id, permission_scope)
    except Exception:
        return False


def _agy_home() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("USERPROFILE", Path.home())) / ".gemini" / "antigravity-cli"
    return Path.home() / ".gemini" / "antigravity-cli"


_RE_RESETS_IN = re.compile(r"Resets in ([0-9hms]+)")


def _parse_agy_log_filename_ts(filename: str) -> float | None:
    import time as _time
    import re
    m = re.match(r"(?:cli|acp-server)-(\d{8})_(\d{6})(?:-\d+)?\.log", filename)
    if not m:
        return None
    date_str, time_str = m.groups()
    try:
        dt_str = f"{date_str} {time_str}"
        struct_time = _time.strptime(dt_str, "%Y%m%d %H%M%S")
        return _time.mktime(struct_time)
    except Exception:
        return None


# A model response line in agy's cli log. Its presence after a denial proves
# the account is still generating, so that denial was not fatal to the turn.
_AGY_MODEL_RESPONSE_MARKER = "streamGenerateContent"
_AGY_RESPONSE_ID_MARKER = "ResponseID:"
# agy logs some PERMISSION_DENIED results as warnings it handles itself, e.g.
# "AICode FetchConfig failed, falling back to CCPA ListExperiments: ... 403".
_AGY_SELF_HANDLED_MARKERS = ("falling back",)


def _agy_log_has_fatal_permission_denial(text: str) -> bool:
    """Return True only for a PERMISSION_DENIED that agy did not recover from.

    A denial is ignored when agy reports handling it on the same line (its
    "falling back" warnings), or when a later model response shows the run
    kept generating after it. Matching the bare substring killed live turns
    whenever an auxiliary config call lacked a token scope.
    """
    if "PERMISSION_DENIED" not in text:
        return False
    pending_denial = False
    for line in text.splitlines():
        if "PERMISSION_DENIED" in line:
            if any(marker in line for marker in _AGY_SELF_HANDLED_MARKERS):
                continue
            pending_denial = True
        elif (pending_denial
                and _AGY_MODEL_RESPONSE_MARKER in line
                and _AGY_RESPONSE_ID_MARKER in line):
            pending_denial = False
    return pending_denial


_AGY_AUX_RPC_MARKERS = (
    "v1internal:writeTrajectoryAcls",
    "v1internal:loadCodeAssist",
    "v1internal:fetchAvailableModels",
    "v1internal:fetchUserInfo",
    "v1internal:fetchConfig",
)
_AGY_QUOTA_MARKERS = (
    "RESOURCE_EXHAUSTED",
    "Individual quota reached",
    "Third-party quota reached",
    "usage limit reached",
)
_RE_AGY_EXECUTOR_ERROR_LOG = re.compile(r"\b(agent executor error:\s*.+)$")
_RE_AGY_EXECUTOR_ERROR_CHUNK = re.compile(r"^\s*\u26a0\s*(agent executor error:\s*[^\r\n]+)\s*$")


def _agy_log_unrecovered_quota_error(text: str) -> str | None:
    """Return a quota error only if not a benign aux RPC warning or recovered before generation."""
    if not any(marker in text for marker in _AGY_QUOTA_MARKERS):
        return None
    pending_line: str | None = None
    in_aux_error_block = False
    for line in text.splitlines():
        if _RE_AGY_GLOG_HEADER.match(line):
            in_aux_error_block = (
                "Failed to make code assist backend request" in line
                and any(marker in line for marker in _AGY_AUX_RPC_MARKERS)
            )
        if in_aux_error_block and "agent executor error:" not in line:
            continue
        if any(marker in line for marker in _AGY_QUOTA_MARKERS):
            pending_line = line
        elif (
            pending_line is not None
            and _AGY_MODEL_RESPONSE_MARKER in line
            and _AGY_RESPONSE_ID_MARKER in line
        ):
            pending_line = None
    if pending_line is None:
        return None
    m = _RE_RESETS_IN.search(pending_line)
    resets = f" — resets in {m.group(1)}" if m else ""
    return f"Antigravity quota reached (429){resets}"


def _agy_log_unrecovered_executor_error(text: str) -> str | None:
    """Return the latest unrecovered `agent executor error:` from an agy log."""
    if "agent executor error:" not in text:
        return None
    pending_err: str | None = None
    for line in text.splitlines():
        m = _RE_AGY_EXECUTOR_ERROR_LOG.search(line)
        if m:
            pending_err = m.group(1).strip()
        elif (
            pending_err is not None
            and _AGY_MODEL_RESPONSE_MARKER in line
            and _AGY_RESPONSE_ID_MARKER in line
        ):
            pending_err = None
    return pending_err


def _scan_agy_log_for_error(since_ts: float, pid: int | None = None) -> str | None:
    """Read a diagnostic from this launch's log."""
    latest = _agy_run_log(since_ts, pid)
    if latest is None:
        return None
    try:
        text = latest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    if not _agy_log_owned_by(text, pid, require_pid=True):
        return None
    quota_err = _agy_log_unrecovered_quota_error(text)
    if quota_err:
        return quota_err
    if "You are not logged into Antigravity" in text:
        success_indicators = [
            "silent auth succeeded",
            "authenticated successfully",
            "Auth succeeded",
        ]
        if not any(indicator in text for indicator in success_indicators):
            return "Antigravity is not logged in — run `agy` interactively to sign in"
    if _agy_log_has_fatal_permission_denial(text):
        return "Antigravity permission denied — check account access"

    # Planner-loop graceful shutdown: agy's planner repeatedly emits
    # "PlannerResponse without ModifiedResponse encountered" when it can't
    # produce a modified response (a planner iteration that doesn't advance
    # the turn), then tears down its own stream ("Stopping conversation
    # stream" + "Language server shutting down") without ever exiting the OS
    # process. Death log had 106 of these; healthy sessions had 0-8. Require
    # >=10 stall lines AND both cascade lines so a session that emits a few
    # benign stall lines and recovers (no cascade) is not flagged.
    if ("Language server shutting down" in text
            and "Stopping conversation stream" in text):
        stall_count = text.count("PlannerResponse without ModifiedResponse encountered")
        if stall_count >= 10:
            return (f"Antigravity planner loop stalled — {stall_count} "
                    "PlannerResponse-without-ModifiedResponse iterations; "
                    "agy tore down the conversation stream without producing a final result")

    exec_err = _agy_log_unrecovered_executor_error(text)
    if exec_err:
        return exec_err
    return None


# Liveness watchdog tuning. agy only writes a log line when a model call
# returns or a tool hook runs, so a quiet log alone does NOT mean agy is dead:
# a long thinking/final-answer generation is silent on both the log and
# stream-json stdout. Only a quiet log whose tail shows agy's own teardown
# (the planner-loop zombie: stream stopped, OS process never exits) is treated
# as dead quickly; any other silence gets the much longer hard ceiling.
_AGY_HEARTBEAT_POLLS = 30          # empty ~1.5s stdout polls between checks
_AGY_LOG_FRESH_S = 45.0            # log touched this recently => working
_AGY_ZOMBIE_QUIET_S = 60.0         # quiet after teardown markers => zombie
_AGY_QUIET_CEILING_S = 20 * 60.0   # quiet without teardown => hung model call
_AGY_SHUTDOWN_MARKERS = (
    "Stopping conversation stream",
    "Language server shutting down",
    "CLI store manager shutting down",
)
# Periodic daemon timers in agy's cli log keep firing even after the
# conversation stream wedges; ignore them when measuring turn inactivity.
_AGY_BACKGROUND_LOG_MARKERS = (
    "v1internal:fetchAvailableModels",
    "v1internal:loadCodeAssist",
    "v1internal:fetchUserInfo",
    "browser.go:",
    "code_assist_client.go:",
    "cache.go:",
    "errorreport.go:",
    "file_watcher.go:",
    "rpcs_plugin_auth.go:",
)
_RE_AGY_GLOG_HEADER = re.compile(
    r"^[IWEF](\d{2})(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\s+"
)
_RE_AGY_LOG_PID = re.compile(r"(?:Starting language server process with pid|Starting ACP server \(pid)\s+(\d+)\b")
_AGY_LOG_CHUNK_BYTES = 64 * 1024
_AGY_LOG_TAIL_BYTES = 64 * 1024
_AGY_WRITE_TIMEOUT_S = 30.0


def _parse_agy_glog_ts(line: str, launch_ts: float, now: float) -> float | None:
    """Parse a glog prefix (`[IWEF]MMDD HH:MM:SS`) when it belongs to this run."""
    m = _RE_AGY_GLOG_HEADER.match(line)
    if not m:
        return None
    month, day, hour, minute, second = (int(v) for v in m.groups())
    launch_year = time.localtime(launch_ts).tm_year
    candidates = []
    for year in (launch_year, launch_year + 1, launch_year - 1):
        try:
            cand = time.mktime((year, month, day, hour, minute, second, 0, 0, -1))
        except (OverflowError, ValueError):
            continue
        tm = time.localtime(cand)
        if (tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec) != (
            year, month, day, hour, minute, second
        ):
            continue
        candidates.append(cand)
    if not candidates:
        return None
    ts = min(candidates, key=lambda c: abs(c - launch_ts))
    if launch_ts - 120.0 <= ts <= now + 120.0:
        return ts
    return None


def _agy_is_background_record(record_text: str) -> bool:
    if any(marker in record_text for marker in _AGY_SHUTDOWN_MARKERS):
        return False
    return any(marker in record_text for marker in _AGY_BACKGROUND_LOG_MARKERS)


def _agy_last_active_log_ts(tail: str, launch_ts: float, now: float) -> float | None:
    """Return timestamp of the latest non-background glog record near `launch_ts`."""
    current_ts: float | None = None
    current_lines: list[str] = []
    last_active_ts: float | None = None
    earliest_bg_ts: float | None = None

    def _flush():
        nonlocal last_active_ts, earliest_bg_ts
        if current_ts is None:
            return
        record_text = "\n".join(current_lines)
        if _agy_is_background_record(record_text):
            if earliest_bg_ts is None:
                earliest_bg_ts = current_ts
        else:
            last_active_ts = current_ts

    for line in tail.splitlines():
        ts = _parse_agy_glog_ts(line, launch_ts, now)
        if ts is not None:
            _flush()
            current_ts = ts
            current_lines = [line]
        elif current_ts is not None:
            current_lines.append(line)
    _flush()
    return last_active_ts if last_active_ts is not None else earliest_bg_ts


def _agy_log_file_pids(log_path: Path) -> set[str] | None:
    """Scan the full log in line-bounded chunks for declared agy process PIDs."""
    pids: set[str] = set()
    carry = b""
    try:
        with log_path.open("rb") as fh:
            while True:
                chunk = fh.read(_AGY_LOG_CHUNK_BYTES)
                if not chunk:
                    break
                data = carry + chunk
                nl = data.rfind(b"\n")
                if nl >= 0:
                    text = data[: nl + 1].decode("utf-8", errors="replace")
                    carry = data[nl + 1 :]
                elif len(data) < _AGY_LOG_CHUNK_BYTES * 2:
                    carry = data
                    continue
                else:
                    text = data.decode("utf-8", errors="replace")
                    carry = b""
                pids.update(_RE_AGY_LOG_PID.findall(text))
        if carry:
            pids.update(_RE_AGY_LOG_PID.findall(carry.decode("utf-8", errors="replace")))
    except OSError:
        return None
    return pids


def _agy_run_log(launch_ts: float, pid: int | None = None) -> Path | None:
    """Return the agy cli log belonging to the run launched at `launch_ts`.

    When `pid` is known, require a unique log whose declared language-server
    PIDs equal `{str(pid)}` so stale or unlabelled sibling logs cannot bind.
    Only tests/callers with `pid=None` fall back to timestamp matching.
    """
    log_dir = _agy_home() / "log"
    if not log_dir.exists():
        return None
    try:
        candidates = []
        for pattern in ("cli-*.log", "acp-server-*.log"):
            for p in log_dir.glob(pattern):
                filename_ts = _parse_agy_log_filename_ts(p.name)
                if filename_ts is not None and abs(filename_ts - launch_ts) <= 30.0:
                    candidates.append((filename_ts, p))
    except OSError:
        return None
    if not candidates:
        return None
    if pid is not None:
        pid_str = str(pid)
        pid_matches = [
            path for _ts, path in candidates if _agy_log_file_pids(path) == {pid_str}
        ]
        return pid_matches[0] if len(pid_matches) == 1 else None
    if len(candidates) == 1:
        return candidates[0][1]
    exact = [path for ts, path in candidates if ts == int(launch_ts)]
    return exact[0] if len(exact) == 1 else None


def _agy_log_owned_by(text: str, pid: int | None, *, require_pid: bool = False) -> bool:
    """Verify `text` declares only `pid` (and strictly `{pid}` when `require_pid`)."""
    if pid is None:
        return True
    pids = set(_RE_AGY_LOG_PID.findall(text))
    return pids == {str(pid)} if require_pid else (not pids) or pids == {str(pid)}


def _agy_log_state(launch_ts: float, pid: int | None = None) -> dict:
    """Describe the run's agy log: freshness, seconds quiet, teardown seen.

    `quiet_s` is None when no log exists yet. `shutdown` is True when the log
    tail contains agy's own stream-teardown lines. Periodic background auth and
    model-refresh log entries do not reset `quiet_s`.
    """
    import time as _time

    state = {"fresh": False, "quiet_s": None, "shutdown": False}
    log_path = _agy_run_log(launch_ts, pid)
    if log_path is None:
        return state
    try:
        stat = log_path.stat()
        now = _time.time()
        quiet_s = max(0.0, now - stat.st_mtime)
        with log_path.open("rb") as fh:
            fh.seek(max(0, stat.st_size - _AGY_LOG_TAIL_BYTES))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return state
    if not _agy_log_owned_by(tail, pid):
        return state
    active_ts = _agy_last_active_log_ts(tail, launch_ts, now)
    if active_ts is not None:
        quiet_s = max(quiet_s, max(0.0, now - active_ts))
    state["quiet_s"] = quiet_s
    state["fresh"] = quiet_s < _AGY_LOG_FRESH_S
    state["shutdown"] = any(marker in tail for marker in _AGY_SHUTDOWN_MARKERS)
    return state


def _start_in_windows_job(proc):
    """Assign the suspended child before its first thread can create descendants."""
    import ctypes
    from ctypes import wintypes as wt

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
            ("flags", wt.DWORD), ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t), ("active_processes", wt.DWORD),
            ("affinity", ctypes.c_size_t), ("priority", wt.DWORD), ("scheduling", wt.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (wt.LPVOID, wt.LPCWSTR)
    kernel.CreateJobObjectW.restype = wt.HANDLE
    kernel.SetInformationJobObject.argtypes = (wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
    kernel.QueryInformationJobObject.argtypes = (wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD, wt.LPDWORD)
    kernel.QueryInformationJobObject.restype = wt.BOOL
    kernel.TerminateJobObject.argtypes = (wt.HANDLE, wt.UINT)
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    resume = ctypes.WinDLL("ntdll").NtResumeProcess
    resume.argtypes = (wt.HANDLE,)
    # asyncio's subprocess transport holds the original CreateProcess handle.
    handle = int(proc._transport.get_extra_info("subprocess")._handle)
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.AssignProcessToJobObject(job, handle):
            raise ctypes.WinError(ctypes.get_last_error())
        status = resume(handle)
        if status < 0:
            raise OSError(f"Cannot resume Antigravity (NTSTATUS {status:#x})")
    except BaseException:
        kernel.CloseHandle(job)
        raise

    job_lock = threading.Lock()
    job_closed = False

    def _query_job_pids() -> list[int] | None:
        with job_lock:
            if job_closed:
                return None
            capacity = 64
            for _ in range(3):
                class JobPidList(ctypes.Structure):
                    _fields_ = [
                        ("NumberOfAssignedProcesses", wt.DWORD),
                        ("NumberOfProcessIdsInList", wt.DWORD),
                        ("ProcessIdList", ctypes.c_size_t * capacity),
                    ]

                buf = JobPidList()
                ret_len = wt.DWORD(0)
                ok = kernel.QueryInformationJobObject(
                    job, 3, ctypes.byref(buf), ctypes.sizeof(buf), ctypes.byref(ret_len)
                )
                if ok:
                    count = min(int(buf.NumberOfProcessIdsInList), capacity)
                    return [int(buf.ProcessIdList[i]) for i in range(count)]
                err = ctypes.get_last_error()
                if err == 234 and int(buf.NumberOfAssignedProcesses) > capacity:
                    capacity = int(buf.NumberOfAssignedProcesses) + 16
                    continue
                return None
        return None

    def _close_job() -> None:
        nonlocal job_closed
        with job_lock:
            if job_closed:
                return
            job_closed = True
            try:
                kernel.TerminateJobObject(job, 1)
            finally:
                kernel.CloseHandle(job)

    proc._loom_close_job = _close_job
    proc._loom_job_pids = _query_job_pids
    proc._loom_job_tracked = True


async def _kill_process_tree(proc, wait_timeout: float = 5.0) -> None:
    """Kill proc and its descendants without blocking the event loop.

    proc.kill() alone leaves agy's language-server children running on
    Windows (and they keep the stdout/stderr pipes open), so kill the whole
    tree there. taskkill runs as an asyncio subprocess, never inline.
    """
    close_job = getattr(proc, "_loom_close_job", None)
    if close_job:
        proc._loom_close_job = None
        close_job()
    elif getattr(proc, "_loom_process_group", False):
        import signal
        proc._loom_process_group = False
        try:
            # While descendants hold the group its number cannot be recycled.
            # A live leader at a reaped leader's PID is a different process.
            if proc.returncode is not None:
                try:
                    os.getpgid(proc.pid)
                except ProcessLookupError:
                    pass
                else:
                    return
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif proc.returncode is None:
        pid = getattr(proc, "pid", None)
        if sys.platform == "win32" and isinstance(pid, int):
            killer = None
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/F", "/T", "/PID", str(pid),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    creationflags=0x08000000,
                )
                await asyncio.wait_for(killer.wait(), timeout=10.0)
            except Exception as e:
                log.warning(f"[AGY] taskkill /T failed for pid {pid}: {e}")
                if killer is not None and killer.returncode is None:
                    try:
                        killer.kill()
                    except ProcessLookupError:
                        pass

        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=wait_timeout)
    except asyncio.TimeoutError:
        log.warning("[AGY] process did not report exit after kill")


async def _stop_agy_process(proc, grace: float = 0.0) -> None:
    """Stop agy and its child tree after an optional grace period."""
    if grace > 0 and proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace)
        except asyncio.TimeoutError:
            pass
    await _kill_process_tree(proc)


def _mark_cancelled(proc) -> None:
    try:
        proc._loom_cancelled = True
    except Exception:
        pass


def _is_cancelled(proc) -> bool:
    return bool(getattr(proc, "_loom_cancelled", False))


async def _finish_reader(task, proc, timeout: float = 5.0) -> None:
    """Let a pipe reader drain, or cancel it at once when the run was cancelled.

    A surviving grandchild can hold the pipe open forever; a cancelled run
    must not wait on it.
    """
    if task.done():
        return
    if not _is_cancelled(proc):
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            return
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            return
    task.cancel()
    try:
        await task
    except BaseException as e:
        if isinstance(e, asyncio.CancelledError) and not task.cancelled():
            raise


def _find_agy_exe() -> str:
    """Find the agy executable on PATH or in known install locations."""
    agy_name = "agy.exe" if sys.platform == "win32" else "agy"
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        known = os.path.join(local_app_data, "agy", "bin", "agy.exe")
        if os.path.exists(known):
            return known
    return agy_name


def _agy_effort_for_model(model: str, effort: str) -> str:
    """Use effort encoded by an agy selector; otherwise use Loom's control."""
    raw = (model or "").removeprefix("gemini:").strip().lower()
    explicit = re.search(r"(?:-|\()(?P<effort>low|medium|high|xhigh)\)?$", raw)
    if explicit:
        return explicit.group("effort")
    return effort if effort in {"low", "medium", "high", "xhigh"} else "high"


def _loom_model_to_agy(model: str, effort: str) -> str:
    """Map a Loom selector without overriding model identity encoded in it."""
    raw = (model or "").strip()
    if raw.lower().startswith("gemini:"):
        raw = raw[7:].strip()
    ml = raw.lower()

    # Discovered values are exact agy selectors, including their effort tier.
    if re.fullmatch(r"(?:claude|gpt)-[a-z0-9.-]+", raw) and raw not in {
        "claude-sonnet", "claude-opus", "gpt-oss", "gpt-oss-120b",
    }:
        return raw
    if re.fullmatch(r"gemini-\d+(?:\.\d+)*-[a-z0-9-]+", ml):
        return raw

    legacy_gemini = re.search(r"gemini\s+(\d+(?:\.\d+)*)\s+([a-z0-9-]+)", ml)
    if legacy_gemini:
        encoded_effort = _agy_effort_for_model(raw, effort)
        return f"gemini-{legacy_gemini.group(1)}-{legacy_gemini.group(2)}-{encoded_effort}"
    if "sonnet" in ml:
        if "4-6" in ml or "4.6" in ml or ml in {"claude-sonnet", "sonnet"}:
            return "claude-sonnet-4-6"
        return raw
    if "opus" in ml:
        if "4-6" in ml or "4.6" in ml or ml in {"claude-opus", "opus"}:
            return "claude-opus-4-6-thinking"
        return raw
    if "gpt-oss" in ml:
        if "120b" in ml or ml in {"gpt-oss", "gpt-oss-120b"}:
            return "gpt-oss-120b-medium"
        return raw
    return raw


EXOGOO_LABEL_PREFIX = "ExoGoo · "


def is_exogoo_selector(value) -> bool:
    """Claude and GPT models Antigravity serves from its separate ExoGoo pool.

    Same rule as the quota meter in static/app.js (`gemini:(claude|gpt)`).
    """
    return re.match(r"gemini:(claude|gpt)", str(value or "").strip(), re.IGNORECASE) is not None


def agy_models_cache_path() -> Path:
    """Loom-owned discovery cache, separate from the Gemini CLI's cache."""
    from exo.core.exo_state import state_path
    return state_path("model-discovery", "agy.json")


def _agy_model_rows(items) -> list[dict]:
    """Validate discovery/cache rows and keep labels stable across reloads."""
    models = []
    seen = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        slug, label = item.get("slug"), item.get("display_name")
        if not isinstance(slug, str) or not isinstance(label, str):
            continue
        slug, label = slug.strip(), label.strip()
        if not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)+", slug) or not label or slug in seen:
            continue
        seen.add(slug)
        models.append({"value": f"gemini:{slug}", "label": label})
    return models


def discover_agy_models() -> list[dict]:
    """Query `agy models` CLI and return available models as dropdown items."""
    agy_exe = _find_agy_exe()
    try:
        import subprocess
        res = subprocess.run(
            [agy_exe, "models"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        if res.returncode != 0 or not res.stdout:
            return []

        cache_items = []
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            if "\t" in line:
                slug, display_name = line.split("\t", 1)
            else:
                m = re.match(r"^([a-z0-9.-]+)\s+\((.+)\)$", line) or re.match(r"^([a-z0-9.-]+)\s+(.+)$", line)
                if m:
                    slug, display_name = m.group(1), m.group(2)
                else:
                    continue
            slug = slug.strip()
            display_name = display_name.strip()
            cache_items.append({
                "slug": slug,
                "display_name": display_name,
            })

        models = _agy_model_rows(cache_items)
        if models:
            try:
                import tempfile
                cache_path = agy_models_cache_path()
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_items = [{"slug": row["value"][7:], "display_name": row["label"]} for row in models]
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_path.parent,
                                                     suffix=".tmp", delete=False) as output:
                        temporary = Path(output.name)
                        json.dump({"models": cache_items}, output, indent=2)
                    temporary.replace(cache_path)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            except Exception as ce:
                log.debug(f"[AGY] Failed to write models_cache.json: {ce}")

        return models
    except Exception as e:
        log.warning(f"[AGY] Failed to discover models via agy CLI: {e}")
        return []


def _agy_model_provider(model: str) -> str:
    value = str(model or "").strip().lower()
    if value.startswith("gemini"):
        return "google"
    if value.startswith("claude"):
        return "anthropic"
    if value.startswith(("gpt", "o3", "o4")):
        return "openai"
    return "antigravity"


def _agy_model_attestation(
    requested_model: str,
    launch_model: str,
    effective_model: str | None,
    *,
    source: str,
    session_id: str = "",
) -> dict:
    effective = str(effective_model or "").strip()
    if effective and effective.casefold() == str(launch_model or "").strip().casefold():
        status = "verified"
    elif effective:
        status = "mismatch"
    elif launch_model:
        status = "configured"
    else:
        status = "unverified"
    return {
        "status": status,
        "harness": "Antigravity (agy)",
        "requested_model": str(requested_model or "").strip(),
        "launch_model": str(launch_model or "").strip() or None,
        "effective_model": effective or None,
        "model_provider": _agy_model_provider(effective or launch_model),
        "source": source,
        "verification_level": "harness" if effective else "launch_configuration",
        "session_id": session_id or None,
        "fallback_allowed": False,
    }


def _set_agy_model(agy_model_id: str):
    """Update agy's settings.json with the desired model."""
    if sys.platform == "win32":
        home = Path(os.environ.get("USERPROFILE", Path.home()))
    else:
        home = Path.home()
    settings_path = home / ".gemini" / "antigravity-cli" / "settings.json"
    if settings_path.exists():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            settings["model"] = agy_model_id
            settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
            log.info(f"[AGY] Model updated in settings.json: {agy_model_id}")
        except Exception as e:
            log.error(f"[AGY] Failed to write model to settings.json: {e}")


def _agy_hook_command(event: str) -> str:
    if event not in {"PreToolUse", "PostToolUse"}:
        raise ValueError("Unsupported Loom hook event")
    if sys.platform == "win32":
        import base64
        # agy's Go cmd /c launcher escapes embedded quotes as literal \".
        # Keep its command line quote-free; encode only our fixed hook entry
        # point (never model input). The JSON request still travels on stdin.
        quote = lambda value: "'" + value.replace("'", "''") + "'"
        script = f"& {quote(sys.executable)} {quote(_HOOK_SCRIPT)} --event {event}; exit $LASTEXITCODE"
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded}"
    return f'"{sys.executable}" "{_HOOK_SCRIPT}" --event {event}'


def agy_mcp_entry(cfg: dict) -> dict:
    """Translate a registry MCP entry into Antigravity's native schema."""
    if "url" in cfg:
        return {"serverUrl": cfg["url"]}
    return {"command": cfg["command"], "args": list(cfg.get("args") or []),
            "env": dict(cfg.get("env") or {})}


_LOOM_MANAGED_MCP_NAMES = frozenset({
    "loom-agent-control",
    "loom-image-tools",
    "loom-state-cards",
    "loom-workspace",
    "loom-nrol-operator",
    "web-tools",
    "search-space",
})


def _is_loom_managed_mcp_entry(name: str, entry: Any) -> bool:
    if name in _LOOM_MANAGED_MCP_NAMES or name.startswith("loom-"):
        return True
    if not isinstance(entry, dict):
        return False
    cmd = str(entry.get("command") or "")
    args_text = " ".join(str(a) for a in (entry.get("args") or []))
    env_keys = set((entry.get("env") or {}).keys()) if isinstance(entry.get("env"), dict) else set()
    markers = ("exo/mcp/", "exo\\mcp\\", "mcp_servers/", "mcp_servers\\", str(ROOT))
    if any(m in cmd or m in args_text for m in markers):
        return True
    if env_keys & {"LOOM_API_URL", "LOOM_CONV_ID", "LOOM_BACKSTAGE_PARENT_ID", "LOOM_HISTORY_TOKEN"}:
        return True
    return False


def _strip_loom_disk_mcp(config_path: Path, *, fail_on_unapproved: bool = False) -> None:
    """Remove only Loom-managed entries from a disk .agents/mcp_config.json."""
    if not config_path.is_file():
        return
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"Invalid Antigravity mcp_config.json at {config_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Antigravity mcp_config.json must be an object; refusing to overwrite it")
    servers = data.get("mcpServers")
    if servers is None:
        return
    if not isinstance(servers, dict):
        raise ValueError("Antigravity mcp_config.json mcpServers must be an object; refusing to overwrite it")

    registered_names: set[str] = set()
    if servers:
        try:
            from exo.extensions.managed_extensions import ExtensionRegistry
            reg = ExtensionRegistry()
            for eid in reg._refs():
                try:
                    manifest = reg.manifest(eid)
                    mcp_name = (manifest.mcp or {}).get("name") if isinstance(manifest.mcp, dict) else None
                    if isinstance(mcp_name, str) and mcp_name:
                        registered_names.add(mcp_name)
                except Exception:
                    pass
        except Exception:
            pass

    kept = {}
    removed = False
    for name, entry in servers.items():
        sname = str(name)
        if sname in registered_names or _is_loom_managed_mcp_entry(sname, entry):
            removed = True
        else:
            kept[name] = entry
    if fail_on_unapproved and kept:
        raise ValueError(
            f"Operator workspace {config_path} contains unapproved disk MCP entries: "
            + ", ".join(sorted(map(str, kept)))
        )
    if removed:
        data["mcpServers"] = kept
        config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _configure_permission_hook(
    cwd: str,
    backstage_parent_id: int | None = None,
    server_port: int = 8000,
    *,
    conv_id: int = 0,
    agent_run_id: str | None = None,
    parent_run_id: str | None = None,
    client_instance_id: str | None = None,
    history_token: str | None = None,
    preparation: bool = False,
    nrol_operator: bool = False,
    include_post_hook: bool = True,
    write_mcp_config: bool = True,
):
    """Configure hooks.json + trust entry so Antigravity CLI calls our permission hook."""
    agents_dir = Path(cwd) / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)

    python_exe = sys.executable
    hook_path = _HOOK_SCRIPT
    _certs_dir = ROOT / "certs"
    protocol = "https" if (_certs_dir / "cert.pem").exists() and (_certs_dir / "key.pem").exists() else "http"
    pre_hook_command = _agy_hook_command("PreToolUse")
    post_hook_command = _agy_hook_command("PostToolUse")

    # PreToolUse: 24 hours — longer than Loom server-side _PERM_TOTAL_DEADLINE
    # so the server can send its deny/allow before the hook times out.
    # User can disconnect, come back, reattach the WS, and approve the hook.
    hooks_def = {
        "PreToolUse": [{
            "matcher": "*",
            "hooks": [{
                "type": "command",
                "command": pre_hook_command,
                "timeout": 86400,
            }]
        }],
    }
    if include_post_hook:
        hooks_def["PostToolUse"] = [{
            "matcher": "*",
            "hooks": [{
                "type": "command",
                "command": post_hook_command,
                "timeout": 90,
            }]
        }]

    # Preparation runs in its own isolated directory and must never walk parents
    # to touch an enclosing repo or home dotfiles repository.
    targets = {Path(cwd)} if preparation else {Path(cwd), _agy_workspace_root(Path(cwd))}

    # Named hooks + event arrays are the current agy schema. Merge only our
    # entry; never replace unrelated project hooks with Loom's configuration.
    for target in targets:
        hooks_path = target / ".agents" / "hooks.json"
        existing = json.loads(hooks_path.read_text(encoding="utf-8")) if hooks_path.exists() else {}
        if not isinstance(existing, dict):
            raise ValueError("Antigravity hooks.json must be an object; refusing to overwrite it")
        for event, command, old_timeout in (("PreToolUse", pre_hook_command, 86400000),
                                             ("PostToolUse", post_hook_command, 90000)):
            # Migrate only the exact obsolete entry Loom itself wrote.
            legacy_command = f'"{python_exe}" "{hook_path}" --event {event}'
            for old_command in (legacy_command, "& " + legacy_command):
                if existing.get(event) == {"matcher": "*", "hooks": [
                        {"type": "command", "command": old_command, "timeout": old_timeout}]}:
                    del existing[event]
        existing["loom-permissions"] = hooks_def
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        _sweep_stale_prompt_files(target / ".agents")
        log.info(f"[AGY] Hooks configured: {hooks_path}")

    if not write_mcp_config:
        # Remove stale Loom-managed disk entries without clobbering user-owned MCPs.
        for target in targets:
            config_path = target / ".agents" / "mcp_config.json"
            if preparation:
                config_path.parent.mkdir(parents=True, exist_ok=True)
                config_path.write_text(json.dumps({"mcpServers": {}}, indent=2), encoding="utf-8")
            else:
                _strip_loom_disk_mcp(config_path, fail_on_unapproved=bool(nrol_operator))
    else:
        if preparation:
            # Tool-free preparation must not expose Loom control, image, or
            # extension MCP tools even though its workspace runs inside .agents/.
            mcp_payload = {"mcpServers": {}}
            for target in targets:
                config_path = target / ".agents" / "mcp_config.json"
                config_path.parent.mkdir(parents=True, exist_ok=True)
                config_path.write_text(json.dumps(mcp_payload, indent=2), encoding="utf-8")
                log.info(f"[AGY] Preparation MCP isolation configured: {config_path}")
        elif backstage_parent_id:
            mcp_config = {
                "mcpServers": {
                    "loom-state-cards": {
                        "command": python_exe,
                        "args": [str(ROOT / 'exo/mcp/mcp_state_cards.py')],
                        "env": {
                            "LOOM_API_URL": f"{protocol}://127.0.0.1:{server_port}",
                            "LOOM_BACKSTAGE_PARENT_ID": str(backstage_parent_id)
                        }
                    }
                }
            }
            mcp_path = agents_dir / "mcp_config.json"
            mcp_path.write_text(json.dumps(mcp_config, indent=2), encoding="utf-8")
            log.info(f"[AGY] MCP server configured: {mcp_path}")
        else:
            # Neutral agy launch (no backstage, no operator). agy reads MCP config
            # from .agents/ at the git-root workspace it discovers — deleting that
            # file breaks agy's project discovery (falls back to default-cli-project
            # with no MCP tools). Keep the directory discoverable and configure
            # ordinary control tools plus explicitly attached extension endpoints.
            from exo.providers.codex_client import _agent_control_mcp_config
            control = _agent_control_mcp_config(
                conv_id,
                server_port,
                agent_run_id=agent_run_id,
                parent_run_id=parent_run_id,
                client_instance_id=client_instance_id,
                workspace_root=cwd,
                history_token=history_token,
            )
            mcp_payload = {"mcpServers": {"loom-agent-control": control}} if control else {"mcpServers": {}}
            # agy print mode is text-only, so native image blocks are not an
            # option. Give it a deliberate local-vision tool and exact paths.
            mcp_payload["mcpServers"]["loom-image-tools"] = {
                "command": python_exe,
                "args": [str(ROOT / "exo/mcp/mcp_image_tools.py")],
                "env": {
                    "LOOM_API_URL": f"{protocol}://127.0.0.1:{server_port}",
                    "LOOM_PORT": str(server_port),
                    "LOOM_CONV_ID": str(conv_id),
                    "LOOM_WORKSPACE_ROOT": str(cwd),
                },
            }
            from exo.extensions.managed_extensions import ExtensionRegistry
            mcp_payload["mcpServers"].update({
                name: agy_mcp_entry(cfg)
                for name, cfg in ExtensionRegistry().mcp_servers(
                    scope="ordinary", conv_id=conv_id, loom_port=server_port, workspace_root=cwd,
                ).items()
            })
            for target in targets:
                config_path = target / ".agents" / "mcp_config.json"
                config_path.parent.mkdir(parents=True, exist_ok=True)
                config_path.write_text(json.dumps(mcp_payload, indent=2), encoding="utf-8")
                log.info(f"[AGY] Configured MCP surface: {config_path}")

    for target in targets:
        _ensure_hook_trusted(str(target), pre_hook_command)
        if include_post_hook:
            _ensure_hook_trusted(str(target), post_hook_command)


_TRUSTED_HOOKS_LOCK = threading.Lock()


def _ensure_hook_trusted(cwd: str, hook_command: str):
    """Add our hook command to agy's trusted_hooks.json for this project path."""
    if sys.platform == "win32":
        home = Path(os.environ.get("USERPROFILE", Path.home()))
    else:
        home = Path.home()
    trusted_path = home / ".gemini" / "trusted_hooks.json"
    trust_key = f":{hook_command}"
    norm_cwd = str(Path(cwd).resolve())

    with _TRUSTED_HOOKS_LOCK:
        trusted = {}
        if trusted_path.exists():
            try:
                loaded = json.loads(trusted_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    trusted = loaded
            except Exception:
                trusted = {}

        project_hooks = list(trusted.get(norm_cwd, []) or [])
        if trust_key not in project_hooks:
            project_hooks.append(trust_key)
            trusted[norm_cwd] = project_hooks
            trusted_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = trusted_path.with_name(
                f".{trusted_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            try:
                tmp_file.write_text(json.dumps(trusted, indent=2), encoding="utf-8")
                os.replace(tmp_file, trusted_path)
            finally:
                tmp_file.unlink(missing_ok=True)
            log.info(f"[AGY] Hook trusted for {norm_cwd}")


_STALE_PROMPT_SECONDS = 24 * 60 * 60

# One lock per agy workspace root. agy reads .agents/hooks.json and
# mcp_config.json at startup, and those files carry the launching run's
# identity; two runs in one workspace must not rewrite them in between.
_AGY_CONFIG_LOCKS: dict[str, asyncio.Lock] = {}
# Upper bound on how long a launch holds the lock waiting for agy's first
# output (by then it has loaded its config).
_AGY_CONFIG_SETTLE_SECONDS = 30.0


async def _acquire_workspace_config_lock(cwd: str, *, preparation: bool = False) -> asyncio.Lock:
    anchor = Path(cwd).resolve() if preparation else _agy_workspace_root(Path(cwd)).resolve()
    key = os.path.normcase(str(anchor))
    lock = _AGY_CONFIG_LOCKS.setdefault(key, asyncio.Lock())
    await lock.acquire()
    return lock


async def _release_config_lock_when_loaded(lock: asyncio.Lock, first_output: asyncio.Event,
                                           proc) -> None:
    """Release once agy has produced output or exited, or after the settle cap."""
    waiters = [asyncio.create_task(first_output.wait()), asyncio.create_task(proc.wait())]
    try:
        await asyncio.wait(waiters, timeout=_AGY_CONFIG_SETTLE_SECONDS,
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
        lock.release()


def _sweep_stale_prompt_files(agents_dir: Path, now: float | None = None) -> None:
    """Delete prompt files left by killed or crashed launches.

    Only files older than a day go, so a long-running turn's file is never
    removed from under it.
    """
    cutoff = (time.time() if now is None else now) - _STALE_PROMPT_SECONDS
    for stale in agents_dir.glob("loom_prompt_*.md"):
        try:
            if stale.stat().st_mtime < cutoff:
                stale.unlink(missing_ok=True)
        except OSError:
            pass


def _agy_workspace_root(cwd: Path) -> Path:
    """Where agy actually anchors its workspace.

    agy walks up from cwd to find a project root marker (`.git` in practice)
    and uses that as the singular entry in `workspaceDirs`. Its `.agents/`
    and `GEMINI.md` discovery happens at that root, not at cwd. So when the
    operator workspace is a subdirectory of a larger git repo (the Loom repo,
    in our case), files dropped in `cwd/.agents/` are invisible — agy reads
    the repo-root `.agents/` instead. This walks the same path agy does so
    we can write where it will actually look.
    """
    current = cwd.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return current


def _get_agy_project_id(workspace: Path) -> str | None:
    """Read the workspace's project ID from agy's project cache.

    agy stores workspace→project mappings in
    `~/.gemini/antigravity-cli/cache/projects.json`. Without the correct
    project ID, new conversations fall into the default-cli-project which
    has no MCP servers configured.
    """
    sys_home = Path(os.environ.get("USERPROFILE", Path.home())) if sys.platform == "win32" else Path.home()
    cache_file = sys_home / ".gemini" / "antigravity-cli" / "cache" / "projects.json"
    if not cache_file.exists():
        return None
    try:
        projects = json.loads(cache_file.read_text(encoding="utf-8"))
        ws_key = str(workspace.resolve())
        return projects.get(ws_key)
    except (json.JSONDecodeError, OSError):
        return None


def _configure_operator(cwd: str, conv_id: int, server_port: int, *, write_mcp_config: bool = True):
    """Load approved extension instructions and the strict operator MCP surface.

    Antigravity's PreToolUse hook enforces the core operator write/shell
    lockdown through LOOM_OPERATOR_MODE; manifests cannot weaken that policy.
    """
    from exo.extensions.managed_extensions import ExtensionRegistry, write_operator_role
    from exo.providers.codex_client import _thread_mcp_servers

    workspace = Path(cwd)
    agy_root = _agy_workspace_root(workspace)
    if agy_root.resolve() != workspace.resolve():
        raise ValueError("Operator workspace must be outside another repository's root")
    registry = ExtensionRegistry()
    if not registry.operator_profiles("gemini"):
        raise ValueError("No approved Antigravity operator extension profile is registered")
    # Instruction files are optional. Empty text also clears a prior role.
    instructions = registry.operator_instructions("gemini")
    write_operator_role(workspace, "GEMINI.md", instructions)
    if write_mcp_config:
        mcp_servers = {name: agy_mcp_entry(cfg) for name, cfg in _thread_mcp_servers(
            conv_id, server_port, nrol_operator=True, workspace_root=cwd,
            operator_provider="gemini",
        ).items()}
        mcp_json = json.dumps({"mcpServers": mcp_servers}, indent=2)
        agents_dir = workspace / ".agents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        (agents_dir / "mcp_config.json").write_text(mcp_json, encoding="utf-8")
        log.info(f"[AGY] Operator MCP surface configured: {agents_dir / 'mcp_config.json'}")


_AGY_TURN_RULES = (
    '<loom_turn_rules provider="agy">\n'
    "Loom runs one Antigravity ACP subprocess per turn and stops its process tree when "
    "your turn completes (`end_turn`) so conversation branches stay isolated. Because the "
    "ACP process exits at turn end, there are no post-turn wakeups in this runtime: any "
    "running `run_command` background task (`task-*`), daemon, timer, or native subagent "
    "is killed immediately when you end your turn.\n"
    "- Set `WaitMsBeforeAsync=10000` on `run_command`.\n"
    "- When a `run_command` auto-backgrounds (`task-*`), NEVER take Option B "
    "(\"update the user ... and end the turn\") — ending the turn kills the command "
    "before it finishes. Always take Option A: continue other work or check "
    "`manage_task` (`Action=\"status\"`) until the task finishes before ending your turn.\n"
    "- For work that must outlive a turn or delegate across agents, use `loom-agent-control` "
    "(`spawn_agent`/`wait_agent`/`get_agent` or `swarm`/`mycelium`) or declare a workspace "
    "service in `exo-extension.json`. Antigravity's built-in `image-generator` subagent "
    "(`invoke_subagent(TypeName=\"image-generator\")`) is allowed for in-turn image generation.\n"
    "</loom_turn_rules>"
)


def _agy_acp_supports_system_prompt_append(init_res: dict | None) -> bool:
    """Return True when agy ACP initialize advertises _meta.antigravity.systemPrompt.append."""
    if not isinstance(init_res, dict):
        return False
    caps = init_res.get("agentCapabilities")
    if not isinstance(caps, dict):
        return False
    meta = caps.get("_meta")
    if not isinstance(meta, dict):
        return False
    agy = meta.get("antigravity")
    if not isinstance(agy, dict):
        return False
    sp = agy.get("systemPrompt")
    return isinstance(sp, dict) and sp.get("append") is True


def _agy_acp_session_meta(
    init_res: dict | None,
    *,
    preparation: bool = False,
    backstage_parent_id: int | None = None,
    nrol_operator: bool = False,
) -> dict | None:
    """Build session-level _meta.antigravity systemPrompt append for ordinary ACP turns."""
    if preparation or backstage_parent_id or nrol_operator:
        return None
    if not _agy_acp_supports_system_prompt_append(init_res):
        return None
    return {"antigravity": {"systemPrompt": {"append": _AGY_TURN_RULES}}}


def _prepare_agy_prompt(
    prompt: str,
    backstage_parent_id: int | None = None,
    nrol_operator: bool = False,
    is_first_turn: bool = True,
    preparation: bool = False,
) -> str:
    """Inject Loom contract on turn 1 and concise agy turn rules on every ordinary turn."""
    if preparation or backstage_parent_id or nrol_operator:
        return prompt
    if not is_first_turn:
        return f"{_AGY_TURN_RULES}\n\n{prompt}"
    wrapped = prepend_loom_agent_context(prompt, "agy")
    marker = "<user_task>\n"
    if marker in wrapped:
        return wrapped.replace(marker, f"{_AGY_TURN_RULES}\n\n{marker}", 1)
    return f"{_AGY_TURN_RULES}\n\n{wrapped}"


def _determine_block_name(etype: str, content: str) -> str:
    et = etype.upper()
    if "SYSTEM" in et:
        return "System Message"
    if "GENERIC" in et:
        if "background task" in content.lower():
            return "Background Task"
        return "System Message"
    return etype.replace("_", " ").title()


def _agy_stream_event_name(raw: dict) -> str:
    return str(raw.get("event") or raw.get("type") or raw.get("method") or "").lower()


def _agy_stream_payload(raw: dict) -> dict:
    event = _agy_stream_event_name(raw)
    payload = raw.get(event) if event else None
    if isinstance(payload, dict):
        return payload
    for key in ("result", "step_update", "step", "init", "payload", "data", "params"):
        payload = raw.get(key)
        if isinstance(payload, dict):
            return payload
    return raw


def _agy_text_from_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        parts = [_agy_text_from_value(v) for v in value]
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        for key in ("text", "content", "response", "message", "output", "result", "summary", "error"):
            text = _agy_text_from_value(value.get(key))
            if text:
                return text
        try:
            return json.dumps(value, ensure_ascii=False)
        except Exception:
            return str(value)
    return str(value)


def _agy_usage(payload: dict) -> dict | None:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None
    input_tokens = usage.get("input_tokens") or usage.get("inputTokens") or 0
    output_tokens = usage.get("output_tokens") or usage.get("outputTokens") or 0
    thinking_tokens = (
        usage.get("thinking_tokens")
        or usage.get("thinkingTokens")
        or usage.get("thoughtTokens")
        or 0
    )
    if not input_tokens and not output_tokens and not thinking_tokens:
        total = usage.get("total_tokens") or usage.get("totalTokens") or 0
        if not total:
            return None
    return {
        "type": "usage",
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
    }


def _agy_tool_event(payload: dict) -> tuple[str, str, dict, str] | None:
    tool = None
    for key in ("tool_info", "toolInfo", "tool", "tool_call", "toolCall"):
        value = payload.get(key)
        if isinstance(value, dict):
            tool = value
            break
    if not tool:
        return None

    raw_name = (
        tool.get("name")
        or tool.get("tool_name")
        or tool.get("toolName")
        or tool.get("display_name")
        or tool.get("displayName")
        or "Tool"
    )
    step_idx = next((source[key] for source in (payload, tool)
                     for key in ("step_index", "stepIndex")
                     if source.get(key) is not None), None)
    tool_id = str(
        (str(step_idx) if step_idx is not None else "")
        or tool.get("id")
        or tool.get("tool_id")
        or tool.get("toolId")
        or payload.get("id")
        or payload.get("step_id")
        or payload.get("stepId")
        or raw_name
    )
    args = (
        tool.get("input")
        or tool.get("args")
        or tool.get("arguments")
        or tool.get("parameters")
        or {}
    )
    if not isinstance(args, dict):
        args = {"input": args}
    result = _agy_text_from_value(
        tool.get("result")
        or tool.get("output")
        or tool.get("observation")
        or payload.get("tool_result")
        or payload.get("toolResult")
    )
    return str(raw_name), tool_id, args, result


class _AgyEventJoin:
    """Join full tool snapshots from stdout and hooks without concatenating JSON."""

    def __init__(self):
        self.starts = set()
        self.inputs = set()
        self.results = {}
        self.questions = set()
        self.plans = set()

    def accept(self, event):
        kind, tool_id = event.get('type'), event.get('tool_id')
        if kind == 'tool_input_delta':
            # AGY sends complete argument snapshots on both transports, not
            # token fragments. Only the first nonempty snapshot is a delta.
            if tool_id in self.inputs:
                return False
            if event.get('json') and event['json'] != '{}':
                self.inputs.add(tool_id)
        elif kind == 'tool_result':
            if not event.get('content') and not event.get('is_error'):
                # Empty stream completion markers can be upgraded by the hook's
                # actual output/error. They must not clear a child retry guard
                # or consume its pending tool identity before that observation.
                event['provisional'] = True
            previous = self.results.get(tool_id)
            if previous is not None:
                # A completion marker may carry no observation. Let the real
                # result (or an error) upgrade it, regardless of arrival order.
                if previous.get('content') or previous.get('is_error'):
                    return False
                if not event.get('content') and not event.get('is_error'):
                    return False
            if event.get('outcome_recorded', True):
                self.results[tool_id] = event
        else:
            seen = {'tool_start': self.starts, 'ask_user_question': self.questions,
                    'plan_ready': self.plans}.get(kind)
            if seen is not None:
                if tool_id in seen:
                    return False
                seen.add(tool_id)
        return True


def _agy_step_events(raw: dict, state: dict) -> list[dict]:
    event = _agy_stream_event_name(raw)
    payload = _agy_stream_payload(raw)
    events: list[dict] = []

    if event == "init":
        session_id = (
            raw.get("conversation_id")
            or raw.get("conversationId")
            or raw.get("session_id")
            or raw.get("sessionId")
            or payload.get("conversation_id")
            or payload.get("conversationId")
            or payload.get("session_id")
            or payload.get("sessionId")
        )
        model = (
            raw.get("model")
            or raw.get("model_id")
            or raw.get("modelId")
            or payload.get("model")
            or payload.get("model_id")
            or payload.get("modelId")
        )
        if session_id or model:
            if session_id:
                state["session_id"] = str(session_id)
            if model:
                state["model"] = str(model)
            events.append({
                "type": "session_info",
                "session_id": str(session_id or state.get("session_id") or ""),
                "model": str(model or state.get("model") or ""),
                "model_confirmed": bool(model),
            })
        return events

    if event == "result":
        result = payload
        text = _agy_text_from_value(
            result.get("response")
            or result.get("text")
            or result.get("content")
            or result.get("output")
            or result.get("result")
        )
        status = str(result.get("status") or "").lower()
        error = _agy_text_from_value(result.get("error"))
        result_session_id = str(
            raw.get("conversation_id")
            or raw.get("conversationId")
            or raw.get("session_id")
            or raw.get("sessionId")
            or result.get("conversation_id")
            or result.get("conversationId")
            or result.get("session_id")
            or result.get("sessionId")
            or ""
        )
        # The requested resume ID may seed state before agy confirms any
        # session. Keep it for diagnostics, never as terminal evidence.
        native_result_session_id = result_session_id
        result_session_id = result_session_id or str(state.get("session_id") or "")
        usage_evt = _agy_usage(result)
        if usage_evt:
            events.append(usage_evt)
        events.append({
            "type": "result",
            "is_error": bool(error) or status in {"error", "failed", "cancelled", "canceled"},
            "result_text": text,
            "error": error or None,
            "session_id": result_session_id,
            "duration_ms": int(float(result.get("duration_seconds") or 0) * 1000),
            "num_turns": result.get("num_turns") or result.get("numTurns") or 0,
            # Only the native result event supplies terminal evidence. A
            # session ID seen earlier or a synthetic exit result is insufficient.
            "terminal_confirmed": bool(native_result_session_id and status not in {"cancelled", "canceled"}),
        })
        return events

    if event not in {"step_update", "stepupdate", "step"}:
        text = _agy_text_from_value(payload)
        if text:
            events.append({"type": "status", "text": text[:500]})
        return events

    usage_evt = _agy_usage(payload)
    if usage_evt:
        events.append(usage_evt)

    tool_evt = _agy_tool_event(payload)
    status = str(payload.get("status") or payload.get("state") or payload.get("phase") or "").lower()
    if tool_evt:
        raw_name, tool_id, args, result = tool_evt
        if raw_name == "call_mcp_tool" and isinstance(args, dict):
            raw_name, args = unwrap_call_mcp_tool(raw_name, args)
        name = normalize_tool_name(raw_name)
        if tool_id not in state.setdefault("tool_starts", set()):
            state["tool_starts"].add(tool_id)
            normalized_input = json.dumps(
                normalize_tool_args(raw_name, args), ensure_ascii=False
            )
            events.append({
                "type": "tool_start",
                "name": name,
                "tool_id": tool_id,
            })
            # Match the provider-independent event contract used by Codex,
            # Claude, Goose, and Hermes.  The server persists and renders tool
            # input from this event; embedding it only on tool_start silently
            # dropped agy's command/path arguments from the user-facing turn.
            if normalized_input and normalized_input != "{}":
                events.append({
                    "type": "tool_input_delta",
                    "json": normalized_input,
                    "tool_id": tool_id,
                })
        if result or status in {"completed", "complete", "finished", "success", "succeeded", "failed", "error", "done"}:
            events.append({
                "type": "tool_result",
                "tool_id": tool_id,
                "content": result,
                "is_error": status in {"failed", "error"},
                "outcome_recorded": status in {"completed", "complete", "finished", "success", "succeeded", "failed", "error", "done"},
            })
        if raw_name in ("ask_question", "AskUserQuestion"):
            questions = args.get("questions") if isinstance(args, dict) else []
            events.append({
                "type": "ask_user_question",
                "questions": questions if isinstance(questions, list) else [],
                "tool_id": tool_id,
            })
        elif raw_name in ("ExitPlanMode", "exit_plan_mode"):
            events.append({
                "type": "plan_ready",
                "plan": args.get("plan", "") if isinstance(args, dict) else "",
                "plan_file": args.get("planFilePath", args.get("plan_file", "")) if isinstance(args, dict) else "",
                "tool_id": tool_id,
            })
        return events

    subagent = payload.get("subagent_info") or payload.get("subagentInfo") or payload.get("subagent")
    if isinstance(subagent, dict):
        name = subagent.get("name") or subagent.get("agent") or subagent.get("id") or "subagent"
        state_text = subagent.get("status") or subagent.get("state") or subagent.get("phase") or "updated"
        detail = _agy_text_from_value(
            subagent.get("message")
            or subagent.get("summary")
            or subagent.get("description")
        )
        events.append({
            "type": "status",
            "text": f"{name}: {state_text}{f' - {detail}' if detail else ''}",
        })
        return events

    thought = _agy_text_from_value(
        payload.get("thought")
        or payload.get("thought_delta")
        or payload.get("thoughtDelta")
        or payload.get("thinking")
        or payload.get("thinking_delta")
        or payload.get("thinkingDelta")
        or payload.get("reasoning")
        or payload.get("reasoning_delta")
        or payload.get("reasoningDelta")
    )
    if thought:
        events.append({"type": "thinking_delta", "text": thought})

    text = _agy_text_from_value(
        payload.get("delta")
        or payload.get("text_delta")
        or payload.get("textDelta")
        or payload.get("content_delta")
        or payload.get("contentDelta")
        or payload.get("text")
        or payload.get("response")
    )
    if text:
        events.append({"type": "text_delta", "text": text})
        return events

    message = _agy_text_from_value(
        payload.get("message")
        or payload.get("summary")
        or payload.get("description")
        or payload.get("content")
    )
    if message:
        events.append({"type": "status", "text": message[:500]})
    return events


_AGY_TERMINAL_TOOL_STATUSES = {
    "completed", "complete", "finished", "success", "succeeded", "done",
    "failed", "error", "errored", "cancelled", "canceled", "denied",
    "rejected", "aborted", "timed_out", "timeout", "timedout", "timed-out",
    "interrupted", "skipped", "blocked",
}
_AGY_ERROR_TOOL_STATUSES = {
    "failed", "error", "errored", "cancelled", "canceled", "denied",
    "rejected", "aborted", "timed_out", "timeout", "timedout", "timed-out",
    "interrupted", "skipped", "blocked",
}
_AGY_MAX_TOOL_WAIT_S = 3600.0
_AGY_TASK_TERMINAL_STATUSES = frozenset({
    "DONE", "COMPLETED", "FINISHED", "FAILED", "ERROR",
    "CANCELLED", "CANCELED", "KILLED", "STOPPED",
})
_AGY_TASK_ACTIVE_STATUSES = frozenset({"RUNNING", "PENDING", "STARTING"})
_AGY_BG_TASK_ID_RE = re.compile(
    r"running as a background task with task id:\s*([^\s\r\n,;]+)",
    re.IGNORECASE,
)


def _record_agy_background_task(
    state: dict,
    raw_name: str,
    tool_id: str,
    args: dict,
    output_text: str,
    status: str,
    is_error: bool,
) -> None:
    """Track AGY run_command background tasks and manage_task resolutions."""
    tool_lower = str(raw_name or "").strip().lower()
    if tool_lower in {"run_command", "execute_command", "run_shell_command", "bash"}:
        cmd = (
            args.get("CommandLine")
            or args.get("command")
            or args.get("Command")
            or ""
        )
        if isinstance(cmd, str) and cmd.strip():
            state.setdefault("_bg_command_inputs", {})[tool_id] = cmd.strip()[:240]
        if status in _AGY_TERMINAL_TOOL_STATUSES and not is_error and output_text:
            match = _AGY_BG_TASK_ID_RE.search(output_text)
            if match:
                tid = match.group(1).strip()
                tasks = state.setdefault("background_tasks", {})
                recorded_cmd = state.get("_bg_command_inputs", {}).get(tool_id, "")
                entry = tasks.setdefault(
                    tid,
                    {"kind": "background_task", "id": tid, "command": recorded_cmd, "resolved": False},
                )
                if recorded_cmd:
                    entry["command"] = recorded_cmd
                entry["resolved"] = False
                entry["last_status"] = "RUNNING"
        return

    if tool_lower == "manage_task":
        action = str(args.get("Action") or args.get("action") or "").strip().lower()
        arg_tid = str(args.get("TaskId") or args.get("task_id") or "").strip()
        if action or arg_tid:
            slot = state.setdefault("_bg_manage_inputs", {}).setdefault(tool_id, {})
            if action:
                slot["action"] = action
            if arg_tid:
                slot["task_id"] = arg_tid
        if status in _AGY_TERMINAL_TOOL_STATUSES and not is_error:
            slot = state.get("_bg_manage_inputs", {}).get(tool_id, {})
            action = slot.get("action", "")
            task_match = re.search(r"(?:^|\n)Task:\s*([^\s\r\n]+)", output_text or "")
            status_match = re.search(r"(?:^|\n)Status:\s*([A-Za-z_]+)", output_text or "")
            tid = (task_match.group(1) if task_match else slot.get("task_id", "")).strip()
            tstatus = status_match.group(1).upper() if status_match else ""
            if tid:
                tasks = state.setdefault("background_tasks", {})
                entry = tasks.setdefault(
                    tid,
                    {"kind": "background_task", "id": tid, "command": "", "resolved": False},
                )
                if action == "kill" or tstatus in _AGY_TASK_TERMINAL_STATUSES:
                    entry["resolved"] = True
                    entry["last_status"] = tstatus or "KILLED"
                elif tstatus in _AGY_TASK_ACTIVE_STATUSES:
                    entry["resolved"] = False
                    entry["last_status"] = tstatus


def _normalize_proc_arg(value: str) -> str:
    return str(value or "").strip().replace("\\", "/").casefold()


def _mcp_process_signatures(mcp_servers: list[dict] | None) -> list[tuple[str, list[str]]]:
    """Build normalized command+arg signatures for session-configured stdio MCP servers."""
    signatures: list[tuple[str, list[str]]] = []
    for entry in mcp_servers or []:
        if not isinstance(entry, dict) or "url" in entry:
            continue
        command = _normalize_proc_arg(entry.get("command") or "")
        args = [_normalize_proc_arg(a) for a in (entry.get("args") or []) if str(a or "").strip()]
        if command or args:
            signatures.append((command, args))
    return signatures


def _is_mcp_helper_process(
    cmdline: list[str],
    exe_norm: str,
    signatures: list[tuple[str, list[str]]],
) -> bool:
    norm_args = [_normalize_proc_arg(part) for part in (cmdline or []) if str(part or "").strip()]
    joined = " ".join(norm_args)
    if "/exo/mcp/" in joined or "/mcp_servers/" in joined:
        return True
    for cmd_sig, arg_sigs in signatures:
        if arg_sigs:
            if all(arg in norm_args or arg in joined for arg in arg_sigs):
                return True
        elif cmd_sig and (exe_norm == cmd_sig or (norm_args and norm_args[0] == cmd_sig)):
            return True
    return False


def _is_agy_internal_process(name_lower: str, exe_norm: str, cmdline_norm: str, agy_root_norm: str) -> bool:
    if name_lower in {"conhost.exe", "agy.exe", "agy"}:
        return True
    if name_lower.startswith("language_server"):
        return True
    if agy_root_norm and exe_norm.startswith(agy_root_norm + "/"):
        return True
    if "acp" in cmdline_norm and "--worker" in cmdline_norm:
        return True
    return False


def _live_process_group_pids(pgid: int) -> list[int] | None:
    try:
        import psutil
    except ImportError:
        return None
    pids: list[int] = []
    try:
        for p in psutil.process_iter(["pid", "status"]):
            pid = p.info.get("pid")
            if not isinstance(pid, int) or p.info.get("status") == psutil.STATUS_ZOMBIE:
                continue
            try:
                if os.getpgid(pid) == pgid:
                    pids.append(pid)
            except OSError:
                continue
        return pids
    except Exception:
        return None


def _inspect_agy_os_survivors(
    pids: list[int],
    *,
    leader_pid: int | None,
    agy_exe: str,
    mcp_servers: list[dict] | None,
) -> list[dict] | None:
    try:
        import psutil
    except ImportError:
        return None
    agy_root_norm = ""
    if agy_exe:
        try:
            exe_path = Path(agy_exe).resolve()
            if exe_path.exists() and (
                "agy" in exe_path.stem.lower() or "agy" in str(exe_path.parent).lower()
            ):
                root = exe_path.parent.parent if exe_path.parent.name.lower() == "bin" else exe_path.parent
                agy_root_norm = _normalize_proc_arg(str(root))
        except OSError:
            pass
    signatures = _mcp_process_signatures(mcp_servers)
    proc_meta: dict[int, dict] = {}
    mcp_pids: set[int] = set()
    for raw_pid in dict.fromkeys(int(p) for p in pids if isinstance(p, int) and p > 0):
        if raw_pid == leader_pid or raw_pid == os.getpid():
            continue
        try:
            proc = psutil.Process(raw_pid)
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                continue
            name = str(proc.name() or "")
            try:
                exe = str(proc.exe() or "")
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                exe = ""
            try:
                cmdline = list(proc.cmdline() or [])
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                cmdline = []
            try:
                ppid = int(proc.ppid() or 0)
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                ppid = 0
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.AccessDenied:
            proc_meta[raw_pid] = {"pid": raw_pid, "name": "unknown", "exe": "", "cmdline": [], "ppid": 0}
            continue
        exe_norm = _normalize_proc_arg(exe)
        cmdline_norm = " ".join(_normalize_proc_arg(part) for part in cmdline)
        if _is_agy_internal_process(name.lower(), exe_norm, cmdline_norm, agy_root_norm):
            continue
        if _is_mcp_helper_process(cmdline, exe_norm, signatures):
            mcp_pids.add(raw_pid)
            continue
        proc_meta[raw_pid] = {"pid": raw_pid, "name": name, "exe": exe, "cmdline": cmdline, "ppid": ppid}

    survivors: list[dict] = []
    for raw_pid, info in proc_meta.items():
        # Descendants of Loom's stdio MCP servers winding down are MCP children, not user commands.
        ancestor = info["ppid"]
        seen_ancestors: set[int] = set()
        from_mcp = False
        while ancestor and ancestor not in seen_ancestors:
            seen_ancestors.add(ancestor)
            if ancestor in mcp_pids:
                from_mcp = True
                break
            parent_info = proc_meta.get(ancestor)
            ancestor = parent_info["ppid"] if parent_info else 0
        if from_mcp:
            continue
        cmd_text = " ".join(str(part) for part in info["cmdline"]).strip()
        if len(cmd_text) > 240:
            cmd_text = cmd_text[:237] + "..."
        survivors.append({
            "kind": "process",
            "pid": raw_pid,
            "name": (info["name"] or "process")[:80],
            "command": cmd_text,
        })
    return survivors


def _collect_turn_boundary_report(
    proc,
    state: dict | None,
    *,
    agy_exe: str = "",
    mcp_servers: list[dict] | None = None,
    cancelled: bool = False,
) -> dict[str, Any]:
    """Verify whether any background tasks or OS child processes outlived the AGY turn."""
    verified_os = False
    os_survivors: list[dict] = []
    if not cancelled:
        job_pids_fn = getattr(proc, "_loom_job_pids", None)
        if getattr(proc, "_loom_job_tracked", False) and callable(job_pids_fn):
            pids = job_pids_fn()
            if pids is not None:
                inspected = _inspect_agy_os_survivors(
                    pids,
                    leader_pid=getattr(proc, "pid", None),
                    agy_exe=agy_exe,
                    mcp_servers=mcp_servers,
                )
                if inspected is not None:
                    verified_os = True
                    os_survivors = inspected
        elif getattr(proc, "_loom_process_group", False) and isinstance(getattr(proc, "pid", None), int):
            pids = _live_process_group_pids(proc.pid)
            if pids is not None:
                inspected = _inspect_agy_os_survivors(
                    pids,
                    leader_pid=proc.pid,
                    agy_exe=agy_exe,
                    mcp_servers=mcp_servers,
                )
                if inspected is not None:
                    verified_os = True
                    os_survivors = inspected

    tasks = (state or {}).get("background_tasks") or {}
    unresolved_tasks = [
        {
            "kind": "background_task",
            "id": str(entry.get("id") or ""),
            "command": str(entry.get("command") or "")[:240],
        }
        for entry in tasks.values()
        if isinstance(entry, dict) and not entry.get("resolved")
    ]
    killed_tasks = (unresolved_tasks + os_survivors)[:10]
    interrupted = bool(killed_tasks)
    return {
        "version": 1,
        "harness": "gemini",
        "verified": bool(verified_os or interrupted),
        "killed_tasks": killed_tasks,
        "interrupted_background_work": interrupted,
    }


def _fork_agy_session_sync(brain_path: Path, parent_session_id: str) -> str:
    """Copy brain/<sid>, conversations/<sid>.db (WAL-safe backup), and .pb cleanly."""
    new_session_id = str(uuid.uuid4())
    src = brain_path / parent_session_id
    dst = brain_path / new_session_id
    conversations_path = brain_path.parent / "conversations"
    db_src = conversations_path / f"{parent_session_id}.db"
    pb_src = conversations_path / f"{parent_session_id}.pb"
    db_dst = conversations_path / f"{new_session_id}.db"
    pb_dst = conversations_path / f"{new_session_id}.pb"

    has_brain = src.exists()
    has_db = db_src.exists()
    has_pb = pb_src.exists()
    if not (has_brain or has_db or has_pb):
        raise FileNotFoundError(f"Missing Antigravity session state for {parent_session_id}")
    if dst.exists() or db_dst.exists() or pb_dst.exists():
        raise FileExistsError(f"Fork destination already exists for {new_session_id}")

    try:
        if has_brain:
            shutil.copytree(src, dst)
        print(f"[AGY] Forked session {parent_session_id} to new session {new_session_id}")

        if has_db:
            conversations_path.mkdir(parents=True, exist_ok=True)
            src_conn = sqlite3.connect(str(db_src), timeout=10.0)
            try:
                dst_conn = sqlite3.connect(str(db_dst), timeout=10.0)
                try:
                    src_conn.backup(dst_conn)
                    dst_conn.execute(
                        "UPDATE trajectory_meta SET cascade_id = ? WHERE cascade_id = ?",
                        (new_session_id, parent_session_id),
                    )
                    dst_conn.commit()
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()
            print(f"[AGY] Updated cascade_id in {db_dst.name}")

        if has_pb:
            conversations_path.mkdir(parents=True, exist_ok=True)
            old_bytes = parent_session_id.encode("utf-8")
            new_bytes = new_session_id.encode("utf-8")
            pb_data = pb_src.read_bytes()
            if len(old_bytes) != len(new_bytes) and len(old_bytes) < 128 and (bytes([len(old_bytes)]) + old_bytes) in pb_data:
                raise ValueError(
                    f"Cannot rewrite protobuf session ID with changed byte length ({len(old_bytes)} != {len(new_bytes)})"
                )
            pb_dst.write_bytes(pb_data.replace(old_bytes, new_bytes))
            print(f"[AGY] Copied and updated protobuf file: {pb_dst.name}")
        return new_session_id
    except Exception:
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        for suffix in ("", "-wal", "-shm"):
            Path(f"{db_dst}{suffix}").unlink(missing_ok=True)
        pb_dst.unlink(missing_ok=True)
        raise


def _agy_work_dir(cwd: str | None) -> str:
    candidate = cwd if cwd and os.path.isdir(cwd) else os.getcwd()
    return str(Path(candidate).resolve())


def _agy_acp_mcp_entry(name: str, cfg: dict | None) -> dict | None:
    if not isinstance(cfg, dict) or not cfg:
        return None
    if "url" in cfg:
        return {"name": name, "type": "http", "url": cfg["url"], "headers": []}
    command = cfg.get("command")
    if not command:
        return None
    return {
        "name": name,
        "command": command,
        "args": list(cfg.get("args") or []),
        "env": [{"name": str(k), "value": str(v)} for k, v in (cfg.get("env") or {}).items()],
    }


def _agy_acp_mcp_servers(
    cwd: str,
    *,
    conv_id: int = 0,
    server_port: int = 8000,
    backstage_parent_id: int | None = None,
    nrol_operator: bool = False,
    agent_run_id: str | None = None,
    parent_run_id: str | None = None,
    client_instance_id: str | None = None,
    history_token: str | None = None,
    preparation: bool = False,
) -> list[dict]:
    """Build per-session ACP mcpServers without mutating shared .agents/mcp_config.json."""
    if preparation:
        return []
    _certs_dir = ROOT / "certs"
    protocol = "https" if (_certs_dir / "cert.pem").exists() and (_certs_dir / "key.pem").exists() else "http"
    python_exe = sys.executable

    if backstage_parent_id:
        entry = _agy_acp_mcp_entry("loom-state-cards", {
            "command": python_exe,
            "args": [str(ROOT / "exo/mcp/mcp_state_cards.py")],
            "env": {
                "LOOM_API_URL": f"{protocol}://127.0.0.1:{server_port}",
                "LOOM_BACKSTAGE_PARENT_ID": str(backstage_parent_id),
            },
        })
        return [entry] if entry else []

    if nrol_operator:
        from exo.providers.codex_client import _thread_mcp_servers
        servers = []
        for name, cfg in _thread_mcp_servers(
            conv_id,
            server_port,
            nrol_operator=True,
            workspace_root=cwd,
            operator_provider="gemini",
        ).items():
            entry = _agy_acp_mcp_entry(name, cfg)
            if entry:
                servers.append(entry)
        return servers

    servers: list[dict] = []
    from exo.providers.codex_client import _agent_control_mcp_config
    control = _agent_control_mcp_config(
        conv_id,
        server_port,
        agent_run_id=agent_run_id,
        parent_run_id=parent_run_id,
        client_instance_id=client_instance_id,
        workspace_root=cwd,
        history_token=history_token,
    )
    control_entry = _agy_acp_mcp_entry("loom-agent-control", control)
    if control_entry:
        servers.append(control_entry)

    image_entry = _agy_acp_mcp_entry("loom-image-tools", {
        "command": python_exe,
        "args": [str(ROOT / "exo/mcp/mcp_image_tools.py")],
        "env": {
            "LOOM_API_URL": f"{protocol}://127.0.0.1:{server_port}",
            "LOOM_PORT": str(server_port),
            "LOOM_CONV_ID": str(conv_id),
            "LOOM_WORKSPACE_ROOT": str(cwd),
        },
    })
    if image_entry:
        servers.append(image_entry)

    from exo.extensions.managed_extensions import ExtensionRegistry
    for name, cfg in ExtensionRegistry().mcp_servers(
        scope="ordinary", conv_id=conv_id, loom_port=server_port, workspace_root=cwd,
    ).items():
        entry = _agy_acp_mcp_entry(name, cfg)
        if entry:
            servers.append(entry)
    return servers


def _agy_image_prompt_block(path: str | Path) -> dict[str, Any] | None:
    p = Path(path)
    if not p.is_file():
        return None
    mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
    if not mime.startswith("image/"):
        return None
    try:
        data = base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return None
    block: dict[str, Any] = {"type": "image", "data": data, "mimeType": mime}
    try:
        block["uri"] = p.resolve().as_uri()
    except ValueError:
        pass
    return block


def _agy_prompt_blocks(
    prompt: str, image_paths: list[str | Path] | None = None
) -> list[dict[str, Any]]:
    return _agy_prompt_blocks_and_missing(prompt, image_paths)[0]


def _agy_prompt_blocks_checked(
    prompt: str,
    image_paths: list[str | Path] | None,
    *,
    max_b64_bytes: int | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    limit = AGY_INLINE_MEDIA_LIMIT_BYTES if max_b64_bytes is None else max_b64_bytes
    missing: list[str] = []
    over_budget: list[str] = []
    blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    used_b64 = 0
    for image_path in image_paths or []:
        p = Path(image_path)
        try:
            size = p.stat().st_size
            projected = ((size + 2) // 3) * 4
        except OSError:
            projected = 0
        if projected and used_b64 + projected > limit:
            over_budget.append(str(image_path))
            continue
        block = _agy_image_prompt_block(image_path)
        if block:
            used_b64 += len(block.get("data") or "")
            blocks.append(block)
        else:
            missing.append(str(image_path))
    return blocks, missing, over_budget


def _agy_prompt_blocks_and_missing(prompt, image_paths):
    blocks, missing, over_budget = _agy_prompt_blocks_checked(prompt, image_paths)
    return blocks, missing + over_budget


class _AgyRpcConn:
    """Minimal JSON-RPC 2.0 connection over agy acp stdin/stdout."""

    def __init__(self, proc):
        self._proc = proc
        self._next_id = 0
        self._pending: dict[Any, asyncio.Future] = {}
        self._write_lock = asyncio.Lock()

    def _alloc_id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def _write(self, msg: dict) -> None:
        async with self._write_lock:
            if self._proc.stdin is None or self._proc.stdin.is_closing():
                raise RuntimeError("Antigravity ACP stdin is closed")
            data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()

    async def _submit(self, msg: dict, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._write(msg), timeout=min(timeout, _AGY_WRITE_TIMEOUT_S))
        except asyncio.TimeoutError as exc:
            await _stop_agy_process(self._proc)
            operation = msg.get("method", "response")
            raise RuntimeError(f"Antigravity ACP {operation} write timed out") from exc

    async def respond(self, req_id: Any, result: Any = None, error: dict | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result if result is not None else {}
        await self._submit(msg, _AGY_WRITE_TIMEOUT_S)

    def resolve_response(self, msg: dict) -> bool:
        rid = msg.get("id")
        if rid is None or "method" in msg:
            return False
        if type(rid) is not int:
            return True
        fut = self._pending.get(rid)
        if fut is None:
            return True
        if fut.done():
            return True
        if "error" in msg and msg["error"] is not None:
            err_text = _agy_text_from_value(msg["error"]) or "Antigravity ACP request failed"
            fut.set_exception(RuntimeError(err_text))
        else:
            if isinstance(msg.get("result"), dict):
                fut.set_result(msg["result"])
            else:
                fut.set_exception(RuntimeError("Antigravity ACP response requires an object result"))
        return True


def _agy_acp_extract_model(
    payload: dict | None,
    *,
    current_model: str = "",
    config_model: str = "",
    config_thought: str = "",
) -> tuple[str, str, str]:
    if not isinstance(payload, dict):
        return current_model, config_model, config_thought
    models = payload.get("models")
    if isinstance(models, dict):
        mid = models.get("currentModelId") or models.get("current_model_id")
        if isinstance(mid, str) and mid.strip():
            current_model = mid.strip()
    cfg_options = payload.get("configOptions")
    if isinstance(cfg_options, list):
        for opt in cfg_options:
            if not isinstance(opt, dict):
                continue
            oid = opt.get("id")
            val = opt.get("currentValue")
            if val is None:
                continue
            val_str = str(val).strip()
            if oid == "model" and val_str:
                config_model = val_str
            elif oid == "thought_level" and val_str:
                config_thought = val_str
    return current_model, config_model, config_thought


def _agy_acp_effective_model(
    launch_model: str,
    current_model: str,
    config_model: str,
    config_thought: str,
) -> str:
    if config_model:
        tier_match = re.search(r"-(low|medium|high|xhigh|thinking)$", config_model, re.I)
        if config_thought and tier_match:
            reported_tier = tier_match.group(1).lower()
            if reported_tier != config_thought.lower() and reported_tier != "thinking":
                base = config_model[:tier_match.start()]
                return f"{base}-{config_thought}"
        if config_model.casefold() == launch_model.casefold():
            return config_model
        if config_thought and f"{config_model}-{config_thought}".casefold() == launch_model.casefold():
            return f"{config_model}-{config_thought}"
        if config_thought and not tier_match:
            return f"{config_model}-{config_thought}"
        return config_model
    return current_model


def _agy_acp_tool_output_text(update: dict) -> str:
    for key in ("rawOutput", "raw_output"):
        raw_out = update.get(key)
        if raw_out is not None:
            if isinstance(raw_out, dict):
                for inner in ("output", "error", "stderr", "message", "text"):
                    if raw_out.get(inner) is not None:
                        return str(raw_out[inner])
            text = _agy_text_from_value(raw_out)
            if text:
                return text
    for key in ("content", "output", "error"):
        val = update.get(key)
        if val is not None:
            text = _agy_text_from_value(val)
            if text:
                return text
    return ""


def _agy_acp_update_events(update: dict, state: dict) -> list[dict]:
    if not isinstance(update, dict):
        return []
    kind = str(
        update.get("sessionUpdate")
        or update.get("session_update")
        or update.get("type")
        or update.get("updateType")
        or update.get("update_type")
        or ""
    )
    events: list[dict] = []
    if kind in {"agent_message_chunk", "agentMessageChunk"}:
        text = _agy_text_from_value(update.get("content"))
        if text:
            state["assistant_text"] = str(state.get("assistant_text") or "") + text
            events.append({"type": "text_delta", "text": text})
        return events
    if kind in {"agent_thought_chunk", "agentThoughtChunk"}:
        text = _agy_text_from_value(update.get("content"))
        if text:
            events.append({"type": "thinking_delta", "text": text})
        return events
    if kind in {"config_option_update", "configOptionUpdate"}:
        if isinstance(update.get("configOptions"), list):
            state["config_options"] = update["configOptions"]
        return events
    if kind in {"tool_call", "toolCall", "tool_call_update", "toolCallUpdate"}:
        if kind in {"tool_call", "toolCall"}:
            remember_tool_call(state, update)
        else:
            update_remembered_tool_call(state, update)
        tool_id = str(
            update.get("toolCallId") or update.get("tool_call_id") or update.get("id") or ""
        )
        anon_ids = state.setdefault("_anon_tool_ids", deque())
        if not tool_id:
            if kind in {"tool_call", "toolCall"} or not anon_ids:
                seq = int(state.get("_anon_tool_seq", 0)) + 1
                state["_anon_tool_seq"] = seq
                tool_id = f"anon-{seq}"
                anon_ids.append(tool_id)
            else:
                tool_id = str(anon_ids[0])
        tool_names = state.setdefault("tool_names", {})
        existing_name = tool_names.get(tool_id)
        raw_name = str(
            update.get("name")
            or update.get("toolName")
            or update.get("tool_name")
            or existing_name
            or update.get("title")
            or update.get("kind")
            or "Tool"
        )
        args = (
            update.get("args")
            or update.get("rawInput")
            or update.get("raw_input")
            or update.get("arguments")
            or update.get("input")
            or {}
        )
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"input": args}
        if not isinstance(args, dict):
            args = {"input": args}
        if raw_name == "call_mcp_tool":
            unwrapped_name, unwrapped_args = unwrap_call_mcp_tool(raw_name, args)
            if unwrapped_name != "call_mcp_tool":
                raw_name, args = unwrapped_name, unwrapped_args
            elif existing_name:
                raw_name = existing_name
        status = str(update.get("status") or update.get("state") or "").lower()
        active_calls = state.setdefault("active_tool_calls", set())
        tool_started_at = state.setdefault("active_tool_started_at", {})
        finished = state.setdefault("finished_tools", set())
        if raw_name == "call_mcp_tool" and not existing_name and status not in _AGY_TERMINAL_TOOL_STATUSES:
            # Wait for ServerName/ToolName in a subsequent tool_call_update
            # before freezing tool_start.name as "call_mcp_tool".
            if tool_id not in finished:
                active_calls.add(tool_id)
                tool_started_at[tool_id] = time.time()
            return events
        if not (raw_name == "call_mcp_tool" and existing_name):
            tool_names[tool_id] = raw_name
        name = normalize_tool_name(raw_name)
        starts = state.setdefault("tool_starts", set())
        inputs = state.setdefault("tool_inputs", set())
        if tool_id not in starts:
            starts.add(tool_id)
            events.append({
                "type": "tool_start",
                "name": name,
                "tool_id": tool_id,
            })
        questions_emitted = state.setdefault("questions_emitted", set())
        plans_emitted = state.setdefault("plans_emitted", set())
        if raw_name in ("ask_question", "AskUserQuestion") and tool_id not in questions_emitted:
            questions = args.get("questions") if isinstance(args, dict) else None
            if (isinstance(questions, list) and questions) or status in _AGY_TERMINAL_TOOL_STATUSES:
                questions_emitted.add(tool_id)
                events.append({
                    "type": "ask_user_question",
                    "questions": questions if isinstance(questions, list) else [],
                    "tool_id": tool_id,
                })
        elif raw_name in ("ExitPlanMode", "exit_plan_mode") and tool_id not in plans_emitted:
            plan_text = args.get("plan", "") if isinstance(args, dict) else ""
            plan_file = args.get("planFilePath", args.get("plan_file", "")) if isinstance(args, dict) else ""
            if plan_text or plan_file or status in _AGY_TERMINAL_TOOL_STATUSES:
                plans_emitted.add(tool_id)
                events.append({
                    "type": "plan_ready",
                    "plan": plan_text,
                    "plan_file": plan_file,
                    "tool_id": tool_id,
                })
        if tool_id not in inputs:
            normalized_input = json.dumps(normalize_tool_args(raw_name, args), ensure_ascii=False)
            if normalized_input and normalized_input != "{}":
                inputs.add(tool_id)
                events.append({
                    "type": "tool_input_delta",
                    "json": normalized_input,
                    "tool_id": tool_id,
                })

        output_text = ""
        is_err = False
        if status in _AGY_TERMINAL_TOOL_STATUSES:
            active_calls.discard(tool_id)
            tool_started_at.pop(tool_id, None)
            state.get("permission_tool_calls", {}).pop(tool_id, None)
            try:
                anon_ids.remove(tool_id)
            except ValueError:
                pass
            output_text = _agy_acp_tool_output_text(update)
            is_err = status in _AGY_ERROR_TOOL_STATUSES
            if tool_id not in finished:
                finished.add(tool_id)
                events.append({
                    "type": "tool_result",
                    "tool_id": tool_id,
                    "content": output_text,
                    "is_error": is_err,
                    "outcome_recorded": True,
                })
        elif tool_id not in finished:
            active_calls.add(tool_id)
            tool_started_at[tool_id] = time.time()
        _record_agy_background_task(
            state,
            raw_name,
            tool_id,
            args,
            output_text,
            status,
            is_err,
        )
        return events
    return events


async def _bridge_acp_permission(
    rpc: _AgyRpcConn,
    req_id: Any,
    params: dict,
    *,
    conv_id: int,
    server_port: int,
    permission_scope: str = "",
    agent_run_id: str | None = None,
    client_instance_id: str | None = None,
    state: dict | None = None,
    cwd: str = "",
    preparation: bool = False,
    backstage_parent_id: int | None = None,
    nrol_operator: bool = False,
) -> None:
    """Defense-in-depth handler if agy ACP ever sends session/request_permission."""
    try:
        if not isinstance(params, dict):
            await rpc.respond(req_id, error={"code": -32602, "message": "Permission params must be an object"})
            return
        options = params.get("options") or []
        from exo.permissions.acp_permissions import permission_action
        from exo.permissions.permission_policy import once_option
        import httpx

        tool_name, tool_input = permission_action(
            params, state=state, cwd=cwd, harness="antigravity"
        )
        lockdown = role_lockdown_reason(
            tool_name,
            preparation=preparation,
            backstage_parent=bool(backstage_parent_id),
            operator_mode=bool(nrol_operator),
        )
        if not lockdown:
            lockdown = agy_async_tool_reason(tool_name, tool_input, agy_acp=True)
        if not lockdown and (backstage_parent_id or nrol_operator) and tool_name == "Unknown":
            lockdown = "Unrecognized tool call is blocked in restricted mode."
        if lockdown:
            log.info(f"[AGY] ACP permission denied by role lockdown ({tool_name}): {lockdown}")
            await rpc.respond(req_id, result={"outcome": {"outcome": "cancelled"}})
            return
        body = {
            "loom_conv_id": conv_id,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "hook_event_name": "PreToolUse",
            "source": "antigravity",
        }
        if permission_scope:
            body["permission_scope"] = permission_scope
        if agent_run_id:
            body["agent_run_id"] = agent_run_id
        if client_instance_id:
            body["client_instance_id"] = client_instance_id
        certs_dir = ROOT / "certs"
        protocol = "https" if (certs_dir / "cert.pem").exists() and (certs_dir / "key.pem").exists() else "http"
        async with httpx.AsyncClient(verify=False) as client:  # pqc-allow: loopback self-signed local relay
            resp = await client.post(
                f"{protocol}://127.0.0.1:{server_port}/api/cc-permission",
                json=body,
                timeout=86400.0,
            )
            payload = resp.json()
        allow = bool(payload.get("allow"))
        decision_source = str(payload.get("decision_source") or "loom_unknown")
        if allow:
            opt_id = once_option(options, True)
        elif decision_source == "user":
            opt_id = once_option(options, False)
        else:
            opt_id = None
        result = {"outcome": {"outcome": "selected", "optionId": opt_id}} if opt_id else {"outcome": {"outcome": "cancelled"}}
        await rpc.respond(req_id, result=result)
    except Exception as exc:
        log.warning(f"[AGY] ACP permission bridge failed for conv {conv_id}: {exc}")
        try:
            await rpc.respond(req_id, result={"outcome": {"outcome": "cancelled"}})
        except Exception:
            pass


def _assert_agy_acp_tool_free(init_result: Any, session_result: Any) -> None:
    """Abort preparation if the ACP handshake advertises callable tool surfaces."""
    def _surfaces(result: Any) -> list[str]:
        if not isinstance(result, dict):
            return []
        found = []
        caps = result.get("agentCapabilities") or result.get("capabilities") or {}
        for key in ("mcpServers", "tools", "extensions", "commands"):
            if isinstance(caps, dict) and caps.get(key):
                found.append(f"capabilities.{key}")
            if result.get(key):
                found.append(key)
        return found

    surfaces = _surfaces(init_result) + _surfaces(session_result)
    if surfaces:
        from exo.context.preparation_errors import PreparationTransportError
        raise PreparationTransportError(
            "Antigravity preparation handshake advertised tool surfaces "
            f"({', '.join(sorted(set(surfaces)))}); preparation aborted before any evidence was sent"
        )


async def run_gemini(prompt: str, cwd: str, conv_id: int = 0, server_port: int = 8000,
                     model: str = "gemini:gemini-4-hydrogen-medium", effort: str = "high",
                     permission_mode: str = "default",
                     resume_session_id: str = None, fork_session: bool = False,
                     backstage_parent_id: int | None = None,
                     nrol_operator: bool = False,
                     is_first_turn: bool = True,
                     permission_scope: str = "",
                     agent_run_id: str | None = None,
                     preparation: bool = False,
                     print_timeout: str | None = None,
                     is_permission_pending=None,
                     image_paths: list[str | Path] | None = None):
    del print_timeout  # ACP does not block on background tasks; parameter kept for signature parity.
    if preparation:
        # Tool-free preparation: no Loom agent contract, no operator surface;
        # the PreToolUse hook (LOOM_PREPARATION=1) and mcpServers=[] isolate tools.
        pass
    elif permission_mode == "plan":
        plan_instruction = (
            "You are running in PLAN MODE. Your task is to analyze the codebase and write a comprehensive "
            "implementation plan to `implementation_plan.md` in the workspace. Do NOT modify any other files "
            "or run commands that modify the repository. Once the plan is written, present it to the user "
            "and ask for their approval. After writing the plan, end your turn immediately without performing "
            "any edits."
        )
        prompt = f"{plan_instruction}\n\n{prompt}"

    task = asyncio.current_task()
    gen_key = getattr(task, "_gen_key", None)
    effective_agent_run_id = agent_run_id or (f"gen:{gen_key[2]}" if gen_key else None)
    effective_parent_run_id = getattr(task, "_parent_run_id", None) or (
        f"gen:{gen_key[2]}" if gen_key and not agent_run_id else None
    )
    history_token = None
    if conv_id and not preparation and not nrol_operator and not backstage_parent_id:
        from search_space.scopes import issue_scope
        history_token = issue_scope(conv_id, cwd, run_id=effective_agent_run_id,
                                    client_instance_id=getattr(task, "_client_instance_id", None))

    def _configure_workspace():
        # Validate isolated operator workspace containment before touching
        # .agents/ so a misconfigured nested workspace never mutates its repo root.
        if nrol_operator and not preparation:
            _configure_operator(cwd, conv_id, server_port, write_mcp_config=False)
        # .agents/hooks.json carries Loom's PreToolUse bridge; write under the
        # workspace lock before spawning so concurrent launches do not race on it.
        # MCP servers travel per-session over ACP mcpServers, not mcp_config.json.
        _configure_permission_hook(
            cwd,
            backstage_parent_id,
            server_port,
            conv_id=conv_id,
            agent_run_id=effective_agent_run_id,
            parent_run_id=effective_parent_run_id,
            client_instance_id=getattr(task, "_client_instance_id", None),
            history_token=history_token,
            preparation=preparation,
            nrol_operator=nrol_operator,
            include_post_hook=False,
            write_mcp_config=False,
        )

    if preparation:
        prompt = _prepare_agy_prompt(
            prompt, backstage_parent_id=None, nrol_operator=False,
            is_first_turn=False, preparation=True,
        )
    elif nrol_operator:
        pass
    else:
        prompt = _prepare_agy_prompt(
            prompt,
            backstage_parent_id,
            nrol_operator,
            is_first_turn=is_first_turn,
            preparation=False,
        )

    agy_model = _loom_model_to_agy(model, effort)
    agy_effort = _agy_effort_for_model(model, effort)

    queue = asyncio.Queue()
    queue_scope = str(
        permission_scope
        or (f"agent:{agent_run_id}" if agent_run_id else "")
        or (f"gen:{gen_key[2]}" if gen_key else "")
    ).strip()
    queue_key = f"{int(conv_id)}:{queue_scope}" if queue_scope else int(conv_id)

    def _release_active_queue():
        if _active_queues.get(queue_key) is queue:
            _active_queues.pop(queue_key, None)
            _hook_activity_ts.pop(queue_key, None)
        if _active_queues.get(int(conv_id)) is queue:
            _active_queues.pop(int(conv_id), None)
            _hook_activity_ts.pop(int(conv_id), None)

    import time as _time

    if sys.platform == "win32":
        home = Path(os.environ.get("USERPROFILE", Path.home()))
    else:
        home = Path.home()
    brain_path = home / ".gemini" / "antigravity-cli" / "brain"

    if nrol_operator and (resume_session_id or fork_session):
        resume_session_id = None
        fork_session = False
        print("[AGY] operator turn: forcing fresh-conv")

    if resume_session_id and fork_session:
        try:
            resume_session_id = await asyncio.to_thread(
                _fork_agy_session_sync, brain_path, resume_session_id
            )
        except Exception as exc:
            err_msg = f"Antigravity session fork failed: {exc}"
            log.warning(f"[AGY] {err_msg}")

            class _FailedForkProc:
                returncode = 1
                pid = None

                async def wait(self):
                    return 1

            async def _failed_fork_stream():
                yield {
                    "type": "result",
                    "is_error": True,
                    "result_text": "",
                    "error": err_msg,
                    "cancelled": False,
                    "session_id": "",
                    "launch_failed": True,
                    "resume_failed": True,
                    "terminal_confirmed": False,
                }

            return _FailedForkProc(), _failed_fork_stream()

    agy_exe = _find_agy_exe()

    if not nrol_operator and not backstage_parent_id:
        from exo.context.context_runtime import admit_rendered
        prompt = await admit_rendered(
            prompt,
            model=model,
            harness="gemini",
            resume_session_id=resume_session_id,
            image_count=len(image_paths or []),
        )

    env = {
        **os.environ,
        "LOOM_CONV_ID": str(conv_id),
        "LOOM_PORT": str(server_port),
        "LOOM_AGY_ACP": "1",
        "BASH_DEFAULT_TIMEOUT_MS": "1200000",  # 20 minutes (default is 2m)
        "BASH_MAX_TIMEOUT_MS": "3600000",      # 60 minutes (default is 10m)
    }
    if agent_run_id:
        env["LOOM_AGENT_RUN_ID"] = str(agent_run_id)
    if queue_scope:
        env["LOOM_PERMISSION_SCOPE"] = queue_scope
    client_instance_id = getattr(task, "_client_instance_id", None)
    if client_instance_id:
        env["LOOM_CLIENT_INSTANCE_ID"] = str(client_instance_id)
    if backstage_parent_id:
        env["LOOM_BACKSTAGE_PARENT_ID"] = str(backstage_parent_id)
    if nrol_operator:
        # cc_permission_hook denies Write/Edit/Bash/etc. without prompting
        # when this is set — agy's only tool-blocking surface.
        env["LOOM_OPERATOR_MODE"] = "1"
    if preparation:
        # Deny every tool through the PreToolUse hook; preparation is
        # text-only and must never receive a permission prompt.
        env["LOOM_PREPARATION"] = "1"

    cmd = [agy_exe, "acp", "--stdio"] + ([] if preparation else ["--dangerously-skip-permissions"])
    print(f"[AGY] CMD: {' '.join(cmd)}")
    print(f"[AGY] agy_model={agy_model}, prompt_len={len(prompt)}")

    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000 | 0x00000200 | 0x00000004  # CREATE_SUSPENDED
    else:
        kwargs["start_new_session"] = True

    config_lock = await _acquire_workspace_config_lock(cwd, preparation=preparation)
    try:
        _configure_workspace()
        work_dir = _agy_work_dir(cwd)
        acp_cwd = work_dir.replace("\\", "/") if sys.platform == "win32" else work_dir
        _active_queues[queue_key] = queue
        if int(conv_id) not in _active_queues:
            _active_queues[int(conv_id)] = queue
        launch_ts = _time.time()
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=work_dir, env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
            **kwargs
        )
        pid = getattr(proc, "pid", None)
        proc._loom_process_group = sys.platform != "win32" and isinstance(pid, int)
        if sys.platform == "win32" and isinstance(proc, asyncio.subprocess.Process):
            try:
                _start_in_windows_job(proc)
            except BaseException:
                proc.kill()
                await proc.wait()
                raise
    except BaseException:
        _release_active_queue()
        config_lock.release()
        raise
    config_settled = asyncio.Event()
    asyncio.create_task(_release_config_lock_when_loaded(config_lock, config_settled, proc))

    stdout_lines: asyncio.Queue[str | None] = asyncio.Queue()
    stderr_tail = bytearray()
    stdout_reader_error: str | None = None

    async def _read_stderr():
        try:
            while chunk := await proc.stderr.read(65536):
                stderr_tail.extend(chunk)
                del stderr_tail[:-65536]
                lines = stderr_tail.rsplit(b"\n", 40)
                if len(lines) == 41:
                    stderr_tail[:] = b"\n".join(lines[1:])
        except Exception as e:
            log.error(f"[AGY] Error reading stderr: {e}")
    stderr_task = asyncio.create_task(_read_stderr())

    async def _read_stdout():
        nonlocal stdout_reader_error
        try:
            async for line in proc.stdout:
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    stdout_lines.put_nowait(text)
        except Exception as e:
            stdout_reader_error = f"Antigravity ACP stdout reader failed ({type(e).__name__}): {e}"
            log.error(f"[AGY] Error reading stdout: {e}")
        finally:
            stdout_lines.put_nowait(None)
    stdout_task = asyncio.create_task(_read_stdout())

    rpc = _AgyRpcConn(proc)
    proc._loom_acp_rpc = rpc
    proc._loom_acp_session_id = resume_session_id or ""
    permission_tasks: set[asyncio.Task] = set()
    stream_state: dict[str, Any] = {"session_id": "", "model": agy_model}
    session_mcp_servers: list[dict] = []

    def _permission_done(task):
        permission_tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.error("[AGY] Permission task failed", exc_info=exc)

    async def _produce_acp_events():
        nonlocal session_mcp_servers
        session_id = ""
        current_model = ""
        config_model = ""
        config_thought = ""
        full_text = ""
        _empty_polls = 0
        last_stdout_ts = launch_ts
        last_exempt_ts = 0.0
        was_exempt = False
        saw_stdout_event = False
        resume_failed = False
        terminal_error: str | None = None
        pending_executor_err: tuple[str, str] | None = None
        got_result = False
        tools_active_since: float | None = None
        perm_pause_started: float | None = None

        def _advance_tool_wait_pause(pause_delta: float) -> None:
            nonlocal tools_active_since
            if pause_delta <= 0.0:
                return
            if tools_active_since is not None:
                tools_active_since += pause_delta
            tool_starts_map = stream_state.get("active_tool_started_at")
            if isinstance(tool_starts_map, dict):
                for tid in list(tool_starts_map):
                    tool_starts_map[tid] += pause_delta

        def _flush_pending_executor_err() -> None:
            nonlocal pending_executor_err, full_text
            if pending_executor_err is None:
                return
            raw_chunk, _ = pending_executor_err
            pending_executor_err = None
            full_text += raw_chunk
            queue.put_nowait({"type": "text_delta", "text": raw_chunk})

        def _consume_pending_executor_err() -> str | None:
            nonlocal pending_executor_err
            if pending_executor_err is None:
                return None
            _, exec_err = pending_executor_err
            pending_executor_err = None
            return exec_err
        post_handshake_attested = False
        last_attested_model = ""
        last_attested_confirmed = False
        perm_scope = queue_scope
        if is_permission_pending is None:
            check_perm_pending = lambda: _is_gemini_permission_pending(conv_id, perm_scope)
        else:
            def check_perm_pending():
                try:
                    return is_permission_pending(conv_id, perm_scope)
                except TypeError:
                    return is_permission_pending()

        pre_handshake_sid = "" if fork_session else (resume_session_id or "")
        queue.put_nowait({
            "type": "session_info",
            "session_id": pre_handshake_sid,
            "requested_model": model,
            "model": agy_model,
            "model_confirmed": False,
            "model_attestation": _agy_model_attestation(
                model,
                agy_model,
                None,
                source="agy_cli_launch_arguments",
                session_id=pre_handshake_sid,
            ),
        })

        async def _handle_acp_line(raw_line: str, *, allow_tool_updates: bool) -> None:
            nonlocal current_model, config_model, config_thought, full_text
            nonlocal last_attested_model, last_attested_confirmed, terminal_error
            nonlocal pending_executor_err
            try:
                msg = json.loads(raw_line)
            except json.JSONDecodeError:
                queue.put_nowait({"type": "status", "text": raw_line[:500]})
                return
            if not isinstance(msg, dict):
                return
            if rpc.resolve_response(msg):
                return
            meth = msg.get("method")
            mid = msg.get("id")
            if meth and mid is not None:
                if meth in {"session/request_permission", "session/requestPermission", "requestPermission"}:
                    if preparation:
                        from exo.context.preparation_errors import PreparationTransportError
                        err_msg = "Antigravity preparation attempted tool execution via session/request_permission"
                        terminal_error = err_msg
                        await rpc.respond(mid, result={"outcome": {"outcome": "cancelled"}})
                        await _stop_agy_process(proc)
                        raise PreparationTransportError(err_msg)
                    if not isinstance(msg.get("params"), dict):
                        await rpc.respond(mid, error={"code": -32602, "message": "Permission params must be an object"})
                        return
                    t = asyncio.create_task(_bridge_acp_permission(
                        rpc,
                        mid,
                        msg.get("params"),
                        conv_id=conv_id,
                        server_port=server_port,
                        permission_scope=perm_scope,
                        agent_run_id=agent_run_id,
                        client_instance_id=client_instance_id,
                        state=stream_state,
                        cwd=work_dir,
                        preparation=preparation,
                        backstage_parent_id=backstage_parent_id,
                        nrol_operator=nrol_operator,
                    ))
                    permission_tasks.add(t)
                    t.add_done_callback(_permission_done)
                elif str(meth).startswith(("fs/", "terminal/")):
                    await rpc.respond(mid, error={"code": -32601, "message": "not supported by Loom client"})
                else:
                    await rpc.respond(mid, result={})
                return
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if "update" in params and isinstance(params["update"], dict):
                update = params["update"]
            elif isinstance(params, dict) and any(
                k in params for k in ("sessionUpdate", "session_update", "type", "updateType", "update_type")
            ):
                update = params
            elif isinstance(msg.get("update"), dict):
                update = msg["update"]
            else:
                update = msg
            if not isinstance(update, dict):
                return
            upd_kind = str(
                update.get("sessionUpdate")
                or update.get("session_update")
                or update.get("type")
                or update.get("updateType")
                or update.get("update_type")
                or ""
            )
            if preparation and upd_kind in {"tool_call", "toolCall", "tool_call_update", "toolCallUpdate"}:
                from exo.context.preparation_errors import PreparationTransportError
                err_msg = f"Antigravity preparation emitted tool activity ({upd_kind}); aborting tool-free turn"
                terminal_error = err_msg
                await _stop_agy_process(proc)
                raise PreparationTransportError(err_msg)
            if isinstance(update.get("configOptions"), list):
                stream_state["config_options"] = update["configOptions"]
                current_model, config_model, config_thought = _agy_acp_extract_model(
                    {"configOptions": update["configOptions"]},
                    current_model=current_model,
                    config_model=config_model,
                    config_thought=config_thought,
                )
                if allow_tool_updates and post_handshake_attested:
                    updated_eff = _agy_acp_effective_model(
                        agy_model, current_model, config_model, config_thought
                    )
                    updated_confirmed = bool(updated_eff)
                    if updated_eff != last_attested_model or updated_confirmed != last_attested_confirmed:
                        last_attested_model = updated_eff
                        last_attested_confirmed = updated_confirmed
                        stream_state["model"] = updated_eff or agy_model
                        queue.put_nowait({
                            "type": "session_info",
                            "session_id": session_id,
                            "requested_model": model,
                            "model": updated_eff or agy_model,
                            "model_confirmed": updated_confirmed,
                            "model_attestation": _agy_model_attestation(
                                model,
                                agy_model,
                                updated_eff or None,
                                source="antigravity_stream_init",
                                session_id=session_id,
                            ),
                        })
            if not allow_tool_updates:
                return
            events = _agy_acp_update_events(update, stream_state)
            if events:
                for evt in events:
                    if evt.get("type") == "text_delta":
                        chunk_text = evt.get("text", "")
                        err_match = _RE_AGY_EXECUTOR_ERROR_CHUNK.match(chunk_text)
                        if err_match and pending_executor_err is None:
                            pending_executor_err = (chunk_text, err_match.group(1).strip())
                            continue
                    _flush_pending_executor_err()
                    if evt.get("type") == "text_delta":
                        full_text += evt.get("text", "")
                    queue.put_nowait(evt)

        async def _rpc_request(
            method: str,
            params: dict,
            *,
            timeout: float = 60.0,
            allow_tool_updates: bool = False,
        ) -> dict:
            rid = rpc._alloc_id()
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            rpc._pending[rid] = fut
            try:
                deadline = loop.time() + timeout
                await rpc._submit({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, timeout)
                while not fut.done():
                    rem = deadline - loop.time()
                    if rem <= 0:
                        raise asyncio.TimeoutError(f"Antigravity ACP {method} timed out after {timeout:g}s")
                    raw_line = await asyncio.wait_for(stdout_lines.get(), timeout=rem)
                    if raw_line is None:
                        log_err = _scan_agy_log_for_error(launch_ts, pid)
                        detail = stdout_reader_error or log_err or "\n".join(stderr_tail.decode(errors="replace").splitlines()[-8:])
                        msg = f"Antigravity ACP closed stdout during {method}"
                        if detail:
                            msg = f"{msg}: {detail}"
                        raise RuntimeError(msg)
                    if raw_line:
                        await _handle_acp_line(raw_line, allow_tool_updates=allow_tool_updates)
                res = fut.result()
                return res if isinstance(res, dict) else {}
            finally:
                rpc._pending.pop(rid, None)

        def _close_stdin():
            try:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    proc.stdin.close()
            except Exception:
                pass

        try:
            init_res = await _rpc_request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "loom", "version": "1"},
                },
                timeout=60.0,
            )

            mcp_servers = _agy_acp_mcp_servers(
                work_dir,
                conv_id=conv_id,
                server_port=server_port,
                backstage_parent_id=backstage_parent_id,
                nrol_operator=nrol_operator,
                agent_run_id=effective_agent_run_id,
                parent_run_id=effective_parent_run_id,
                client_instance_id=client_instance_id,
                history_token=history_token,
                preparation=preparation,
            )
            session_mcp_servers = mcp_servers

            session_params = {"cwd": acp_cwd, "mcpServers": mcp_servers}
            session_meta = _agy_acp_session_meta(
                init_res,
                preparation=preparation,
                backstage_parent_id=backstage_parent_id,
                nrol_operator=nrol_operator,
            )
            if session_meta is not None:
                session_params["_meta"] = session_meta

            if not nrol_operator and resume_session_id:
                try:
                    sess_res = await _rpc_request(
                        "session/resume",
                        {"sessionId": resume_session_id, **session_params},
                        timeout=60.0,
                    )
                except Exception as exc:
                    resume_failed = True
                    raise RuntimeError(f"Antigravity session resume failed: {exc}") from exc
                session_id = str(
                    sess_res.get("sessionId") or sess_res.get("session_id") or resume_session_id
                )
            else:
                sess_res = await _rpc_request(
                    "session/new",
                    session_params,
                    timeout=60.0,
                )
                session_id = str(sess_res.get("sessionId") or sess_res.get("session_id") or "")

            if preparation:
                _assert_agy_acp_tool_free(init_res, sess_res)

            proc._loom_acp_session_id = session_id
            stream_state["session_id"] = session_id
            config_settled.set()
            current_model, config_model, config_thought = _agy_acp_extract_model(
                sess_res,
                current_model=current_model,
                config_model=config_model,
                config_thought=config_thought,
            )
            if isinstance(sess_res.get("configOptions"), list):
                stream_state["config_options"] = sess_res["configOptions"]

            set_model_res = await _rpc_request(
                "session/set_model",
                {"sessionId": session_id, "modelId": agy_model},
                timeout=30.0,
            )
            set_model_has_identity = bool(
                isinstance(set_model_res.get("models"), dict)
                or isinstance(set_model_res.get("configOptions"), list)
            )
            if isinstance(set_model_res.get("configOptions"), list):
                stream_state["config_options"] = set_model_res["configOptions"]
            current_model, config_model, config_thought = _agy_acp_extract_model(set_model_res)

            cfg_options = stream_state.get("config_options") or []
            cfg_by_id = {
                opt.get("id"): opt for opt in cfg_options if isinstance(opt, dict) and opt.get("id")
            }
            cfg_refreshed = False
            mode_opt = cfg_by_id.get("mode")
            if isinstance(mode_opt, dict):
                valid_modes = {
                    str(o.get("value"))
                    for o in (mode_opt.get("options") or [])
                    if isinstance(o, dict) and o.get("value") is not None
                }
                desired_mode = (
                    "default"
                    if (preparation or nrol_operator or backstage_parent_id or permission_mode == "plan")
                    else "accept-edits"
                )
                chosen_mode = (
                    desired_mode
                    if desired_mode in valid_modes
                    else ("default" if "default" in valid_modes else "")
                )
                if chosen_mode:
                    mode_res = await _rpc_request(
                        "session/set_config_option",
                        {"sessionId": session_id, "configId": "mode", "value": chosen_mode},
                        timeout=30.0,
                    )
                    cfg_refreshed = True
                    if isinstance(mode_res.get("configOptions"), list):
                        stream_state["config_options"] = mode_res["configOptions"]
                    current_model, config_model, config_thought = _agy_acp_extract_model(
                        mode_res,
                        current_model=current_model,
                        config_model=config_model,
                        config_thought=config_thought,
                    )

            cfg_options = stream_state.get("config_options") or []
            cfg_by_id = {
                opt.get("id"): opt for opt in cfg_options if isinstance(opt, dict) and opt.get("id")
            }
            thought_opt = cfg_by_id.get("thought_level")
            if isinstance(thought_opt, dict):
                valid_thoughts = {
                    str(o.get("value"))
                    for o in (thought_opt.get("options") or [])
                    if isinstance(o, dict) and o.get("value") is not None
                }
                cur_thought = str(thought_opt.get("currentValue") or "")
                chosen_thought = (
                    agy_effort
                    if agy_effort in valid_thoughts
                    else (cur_thought if cur_thought in valid_thoughts else "")
                )
                needs_thought_update = agy_effort in valid_thoughts and cur_thought != agy_effort
                needs_post_switch_refresh = (not set_model_has_identity and not cfg_refreshed and bool(chosen_thought))
                if (needs_thought_update or needs_post_switch_refresh) and chosen_thought:
                    thought_res = await _rpc_request(
                        "session/set_config_option",
                        {"sessionId": session_id, "configId": "thought_level", "value": chosen_thought},
                        timeout=30.0,
                    )
                    if isinstance(thought_res.get("configOptions"), list):
                        stream_state["config_options"] = thought_res["configOptions"]
                    current_model, config_model, config_thought = _agy_acp_extract_model(
                        thought_res,
                        current_model=current_model,
                        config_model=config_model,
                        config_thought=config_thought,
                    )

            effective_model = _agy_acp_effective_model(
                agy_model, current_model, config_model, config_thought
            )
            last_attested_model = effective_model
            last_attested_confirmed = bool(effective_model)
            post_handshake_attested = True
            stream_state["model"] = effective_model or agy_model
            queue.put_nowait({
                "type": "session_info",
                "session_id": session_id,
                "requested_model": model,
                "model": effective_model or agy_model,
                "model_confirmed": bool(effective_model),
                "model_attestation": _agy_model_attestation(
                    model,
                    agy_model,
                    effective_model or None,
                    source="antigravity_stream_init",
                    session_id=session_id,
                ),
            })

            prompt_blocks, missing_images, over_budget_images = await asyncio.to_thread(
                _agy_prompt_blocks_checked, prompt, image_paths
            )
            if missing_images:
                warn_text = f"Skipped unreadable or unsupported native image attachment(s): {', '.join(missing_images)}"
                log.warning(f"[AGY] {warn_text}")
                queue.put_nowait({"type": "status", "text": warn_text})
            if over_budget_images:
                budget_names = ", ".join(Path(p).name for p in over_budget_images)
                warn_text = f"Skipped inline AGY image attachment(s) exceeding 24 MiB request budget: {budget_names}"
                log.warning(f"[AGY] {warn_text}")
                queue.put_nowait({"type": "status", "text": warn_text})
                prompt_blocks[0]["text"] = (
                    f"{prompt_blocks[0]['text']}\n\n"
                    f"[Inline image budget note: omitted {budget_names} from inline ACP media to stay within AGY's 24 MiB limit; "
                    "use `describe_image` from `loom-image-tools` on the attached file path if visual inspection is needed.]"
                )

            prompt_req_id = rpc._alloc_id()
            loop = asyncio.get_running_loop()
            prompt_fut = loop.create_future()
            rpc._pending[prompt_req_id] = prompt_fut
            try:
                await rpc._submit({
                    "jsonrpc": "2.0",
                    "id": prompt_req_id,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": session_id,
                        "prompt": prompt_blocks,
                    },
                }, _AGY_WRITE_TIMEOUT_S)
                while not prompt_fut.done():
                    try:
                        line = await asyncio.wait_for(stdout_lines.get(), timeout=1.5)
                    except asyncio.TimeoutError:
                        if proc.returncode is not None:
                            # An inherited pipe may hide EOF after the leader exits.
                            await _kill_process_tree(proc)
                        line = ""
                    if line is None:
                        break
                    if line:
                        _empty_polls = 0
                        last_stdout_ts = _time.time()
                        saw_stdout_event = True
                        await _handle_acp_line(line, allow_tool_updates=True)
                        if not stream_state.get("active_tool_calls"):
                            tools_active_since = None
                            perm_pause_started = None
                        elif perm_pause_started is not None and not check_perm_pending():
                            hook_ts = _last_hook_activity_ts(queue_key, conv_id, queue_scope)
                            pause_end = min(last_stdout_ts, max(perm_pause_started, hook_ts))
                            _advance_tool_wait_pause(pause_end - perm_pause_started)
                            perm_pause_started = None
                        if prompt_fut.done():
                            break
                        continue

                    _empty_polls += 1
                    if _empty_polls % _AGY_HEARTBEAT_POLLS == 0:
                        now = _time.time()
                        elapsed = int(now - launch_ts)
                        log_err = _scan_agy_log_for_error(launch_ts, pid)
                        if log_err:
                            print(f"[AGY] Live log diagnosis ({elapsed}s): {log_err}")
                            terminal_error = log_err
                            queue.put_nowait({"type": "status", "text": log_err})
                            await _stop_agy_process(proc, grace=5.0)
                            break

                        perm_pending = bool(check_perm_pending())
                        hook_ts = _last_hook_activity_ts(queue_key, conv_id, queue_scope)
                        active_calls = stream_state.get("active_tool_calls") or set()
                        raw_tools_active = bool(active_calls)
                        if raw_tools_active:
                            tool_starts_map = stream_state.get("active_tool_started_at") or {}
                            tracked_starts = [
                                tool_starts_map[tid] for tid in active_calls if tid in tool_starts_map
                            ]
                            if tracked_starts:
                                tools_active_since = min(tracked_starts)
                            else:
                                tools_active_since = tools_active_since or now
                            if perm_pending:
                                if perm_pause_started is None:
                                    perm_pause_started = (
                                        hook_ts
                                        if tools_active_since <= hook_ts <= now
                                        else now
                                    )
                                else:
                                    _advance_tool_wait_pause(now - perm_pause_started)
                                    perm_pause_started = now
                            elif perm_pause_started is not None:
                                pause_end = min(now, max(perm_pause_started, hook_ts))
                                _advance_tool_wait_pause(pause_end - perm_pause_started)
                                perm_pause_started = None
                            tracked_starts = [
                                tool_starts_map[tid] for tid in active_calls if tid in tool_starts_map
                            ]
                            if tracked_starts:
                                tools_active_since = min(tracked_starts)
                            tool_wait_s = max(0.0, now - tools_active_since)
                        else:
                            perm_pause_started = None
                            tools_active_since = None
                            tool_wait_s = 0.0
                        tools_active = raw_tools_active and tool_wait_s <= _AGY_MAX_TOOL_WAIT_S
                        exempt = perm_pending or tools_active
                        if exempt:
                            was_exempt = True
                            last_exempt_ts = now
                        elif was_exempt:
                            was_exempt = False
                            last_exempt_ts = now
                        latest_hook_or_exempt = max(hook_ts, last_exempt_ts)
                        last_activity_ts = max(last_stdout_ts, latest_hook_or_exempt)

                        log_state = _agy_log_state(launch_ts, pid)
                        quiet_s = log_state["quiet_s"]
                        if quiet_s is None:
                            quiet_s = now - last_activity_ts
                        elif not log_state["shutdown"] and (saw_stdout_event or latest_hook_or_exempt > 0):
                            quiet_s = min(quiet_s, max(0.0, now - last_activity_ts))
                        log_fresh = log_state["fresh"] or (
                            not log_state["shutdown"]
                            and (saw_stdout_event or latest_hook_or_exempt > 0)
                            and (now - last_activity_ts) < _AGY_LOG_FRESH_S
                        )
                        stop_reason = None
                        if perm_pending:
                            if not full_text:
                                queue.put_nowait({
                                    "type": "status",
                                    "text": "Working — awaiting tool permission...",
                                })
                        elif raw_tools_active and tool_wait_s > _AGY_MAX_TOOL_WAIT_S:
                            stop_reason = (
                                f"Loom stopped Antigravity after {int(tool_wait_s)}s waiting on an "
                                f"incomplete tool call (hard limit {int(_AGY_MAX_TOOL_WAIT_S)}s)"
                            )
                        elif log_state["shutdown"] and quiet_s > _AGY_ZOMBIE_QUIET_S:
                            stop_reason = (
                                "Antigravity tore down its conversation stream but its "
                                "process neither exited nor returned a result; Loom "
                                f"stopped it after {int(quiet_s)}s of log silence")
                        elif tools_active:
                            if not full_text:
                                queue.put_nowait({
                                    "type": "status",
                                    "text": "Working — executing tool(s)...",
                                })
                        elif log_fresh:
                            if not full_text:
                                queue.put_nowait({
                                    "type": "status",
                                    "text": "Working — agy is processing...",
                                })
                        elif quiet_s > _AGY_QUIET_CEILING_S:
                            stop_reason = (
                                f"Loom stopped Antigravity after {int(quiet_s)}s with no "
                                "log or stream activity (hard limit "
                                f"{int(_AGY_QUIET_CEILING_S)}s); the model call may have hung")
                        else:
                            queue.put_nowait({
                                "type": "status",
                                "text": (f"Working — agy log quiet for "
                                         f"{int(quiet_s)}s; model likely generating..."),
                            })
                        if stop_reason:
                            terminal_error = stop_reason
                            print(f"[AGY] Liveness stop ({elapsed}s): {stop_reason}")
                            queue.put_nowait({"type": "status", "text": stop_reason})
                            await _stop_agy_process(proc)
                            break

                    await asyncio.sleep(0.05)
            finally:
                rpc._pending.pop(prompt_req_id, None)

            _close_stdin()
            if prompt_fut.done():
                prompt_failed = False
                prompt_res: dict = {}
                try:
                    prompt_res = prompt_fut.result() or {}
                except Exception as exc:
                    prompt_failed = True
                    log_err = _scan_agy_log_for_error(launch_ts, pid)
                    terminal_error = terminal_error or log_err or str(exc) or "Antigravity ACP prompt failed"
                stop_reason_str = str(
                    prompt_res.get("stopReason") or prompt_res.get("stop_reason") or ""
                ).lower()
                if not prompt_failed and stop_reason_str in {"error", "failed"}:
                    terminal_error = terminal_error or _scan_agy_log_for_error(launch_ts, pid) or f"Antigravity stopped with {stop_reason_str}"
                # agy ACP can emit `\n⚠ agent executor error: ...` as an agent_message_chunk
                # and still resolve session/prompt with stopReason="end_turn".
                exec_err = _consume_pending_executor_err()
                if exec_err is not None:
                    if not prompt_failed:
                        log_err = _scan_agy_log_for_error(launch_ts, pid)
                        terminal_error = terminal_error or log_err or exec_err
                elif not prompt_failed and stop_reason_str == "end_turn" and not terminal_error:
                    log_err = _scan_agy_log_for_error(launch_ts, pid)
                    if log_err:
                        terminal_error = log_err
                    else:
                        full_err = _RE_AGY_EXECUTOR_ERROR_CHUNK.match(full_text)
                        if full_err:
                            terminal_error = full_err.group(1).strip()
                            full_text = ""
                known_stop = stop_reason_str in {"end_turn", "max_tokens", "max_turn_requests", "refusal"}
                if not known_stop and not prompt_failed and stop_reason_str not in {"cancelled", "canceled"}:
                    terminal_error = terminal_error or f"Invalid Antigravity ACP stopReason: {stop_reason_str!r}"
                usage_evt = _agy_usage(prompt_res)
                if usage_evt:
                    queue.put_nowait(usage_evt)
                is_err = (
                    bool(prompt_failed or terminal_error)
                    or stop_reason_str in {"error", "failed", "cancelled", "canceled"}
                    or _is_cancelled(proc)
                )
                queue.put_nowait({
                    "type": "result",
                    "is_error": is_err,
                    "result_text": full_text.strip(),
                    "error": terminal_error,
                    "cancelled": _is_cancelled(proc) or stop_reason_str in {"cancelled", "canceled"},
                    "session_id": session_id,
                    "duration_ms": int((_time.time() - launch_ts) * 1000),
                    "num_turns": 1,
                    "terminal_confirmed": bool(
                        session_id and known_stop and not is_err
                    ),
                })
                got_result = True
            else:
                if stdout_reader_error:
                    terminal_error = terminal_error or stdout_reader_error
                    await _stop_agy_process(proc)
                await _finish_reader(stdout_task, proc)
                if proc.returncode is None and not _is_cancelled(proc):
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=0.5)
                    except asyncio.TimeoutError:
                        pass
                await _finish_reader(stderr_task, proc, timeout=0.5)
                exec_err = _consume_pending_executor_err()
                if exec_err is not None:
                    terminal_error = terminal_error or exec_err
                post_err = terminal_error
                if not post_err and _is_cancelled(proc):
                    post_err = "Antigravity run cancelled"
                if not post_err:
                    post_err = _scan_agy_log_for_error(launch_ts, pid)
                    if post_err:
                        print(f"[AGY] CLI log diagnosis: {post_err}")
                    elif proc.returncode not in (0, None):
                        tail = "\n".join(stderr_tail.decode(errors="replace").splitlines()[-8:]).strip()
                        post_err = f"Antigravity exited with code {proc.returncode}"
                        if tail:
                            post_err = f"{post_err}\n{tail}"
                    else:
                        post_err = "Antigravity ACP exited before completing the turn"
                        print(f"[AGY] CLI log diagnosis: {post_err}")
                queue.put_nowait({
                    "type": "result",
                    "is_error": True,
                    "result_text": full_text.strip(),
                    "error": post_err,
                    "cancelled": _is_cancelled(proc),
                    "session_id": session_id,
                    "terminal_confirmed": False,
                })
                got_result = True
        except Exception as exc:
            _close_stdin()
            from exo.context.preparation_errors import PreparationTransportError
            if isinstance(exc, PreparationTransportError):
                await _stop_agy_process(proc)
                queue.put_nowait({"_raise": exc})
            elif not got_result:
                exec_err = _consume_pending_executor_err()
                if exec_err is not None:
                    terminal_error = terminal_error or exec_err
                log_err = _scan_agy_log_for_error(launch_ts, pid)
                err_msg = terminal_error or stdout_reader_error or log_err or str(exc) or "Antigravity ACP failed"
                res_evt: dict[str, Any] = {
                    "type": "result",
                    "is_error": True,
                    "result_text": full_text.strip(),
                    "error": err_msg,
                    "cancelled": _is_cancelled(proc),
                    "session_id": session_id,
                    "terminal_confirmed": False,
                }
                if resume_failed:
                    res_evt["launch_failed"] = True
                    res_evt["resume_failed"] = True
                queue.put_nowait(res_evt)
        finally:
            config_settled.set()
            _close_stdin()
            for ptask in list(permission_tasks):
                ptask.cancel()
            queue.put_nowait(None)

    producer_task = asyncio.create_task(_produce_acp_events())

    async def _event_stream():
        got_result = False
        queue_done = False

        try:
            while not (queue_done and queue.empty()):
                evt = await queue.get()
                if evt is None:
                    queue_done = True
                    continue
                if isinstance(evt, dict) and "_raise" in evt:
                    raise evt["_raise"]

                if evt.get("type") == "result":
                    got_result = True
                yield evt
        finally:
            if not queue_done:
                # Preserve CancelledError/GeneratorExit so the server's shared
                # stop finalizer records Cancel versus Interrupt correctly.
                await cancel_gemini(proc)
            _release_active_queue()
            try:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    proc.stdin.close()
            except Exception:
                pass
            try:
                if proc.returncode is None and queue_done and not _is_cancelled(proc):
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        pass
                boundary_report = await asyncio.to_thread(
                    _collect_turn_boundary_report,
                    proc,
                    stream_state,
                    agy_exe=agy_exe,
                    mcp_servers=session_mcp_servers,
                    cancelled=_is_cancelled(proc),
                )
                proc._loom_turn_boundary = boundary_report
                # Inspect survivors before terminating the Job Object / process tree.
                if proc.returncode is not None or boundary_report.get("interrupted_background_work"):
                    await _kill_process_tree(proc)
                drain_timeout = 1.5 if proc.returncode is not None else 3.0
                await asyncio.gather(
                    _finish_reader(stdout_task, proc, timeout=drain_timeout),
                    _finish_reader(stderr_task, proc, timeout=drain_timeout),
                )
                if proc.returncode is None:
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=3.0)
                    except asyncio.TimeoutError:
                        pass
                await _kill_process_tree(proc)
            finally:
                if not producer_task.done():
                    producer_task.cancel()
                await asyncio.gather(producer_task, return_exceptions=True)

        if not got_result:
            yield {
                "type": "result",
                "is_error": True,
                "result_text": "",
                "error": "Antigravity ACP stream ended without a terminal result",
                "session_id": "" if fork_session else (resume_session_id or ""),
                "terminal_confirmed": False,
            }

    return proc, _event_stream()


async def cancel_gemini(proc):
    """Cancel promptly: flag first, signal ACP session/cancel best-effort, then kill the tree."""
    _mark_cancelled(proc)
    try:
        rpc = getattr(proc, "_loom_acp_rpc", None)
        sid = getattr(proc, "_loom_acp_session_id", "")
        if rpc is not None and sid and getattr(proc, "returncode", None) is None:
            try:
                await asyncio.wait_for(
                    rpc._write({
                        "jsonrpc": "2.0",
                        "method": "session/cancel",
                        "params": {"sessionId": str(sid)},
                    }),
                    timeout=0.5,
                )
            except Exception:
                pass
    finally:
        await _kill_process_tree(proc)
