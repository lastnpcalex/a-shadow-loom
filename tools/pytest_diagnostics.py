"""Case progress and stall stacks for the maintained check runner.

This observes pytest phases; it neither replaces fixtures nor marks a case as
passing. The parent check runner owns optional deadlines and process cleanup.
"""
from __future__ import annotations

import asyncio
import faulthandler
import json
import os
from pathlib import Path
import threading
import time
import traceback

import pytest

_lock = threading.Lock()


def _folder():
    value = os.environ.get("LOOM_CHECK_EVIDENCE")
    return Path(value) if value else None


def _event(item, event, phase):
    folder = _folder()
    if folder is not None:
        with _lock, (folder / "cases.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps({"nodeid": item.nodeid, "event": event,
                                     "phase": phase, "monotonic": time.monotonic()}) + "\n")


def _dump_tasks(loop, folder):
    with _lock, (folder / "stacks.log").open("a", encoding="utf-8") as output:
        for task in asyncio.all_tasks(loop):
            print(f"Task: {task.get_name()} ({getattr(task.get_coro(), '__qualname__', 'unknown')})",
                  file=output)
            for frame in task.get_stack(limit=8):
                traceback.print_stack(frame, limit=1, file=output)


def _stalled(item):
    folder = _folder()
    if folder is None:
        return
    with _lock, (folder / "stacks.log").open("a", encoding="utf-8") as output:
        print(f"\nCase still active after 30 seconds: {item.nodeid}", file=output, flush=True)
        faulthandler.dump_traceback(file=output, all_threads=True)
    # pytest-asyncio exposes its runner through fixtures. Observe existing
    # loops only; never create, close, cancel or replace the test's loop/tasks.
    loops = set()
    for value in list(item.funcargs.values()):
        loop = (value if isinstance(value, asyncio.AbstractEventLoop) else
                value._loop if isinstance(value, asyncio.Runner) else None)
        if isinstance(loop, asyncio.AbstractEventLoop) and not loop.is_closed():
            loops.add(loop)
    for loop in loops:
        try:
            loop.call_soon_threadsafe(_dump_tasks, loop, folder)
        except RuntimeError:
            pass


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    _event(item, "start", "setup")
    timer = threading.Timer(30, _stalled, args=(item,))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        _event(item, "finish", "finished")


def pytest_runtest_setup(item):
    _event(item, "phase", "setup")


def pytest_runtest_call(item):
    _event(item, "phase", "call")


def pytest_runtest_teardown(item):
    _event(item, "phase", "teardown")
