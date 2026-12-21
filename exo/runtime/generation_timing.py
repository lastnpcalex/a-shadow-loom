"""Content-free monotonic timings for Loom-owned generation boundaries.

Spans do not measure native MCP/provider internals. Overlapping spans are
independent measurements, never additive totals. A terminal provider result is
not provider exit: callers mark provider_exit_acknowledged only after teardown
acknowledgement, and lease_released only after the actual release.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import logging
import re
import time
from types import MappingProxyType


IDENTITY_FIELDS = frozenset({
    "instance_id", "conversation_id", "run_id", "parent_id", "loom_thread_id",
})
STAGES = frozenset({
    "launch_admitted", "task_started", "safety_capture", "canvas_preparation",
    "provider_handler", "first_provider_event", "finalize",
    "provider_exit_acknowledged", "lease_released",
    # Turn-start milestones inside provider_handler. Consecutive milestones
    # bound Loom context work, process spawn and native setup separately.
    # Only harnesses that report a boundary mark it; absence is not zero.
    "context_prepared", "provider_spawned", "native_initialized",
    "context_admitted", "native_session_ready", "required_tools_checked",
    "turn_submitted",
})
STATUSES = frozenset({"ok", "error", "cancelled"})
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_logger = logging.getLogger(__name__)


def _log_record(record: dict) -> None:
    _logger.info("generation_timing %s", json.dumps(record, sort_keys=True))


def _validate(stage: str, status: str = "ok") -> None:
    if stage not in STAGES:
        raise ValueError("Unknown generation timing stage")
    if status not in STATUSES:
        raise ValueError("Unknown generation timing status")


@dataclass(frozen=True)
class GenerationTiming:
    """One run, with seconds from ``clock`` and milliseconds in sink records.

    Identity is copied and frozen; emitted records contain ordinary dicts.
    Only bounded identifier strings, nonnegative integer IDs and None are
    accepted. Callers must supply IDs, never prompt/content/path values.
    The synchronous sink receives a fresh record and cannot fail generation.
    No records or global run history are retained here.
    """

    identity: Mapping[str, str | int | None]
    clock: Callable[[], float] = field(default=time.perf_counter, repr=False, kw_only=True)
    sink: Callable[[dict], None] = field(default=_log_record, repr=False, kw_only=True)
    _started: float = field(init=False, repr=False)

    def __post_init__(self) -> None:
        identity = dict(self.identity)
        if identity.keys() - IDENTITY_FIELDS:
            raise ValueError("Unknown generation timing identity field")
        for value in identity.values():
            if value is None or (type(value) is int and value >= 0):
                continue
            if type(value) is str and _IDENTIFIER.fullmatch(value):
                continue
            raise ValueError("Generation timing identity must contain only bounded identifiers")
        object.__setattr__(self, "identity", MappingProxyType(identity))
        object.__setattr__(self, "_started", self.clock())

    def _emit(self, stage: str, status: str, now: float, *, started: float | None = None) -> None:
        record = {
            "event": "generation_timing",
            "kind": "milestone" if started is None else "span",
            "identity": dict(self.identity),
            "stage": stage,
            "status": status,
            "elapsed_ms": max(0.0, (now - self._started) * 1000),
        }
        if started is not None:
            record["duration_ms"] = max(0.0, (now - started) * 1000)
        try:
            self.sink(record)
        except BaseException:
            # Even a sink's cancellation/system exception must not replace the
            # generation's own outcome or exception. Do not log exception text.
            pass

    def mark(self, stage: str, status: str = "ok") -> None:
        _validate(stage, status)
        self._emit(stage, status, self.clock())

    @contextmanager
    def span(self, stage: str) -> Iterator[None]:
        _validate(stage)
        started = self.clock()
        status = "ok"
        try:
            yield
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except BaseException:
            status = "error"
            raise
        finally:
            self._emit(stage, status, self.clock(), started=started)


_current_timing: ContextVar[GenerationTiming | None] = ContextVar("generation_timing", default=None)


def get_current_timing() -> GenerationTiming | None:
    return _current_timing.get()


def bind_task_timing(timing: GenerationTiming | None) -> None:
    """Bind for the rest of the calling task, at the top of its own coroutine.

    Each asyncio task runs in a copied context, so the binding ends with the
    task and never reaches its creator or sibling runs. ``None`` still binds:
    a run launched from inside another run must not inherit its timeline.
    """
    _current_timing.set(timing)


def mark_current(stage: str) -> None:
    """Mark ``stage`` on the bound run, if any; adapters stay Main-independent."""
    timing = _current_timing.get()
    if timing is not None:
        timing.mark(stage)


@contextmanager
def use_generation_timing(timing: GenerationTiming) -> Iterator[GenerationTiming]:
    """Bind only this context; child asyncio tasks inherit the binding normally."""
    token = _current_timing.set(timing)
    try:
        yield timing
    finally:
        _current_timing.reset(token)
