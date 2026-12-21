"""Main's application lifetime state owned by one object.

Admission, auxiliary tasks, the child supervisor and the uvicorn handle were
independent ``server.py`` globals rebound from the lifespan and setters.
``ApplicationState`` is now their single owner; ``server.py`` reads
``_application_state.<field>`` at call time and the legacy ``server._name``
attributes are descriptor aliases (see ``exo.runtime.state_aliases``).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakValueDictionary

from exo.runtime.background_tasks import BackgroundTasks


# Legacy ``server`` attribute -> ``ApplicationState`` field.
LEGACY_ATTRIBUTES: dict[str, str] = {
    "_application_tasks": "tasks",
    "_generation_admission_lock": "admission_lock",
    "_agent_supervisor": "agent_supervisor",
    "_server_ref": "server_ref",
    "_child_control_locks": "child_control_locks",
}


@dataclass
class ApplicationState:
    # Auxiliary tasks and schedulers; ``tasks.stopping`` rejects new launches.
    tasks: BackgroundTasks = field(default_factory=BackgroundTasks)
    # Shared by launch admission and shutdown: once shutdown holds it, every
    # earlier launch is registered and every later one sees ``stopping``.
    admission_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Durable child supervisor; created in the lifespan, ``None`` outside it.
    agent_supervisor: Any = None
    # Holds the running uvicorn.Server for shutdown requests.
    server_ref: list = field(default_factory=list)
    # Per-run child share/resume locks; weak so idle runs leave no entry.
    child_control_locks: WeakValueDictionary = field(default_factory=WeakValueDictionary)
