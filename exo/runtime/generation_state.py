"""Process-wide generation registries owned by one object.

Main previously kept these as fifteen independent module globals and
forwarded each one into helpers.  ``GenerationState`` is now their single
owner; ``server.py`` reads ``_generation_state.<field>`` at call time.

``install_module_aliases`` keeps the historical ``server._name`` attributes
as data descriptors over the state, so ``monkeypatch.setattr(server, name,
...)`` and ``server._name[...] = ...`` keep reaching the live registry.  The
legacy names are deliberately absent from the module namespace: a bare-name
read inside ``server.py`` would bypass the descriptor and see a stale object.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from exo.runtime.event_router import EventSequencer, SubscriptionRouter
from exo.runtime.state_aliases import install_state_aliases


MAX_RECENT_GENERATIONS = 128

# Legacy ``server`` attribute -> ``GenerationState`` field.
LEGACY_ATTRIBUTES: dict[str, str] = {
    "_active_generations": "active_generations",
    "_gen_seq": "gen_seq",
    "_active_claude_procs": "active_claude_procs",
    "_active_goose_procs": "active_goose_procs",
    "_active_websockets": "active_websockets",
    "_event_router": "event_router",
    "_event_sequencer": "event_sequencer",
    "_stream_state": "stream_state",
    "_pending_hook_permissions": "pending_hook_permissions",
    "_auto_approve_permissions": "auto_approve_permissions",
    "_permission_rules": "permission_rules",
    "_generation_snapshots": "generation_snapshots",
    "_recent_generations": "recent_generations",
    "_MAX_RECENT_GENERATIONS": "max_recent_generations",
    "_queued_generation_dispatch_lock": "queued_dispatch_lock",
}


@dataclass
class GenerationState:
    # Active generation tasks keyed by (conv_id, parent_id, seq). CC mode
    # allows one per conversation; Weave/OODA allow several on one parent.
    active_generations: dict[tuple[int, int | None, int], asyncio.Task] = field(default_factory=dict)
    # Monotonic counter for unique generation keys.
    gen_seq: int = 0
    # Provider subprocesses kept for cancellation.
    active_claude_procs: dict[int, Any] = field(default_factory=dict)
    active_goose_procs: dict[int, Any] = field(default_factory=dict)
    # Every client socket watching a conversation.
    active_websockets: dict[int, set] = field(default_factory=dict)
    # Explicit run subscriptions; a conversation socket is not implicitly
    # subscribed to every generation in that conversation.
    event_router: SubscriptionRouter = field(default_factory=SubscriptionRouter)
    event_sequencer: EventSequencer = field(default_factory=EventSequencer)
    # Per-conversation last-event tracker for /api/debug/stream-state.
    stream_state: dict[int, dict] = field(default_factory=dict)
    # Hook permission requests: request_id -> {event, response, conv_id}.
    pending_hook_permissions: dict[str, dict] = field(default_factory=dict)
    # Branch-generation approvals keyed by (conversation id, scope), then an
    # exact request fingerprint.
    auto_approve_permissions: dict[tuple[int, str], set[str]] = field(default_factory=dict)
    # Session-local grants: outlive a generation, not a server restart.
    permission_rules: dict[str, dict] = field(default_factory=dict)
    # Live snapshots that survive socket disconnects, keyed like
    # ``active_generations`` and updated on every stream event.
    generation_snapshots: dict[tuple[int, int | None, int], dict] = field(default_factory=dict)
    recent_generations: dict[tuple[int, int], dict] = field(default_factory=dict)
    max_recent_generations: int = MAX_RECENT_GENERATIONS
    queued_dispatch_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def next_generation_seq(self) -> int:
        self.gen_seq += 1
        return self.gen_seq


def install_module_aliases(module_name: str) -> None:
    """Expose ``LEGACY_ATTRIBUTES`` on ``module_name`` as descriptors over
    its ``_generation_state``."""
    install_state_aliases(module_name, "_generation_state", GenerationState, LEGACY_ATTRIBUTES)
