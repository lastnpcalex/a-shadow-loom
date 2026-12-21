"""Process reconciliation for server startup and shutdown.

Extracted from server.py: PID liveness, orphan generation reaping, stale-draft
repair, pending-permission reload, the llama startup probe and the shutdown
drain. This module never imports server.py. Collaborators (database, process
probes, llama probe module, task registries) are keyword-only parameters that
default to the modules server.py uses today.

Keyword parameters documented as reserved are accepted for the planned server
wiring. The extracted bodies do not read them, matching server.py.
"""

import asyncio
import os
import sys
import time


def _database(db):
    if db is not None:
        return db
    from exo.core import database
    return database


def _default_llama_module():
    from exo.roleplay import local_llm
    return local_llm


def _pid_running(pid: int) -> bool:
    """Cross-platform PID liveness check. Returns False on unknown error."""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            try:
                exit_code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(h, ctypes.byref(exit_code))
                return bool(ok) and exit_code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _process_create_time(pid: int) -> int | None:
    """Identity token for a PID: FILETIME ticks on Windows, /proc start time elsewhere.

    Returns None when the process or its start time cannot be read. Record the
    value with the PID at launch and pass it back as expected_create_time so a
    reused PID is not mistaken for the original process.
    """
    if not pid or pid <= 0:
        return None
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return None
            try:
                creation = wintypes.FILETIME()
                exited = wintypes.FILETIME()
                kernel = wintypes.FILETIME()
                user = wintypes.FILETIME()
                ok = kernel32.GetProcessTimes(
                    h,
                    ctypes.byref(creation),
                    ctypes.byref(exited),
                    ctypes.byref(kernel),
                    ctypes.byref(user),
                )
                if not ok:
                    return None
                return (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            finally:
                kernel32.CloseHandle(h)
        except Exception:
            return None
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            stat = fh.read()
        # comm may contain spaces or parens; fields after the last ')' start at
        # field 3 (state), so starttime (field 22) is at index 19.
        return int(stat.rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _pid_alive(pid: int, expected_create_time: int | None = None) -> bool:
    """PID liveness, optionally bound to the process identity recorded at launch."""
    if not _pid_running(pid):
        return False
    if expected_create_time is None:
        return True
    return _process_create_time(pid) == expected_create_time


def _kill_pid(pid: int) -> bool:
    """Force-kill a process. Returns True if the kill was dispatched."""
    if not pid or pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import subprocess
            # /T kills the child tree too; CC spawns sub-procs (e.g. bash for tools)
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True, timeout=5,
                creationflags=0x08000000,
            )
        else:
            import signal as _signal
            os.kill(pid, _signal.SIGKILL)
        return True
    except Exception as e:
        print(f"[REAP] Failed to kill pid={pid}: {e}")
        return False


async def _wait_for_pid_exit(
    pid: int,
    expected_create_time: int | None = None,
    *,
    timeout: float = 5.0,
    pid_alive_fn=None,
) -> bool:
    """Wait until an exact provider PID is gone without blocking the event loop.

    pid_alive_fn, when given, is called as pid_alive_fn(pid) when no identity is
    expected, else pid_alive_fn(pid, expected_create_time).
    """
    if not pid:
        return True
    alive = pid_alive_fn or _pid_alive

    def _alive() -> bool:
        if expected_create_time is None:
            return alive(pid)
        return alive(pid, expected_create_time)

    deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
    while _alive():
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


async def _reap_orphan_generations(
    *,
    db=None,
    pid_alive_fn=None,
    kill_pid_fn=None,
    wait_for_pid_exit_fn=None,
) -> None:
    """On server startup, any row in active_generations came from a prior
    server instance that didn't finalize before shutdown. Kill the subprocess
    if it's still alive, mark the draft errored, and delete the tracking row."""
    database = _database(db)
    alive_fn = pid_alive_fn or _pid_alive
    kill_fn = kill_pid_fn or _kill_pid
    wait_fn = wait_for_pid_exit_fn or _wait_for_pid_exit
    rows = await database.list_active_generations()
    if not rows:
        print("[REAP] No orphan generations to check")
        return
    print(f"[REAP] Found {len(rows)} tracked generation(s) from prior run")
    for row in rows:
        pid = row.get("pid")
        draft_msg_id = row.get("draft_msg_id")
        conv_id = row.get("conv_id")
        alive = alive_fn(pid) if pid else False
        killed = False
        if alive:
            killed = kill_fn(pid)
            print(f"[REAP] conv={conv_id} draft={draft_msg_id} pid={pid} alive — killed={killed}")
        else:
            print(f"[REAP] conv={conv_id} draft={draft_msg_id} pid={pid} already dead")
        if alive and killed:
            alive = not await wait_fn(pid, timeout=8.0)
        if alive:
            # Fail closed. Keep both the active-generation row and its
            # database lease so the scheduler cannot launch another provider
            # beside a process tree that resisted startup reaping.
            print(
                f"[REAP] conv={conv_id} draft={draft_msg_id} pid={pid} "
                "still alive; retaining serial lane"
            )
            continue
        # Mark draft as errored if it's still an empty draft (don't clobber
        # finalized content).
        try:
            m = await database.get_message(draft_msg_id)
            if m and (m.get("role") == "assistant") and not (m.get("content") or "").strip():
                await database.update_message_content(
                    draft_msg_id,
                    content="[Error: generation orphaned by server restart]",
                )
        except Exception as e:
            print(f"[REAP] Could not update draft {draft_msg_id}: {e}")
        await database.unregister_active_generation(draft_msg_id)
        # The request has no live owner any more, so keep the durable row from
        # resurfacing as an unresolvable approval in the notification bell.
        try:
            dropped = await database.delete_pending_permissions_for_draft(draft_msg_id)
            if dropped:
                print(f"[REAP] conv={conv_id} draft={draft_msg_id} dropped {dropped} stale permission(s)")
        except Exception as e:
            print(f"[REAP] Could not drop pending permissions for draft {draft_msg_id}: {e}")
    print(f"[REAP] Reaped {len(rows)} orphan generation(s)")


async def _cleanup_stale_drafts(*, db=None) -> None:
    """Retain and repair empty assistant draft messages older than 30 minutes on startup.

    Does not delete branches, queued descendants, or parent links.
    """
    database = _database(db)
    cutoff = time.time() - 1800  # 30 minutes
    conn = await database.get_db()
    rows = await conn.execute_fetchall(
        "SELECT id FROM messages WHERE role='assistant' AND (content IS NULL OR content='') AND content_blocks IS NULL AND created_at < ?",
        (cutoff,),
    )
    if rows:
        ids = [r["id"] for r in rows]
        print(f"[STARTUP] Repairing {len(ids)} stale draft(s): {ids}")
        for msg_id in ids:
            await database.update_message_content(
                msg_id,
                content="[Generation interrupted by server restart]",
                turn_lifecycle_state="interrupted",
            )


async def _reload_pending_permissions(
    *,
    db=None,
    pending_hook_permissions=None,
    auto_approve_permissions=None,
    permission_wait_limit_fn=None,
) -> None:
    """Keep pending permissions durable; route them on the owning socket.

    Rows stay in SQLite. A reconnecting socket reads its own conversation's
    pending rows through the explicit run subscription.
    """
    database = _database(db)
    # Clean up very old permissions (1 hour+) before reloading
    await database.delete_old_pending_permissions(time.time() - 3600)
    print("[STARTUP] Cleaned up permissions older than 1 hour")

    # Keep rows in SQLite.  A reconnecting socket will request its own
    # conversation's pending rows through ``_send_pending_permissions``.
    conn = await database.get_db()
    rows = await conn.execute_fetchall(
        "SELECT request_id, conv_id, run_id, parent_id, draft_msg_id, client_instance_id, permission_scope "
        "FROM pending_permissions ORDER BY started_at"
    )
    for row in rows:
        print(
            f"[STARTUP] Preserved pending permission: {row['request_id']} "
            f"for conv={row['conv_id']} run={row['run_id'] or row['permission_scope'] or 'conversation'}"
        )


async def _ensure_llama(
    *,
    config=None,
    llama_client_mod=None,
    load_model_configs_fn=None,
    health_check_fn=None,
) -> None:
    """Check if Llama Server is reachable; warn if not.

    health_check_fn, when given, is awaited directly. Otherwise llama_client_mod
    (default exo.roleplay.local_llm, the module server.py probes today) must
    expose an awaitable health_check().
    """
    if health_check_fn is None:
        module = llama_client_mod or _default_llama_module()
        health_check_fn = module.health_check
    try:
        status = await health_check_fn()
        if status.get("status") == "ok":
            print(
                f"[STARTUP] Llama Server already running — {len(status.get('models', []))} model(s) available"
            )
            return
    except Exception:
        pass

    print("[STARTUP] Llama Server not reachable — local turns will fail until it starts")


def _request_generation_stop(task: asyncio.Task, disposition: str) -> None:
    """Mirror of server._request_generation_stop: annotate the task, then cancel it."""
    task._stop_disposition = (
        "interrupt" if disposition == "interrupt" else "cancel"
    )
    task.cancel()


async def _drain_active_generations_for_shutdown(
    *,
    active_generations,
    pending_generation_launches=None,
    generation_tasks_by_conv=None,
    deferred_teardown_tasks=None,
    pending_hook_permissions=None,
    timeout: float = 5.0,
    db=None,
    request_stop_fn=None,
    pid_alive_fn=None,
    kill_pid_fn=None,
    wait_for_pid_exit_fn=None,
) -> None:
    """Interrupt active turns and wait for provider process-tree teardown.

    Grace for adapter teardown is 20 seconds; each provider tree reap is bounded
    at 8 seconds. timeout bounds the final wait after forced cancellation.
    pending_generation_launches, generation_tasks_by_conv, deferred_teardown_tasks
    and pending_hook_permissions are reserved for the planned server wiring.
    """
    tasks = list({
        task for task in active_generations.values() if not task.done()
    })
    if not tasks:
        return
    print(f"[SHUTDOWN] Interrupting {len(tasks)} active generation(s)")
    stop = request_stop_fn or _request_generation_stop
    for task in tasks:
        stop(task, "interrupt")
    done, pending = await asyncio.wait(tasks, timeout=20.0)
    if done:
        await asyncio.gather(*done, return_exceptions=True)
    if not pending:
        return

    # Adapter teardown normally owns its subprocess. If a task remains after
    # the grace period, force only the exact persisted provider process trees.
    rows = await _database(db).list_active_generations()
    alive_fn = pid_alive_fn or _pid_alive
    kill_fn = kill_pid_fn or _kill_pid
    wait_fn = wait_for_pid_exit_fn or _wait_for_pid_exit

    async def _reap_provider(row: dict) -> None:
        pid = row.get("pid")
        if pid and alive_fn(int(pid)):
            kill_fn(int(pid))
            await wait_fn(int(pid), timeout=8.0)

    # One bounded reap window for all providers; N providers must not turn an
    # 8-second phase into N*8 seconds and outrun the admin's outer deadline.
    await asyncio.gather(*(_reap_provider(row) for row in rows))
    for task in pending:
        task.cancel()
    done_after_kill, pending = await asyncio.wait(pending, timeout=timeout)
    if done_after_kill:
        await asyncio.gather(*done_after_kill, return_exceptions=True)
    if pending:
        print(
            f"[SHUTDOWN] {len(pending)} generation task(s) resisted teardown; "
            "database reopen is now disabled"
        )
