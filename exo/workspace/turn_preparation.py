"""Workspace recovery/Canvas preparation around one provider turn.

The caller owns admission, authorization, exact-run events and provider lifetime.
This module owns preparation deadlines, capture cancellation signals and recovery
finalization ordering. It imports neither the root server nor application state.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextvars
import threading
import time
from typing import Any

from exo.workspace.canvas_workspace import ensure_canvas_workspace
from exo.workspace.workspace_safety import (
    SnapshotAbandoned, capture_workspace_snapshot, default_recovery_root,
    finalize_workspace_snapshot,
)


async def _finalize_before_cancellation(snapshot, conversation_id: int) -> dict:
    """Defer caller cancellation until the private filesystem worker exits.

    Cancelling an asyncio thread awaiter does not stop its OS thread. Keep the
    executor future private and shield each await, including after repeated
    cancellation. There is no child task for loop teardown to cancel. Envelope
    exceptions inside the thread so its own CancelledError cannot be confused
    with a cancellation of the caller (and retains its original identity).
    """
    def worker():
        try:
            return True, finalize_workspace_snapshot(snapshot)
        except BaseException as exc:
            return False, exc

    # Preserve to_thread's context propagation without a cancellable child task.
    context = contextvars.copy_context()
    work = asyncio.get_running_loop().run_in_executor(None, context.run, worker)
    cancellation = None
    while True:
        try:
            succeeded, outcome = await asyncio.shield(work)
            break
        except asyncio.CancelledError as exc:
            if cancellation is None:
                cancellation = exc
            if work.done():
                succeeded, outcome = work.result()
                break

    if not succeeded:
        if cancellation is None or not isinstance(outcome, (Exception, asyncio.CancelledError)):
            raise outcome
        if isinstance(outcome, Exception):
            # Ordinary failures stay advisory, but must still be observed when
            # cancellation prevents the caller from receiving a report.
            print(f"[WORKSPACE-SAFETY] Change report failed for conv={conversation_id}: {outcome!r}")
    if cancellation is not None:
        raise cancellation
    return outcome


async def run_prepared_turn(
    project_dir: str | None, *, conversation_id: int,
    generation_id: int | None, recovery_enabled: bool, canvas_enabled: bool,
    snapshot_timeout: float, canvas_guidance: str,
    on_preparing: Callable[..., Awaitable[None]],
    on_report: Callable[[dict], Awaitable[None]],
    run_provider: Callable[[], Awaitable[None]],
    timed_await: Callable[[str, Awaitable[Any]], Awaitable[Any]],
) -> None:
    """Finish before-image capture before provider work; finalize before return.

    Callbacks preserve the caller's exact-run routing/timing and are awaited in
    order. Snapshot unavailability is advisory; cancellation propagates. Worker
    cancellation signals capture to abandon its result; it is not thread exit.
    The caller retains its generation lease through this entire operation.
    """
    snapshot = None
    # Each preparation step has its own clock. The recovery snapshot is a safety
    # net: on expiry the agent launches with partial or no coverage instead of
    # failing the turn, and it never consumes the history-preparation budget.
    snapshot_limit = max(0.01, float(snapshot_timeout))

    async def _bounded_workspace_preparation(function, *args, phase, label, limit,
                                             stop_event=None, **kwargs):
        started = time.monotonic()
        if stop_event is not None:
            kwargs["stop_event"] = stop_event
        work = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        try:
            while True:
                remaining = limit - (time.monotonic() - started)
                if remaining <= 0:
                    if stop_event is not None:
                        stop_event.set()
                    raise TimeoutError(f"{label} exceeded {limit:g}s")
                done, _ = await asyncio.wait({work}, timeout=min(10, remaining))
                if done:
                    return work.result()
                await on_preparing(phase, f"{label} ({int(time.monotonic() - started)}s elapsed)…")
        finally:
            # Cancellation stops awaiting the worker. A snapshot worker sees
            # stop_event and discards its capture rather than recording files
            # the launched agent may already be editing.
            if not work.done():
                if stop_event is not None:
                    stop_event.set()
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)

    if project_dir and recovery_enabled:
        await on_preparing(
            "workspace_snapshot",
            "Preparing workspace recovery snapshot…",
        )
        recovery_root = default_recovery_root()
        snapshot_started = time.perf_counter()
        snapshot_stop = threading.Event()
        try:
            snapshot = await timed_await("safety_capture", _bounded_workspace_preparation(
                capture_workspace_snapshot,
                project_dir,
                recovery_root,
                conversation_id=conversation_id,
                generation_id=generation_id,
                # The capture stops starting new files at the soft deadline and
                # writes an honest partial manifest; the hard limit leaves room
                # for in-flight reads to finish.
                deadline=time.monotonic() + snapshot_limit,
                stop_event=snapshot_stop,
                phase="workspace_snapshot",
                label="Preparing workspace recovery snapshot",
                limit=snapshot_limit + min(15.0, max(0.5, snapshot_limit * 0.25)),
            ))
        except (TimeoutError, SnapshotAbandoned):
            snapshot = None
            elapsed_ms = int((time.perf_counter() - snapshot_started) * 1000)
            print(f"[WORKSPACE-SAFETY] Snapshot timed out for conv={conversation_id} after {elapsed_ms / 1000:.1f}s; launching without recovery")
            await on_preparing(
                "launching",
                f"Workspace recovery unavailable (snapshot timed out after {elapsed_ms / 1000:.0f}s) · launching agent…",
                preparation_ms=elapsed_ms,
            )
        except Exception as exc:
            print(f"[WORKSPACE-SAFETY] Snapshot failed for conv={conversation_id}: {exc!r}")
            elapsed_ms = int((time.perf_counter() - snapshot_started) * 1000)
            await on_preparing(
                "launching",
                "Workspace recovery unavailable · launching agent…",
                preparation_ms=elapsed_ms,
            )
        else:
            elapsed_ms = int((time.perf_counter() - snapshot_started) * 1000)
            recovery_stats = getattr(snapshot, "stats", None) or {}
            skipped = recovery_stats.get("skipped_count", 0)
            if snapshot is None:
                status_text = "Workspace recovery unavailable · launching agent…"
            elif skipped:
                limit_note = "; time limit reached" if recovery_stats.get("deadline_reached") else ""
                status_text = f"Workspace recovery partial ({skipped} files skipped{limit_note}; {elapsed_ms / 1000:.1f}s) · launching agent…"
            else:
                reused = recovery_stats.get("files_reused", 0)
                reuse_note = f"; reused {reused} files" if reused else ""
                status_text = f"Workspace protected ({elapsed_ms / 1000:.1f}s{reuse_note}) · launching agent…"
            await on_preparing(
                "launching",
                status_text,
                preparation_ms=elapsed_ms,
                recovery_stats=recovery_stats,
            )
    else:
        await on_preparing("launching", "Launching agent…")

    try:
        if canvas_enabled and project_dir:
            try:
                await timed_await("canvas_preparation", _bounded_workspace_preparation(
                    ensure_canvas_workspace, project_dir, canvas_guidance,
                    phase="canvas_workspace", label="Preparing Canvas workspace",
                    limit=snapshot_limit,
                ))
            except TimeoutError as exc:
                # Canvas guidance is advisory; a slow disk must not fail the turn.
                print(f"[CANVAS] {exc} for conv={conversation_id}; launching without refreshed Canvas guidance")
        await timed_await("provider_handler", run_provider())
    finally:
        if snapshot is not None:
            try:
                report = await timed_await("finalize", _finalize_before_cancellation(snapshot, conversation_id))
                if report.get("changed_count") or report.get("warnings"):
                    await on_report(report)
            except Exception as exc:
                print(f"[WORKSPACE-SAFETY] Change report failed for conv={conversation_id}: {exc!r}")
