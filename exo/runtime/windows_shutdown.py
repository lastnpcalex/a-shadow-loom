"""Best-effort Windows console shutdown guard around server.run().

Installs a Win32 SetConsoleCtrlHandler for CTRL_CLOSE_EVENT,
CTRL_LOGOFF_EVENT, and CTRL_SHUTDOWN_EVENT so Windows logoff/shutdown
triggers graceful ASGI lifespan teardown and WAL checkpointing before the
OS terminates the process (subject to Windows's shutdown grace ceiling).
Ctrl+C and Ctrl+Break return False so Python/Uvicorn retain their handling.
"""

from __future__ import annotations

from contextlib import contextmanager
import sys
import threading
from typing import Callable

CTRL_C_EVENT = 0
CTRL_BREAK_EVENT = 1
CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6

HANDLED_CTRL_EVENTS = frozenset({
    CTRL_CLOSE_EVENT,
    CTRL_LOGOFF_EVENT,
    CTRL_SHUTDOWN_EVENT,
})


@contextmanager
def windows_shutdown_guard(
    on_shutdown: Callable[[int], None],
    *,
    timeout: float = 10.0,
    kernel32=None,
    platform: str | None = None,
):
    """Register a Windows console control handler for close/logoff/shutdown."""
    active_platform = sys.platform if platform is None else platform
    if kernel32 is None and active_platform != "win32":
        yield
        return

    exited = threading.Event()
    triggered = threading.Event()

    def _on_ctrl_event(ctrl_type: int) -> bool:
        code = int(ctrl_type)
        if code not in HANDLED_CTRL_EVENTS:
            return False
        if not triggered.is_set():
            triggered.set()
            print(
                f"[SHUTDOWN] Windows console event {code} received; requesting graceful exit",
                flush=True,
            )
            try:
                on_shutdown(code)
            except Exception as exc:
                print(
                    f"[SHUTDOWN] Windows shutdown callback failed: {exc}",
                    flush=True,
                )
        exited.wait(timeout=max(0.0, float(timeout)))
        return True

    if kernel32 is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
        callback = handler_type(_on_ctrl_event)
        k32.SetConsoleCtrlHandler.argtypes = [handler_type, wintypes.BOOL]
        k32.SetConsoleCtrlHandler.restype = wintypes.BOOL
    else:
        k32 = kernel32
        callback = _on_ctrl_event

    registered = False
    try:
        registered = bool(k32.SetConsoleCtrlHandler(callback, True))
    except Exception:
        registered = False

    try:
        yield
    finally:
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass
        exited.set()
        if registered:
            try:
                k32.SetConsoleCtrlHandler(callback, False)
            except Exception:
                pass
