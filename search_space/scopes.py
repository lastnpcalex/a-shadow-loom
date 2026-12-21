"""Ephemeral server-issued history capabilities; never trust caller-supplied paths."""
from dataclasses import dataclass
import asyncio
import hashlib
import secrets
import threading
import time
from pathlib import Path

from .index import workspace_key


@dataclass(frozen=True)
class HistoryScope:
    conversation_id: int
    workspace_key: str
    local: bool
    run_id: str | None
    expires_at: float
    source_id: str
    client_instance_id: str | None


# A run-bound capability must outlive the turn task that minted it, and a
# generation can run for hours. Expiry is the only thing that retires it.
RUN_SCOPE_TTL = 12 * 60 * 60

_scopes: dict[str, HistoryScope] = {}
_lock = threading.Lock()


def issue_scope(conversation_id: int, workspace: str, *, local: bool = False,
                run_id: str | None = None, client_instance_id: str | None = None) -> str:
    from exo.core import database as db
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    try:
        owner = asyncio.current_task()
    except RuntimeError:
        owner = None
    # Long turns retain their scope until task completion. Unowned configuration
    # probes receive a short-lived scope, never a permanent server credential.
    # A provider run outlives the task that configures it. Goose mints this
    # capability while building the turn's MCP environment, then keeps running
    # after that configuration returns, so revoking on the minting task's
    # completion killed the capability mid-turn and every publish failed as
    # 'already-finished' while the generation was still live. Run-bound scopes
    # now expire on a clock; the publication route still proves the run is live
    # before anything is written, so a leftover token for a finished turn can
    # only ever ask about a dead run id.
    with _lock:
        now = time.time()
        for key in [key for key, scope in _scopes.items() if scope.expires_at <= now]:
            _scopes.pop(key, None)
        run_id = str(run_id or "").strip() or None
        task_bound = owner is not None and run_id is None
        _scopes[digest] = HistoryScope(int(conversation_id), workspace_key(workspace),
                                      bool(local), run_id,
                                      float("inf") if task_bound else now + (RUN_SCOPE_TTL if run_id else 900),
                                      hashlib.sha256(str(Path(db.DB_PATH).expanduser().resolve()).encode()).hexdigest(),
                                      client_instance_id)
    if task_bound:
        owner.add_done_callback(lambda _: revoke_scope(token))
    return token


def resolve_scope(token: str) -> HistoryScope | None:
    if not isinstance(token, str) or not token or len(token) > 256:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    with _lock:
        scope = _scopes.get(digest)
        if scope and scope.expires_at > time.time():
            return scope
        _scopes.pop(digest, None)
    return None


def revoke_scope(token: str) -> None:
    with _lock:
        _scopes.pop(hashlib.sha256(token.encode()).hexdigest(), None)
