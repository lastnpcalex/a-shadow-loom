"""Workspace-scoped Mycelial Swarm manager and Pareto + Quota model selector.

Wraps the three Swarm skills (`swarm`, `swarm-monitor`, `swarm-narrator`) into a
harness-invariant coordination layer backed by Loom's WAL SQLite database and
durable `AgentSupervisor` child runs. Any conversation in the same workspace can
inspect, launch, or interact with the workspace's swarm via `/swarm`, the
`loom-agent-control` MCP tools, or the browser's Mycelial UI.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
import uuid

from exo.core.exo_state import state_path
from exo.runtime import swarm_land

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS swarms (
    swarm_id TEXT PRIMARY KEY,
    workspace_key TEXT NOT NULL,
    project_dir TEXT NOT NULL,
    conversation_id INTEGER,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    swarm_dir TEXT NOT NULL,
    base_sha TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_swarms_workspace ON swarms(workspace_key, updated_at DESC);

CREATE TABLE IF NOT EXISTS swarm_members (
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'worker',
    added_by TEXT NOT NULL DEFAULT 'coordinator',
    model TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    effort TEXT,
    workspace_mode TEXT NOT NULL DEFAULT 'inherit',
    worktree_path TEXT,
    state TEXT NOT NULL DEFAULT 'waiting',
    mentions_only INTEGER NOT NULL DEFAULT 1,
    wait_since INTEGER NOT NULL DEFAULT 0,
    last_read_seq INTEGER NOT NULL DEFAULT 0,
    last_post_seq INTEGER,
    last_post_at REAL,
    current_run_id TEXT,
    fork_from TEXT,
    brief TEXT NOT NULL DEFAULT '',
    base_sha TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (swarm_id, name)
);
CREATE INDEX IF NOT EXISTS idx_swarm_members_run ON swarm_members(current_run_id);

CREATE TABLE IF NOT EXISTS swarm_channels (
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    topic TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'coordinator',
    archived INTEGER NOT NULL DEFAULT 0,
    subscribers TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    PRIMARY KEY (swarm_id, channel)
);

CREATE TABLE IF NOT EXISTS swarm_posts (
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    sender TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'main',
    text TEXT NOT NULL,
    mentions TEXT NOT NULL DEFAULT '[]',
    refs TEXT NOT NULL DEFAULT '[]',
    kind TEXT NOT NULL DEFAULT 'post',
    created_at REAL NOT NULL,
    PRIMARY KEY (swarm_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_swarm_posts_channel ON swarm_posts(swarm_id, channel, seq);
"""

# Columns added after the first release; CREATE TABLE IF NOT EXISTS does not
# add them to existing databases.
_ADDED_COLUMNS = (
    ("swarms", "base_sha", "TEXT"),
    ("swarm_members", "base_sha", "TEXT"),
)
# Per-call `add` fan-out ceiling. Concurrency is bounded separately by the
# AgentSupervisor; extra workers queue rather than run.
_MAX_SHARDS_PER_ADD = 32

_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.-])@(#?[A-Za-z0-9_][A-Za-z0-9_-]*)")
_SEQ_REF_RE = re.compile(r"(?<![A-Za-z0-9_&/#])#([1-9]\d{0,4})(?![A-Za-z0-9_])")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_DONE_TOKEN_RE = re.compile(r"(?:^|\s)\[done\](?=\s|$|:|[-—.,!])", re.IGNORECASE)
_VERIFIER_NAME_RE = re.compile(r"^(?:verifier|reviewer|auditor|checker|qa)(?:[-_][a-z0-9_-]+)?$")
_VALID_SWARM_ACTIONS = frozenset(
    {
        "status", "models", "list", "add", "model", "kill",
        "title", "channel", "archive", "clear", "reset",
        "reopen", "unarchive", "fork", "delete", "land",
    }
)

# Name hints are used only for routes the Pareto leaderboard has not measured.
_FAST_MODEL_RE = re.compile(r"(?:^|[^a-z0-9])(flash|mini|haiku|nano|lite|small|fast)(?:$|[^a-z0-9])")
_CHEAP_PAID_MODEL_RE = re.compile(r"(?:^|[^a-z0-9])(flash|mini|haiku|nano|lite|small)(?:$|[^a-z0-9])")
_HEAVY_MODEL_RE = re.compile(
    r"(?:^|[^a-z0-9])(opus|astra|argon|carbon|fable|pro|xhigh|max)(?:$|[^a-z0-9])"
)
_CARBON_MODEL_RE = re.compile(r"(?:^|[^a-z0-9])carbon(?:$|[^a-z0-9])")
_FABLE_MODEL_RE = re.compile(r"(?:^|[^a-z0-9])fable(?:$|[^a-z0-9])")
_EXOGOO_MODEL_RE = re.compile(r"^gemini:(?:claude-|gpt-)")
_CARBON_SWARM_CAUTION = (
    "Caution: Antigravity Carbon models in parallel swarms risk AGY account bans; use sparingly."
)
_FABLE_TIER_CAUTION = (
    "Not available at standard Claude subscription tiers — verify plan entitlement before use."
)
_PAID_TIER_CAUTION = (
    "Paid per-token model above cheapest flash/grinder tier — restricted in swarms."
)
_UNRANKED_NOTE = "No Pareto leaderboard row — ranked below measured models."
_LOCAL_NOTE = "Local hardware (not on the Pareto leaderboard)."
# Tier bands are ratios of the live leaderboard's top AA score, so they keep
# working when the index rescales; cost is OpenRouter $/1M (3:1 blend).
_HEAVY_AA_RATIO = 0.82
_GRINDER_AA_RATIO = 0.52
_CHEAP_COST_PER_M = 1.0
_UNUSABLE_QUOTA_STATUSES = frozenset({"exhausted", "unavailable", "restricted"})


def normalize_workspace_key(project_dir: str | Path | None) -> str:
    raw = str(project_dir or ".").strip() or "."
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(os.path.normpath(resolved))


def _sanitize_child_harness(harness: str | None) -> str:
    h = str(harness or "").strip().lower()
    if not h or h == "weave":
        return "claude"
    return h


def _infer_harness_for_model(model: str, fallback: str = "claude") -> str:
    safe_fb = _sanitize_child_harness(fallback)
    low = str(model or "").strip().lower()
    if not low:
        return safe_fb
    if low.startswith("openrouter:"):
        return "openrouter"
    if low.startswith("goose:"):
        return "goose"
    if low.startswith("gemini") or "antigravity" in low:
        return "gemini"
    if low.endswith(".gguf") or low.startswith("llama:"):
        return "local"
    if low.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "codex"
    if low.startswith(("claude-", "sonnet", "opus", "haiku", "fable")):
        return "claude"
    if "/" in low:
        return "openrouter"
    return safe_fb


def _provider_key_for_harness(harness: str) -> str:
    h = str(harness or "").lower()
    if h in {"claude", "claude_code"}:
        return "claude"
    if h in {"codex", "codex_app_server"}:
        return "codex"
    if h in {"gemini", "agy", "antigravity"}:
        return "antigravity"
    if h == "openrouter":
        return "openrouter"
    return h


def _provider_key_for_model(model: str, harness: str) -> str:
    low = str(model or "").strip().lower()
    if low.startswith(("openrouter:", "goose:openrouter:")) or ":openrouter:" in low:
        return "openrouter"
    pkey = _provider_key_for_harness(harness)
    if pkey == "antigravity":
        return "antigravity_exogoo" if _EXOGOO_MODEL_RE.match(low) else "antigravity_gemini"
    return pkey


def _caution_for_model(model: str, label: str = "", harness: str = "") -> str | None:
    low = str(model or "").strip().lower()
    stripped = low.split(":", 1)[-1]
    low_label = f"{low} {label or ''}".lower()
    eff_harness = harness or _infer_harness_for_model(low)
    if _FABLE_MODEL_RE.search(stripped):
        return _FABLE_TIER_CAUTION
    if eff_harness in {"gemini", "agy", "antigravity"} and _CARBON_MODEL_RE.search(low_label):
        return _CARBON_SWARM_CAUTION
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _classify_tier(
    aa: float | None,
    cost: float | None,
    top_aa: float | None,
    low_label: str,
    effort: str,
) -> tuple[str, bool]:
    """Return (tier, is_grinder) from Pareto AA/cost; name hints only for unmeasured routes.

    Measured: AA >= `_HEAVY_AA_RATIO` x top AA is `heavy_author`; AA <= `_GRINDER_AA_RATIO`
    x top AA, or a cheap (<= `_CHEAP_COST_PER_M`) model below the heavy band, is a grinder;
    everything between is the `bounded_author_or_verifier` workhorse band.
    """
    if aa is not None and top_aa:
        if aa >= _HEAVY_AA_RATIO * top_aa:
            return "heavy_author", False
        if aa <= _GRINDER_AA_RATIO * top_aa or (cost is not None and 0.0 <= cost <= _CHEAP_COST_PER_M):
            return "monitor_or_narrator", True
        return "bounded_author_or_verifier", False
    if _FAST_MODEL_RE.search(low_label) or effort in {"minimal", "low"}:
        return "monitor_or_narrator", True
    if _HEAVY_MODEL_RE.search(low_label):
        return "heavy_author", False
    return "bounded_author_or_verifier", False


_SCORER_FOR_TIER = {
    "heavy_author": "heavy_author",
    "bounded_author_or_verifier": "bounded_author_or_verifier",
    "monitor_or_narrator": "grinder",
}


def _tier_scores(aa_norm: float, status: str, cost: float | None, quota_frac: float) -> dict[str, float]:
    """Per-role Pareto + quota scores.

    Heavy ranks by AA, frontier status and quota; the workhorse band adds cost
    efficiency; grinders weigh low cost and remaining quota most.
    """
    status_bonus = {"frontier": 1.0, "dent": 0.5}.get(status, 0.0)
    cost_eff = 1.0 / (1.0 + cost) if cost is not None else 0.5
    return {
        "heavy_author": 60.0 * aa_norm + 12.0 * status_bonus + 20.0 * quota_frac,
        "bounded_author_or_verifier": (
            45.0 * aa_norm + 12.0 * status_bonus + 20.0 * cost_eff + 20.0 * quota_frac
        ),
        "grinder": 25.0 * aa_norm + 12.0 * status_bonus + 25.0 * cost_eff + 26.0 * quota_frac,
    }


def _extract_refs(text: str) -> list[int]:
    refs: list[int] = []
    for match in _SEQ_REF_RE.finditer(text or ""):
        try:
            val = int(match.group(1))
            if val > 0 and val not in refs:
                refs.append(val)
        except ValueError:
            continue
    return refs


def _resolve_mentions(
    text: str,
    members: list[dict[str, Any]],
    channels: list[dict[str, Any]],
    sender: str,
) -> tuple[list[str], list[str]]:
    """Return (raw_tokens, resolved_member_names) from @mentions in `text`."""
    raw_tokens: list[str] = []
    for match in _MENTION_RE.finditer(text or ""):
        tok = match.group(1).lower()
        if tok not in raw_tokens:
            raw_tokens.append(tok)

    active_members = [m for m in members if m.get("state") != "killed"]
    by_name = {m["name"].lower(): m["name"] for m in active_members}
    channel_map = {
        c["channel"].lower(): json.loads(c["subscribers"])
        if isinstance(c.get("subscribers"), str)
        else list(c.get("subscribers") or [])
        for c in channels
        if not c.get("archived")
    }

    resolved: list[str] = []

    def _add(target: str) -> None:
        if target and target != sender and target not in resolved:
            resolved.append(target)

    for tok in raw_tokens:
        if tok == "all":
            for m in active_members:
                if m["role"] not in {"narrator", "monitor"}:
                    _add(m["name"])
            continue
        if tok.startswith("#"):
            ch_name = tok[1:]
            subs = channel_map.get(ch_name, [])
            if ch_name == "main" or "*" in subs:
                if ch_name == "main" or ch_name in channel_map:
                    for m in active_members:
                        if m["role"] not in {"narrator", "monitor"}:
                            _add(m["name"])
            else:
                for sub in subs:
                    sub_low = str(sub).lower()
                    if sub_low in by_name:
                        _add(by_name[sub_low])
            continue
        if tok in by_name:
            _add(by_name[tok])
            continue
        # Prefix match for sharded groups: @parser wakes parser-1..parser-k
        prefix = f"{tok}-"
        for m_low, m_real in by_name.items():
            if m_low.startswith(prefix) and m_low[len(prefix):].isdigit():
                _add(m_real)

    return raw_tokens, resolved


class SwarmManager:
    """Durable workspace-scoped manager for Loom Mycelium Swarms."""

    def __init__(
        self,
        *,
        database_fn,
        get_agent_supervisor_fn,
        ensure_agent_supervisor_fn=None,
        canonical_picker_catalog_fn=None,
        subagent_models_fn=None,
        resolve_agent_target_fn=None,
        ws_broadcast_fn=None,
    ) -> None:
        self._database_fn = database_fn
        self._get_supervisor_fn = get_agent_supervisor_fn
        self._ensure_supervisor_fn = ensure_agent_supervisor_fn
        self._catalog_fn = canonical_picker_catalog_fn
        self._subagent_models_fn = subagent_models_fn
        self._resolve_target_fn = resolve_agent_target_fn
        self._ws_broadcast_fn = ws_broadcast_fn
        self._schema_ready = False
        self._bound_loop: asyncio.AbstractEventLoop | None = None
        self._loop_locks: dict[str, asyncio.Lock] = {}
        self._wake_events: dict[str, asyncio.Event] = {}
        self._narrator_tasks: dict[str, asyncio.Task] = {}
        self._last_monitor_tick: dict[str, float] = {}
        self._catalog_cache: tuple[Any, float, list[dict[str, Any]]] | None = None
        self._ticking = False

    def _ensure_loop_sync(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._bound_loop is not loop:
            self._bound_loop = loop
            self._schema_ready = False
            self._wake_events = {}
            self._loop_locks = {}

    def _get_lock(self, name: str) -> asyncio.Lock:
        self._ensure_loop_sync()
        lock = self._loop_locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            self._loop_locks[name] = lock
        return lock

    @property
    def _lock(self) -> asyncio.Lock:
        return self._get_lock("board")

    @property
    def _launch_lock(self) -> asyncio.Lock:
        return self._get_lock("launch")

    @property
    def _git_lock(self) -> asyncio.Lock:
        return self._get_lock("git")

    @property
    def _view_lock(self) -> asyncio.Lock:
        return self._get_lock("view")

    @property
    def _schema_lock(self) -> asyncio.Lock:
        return self._get_lock("schema")

    def _event_for(self, swarm_id: str) -> asyncio.Event:
        self._ensure_loop_sync()
        ev = self._wake_events.get(swarm_id)
        if ev is None:
            ev = asyncio.Event()
            self._wake_events[swarm_id] = ev
        return ev

    def _pulse_wake(self, swarm_id: str) -> None:
        ev = self._event_for(swarm_id)
        ev.set()
        ev.clear()

    async def _db(self):
        self._ensure_loop_sync()
        db_mod = self._database_fn()
        conn = await db_mod.get_db()
        if not self._schema_ready:
            async with self._schema_lock:
                if not self._schema_ready:
                    await conn.executescript(SCHEMA)
                    for table, column, decl in _ADDED_COLUMNS:
                        cols = {r[1] for r in await conn.execute_fetchall(f"PRAGMA table_info({table})")}
                        if column not in cols:
                            await conn.executescript(f"ALTER TABLE {table} ADD COLUMN {column} {decl};")
                    self._schema_ready = True
        return db_mod, conn

    async def _broadcast_update(self, swarm: dict[str, Any], event_kind: str = "swarm_updated") -> None:
        if not self._ws_broadcast_fn:
            return
        payload = {
            "type": event_kind,
            "swarm_id": swarm["swarm_id"],
            "workspace_key": swarm["workspace_key"],
            "project_dir": swarm["project_dir"],
            "conversation_id": swarm.get("conversation_id"),
            "title": swarm.get("title") or "",
            "status": swarm.get("status") or "active",
            "updated_at": time.time(),
        }
        try:
            await self._ws_broadcast_fn(payload)
        except Exception:
            log.debug("Swarm websocket broadcast skipped", exc_info=True)

    # ── Lookup & Lifecycle ──

    async def get_swarm(self, swarm_id: str) -> dict[str, Any] | None:
        _db_mod, conn = await self._db()
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarms WHERE swarm_id = ?", (str(swarm_id),)
        )
        return dict(rows[0]) if rows else None

    async def get_workspace_swarm(
        self,
        project_dir: str,
        *,
        conversation_id: int | None = None,
        create: bool = False,
        default_model: str = "",
        default_harness: str = "claude",
    ) -> dict[str, Any] | None:
        db_mod, conn = await self._db()
        wkey = normalize_workspace_key(project_dir)
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarms WHERE workspace_key = ? AND status != 'archived' "
            "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1",
            (wkey,),
        )
        if rows:
            swarm = dict(rows[0])
            if conversation_id and not swarm.get("conversation_id"):
                await conn.execute(
                    "UPDATE swarms SET conversation_id = ?, updated_at = ? WHERE swarm_id = ?",
                    (int(conversation_id), time.time(), swarm["swarm_id"]),
                )
                swarm["conversation_id"] = int(conversation_id)
            return swarm
        if not create:
            return None
        return await self.create_swarm(
            project_dir,
            conversation_id=conversation_id,
            default_model=default_model,
            default_harness=default_harness,
        )

    async def list_swarms(
        self,
        project_dir: str | None = None,
        *,
        status: str | None = None,
        include_archived: bool = True,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        _db_mod, conn = await self._db()
        bounded_limit = max(1, min(int(limit or 50), 200))
        status_filter = str(status or "").strip().lower()
        clauses: list[str] = []
        params: list[Any] = []
        if project_dir:
            clauses.append("workspace_key = ?")
            params.append(normalize_workspace_key(project_dir))
        if status_filter and status_filter != "all":
            clauses.append("status = ?")
            params.append(status_filter)
        elif not include_archived:
            clauses.append("status != 'archived'")
        where_sql = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        params.append(bounded_limit)
        rows = await conn.execute_fetchall(
            f"SELECT * FROM swarms {where_sql}ORDER BY updated_at DESC LIMIT ?",
            tuple(params),
        )
        swarms = [dict(r) for r in rows]
        if not swarms:
            return []

        sids = [s["swarm_id"] for s in swarms]
        placeholders = ",".join("?" for _ in sids)
        post_stats: dict[str, tuple[int, int]] = {}
        prows = await conn.execute_fetchall(
            f"SELECT swarm_id, COUNT(*) AS post_count, COALESCE(MAX(seq), 0) AS latest_seq "
            f"FROM swarm_posts WHERE swarm_id IN ({placeholders}) GROUP BY swarm_id",
            tuple(sids),
        )
        for pr in prows:
            post_stats[pr["swarm_id"]] = (int(pr["post_count"] or 0), int(pr["latest_seq"] or 0))

        member_stats: dict[str, tuple[int, int, int]] = {}
        mrows = await conn.execute_fetchall(
            f"SELECT swarm_id, COUNT(*) AS total_members, "
            f"SUM(CASE WHEN state != 'killed' THEN 1 ELSE 0 END) AS active_members, "
            f"SUM(CASE WHEN state = 'working' THEN 1 ELSE 0 END) AS working_members "
            f"FROM swarm_members WHERE swarm_id IN ({placeholders}) GROUP BY swarm_id",
            tuple(sids),
        )
        for mr in mrows:
            member_stats[mr["swarm_id"]] = (
                int(mr["total_members"] or 0),
                int(mr["active_members"] or 0),
                int(mr["working_members"] or 0),
            )

        for sw in swarms:
            sid = sw["swarm_id"]
            p_count, l_seq = post_stats.get(sid, (0, 0))
            m_total, m_active, m_working = member_stats.get(sid, (0, 0, 0))
            sw["post_count"] = p_count
            sw["latest_seq"] = l_seq
            sw["member_count"] = m_total
            sw["active_member_count"] = m_active
            sw["working_count"] = m_working
        return swarms

    async def create_swarm(
        self,
        project_dir: str,
        *,
        conversation_id: int | None = None,
        title: str = "",
        default_model: str = "",
        default_harness: str = "claude",
    ) -> dict[str, Any]:
        db_mod, conn = await self._db()
        now = time.time()
        swarm_id = f"swarm-{uuid.uuid4().hex[:10]}"
        resolved_dir = str(Path(project_dir or ".").resolve())
        wkey = normalize_workspace_key(resolved_dir)
        sdir = state_path("swarms", swarm_id)
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "worktrees").mkdir(parents=True, exist_ok=True)
        safe_harness = _sanitize_child_harness(default_harness)
        # Pin the starting commit before any workers run or the checkout drifts.
        # Legacy/non-git workspaces keep a null base and fall back on first add.
        base_sha = None
        try:
            rc, head_out, _err = await self._run_git(
                ["-C", resolved_dir, "rev-parse", "--verify", "HEAD"], timeout=10.0
            )
            if rc == 0 and head_out.strip():
                base_sha = head_out.strip()
        except Exception:
            log.debug("Unable to record swarm start commit for %s", resolved_dir, exc_info=True)

        async with db_mod.write_transaction() as tx:
            await tx.executescript(SCHEMA)
            await tx.execute(
                "INSERT INTO swarms (swarm_id, workspace_key, project_dir, conversation_id, title, status, swarm_dir, base_sha, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                (swarm_id, wkey, resolved_dir, conversation_id, title.strip(), str(sdir), base_sha, now, now),
            )
            await tx.execute(
                "INSERT INTO swarm_channels (swarm_id, channel, topic, created_by, archived, subscribers, created_at) "
                "VALUES (?, 'main', 'Main coordination board', 'coordinator', 0, '[\"*\"]', ?)",
                (swarm_id, now),
            )
            await tx.execute(
                "INSERT INTO swarm_members (swarm_id, name, role, added_by, model, harness, workspace_mode, worktree_path, state, mentions_only, wait_since, last_read_seq, created_at, updated_at) "
                "VALUES (?, 'coordinator', 'coordinator', 'coordinator', ?, ?, 'inherit', ?, 'waiting', 0, 0, 0, ?, ?)",
                (swarm_id, default_model or "", safe_harness, resolved_dir, now, now),
            )

        swarm = await self.get_swarm(swarm_id)
        await self._sync_baseline_view(swarm_id)
        if swarm:
            await self._broadcast_update(swarm)
        return swarm or {}

    async def resolve_caller_context(
        self,
        *,
        conversation_id: int | None = None,
        project_dir: str | None = None,
        run_id: str | None = None,
        swarm_id: str | None = None,
        caller: str | None = None,
        create_if_missing: bool = True,
    ) -> tuple[dict[str, Any] | None, str]:
        """Identify (swarm_dict, caller_member_name) from run_id, swarm_id, or workspace."""
        db_mod, conn = await self._db()
        clean_caller = str(caller or "").strip().lower() or None
        clean_run = str(run_id or "").strip().removeprefix("agent:")
        run_swarm_id: str | None = None
        run_member_name: str | None = None
        if clean_run and not clean_run.startswith("gen:"):
            from exo.runtime import agent_access

            cursor_run = clean_run
            seen_runs: set[str] = set()
            for _ in range(16):
                if not cursor_run or cursor_run in seen_runs or cursor_run.startswith("gen:"):
                    break
                seen_runs.add(cursor_run)
                agent_run = await db_mod.get_agent_run(cursor_run)
                if agent_run and agent_access.sensitive(agent_run):
                    raise PermissionError("Sensitive child runs cannot access shared workspace swarms")
                if run_swarm_id is None:
                    rows = await conn.execute_fetchall(
                        "SELECT m.swarm_id, m.name FROM swarm_members m "
                        "JOIN swarms s ON s.swarm_id = m.swarm_id "
                        "WHERE m.current_run_id = ? AND s.status != 'archived'",
                        (cursor_run,),
                    )
                    if rows:
                        run_swarm_id = str(rows[0]["swarm_id"])
                        run_member_name = str(rows[0]["name"])
                cursor_run = str((agent_run or {}).get("parent_run_id") or "").removeprefix("agent:")

        conv = await db_mod.get_conversation(int(conversation_id)) if conversation_id else None
        effective_dir = project_dir or (conv or {}).get("project_dir") or "."
        default_model = (conv or {}).get("cc_model") or (conv or {}).get("local_model") or ""
        default_harness = _sanitize_child_harness(
            (conv or {}).get("mode") or _infer_harness_for_model(default_model)
        )

        if swarm_id:
            found = await self.get_swarm(swarm_id)
            if not found:
                return None, (clean_caller or "coordinator")
            if (project_dir or conversation_id) and found.get("workspace_key"):
                try:
                    sdir_res = Path(found.get("swarm_dir") or "").resolve()
                    eff_res = Path(effective_dir).resolve()
                    in_swarm_dir = eff_res == sdir_res or sdir_res in eff_res.parents
                except OSError:
                    in_swarm_dir = False
                if not in_swarm_dir and found["workspace_key"] != normalize_workspace_key(effective_dir):
                    raise PermissionError("Swarm belongs to a different workspace")
            if run_swarm_id == found["swarm_id"] and run_member_name:
                return found, run_member_name
            if run_swarm_id and run_swarm_id != found["swarm_id"]:
                return found, (clean_caller or "external_worker")
            return found, (clean_caller or "coordinator")

        if run_swarm_id and run_member_name:
            found_swarm = await self.get_swarm(run_swarm_id)
            if found_swarm:
                return found_swarm, run_member_name

        swarm = await self.get_workspace_swarm(
            effective_dir,
            conversation_id=conversation_id,
            create=create_if_missing,
            default_model=default_model,
            default_harness=default_harness,
        )
        return swarm, (clean_caller or "coordinator")

    # ── Pareto Frontier + Live Quota Model Catalog ──

    async def build_pareto_quota_models(
        self,
        *,
        all_models: bool = False,
        conversation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Join Loom's launchable subagent catalog, Pareto Frontier, and live quota."""
        from exo.runtime import model_discovery
        from exo.runtime.subagent_usage import snapshot as usage_snapshot
        from exo.web import model_benchmarks

        picker_groups: list[dict[str, Any]] = []
        if self._catalog_fn is not None:
            now_mono = time.monotonic()
            cached = self._catalog_cache
            if cached is not None and cached[0] is self._catalog_fn and (now_mono - cached[1]) < 30.0:
                picker_groups = cached[2]
            else:
                try:
                    picker_groups = await self._catalog_fn()
                except Exception:
                    picker_groups = []
                if picker_groups:
                    self._catalog_cache = (self._catalog_fn, time.monotonic(), picker_groups)
        if not picker_groups:
            picker_groups = model_discovery.initial_groups()

        board_index = model_benchmarks.BenchmarkIndex([])
        try:
            board_res = model_benchmarks.leaderboard()
            board = await board_res if asyncio.iscoroutine(board_res) else board_res
            board_index = model_benchmarks.BenchmarkIndex(model_benchmarks.board_rows(board))
        except Exception:
            pass
        top_aa = board_index.top_aa

        usage_data: dict[str, Any] = {}
        try:
            usage_data = await usage_snapshot()
        except Exception:
            usage_data = {}

        def _summarize_windows(raw_status: str, win_list: list[dict[str, Any]]) -> dict[str, Any]:
            max_used = None
            resets_at = None
            for w in win_list:
                used = w.get("used_percent")
                if isinstance(used, (int, float)) and not isinstance(used, bool):
                    if max_used is None or float(used) > max_used:
                        max_used = float(used)
                        resets_at = w.get("resets_at")
            if raw_status in {"unavailable", "unconfigured", "error"}:
                rem = None
                qstatus = "unavailable"
                summary = raw_status if raw_status != "unavailable" else "unavailable"
            elif raw_status == "exhausted":
                rem = 0.0
                qstatus = "exhausted"
                summary = "0% remaining (100% used)"
            elif max_used is not None:
                rem = max(0.0, round(100.0 - max_used, 1))
                qstatus = "exhausted" if max_used >= 100.0 else ("near_cap" if max_used >= 85.0 else "ok")
                summary = f"{rem:.0f}% remaining ({max_used:.0f}% used)"
            else:
                rem = None
                qstatus = "ok" if raw_status == "ok" else "unknown"
                summary = "available" if qstatus == "ok" else (raw_status or "unknown")
            return {
                "status": qstatus,
                "used_percent": max_used,
                "remaining_percent": rem,
                "resets_at": resets_at,
                "summary": summary,
            }

        provider_quota: dict[str, dict[str, Any]] = {}
        for prov in (usage_data or {}).get("providers") or []:
            pkey = _provider_key_for_harness(str(prov.get("provider") or ""))
            if not pkey:
                continue
            raw_status = str(prov.get("status") or "").strip().lower()
            windows = [w for w in (prov.get("windows") or []) if isinstance(w, dict)]
            provider_quota[pkey] = _summarize_windows(raw_status, windows)
            if pkey == "antigravity":
                gemini_wins: list[dict[str, Any]] = []
                exogoo_wins: list[dict[str, Any]] = []
                generic_wins: list[dict[str, Any]] = []
                for w in windows:
                    wlabel = str(w.get("label") or w.get("window") or "").lower()
                    if "claude" in wlabel or "gpt" in wlabel:
                        exogoo_wins.append(w)
                    elif "gemini" in wlabel:
                        gemini_wins.append(w)
                    else:
                        generic_wins.append(w)
                provider_quota["antigravity_gemini"] = _summarize_windows(
                    raw_status, gemini_wins + generic_wins if (gemini_wins or generic_wins) else windows
                )
                provider_quota["antigravity_exogoo"] = _summarize_windows(
                    raw_status, exogoo_wins + generic_wins if (exogoo_wins or generic_wins) else windows
                )

        or_info = (usage_data or {}).get("openrouter") or {}
        or_status = str(or_info.get("status") or "").strip().lower()
        if or_status and or_status != "ok":
            provider_quota["openrouter"] = {
                "status": "exhausted" if or_status == "exhausted" else "unavailable",
                "used_percent": None,
                "remaining_percent": 0.0 if or_status == "exhausted" else None,
                "resets_at": None,
                "summary": "unavailable" if or_status in {"unavailable", "unconfigured"} else or_status,
            }
        elif or_status == "ok":
            rem_usd = or_info.get("remaining_usd")
            if isinstance(rem_usd, bool) or not isinstance(rem_usd, (int, float)):
                candidates = [
                    float(or_info[k])
                    for k in ("key_remaining_usd", "weekly_remaining_usd", "monthly_remaining_usd")
                    if not isinstance(or_info.get(k), bool) and isinstance(or_info.get(k), (int, float))
                ]
                rem_usd = min(candidates) if candidates else None
            used_pct_candidates: list[float] = []
            for used_k, limit_k in (
                ("weekly_used_usd", "weekly_limit_usd"),
                ("monthly_used_usd", "monthly_limit_usd"),
            ):
                u_val = or_info.get(used_k)
                l_val = or_info.get(limit_k)
                if (
                    isinstance(u_val, (int, float)) and not isinstance(u_val, bool)
                    and isinstance(l_val, (int, float)) and not isinstance(l_val, bool)
                    and float(l_val) > 0
                ):
                    used_pct_candidates.append((float(u_val) / float(l_val)) * 100.0)
            k_lim = or_info.get("key_limit_usd")
            k_rem = or_info.get("key_remaining_usd")
            if (
                isinstance(k_lim, (int, float)) and not isinstance(k_lim, bool) and float(k_lim) > 0
                and isinstance(k_rem, (int, float)) and not isinstance(k_rem, bool)
            ):
                used_pct_candidates.append(((float(k_lim) - float(k_rem)) / float(k_lim)) * 100.0)
            max_or_used = round(min(100.0, max(0.0, max(used_pct_candidates))), 1) if used_pct_candidates else None
            if (isinstance(rem_usd, (int, float)) and rem_usd <= 0.01) or (max_or_used is not None and max_or_used >= 100.0):
                provider_quota["openrouter"] = {
                    "status": "exhausted",
                    "used_percent": 100.0,
                    "remaining_percent": 0.0,
                    "resets_at": None,
                    "summary": f"${rem_usd:.2f} remaining" if isinstance(rem_usd, (int, float)) else "0% remaining (100% used)",
                }
            elif max_or_used is not None:
                rem_pct = round(max(0.0, 100.0 - max_or_used), 1)
                qstatus = "near_cap" if (max_or_used >= 85.0 or (isinstance(rem_usd, (int, float)) and rem_usd < 1.0)) else "ok"
                summary = (
                    f"${rem_usd:.2f} left ({rem_pct:.0f}% remaining)"
                    if isinstance(rem_usd, (int, float))
                    else f"{rem_pct:.0f}% remaining ({max_or_used:.0f}% used)"
                )
                provider_quota["openrouter"] = {
                    "status": qstatus,
                    "used_percent": max_or_used,
                    "remaining_percent": rem_pct,
                    "resets_at": None,
                    "summary": summary,
                }
            elif isinstance(rem_usd, (int, float)):
                provider_quota["openrouter"] = {
                    "status": "near_cap" if rem_usd < 1.0 else "ok",
                    "used_percent": None,
                    "remaining_percent": 100.0 if rem_usd > 1.0 else 50.0,
                    "resets_at": None,
                    "summary": f"${rem_usd:.2f} remaining",
                }

        entries: list[dict[str, Any]] = []
        tier_scores: dict[int, dict[str, float]] = {}
        seen_values: set[str] = set()
        for grp in picker_groups:
            for item in grp.get("models") or []:
                val = str(item.get("value") or "").strip()
                if not val or val.lower() in seen_values:
                    continue
                seen_values.add(val.lower())
                harness = _infer_harness_for_model(val, fallback=str((conversation or {}).get("mode") or "claude"))
                pkey = _provider_key_for_model(val, harness)
                fallback_pkey = _provider_key_for_harness(harness)
                quota = dict(
                    provider_quota.get(pkey)
                    or provider_quota.get(fallback_pkey)
                    or {
                        "status": "unlimited" if harness == "local" else "ok",
                        "used_percent": 0.0 if harness == "local" else None,
                        "remaining_percent": 100.0 if harness == "local" else None,
                        "resets_at": None,
                        "summary": "local hardware" if harness == "local" else "available",
                    }
                )
                item_effort = str(item.get("effort") or "").strip().lower()
                bench = board_index.match(val, item_effort) or {}
                benchmarked = bool(bench)
                aa_score = bench.get("aa")
                cost_per_m = bench.get("cost")
                aa_f = _num(aa_score)
                cost_f = _num(cost_per_m)
                val_low = val.lower()
                stripped_val = val_low.split(":", 1)[-1]
                label_str = str(item.get("label") or val)
                low_label = f"{val} {label_str}".lower()

                is_local = harness == "local" or val_low.startswith(("goose:llama:", "goose:auto:llama:"))
                is_exogoo = bool(_EXOGOO_MODEL_RE.match(val_low))
                is_carbon = harness == "gemini" and bool(_CARBON_MODEL_RE.search(low_label))
                is_subscription_gated = bool(_FABLE_MODEL_RE.search(stripped_val))

                is_paid_route = pkey == "openrouter"
                # Measured price decides; the cheap-name hint covers only unpriced routes.
                is_cheap_paid = (
                    0.0 <= cost_f <= _CHEAP_COST_PER_M
                    if cost_f is not None
                    else bool(_CHEAP_PAID_MODEL_RE.search(low_label))
                )
                paid_tier_restricted = is_paid_route and not is_cheap_paid

                caution: str | None = None
                if paid_tier_restricted:
                    caution = _PAID_TIER_CAUTION
                    if quota["status"] not in {"exhausted", "unavailable"}:
                        quota = {
                            **quota,
                            "status": "restricted",
                            "summary": "paid tier restricted (cheapest flash/grinder only)",
                        }
                elif is_subscription_gated:
                    caution = _FABLE_TIER_CAUTION
                elif is_carbon:
                    caution = _CARBON_SWARM_CAUTION

                effort_hint = model_benchmarks.split_effort(model_benchmarks.bench_key(val))[1] or item_effort
                tier, is_grinder = _classify_tier(aa_f, cost_f, top_aa, low_label, effort_hint)
                if is_grinder:
                    roles = ["grinder", "monitor", "narrator", "bounded_worker"]
                elif tier == "heavy_author":
                    roles = ["heavy_author", "coordinator", "complex_verifier"]
                else:
                    roles = ["bounded_author", "verifier", "workhorse"]

                if benchmarked:
                    pareto_status = model_benchmarks.pareto_status(bench)
                elif is_local:
                    pareto_status = "local"
                else:
                    pareto_status = "unranked"

                if quota["status"] in _UNUSABLE_QUOTA_STATUSES:
                    scores = {name: -1000.0 for name in _SCORER_FOR_TIER.values()}
                else:
                    if aa_f is not None and top_aa:
                        aa_norm = aa_f / top_aa
                    elif is_local:
                        # A usable local workhorse: the bottom of the measured workhorse band.
                        aa_norm = _GRINDER_AA_RATIO
                    else:
                        aa_norm = 0.0
                    rem_pct = _num(quota.get("remaining_percent"))
                    quota_frac = rem_pct / 100.0 if rem_pct is not None else 0.6
                    scores = _tier_scores(aa_norm, pareto_status, cost_f, quota_frac)
                    penalty = 0.0
                    if is_exogoo:
                        penalty += 4.0  # prefer native routes over the ExoGoo proxy pool
                    if is_carbon:
                        penalty += 10.0
                    if is_subscription_gated:
                        penalty += 18.0
                    if val_low.startswith("goose:auto:"):
                        penalty += 1.0
                    scores = {name: score - penalty for name, score in scores.items()}

                entry = {
                    "model": val,
                    "label": label_str,
                    "harness": harness,
                    "effort": item.get("effort") or bench.get("effort") or None,
                    "pareto_status": pareto_status,
                    "benchmarked": benchmarked,
                    "benchmark_id": bench.get("id") if benchmarked else None,
                    "aa_score": aa_score,
                    "cost_per_m": cost_per_m,
                    "quota": quota,
                    "tier": tier,
                    "is_grinder": is_grinder,
                    "recommended_roles": roles,
                    "caution": caution,
                    "note": _LOCAL_NOTE if pareto_status == "local" else None,
                    "subscription_gated": is_subscription_gated,
                    "paid_tier_restricted": paid_tier_restricted,
                    "auto_recommend": not (is_subscription_gated or is_carbon or paid_tier_restricted),
                    "pareto_quota_score": round(scores[_SCORER_FOR_TIER[tier]], 2),
                }
                tier_scores[id(entry)] = scores
                entries.append(entry)

        def _is_usable(e: dict[str, Any]) -> bool:
            return e["quota"]["status"] not in _UNUSABLE_QUOTA_STATUSES

        # Unmeasured catalog routes never outrank leaderboard-measured ones in their tier.
        for tier_name in _SCORER_FOR_TIER:
            has_any_measured = any(
                e["tier"] == tier_name and e["benchmarked"] for e in entries
            )
            if not has_any_measured:
                continue
            measured_scores = [
                e["pareto_quota_score"] for e in entries
                if e["tier"] == tier_name and e["benchmarked"] and _is_usable(e)
            ]
            floor = min(measured_scores) if measured_scores else None
            for e in entries:
                if e["tier"] == tier_name and e["pareto_status"] == "unranked":
                    e["auto_recommend"] = False
                    e["note"] = _UNRANKED_NOTE
                    if _is_usable(e) and floor is not None:
                        e["pareto_quota_score"] = round(min(e["pareto_quota_score"], floor - 1.0), 2)

        entries.sort(key=lambda e: (_is_usable(e), e["pareto_quota_score"]), reverse=True)

        usable = [e for e in entries if _is_usable(e)]
        filtered = entries if all_models else usable

        def _best_for(target_tier: str, *, grinder_only: bool = False) -> dict[str, Any] | None:
            scorer = "grinder" if grinder_only else _SCORER_FOR_TIER[target_tier]

            def _in_tier(e: dict[str, Any]) -> bool:
                return bool(e.get("is_grinder")) if grinder_only else e["tier"] == target_tier

            def _rank(e: dict[str, Any]) -> tuple[bool, float]:
                return (e["pareto_status"] != "unranked", tier_scores[id(e)][scorer])

            # An empty tier borrows the best recommendable model ranked for that role
            # before it falls back to an opt-in-only (gated/Carbon/unranked) route.
            for pool in (
                [e for e in usable if _in_tier(e) and e.get("auto_recommend", True)],
                [e for e in usable if e.get("auto_recommend", True)],
                [e for e in usable if _in_tier(e)],
                usable,
            ):
                if pool:
                    return max(pool, key=_rank)
            return None

        recommendations = {
            "heavy_author": _best_for("heavy_author"),
            "bounded_author_or_verifier": _best_for("bounded_author_or_verifier"),
            "grinder": _best_for("monitor_or_narrator", grinder_only=True),
            "monitor_or_narrator": _best_for("monitor_or_narrator"),
        }

        badges = {
            "frontier": "★ frontier",
            "dent": "◇ dent",
            "dominated": "dominated",
            "local": "local",
            "unranked": "unranked",
        }
        lines = [
            "### Pareto Frontier + Live Quota Model Catalog",
            "| Model (`model`) | Harness | Pareto | AA / Cost | Quota | Best Role Tier | Notes |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for e in filtered:
            p_badge = badges.get(e["pareto_status"], e["pareto_status"])
            aa_cost = (
                f"AA {e['aa_score']} · ${e['cost_per_m']}/M"
                if e.get("aa_score") is not None and e.get("cost_per_m") is not None
                else ("AA " + str(e["aa_score"]) if e.get("aa_score") is not None else "—")
            )
            tier_disp = f"`grinder` / `{e['tier']}`" if e.get("is_grinder") else f"`{e['tier']}`"
            note_disp = f"⚠️ {e['caution']}" if e.get("caution") else (e.get("note") or "—")
            lines.append(
                f"| `{e['model']}` ({e['label']}) | `{e['harness']}` | {p_badge} | {aa_cost} | {e['quota']['summary']} | {tier_disp} | {note_disp} |"
            )

        return {
            "models": filtered,
            "total_available": len(usable),
            "total_catalog": len(entries),
            "leaderboard_available": bool(board_index),
            "tier_recommendations": {
                k: (v["model"] if v else None) for k, v in recommendations.items()
            },
            "concurrency": self.concurrency_info(),
            "summary_markdown": "\n".join(lines),
        }

    def concurrency_info(self) -> dict[str, Any]:
        """Live AgentSupervisor admission limits, so coordinators size swarms from facts."""
        from exo.runtime.agent_supervisor import resolve_concurrency_limits

        limits = resolve_concurrency_limits()
        max_c = limits["max_concurrent"]
        max_local = limits["max_local_concurrent"]
        return {
            "max_concurrent": max_c,
            "max_local_concurrent": max_local,
            "max_shards_per_add": _MAX_SHARDS_PER_ADD,
            "note": (
                f"At most {max_c} leaf workers run at once (local models: {max_local}); "
                "extra workers queue on worker_capacity. narrator and monitor consume slots too."
            ),
        }

    async def resolve_and_validate_model(
        self,
        requested_model: str | None,
        *,
        role: str = "worker",
        conversation: dict[str, Any] | None = None,
        fallback_model: str = "",
        fallback_harness: str = "claude",
    ) -> tuple[str, str]:
        """Return (harness, model_selector), refusing exhausted, unavailable, or non-cheap paid pools."""
        catalog_info = await self.build_pareto_quota_models(all_models=True, conversation=conversation)
        all_entries = catalog_info.get("models") or []
        recs = catalog_info.get("tier_recommendations") or {}

        def _find_entry(selector: str) -> dict[str, Any] | None:
            sel_low = selector.lower()
            for item in all_entries:
                m_low = item["model"].lower()
                m_bare = m_low.split(":", 1)[-1]
                if m_low == sel_low or m_bare == sel_low or item["label"].lower() == sel_low:
                    return item
            pref_harness = _infer_harness_for_model(selector, fallback=fallback_harness)
            for item in all_entries:
                if item["harness"] == pref_harness and (sel_low in item["model"].lower() or sel_low in item["label"].lower()):
                    return item
            for item in all_entries:
                if sel_low in item["model"].lower() or sel_low in item["label"].lower():
                    return item
            return None

        raw = str(requested_model or "").strip()
        if not raw:
            if role == "grinder" and recs.get("grinder"):
                raw = str(recs["grinder"])
            elif role in {"monitor", "narrator"} and recs.get("monitor_or_narrator"):
                raw = str(recs["monitor_or_narrator"])
            elif fallback_model:
                fb_entry = _find_entry(fallback_model)
                if fb_entry is None:
                    if _caution_for_model(fallback_model) is None:
                        raw = fallback_model
                elif (
                    fb_entry["quota"].get("status") not in _UNUSABLE_QUOTA_STATUSES
                    and fb_entry.get("auto_recommend", True)
                ):
                    raw = fallback_model
            if not raw:
                if recs.get("bounded_author_or_verifier"):
                    raw = str(recs["bounded_author_or_verifier"])
                elif recs.get("heavy_author"):
                    raw = str(recs["heavy_author"])
                else:
                    usable = [e for e in all_entries if e["quota"].get("status") not in _UNUSABLE_QUOTA_STATUSES]
                    if usable:
                        raw = str(usable[0]["model"])
                    elif all_entries:
                        raw = str(all_entries[0]["model"])

        matched = _find_entry(raw) if raw else None

        if matched is not None:
            qstatus = matched["quota"].get("status")
            if qstatus in _UNUSABLE_QUOTA_STATUSES:
                alt = (
                    recs.get("grinder")
                    if qstatus == "restricted"
                    else (recs.get("bounded_author_or_verifier") or recs.get("heavy_author") or "another provider")
                )
                if qstatus == "exhausted":
                    raise ValueError(
                        f"Model '{matched['model']}' ({matched['harness']}) has exhausted quota "
                        f"({matched['quota'].get('summary')}). Pick a non-exhausted Pareto alternative such as '{alt}'."
                    )
                if qstatus == "restricted":
                    raise ValueError(
                        f"Model '{matched['model']}' ({matched['harness']}) is a paid per-token model above the "
                        f"cheapest flash/grinder tier. Use a cheap grinder such as '{alt}' or a subscription model."
                    )
                raise ValueError(
                    f"Model '{matched['model']}' ({matched['harness']}) is unavailable "
                    f"({matched['quota'].get('summary')}). Pick an available Pareto alternative such as '{alt}'."
                )
            return matched["harness"], matched["model"]

        harness = _infer_harness_for_model(raw, fallback=fallback_harness)
        req_pkey = _provider_key_for_model(raw, harness)
        for item in all_entries:
            if (
                _provider_key_for_model(item["model"], item["harness"]) == req_pkey
                and item["quota"].get("status") in {"exhausted", "unavailable"}
            ):
                qstatus = item["quota"].get("status")
                alt = recs.get("bounded_author_or_verifier") or recs.get("heavy_author") or "another provider"
                raise ValueError(
                    f"Model '{raw}' ({harness}) cannot launch because provider quota is {qstatus} "
                    f"({item['quota'].get('summary')}). Pick a Pareto alternative such as '{alt}'."
                )
        if req_pkey == "openrouter" and not _CHEAP_PAID_MODEL_RE.search(raw.lower()):
            alt = recs.get("grinder") or recs.get("bounded_author_or_verifier") or "haiku"
            raise ValueError(
                f"Model '{raw}' ({harness}) is a paid per-token model above the cheapest flash/grinder tier. "
                f"Use a cheap grinder such as '{alt}' or a subscription model."
            )
        return harness, raw

    # ── Git Worktree Management for `share` and `branch` ──

    async def _run_git(self, args: list[str], *, timeout: float = 20.0) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.communicate()
            except Exception:
                pass
            return 124, "", "git command timed out"
        return (
            proc.returncode if proc.returncode is not None else 1,
            out_b.decode("utf-8", errors="replace").strip(),
            err_b.decode("utf-8", errors="replace").strip(),
        )

    async def _prepare_member_workspace(
        self,
        swarm: dict[str, Any],
        member_name: str,
        role: str,
        workspace_mode: str,
        base_sha: str | None = None,
    ) -> str:
        swarm_dir = Path(swarm["swarm_dir"])
        project_dir = Path(swarm["project_dir"]).resolve()
        if role in {"narrator", "monitor"}:
            role_dir = swarm_dir if role == "narrator" else (swarm_dir / "monitor")
            role_dir.mkdir(parents=True, exist_ok=True)
            return str(role_dir)
        if workspace_mode == "inherit":
            return str(project_dir)

        target_dir = (swarm_dir / "worktrees" / member_name).resolve()
        branch_name = f"loom-swarm/{swarm['swarm_id'][-6:]}/{member_name}"
        start_ref = str(base_sha or "HEAD")

        async with self._git_lock:
            if target_dir.exists():
                if (target_dir / ".git").exists():
                    return str(target_dir)
                await asyncio.to_thread(shutil.rmtree, target_dir, True)
            target_dir.parent.mkdir(parents=True, exist_ok=True)

            if workspace_mode == "branch":
                rc, _out, err = await self._run_git(
                    ["clone", "--local", "--no-hardlinks", str(project_dir), str(target_dir)],
                    timeout=25.0,
                )
                if rc == 0 and (target_dir / ".git").exists():
                    rc, _out, err = await self._run_git(
                        ["-C", str(target_dir), "fetch", "--no-tags", str(project_dir), start_ref],
                        timeout=30.0,
                    )
                    if rc == 0:
                        rc, _out, err = await self._run_git(
                            ["-C", str(target_dir), "checkout", "-B", branch_name, "FETCH_HEAD"],
                            timeout=10.0,
                        )
                        if rc == 0:
                            return str(target_dir)
            else:
                rc, _out, err = await self._run_git(
                    ["-C", str(project_dir), "worktree", "add", "-f", "-B", branch_name, str(target_dir), start_ref],
                    timeout=20.0,
                )
                if rc == 0 and (target_dir / ".git").exists():
                    return str(target_dir)

            if target_dir.exists():
                await asyncio.to_thread(shutil.rmtree, target_dir, True)
            raise ValueError(
                f"Cannot create git '{workspace_mode}' workspace for '{member_name}' in '{project_dir}' "
                f"({err or 'not a git repository with commits'}). Use workspace='inherit' instead."
            )

    def _member_workspace_path(self, swarm: dict[str, Any], member_name: str) -> str:
        return str((Path(swarm["swarm_dir"]) / "worktrees" / member_name).resolve())

    async def prepare_agent_run(self, run: dict[str, Any]) -> None:
        """Create an isolated swarm workspace only after its child run gets a slot."""
        run_id = str(run.get("run_id") or "")
        if not run_id:
            return
        db_mod, conn = await self._db()
        rows = await conn.execute_fetchall(
            """SELECT s.swarm_id, s.project_dir, s.swarm_dir, s.status AS swarm_status,
                      s.base_sha AS swarm_base_sha,
                      m.name, m.role, m.workspace_mode, m.worktree_path,
                      m.base_sha AS member_base_sha, m.state, m.current_run_id
                 FROM swarm_members m JOIN swarms s ON s.swarm_id = m.swarm_id
                WHERE m.current_run_id = ?""",
            (run_id,),
        )
        if not rows:
            return
        member = dict(rows[0])
        if (member["workspace_mode"] not in swarm_land.ISOLATED_MODES
                or member.get("role") in {"narrator", "monitor"}):
            return
        if member["state"] != "working" or member["swarm_status"] != "active":
            raise RuntimeError("Swarm member was stopped before its isolated workspace could be prepared")

        swarm = {
            "swarm_id": member["swarm_id"],
            "project_dir": member["project_dir"],
            "swarm_dir": member["swarm_dir"],
            "base_sha": member["swarm_base_sha"],
        }
        target = str(member.get("worktree_path") or self._member_workspace_path(swarm, member["name"]))
        had_workspace = (Path(target) / ".git").exists()
        base_sha = str(member.get("member_base_sha") or member.get("swarm_base_sha") or "")
        if not had_workspace:
            target = await self._prepare_member_workspace(
                swarm, member["name"], member.get("role") or "worker",
                member["workspace_mode"], base_sha=base_sha or None,
            )

        now = time.time()
        async with db_mod.write_transaction() as tx:
            cursor = await tx.execute(
                """UPDATE swarm_members
                      SET worktree_path = ?, base_sha = COALESCE(base_sha, ?), updated_at = ?
                    WHERE swarm_id = ? AND name = ? AND current_run_id = ? AND state = 'working'
                      AND EXISTS (SELECT 1 FROM swarms WHERE swarm_id = ? AND status = 'active')""",
                (target, base_sha or None, now, member["swarm_id"], member["name"], run_id, member["swarm_id"]),
            )
            kept = cursor.rowcount == 1
        if not kept:
            if not had_workspace:
                await self._cleanup_member_workspace(
                    swarm,
                    {"workspace_mode": member["workspace_mode"], "worktree_path": target, "name": member["name"]},
                )
            raise RuntimeError("Swarm member ended before its isolated workspace was ready")
        run["project_dir"] = target
        task = str(run.get("task") or "")
        old_cwd = f"- **Working Directory**: `{member['project_dir']}`"
        new_cwd = f"- **Working Directory**: `{target}`"
        if old_cwd in task:
            run["task"] = task.replace(old_cwd, new_cwd, 1)

    async def _cleanup_member_workspace(self, swarm: dict[str, Any], member: dict[str, Any]) -> None:
        wmode = str(member.get("workspace_mode") or "inherit")
        wpath = member.get("worktree_path")
        if wmode not in {"share", "branch"} or not wpath:
            return
        if member.get("role") in {"narrator", "monitor"}:
            return
        try:
            target = Path(wpath).resolve()
            project_dir = Path(swarm["project_dir"]).resolve()
        except OSError:
            return
        if target == project_dir:
            return
        branch_name = f"loom-swarm/{swarm['swarm_id'][-6:]}/{member.get('name', '')}"
        async with self._git_lock:
            if wmode == "share":
                await self._run_git(["-C", str(project_dir), "worktree", "remove", "--force", str(target)], timeout=15.0)
            if target.exists():
                await asyncio.to_thread(shutil.rmtree, target, True)
            if wmode == "share":
                await self._run_git(["-C", str(project_dir), "worktree", "prune"], timeout=10.0)
            # `land` fetches clone branches into the project under the same name.
            await self._run_git(["-C", str(project_dir), "branch", "-D", branch_name], timeout=10.0)

    async def _teardown_swarm_resources(self, swarm: dict[str, Any], *, force: bool = False) -> None:
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        ntask = self._narrator_tasks.pop(sid, None)
        if ntask and not ntask.done():
            ntask.cancel()
        self._last_monitor_tick.pop(sid, None)

        mrows = [
            dict(r)
            for r in await conn.execute_fetchall(
                "SELECT * FROM swarm_members WHERE swarm_id = ?", (sid,)
            )
        ]
        sup = self._get_supervisor_fn() if self._get_supervisor_fn else None
        for member in mrows:
            run_id = member.get("current_run_id")
            if run_id:
                await self._cancel_run_before_cleanup(sup, run_id, member.get("name") or sid)

        # A worker can write between the preflight guard and cancellation.
        # Recheck after all run wrappers confirm provider teardown.
        if not force:
            await self._guard_unlanded(swarm, {})

        for member in mrows:
            await self._cleanup_member_workspace(swarm, member)
        try:
            async with self._git_lock:
                await swarm_land.remove_integration_worktree(self._run_git, swarm)
        except Exception:
            log.debug("Failed removing integration worktree for swarm %s", sid, exc_info=True)

        now = time.time()
        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "UPDATE swarm_members SET state = CASE WHEN name = 'coordinator' THEN 'waiting' ELSE 'killed' END, "
                "current_run_id = NULL, worktree_path = CASE WHEN name = 'coordinator' THEN worktree_path ELSE NULL END, "
                "updated_at = ? WHERE swarm_id = ?",
                (now, sid),
            )
            await tx.execute(
                "UPDATE swarms SET status = 'archived', updated_at = ? WHERE swarm_id = ?",
                (now, sid),
            )
        self._pulse_wake(sid)
        self._wake_events.pop(sid, None)
        archived_swarm = dict(swarm, status="archived", updated_at=now)
        await self._broadcast_update(archived_swarm)

    # ── Core Swarm Actions (`swarm`, `post_message`, `read_board`, `swarm_wait`) ──

    async def _rollback_aborted_swarm(self, swarm: dict[str, Any]) -> None:
        """Delete an auto-created swarm when its initializing action fails before committing work."""
        db_mod, _conn = await self._db()
        sid = swarm["swarm_id"]
        self._wake_events.pop(sid, None)
        async with db_mod.write_transaction() as tx:
            await tx.execute("DELETE FROM swarm_posts WHERE swarm_id = ?", (sid,))
            await tx.execute("DELETE FROM swarm_channels WHERE swarm_id = ?", (sid,))
            await tx.execute("DELETE FROM swarm_members WHERE swarm_id = ?", (sid,))
            await tx.execute("DELETE FROM swarms WHERE swarm_id = ?", (sid,))
        sdir = swarm.get("swarm_dir")
        if sdir:
            try:
                target = Path(sdir).resolve()
                if target.exists():
                    await asyncio.to_thread(shutil.rmtree, target, True)
            except OSError:
                pass

    async def _reopen_swarm(
        self,
        swarm: dict[str, Any],
        *,
        actor: str,
        conversation_id: int | None = None,
    ) -> dict[str, Any]:
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        now = time.time()
        was_archived = swarm.get("status") == "archived"
        next_conv = swarm.get("conversation_id") or (int(conversation_id) if conversation_id else None)
        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "UPDATE swarms SET status = 'active', conversation_id = ?, updated_at = ? WHERE swarm_id = ?",
                (next_conv, now, sid),
            )
            coord_rows = await tx.execute_fetchall(
                "SELECT 1 FROM swarm_members WHERE swarm_id = ? AND name = 'coordinator'",
                (sid,),
            )
            if coord_rows:
                await tx.execute(
                    "UPDATE swarm_members SET state = 'waiting', current_run_id = NULL, updated_at = ? "
                    "WHERE swarm_id = ? AND name = 'coordinator'",
                    (now, sid),
                )
            else:
                await tx.execute(
                    "INSERT INTO swarm_members (swarm_id, name, role, added_by, model, harness, workspace_mode, worktree_path, state, mentions_only, wait_since, last_read_seq, created_at, updated_at) "
                    "VALUES (?, 'coordinator', 'coordinator', 'coordinator', '', 'claude', 'inherit', ?, 'waiting', 0, 0, 0, ?, ?)",
                    (sid, swarm.get("project_dir") or ".", now, now),
                )
            if was_archived:
                seq_rows = await tx.execute_fetchall(
                    "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM swarm_posts WHERE swarm_id = ?",
                    (sid,),
                )
                next_seq = int(seq_rows[0]["max_seq"] or 0) + 1
                await tx.execute(
                    "INSERT INTO swarm_posts (swarm_id, seq, sender, channel, text, mentions, refs, kind, created_at) "
                    "VALUES (?, ?, ?, 'main', ?, '[]', '[]', 'system', ?)",
                    (sid, next_seq, actor, f"Swarm reopened from archive by @{actor}.", now),
                )
        await self._sync_baseline_view(sid, write_disk=True)
        updated = await self.get_swarm(sid)
        if updated:
            await self._broadcast_update(updated)
        return await self.get_status_projection(sid)

    async def _fork_swarm(
        self,
        source: dict[str, Any],
        *,
        actor: str,
        conversation_id: int | None = None,
        title: str = "",
    ) -> dict[str, Any]:
        db_mod, conn = await self._db()
        src_id = source["swarm_id"]
        conv_id_eff = conversation_id or source.get("conversation_id")
        conv = await db_mod.get_conversation(int(conv_id_eff)) if conv_id_eff else None
        default_model = (conv or {}).get("cc_model") or (conv or {}).get("local_model") or ""
        default_harness = _sanitize_child_harness(
            (conv or {}).get("mode") or _infer_harness_for_model(default_model)
        )
        src_title = str(source.get("title") or "").strip() or f"Swarm {src_id[-6:]}"
        next_title = (str(title or "").strip() or f"{src_title} (continued)")[:140]

        view_goal = ""
        view_summary = ""
        sdir = source.get("swarm_dir")
        if sdir:
            vpath = Path(sdir) / "view.json"
            if vpath.exists():
                try:
                    loaded = json.loads(vpath.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        view_goal = str(loaded.get("goal") or "").strip()
                        view_summary = str(loaded.get("running_summary") or "").strip()
                except Exception:
                    pass

        recent_rows = await conn.execute_fetchall(
            "SELECT seq, sender, channel, substr(text, 1, 240) AS snippet "
            "FROM swarm_posts WHERE swarm_id = ? ORDER BY seq DESC LIMIT 6",
            (src_id,),
        )
        fresh = await self.create_swarm(
            source.get("project_dir") or ".",
            conversation_id=conv_id_eff,
            title=next_title,
            default_model=default_model,
            default_harness=default_harness,
        )
        new_sid = fresh["swarm_id"]
        lines = [f"Forked from `{src_id}` ({src_title}) by @{actor}."]
        if view_goal:
            lines.append(f"Prior goal: {view_goal[:300]}")
        if view_summary:
            lines.append(f"Prior summary: {view_summary[:400]}")
        if recent_rows:
            lines.append("Recent posts from parent swarm:")
            for pr in reversed(recent_rows):
                snippet = str(pr["snippet"] or "").replace("\n", " ").strip()
                lines.append(f"- #{pr['seq']} [@{pr['sender']} in #{pr['channel']}]: {snippet}")
        await self.post_message(
            "\n".join(lines),
            channel="main",
            swarm_id=new_sid,
            sender=actor,
            kind="system",
        )
        proj = await self.get_status_projection(new_sid)
        proj["forked_from_swarm_id"] = src_id
        return proj

    async def _delete_swarm_permanently(self, swarm: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        if swarm.get("status") != "archived":
            raise ValueError("Only archived swarms can be deleted permanently. Archive the swarm first.")
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        ntask = self._narrator_tasks.pop(sid, None)
        if ntask and not ntask.done():
            ntask.cancel()
        self._last_monitor_tick.pop(sid, None)

        mrows = [
            dict(r)
            for r in await conn.execute_fetchall(
                "SELECT * FROM swarm_members WHERE swarm_id = ?", (sid,)
            )
        ]
        sup = self._get_supervisor_fn() if self._get_supervisor_fn else None
        if not payload.get("force"):
            await self._guard_unlanded(swarm, payload)
        for member in mrows:
            run_id = member.get("current_run_id")
            if run_id:
                await self._cancel_run_before_cleanup(sup, run_id, member.get("name") or sid)

        if not payload.get("force"):
            await self._guard_unlanded(swarm, payload)

        for member in mrows:
            await self._cleanup_member_workspace(swarm, member)

        async with db_mod.write_transaction() as tx:
            await tx.execute("DELETE FROM swarm_posts WHERE swarm_id = ?", (sid,))
            await tx.execute("DELETE FROM swarm_channels WHERE swarm_id = ?", (sid,))
            await tx.execute("DELETE FROM swarm_members WHERE swarm_id = ?", (sid,))
            await tx.execute("DELETE FROM swarms WHERE swarm_id = ?", (sid,))

        sdir = swarm.get("swarm_dir")
        if sdir:
            try:
                swarms_root = state_path("swarms").resolve()
                target = Path(sdir).resolve()
                if target != swarms_root and swarms_root in target.parents and target.exists():
                    await asyncio.to_thread(shutil.rmtree, target, True)
            except OSError:
                pass

        self._pulse_wake(sid)
        self._wake_events.pop(sid, None)
        await self._broadcast_update(dict(swarm, status="deleted"), event_kind="swarm_deleted")
        return {"deleted": True, "swarm_id": sid, "status": "deleted"}

    async def swarm_action(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        conversation_id: int | None = None,
        project_dir: str | None = None,
        run_id: str | None = None,
        swarm_id: str | None = None,
        caller: str | None = None,
    ) -> dict[str, Any]:
        payload = dict(payload or {})
        act = str(action or payload.get("action") or "status").strip().lower()
        if act not in _VALID_SWARM_ACTIONS:
            raise ValueError(
                f"Unsupported swarm action '{act}'. Expected status, models, list, add, model, kill, title, channel, archive, reopen, fork, delete, reset, or land."
            )
        db_mod, conn = await self._db()

        if act == "models":
            conv = await db_mod.get_conversation(int(conversation_id)) if conversation_id else None
            return await self.build_pareto_quota_models(
                all_models=bool(payload.get("all")),
                conversation=conv,
            )

        swarm, actor = await self.resolve_caller_context(
            conversation_id=conversation_id,
            project_dir=project_dir,
            run_id=run_id,
            swarm_id=swarm_id,
            caller=caller,
            create_if_missing=False,
        )

        if act == "list":
            conv = await db_mod.get_conversation(int(conversation_id)) if conversation_id else None
            effective_dir = project_dir or (conv or {}).get("project_dir") or "."
            raw_inc = payload.get("include_archived")
            include_archived = True if raw_inc is None else bool(raw_inc)
            raw_limit = payload.get("limit")
            limit = int(raw_limit) if raw_limit not in (None, "") and not isinstance(raw_limit, bool) else 50
            swarms = await self.list_swarms(
                effective_dir,
                status=payload.get("status"),
                include_archived=include_archived,
                limit=limit,
            )
            return {
                "status": "ok",
                "project_dir": effective_dir,
                "swarms": swarms,
            }

        created_now = False
        if swarm is None and act in {"title", "add", "channel"} and not swarm_id:
            swarm, actor = await self.resolve_caller_context(
                conversation_id=conversation_id,
                project_dir=project_dir,
                run_id=run_id,
                swarm_id=swarm_id,
                caller=caller,
                create_if_missing=True,
            )
            created_now = swarm is not None

        if act in {"archive", "clear"}:
            if actor not in {"coordinator", "user"}:
                raise PermissionError("Only the coordinator or user may archive the swarm")
            if swarm and swarm.get("status") != "archived":
                await self._guard_unlanded(swarm, payload)
                await self._teardown_swarm_resources(swarm, force=bool(payload.get("force")))
            return {"status": "empty", "swarm_id": None, "members": [], "channels": [], "title": "", "latest_seq": 0}

        if act in {"reopen", "unarchive"}:
            if actor not in {"coordinator", "user"}:
                raise PermissionError("Only the coordinator or user may reopen an archived swarm")
            target_swarm = swarm
            if swarm_id and not target_swarm:
                raise ValueError(f"Swarm '{swarm_id}' not found")
            if not target_swarm or (not swarm_id and target_swarm.get("status") != "archived"):
                conv = await db_mod.get_conversation(int(conversation_id)) if conversation_id else None
                effective_dir = project_dir or (conv or {}).get("project_dir") or "."
                wkey = normalize_workspace_key(effective_dir)
                rows = await conn.execute_fetchall(
                    "SELECT * FROM swarms WHERE workspace_key = ? AND status = 'archived' ORDER BY updated_at DESC LIMIT 1",
                    (wkey,),
                )
                if rows:
                    target_swarm = dict(rows[0])
            if not target_swarm:
                raise ValueError("No archived swarm found to reopen")
            return await self._reopen_swarm(target_swarm, actor=actor, conversation_id=conversation_id)

        if act == "fork":
            if actor not in {"coordinator", "user"}:
                raise PermissionError("Only the coordinator or user may fork a swarm")
            target_swarm = swarm
            if swarm_id and not target_swarm:
                raise ValueError(f"Swarm '{swarm_id}' not found")
            if not target_swarm:
                conv = await db_mod.get_conversation(int(conversation_id)) if conversation_id else None
                effective_dir = project_dir or (conv or {}).get("project_dir") or "."
                wkey = normalize_workspace_key(effective_dir)
                rows = await conn.execute_fetchall(
                    "SELECT * FROM swarms WHERE workspace_key = ? ORDER BY updated_at DESC LIMIT 1",
                    (wkey,),
                )
                if rows:
                    target_swarm = dict(rows[0])
            if not target_swarm:
                raise ValueError("No swarm found to fork")
            return await self._fork_swarm(
                target_swarm,
                actor=actor,
                conversation_id=conversation_id,
                title=str(payload.get("title") or ""),
            )

        if act == "delete":
            if actor not in {"coordinator", "user"}:
                raise PermissionError("Only the coordinator or user may delete an archived swarm")
            if not swarm_id:
                raise ValueError("swarm_id is required for action='delete'")
            if not swarm:
                raise ValueError(f"Swarm '{swarm_id}' not found")
            return await self._delete_swarm_permanently(swarm, payload)

        if act == "reset":
            if actor not in {"coordinator", "user"}:
                raise PermissionError("Only the coordinator or user may reset the swarm")
            conv_id_eff = conversation_id or (swarm or {}).get("conversation_id")
            conv = await db_mod.get_conversation(int(conv_id_eff)) if conv_id_eff else None
            target_dir = (swarm or {}).get("project_dir") or project_dir or (conv or {}).get("project_dir") or "."
            default_model = (conv or {}).get("cc_model") or (conv or {}).get("local_model") or ""
            default_harness = _sanitize_child_harness(
                (conv or {}).get("mode") or _infer_harness_for_model(default_model)
            )
            if swarm and swarm.get("status") != "archived":
                await self._guard_unlanded(swarm, payload)
                await self._teardown_swarm_resources(swarm, force=bool(payload.get("force")))
            fresh = await self.create_swarm(
                target_dir,
                conversation_id=conv_id_eff,
                title=str(payload.get("title") or ""),
                default_model=default_model,
                default_harness=default_harness,
            )
            return await self.get_status_projection(fresh["swarm_id"])

        if not swarm:
            if swarm_id:
                raise ValueError(f"Swarm '{swarm_id}' not found")
            return {"status": "empty", "swarm_id": None, "members": [], "channels": [], "title": "", "latest_seq": 0}

        sid = swarm["swarm_id"]

        if act == "status":
            return await self.get_status_projection(sid)

        if swarm.get("status") == "archived":
            raise ValueError(
                f"Swarm '{sid}' is archived and read-only. Reopen it with action='reopen' or fork a new swarm with action='fork'."
            )

        try:
            if act == "title":
                if actor not in {"coordinator", "user"}:
                    raise PermissionError("Only the coordinator may set the swarm title")
                new_title = str(payload.get("title") or "").strip()[:140]
                if not new_title:
                    raise ValueError("title is required for action='title'")
                async with db_mod.write_transaction() as tx:
                    await tx.execute(
                        "UPDATE swarms SET title = ?, updated_at = ? WHERE swarm_id = ?",
                        (new_title, time.time(), sid),
                    )
                await self._sync_baseline_view(sid, write_disk=True)
                updated = await self.get_swarm(sid)
                if updated:
                    await self._broadcast_update(updated)
                return await self.get_status_projection(sid)

            if act == "channel":
                return await self._handle_channel_action(swarm, actor, payload)

            if act == "add":
                return await self._handle_add_action(swarm, actor, payload, conversation_id=conversation_id)

            if act == "model":
                return await self._handle_model_switch(swarm, actor, payload, conversation_id=conversation_id)

            if act == "kill":
                return await self._handle_kill_action(swarm, actor, payload)

            if act == "land":
                from exo.core.config import config as _config

                return await swarm_land.land(
                    self, swarm, actor, payload,
                    default_gate=str(getattr(_config, "swarm_land_gate", "") or ""),
                )
        except Exception:
            if created_now:
                await self._rollback_aborted_swarm(swarm)
            raise

        raise ValueError(
            f"Unsupported swarm action '{act}'. Expected status, models, list, add, model, kill, title, channel, archive, reopen, fork, delete, reset, or land."
        )

    async def _cancel_run_before_cleanup(self, supervisor, run_id: str, member_name: str) -> None:
        """Wait for a terminal child outcome before removing its workspace."""
        if supervisor is None:
            raise RuntimeError(f"Cannot remove '{member_name}' workspace while run {run_id} may still be active")
        try:
            result = await supervisor.cancel(run_id)
        except Exception as exc:
            raise RuntimeError(
                f"Cannot remove '{member_name}' workspace because run {run_id} did not finish cancellation: {exc}"
            ) from exc
        db_mod, _conn = await self._db()
        latest = await db_mod.get_agent_run(run_id)
        terminal = {"cancelled", "completed", "failed"}
        statuses = [(result or {}).get("status"), (latest or {}).get("status")]
        status = next((value for value in statuses if value in terminal), None)
        if status is None:
            status = next((value for value in statuses if value), "unknown")
            raise RuntimeError(
                f"Cannot remove '{member_name}' workspace while run {run_id} has unconfirmed status '{status}'"
            )

    async def _guard_unlanded(self, swarm: dict[str, Any], payload: dict[str, Any]) -> None:
        """Refuse teardown that would delete worker work merged nowhere, unless forced."""
        if payload.get("force"):
            return
        _db_mod, conn = await self._db()
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarm_members WHERE swarm_id = ? AND state != 'killed' ORDER BY created_at ASC",
            (swarm["swarm_id"],),
        )
        issues = []
        for row in rows:
            issue = await swarm_land.member_unlanded(self._run_git, swarm, dict(row))
            if issue:
                issues.append(issue)
        if issues:
            raise ValueError(swarm_land.describe_unlanded(issues))

    async def _handle_channel_action(
        self,
        swarm: dict[str, Any],
        actor: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if actor in {"narrator", "monitor"}:
            raise PermissionError(f"{actor} cannot modify channels")
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        ch_name = str(payload.get("channel") or "").strip().lstrip("#").lower()
        if not ch_name or not _NAME_RE.match(ch_name):
            raise ValueError("channel must be a short lowercase name (e.g. 'auth' or 'frontend')")
        if ch_name == "main":
            raise ValueError("The 'main' channel is built-in and cannot be modified")

        now = time.time()
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarm_channels WHERE swarm_id = ? AND channel = ?",
            (sid, ch_name),
        )
        existing = dict(rows[0]) if rows else None
        topic = str(payload.get("topic") or (existing or {}).get("topic") or "").strip()
        archive = payload.get("archive")
        subscribe = payload.get("subscribe")
        members_arg = payload.get("members") or []
        if isinstance(members_arg, str):
            members_arg = [members_arg]

        subs: list[str] = (
            json.loads(existing["subscribers"]) if existing and existing.get("subscribers") else []
        )
        for m_name in members_arg:
            clean = str(m_name).strip().lower()
            if clean:
                if subscribe is False and clean in subs:
                    subs.remove(clean)
                elif subscribe is not False and clean not in subs:
                    subs.append(clean)
        if subscribe is True and actor not in subs:
            subs.append(actor)
        elif subscribe is False and not members_arg and actor in subs:
            subs.remove(actor)

        archived_flag = int(bool(archive)) if archive is not None else int((existing or {}).get("archived") or 0)
        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "INSERT INTO swarm_channels (swarm_id, channel, topic, created_by, archived, subscribers, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(swarm_id, channel) DO UPDATE SET topic = excluded.topic, archived = excluded.archived, subscribers = excluded.subscribers",
                (sid, ch_name, topic, actor, archived_flag, json.dumps(subs), now),
            )
            await tx.execute("UPDATE swarms SET updated_at = ? WHERE swarm_id = ?", (now, sid))

        if not existing and topic:
            mention_str = " ".join(f"@{m}" for m in subs if m != actor)
            await self.post_message(
                f"{mention_str} Channel #{ch_name} opened: {topic}".strip(),
                channel=ch_name,
                swarm_id=sid,
                sender=actor,
                kind="system",
            )
        await self._broadcast_update(swarm)
        return await self.get_status_projection(sid)

    async def _handle_add_action(
        self,
        swarm: dict[str, Any],
        actor: str,
        payload: dict[str, Any],
        *,
        conversation_id: int | None = None,
    ) -> dict[str, Any]:
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        if actor in {"narrator", "monitor"}:
            raise PermissionError(f"{actor} cannot spawn workers")

        base_name = str(payload.get("name") or "").strip().lower()
        if not base_name or not _NAME_RE.match(base_name):
            raise ValueError("name is required and must be lowercase letters, digits, or hyphens")
        if base_name in {"coordinator", "user", "all"}:
            raise ValueError(f"'{base_name}' is a reserved swarm identity")

        brief = str(payload.get("brief") or "").strip()
        if not brief:
            raise ValueError("brief is required when adding a swarm worker")

        workspace_mode = str(payload.get("workspace") or "inherit").strip().lower()
        if workspace_mode not in {"inherit", "share", "branch"}:
            raise ValueError("workspace must be 'inherit', 'share', or 'branch'")

        tasks = payload.get("tasks")
        raw_n = payload.get("n")
        if raw_n is not None and raw_n != "":
            if isinstance(raw_n, bool):
                raise ValueError(f"n must be an integer between 1 and {_MAX_SHARDS_PER_ADD}")
            n_copies = int(raw_n)
            if n_copies < 1 or n_copies > _MAX_SHARDS_PER_ADD:
                raise ValueError(f"n must be between 1 and {_MAX_SHARDS_PER_ADD}")
        else:
            n_copies = 1

        if tasks and isinstance(tasks, list) and len(tasks) > 0:
            if len(tasks) > _MAX_SHARDS_PER_ADD:
                raise ValueError(f"tasks supports at most {_MAX_SHARDS_PER_ADD} shards per add call")
            specs = [
                (f"{base_name}-{idx + 1}" if len(tasks) > 1 else base_name, f"{brief}\n\nAssigned slice: {slice_text}")
                for idx, slice_text in enumerate(tasks)
            ]
        elif n_copies > 1:
            specs = [(f"{base_name}-{idx + 1}", brief) for idx in range(n_copies)]
        else:
            specs = [(base_name, brief)]

        for m_cand, _ in specs:
            if not _NAME_RE.match(m_cand):
                raise ValueError(f"Generated member name '{m_cand}' exceeds 40 characters or has invalid syntax")

        explicit_role = str(payload.get("role") or "").strip().lower()
        model_role: str | None = None
        if explicit_role == "grinder":
            role = "worker"
            model_role = "grinder"
        elif explicit_role in {"worker", "verifier", "narrator", "monitor"}:
            role = explicit_role
        elif base_name == "narrator":
            role = "narrator"
        elif base_name == "monitor":
            role = "monitor"
        elif _VERIFIER_NAME_RE.match(base_name):
            role = "verifier"
        elif base_name.startswith("grinder"):
            role = "worker"
            model_role = "grinder"
        else:
            role = "worker"

        conv_id = conversation_id or swarm.get("conversation_id")
        conv = await db_mod.get_conversation(int(conv_id)) if conv_id else None
        coord_rows = await conn.execute_fetchall(
            "SELECT model, harness FROM swarm_members WHERE swarm_id = ? AND name = ?",
            (sid, actor),
        )
        fallback_model = (coord_rows[0]["model"] if coord_rows else "") or (conv or {}).get("cc_model") or ""
        fallback_harness = _sanitize_child_harness(
            (coord_rows[0]["harness"] if coord_rows else "") or (conv or {}).get("mode") or "claude"
        )

        harness, resolved_model = await self.resolve_and_validate_model(
            payload.get("model"),
            role=model_role or role,
            conversation=conv,
            fallback_model=fallback_model,
            fallback_harness=fallback_harness,
        )
        caution = _caution_for_model(resolved_model, harness=harness)
        fork_from = str(payload.get("fork") or "").strip().lower() or None
        effort = str(payload.get("effort") or "").strip().lower() or None
        mentions_only = 0 if role == "narrator" else 1

        now = time.time()
        added_names: list[str] = []
        sup = self._get_supervisor_fn() if self._get_supervisor_fn else None
        isolated_worker = workspace_mode in swarm_land.ISOLATED_MODES and role not in {"narrator", "monitor"}
        if isolated_worker:
            # All isolated workers fork from one recorded base, even if the
            # user's checkout moves while later shards are still queued.
            rc, head_out, _err = await self._run_git(
                ["-C", str(Path(swarm["project_dir"]).resolve()), "rev-parse", "HEAD"], timeout=10.0
            )
            if rc != 0 or not head_out.strip():
                raise ValueError(
                    f"Cannot create git '{workspace_mode}' workspace in '{swarm['project_dir']}' "
                    "(not a git repository with commits). Use workspace='inherit' instead."
                )
            recorded_base = str(swarm.get("base_sha") or head_out.strip())
            rc, _out, err = await self._run_git(
                ["-C", str(Path(swarm["project_dir"]).resolve()), "rev-parse", "--verify", f"{recorded_base}^{{commit}}"],
                timeout=10.0,
            )
            if rc != 0:
                raise ValueError(f"Cannot resolve the swarm's recorded base '{recorded_base}': {err}")
            if not swarm.get("base_sha"):
                swarm = dict(swarm, base_sha=recorded_base)
                async with db_mod.write_transaction() as tx:
                    await tx.execute(
                        "UPDATE swarms SET base_sha = COALESCE(base_sha, ?) WHERE swarm_id = ?",
                        (recorded_base, sid),
                    )
        # One post for a sharded add keeps `main` readable at 32 shards; each
        # worker's own slice is in its member brief and wakeup prompt.
        aggregate = len(specs) > 1
        for member_name, member_brief in specs:
            prev_rows = await conn.execute_fetchall(
                "SELECT * FROM swarm_members WHERE swarm_id = ? AND name = ?",
                (sid, member_name),
            )
            prev_member = dict(prev_rows[0]) if prev_rows else None
            if prev_member and (
                prev_member.get("workspace_mode") != workspace_mode
                or prev_member.get("role") != role
            ):
                issue = await swarm_land.member_unlanded(self._run_git, swarm, prev_member)
                if issue:
                    raise ValueError(swarm_land.describe_unlanded([issue]))
            if prev_member and prev_member.get("current_run_id") and sup is not None:
                try:
                    await sup.cancel(prev_member["current_run_id"])
                except Exception:
                    pass

            if isolated_worker:
                worktree_path = self._member_workspace_path(swarm, member_name)
            else:
                worktree_path = await self._prepare_member_workspace(swarm, member_name, role, workspace_mode)
            workspace_changed = bool(
                prev_member
                and (
                    prev_member.get("workspace_mode") != workspace_mode
                    or prev_member.get("role") != role
                    or (prev_member.get("worktree_path") and prev_member.get("worktree_path") != worktree_path)
                )
            )
            if workspace_changed and prev_member:
                issue = await swarm_land.member_unlanded(self._run_git, swarm, prev_member)
                if issue:
                    raise ValueError(swarm_land.describe_unlanded([issue]))
                await self._cleanup_member_workspace(swarm, prev_member)
            member_base = None
            if isolated_worker:
                if prev_member and prev_member.get("base_sha") and prev_member.get("worktree_path") == worktree_path:
                    member_base = prev_member["base_sha"]
                else:
                    member_base = str(swarm.get("base_sha") or "") or None

            async with db_mod.write_transaction() as tx:
                await tx.execute(
                    "INSERT INTO swarm_members "
                    "(swarm_id, name, role, added_by, model, harness, effort, workspace_mode, worktree_path, state, mentions_only, wait_since, last_read_seq, fork_from, brief, base_sha, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?, 0, 0, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(swarm_id, name) DO UPDATE SET "
                    "role = excluded.role, added_by = excluded.added_by, model = excluded.model, harness = excluded.harness, "
                    "effort = excluded.effort, workspace_mode = excluded.workspace_mode, worktree_path = excluded.worktree_path, "
                    "state = 'waiting', current_run_id = NULL, mentions_only = excluded.mentions_only, "
                    "fork_from = excluded.fork_from, brief = excluded.brief, base_sha = excluded.base_sha, "
                    "updated_at = excluded.updated_at",
                    (
                        sid, member_name, role, actor, resolved_model, harness, effort,
                        workspace_mode, worktree_path, mentions_only, fork_from, member_brief, member_base, now, now,
                    ),
                )
            added_names.append(member_name)
            if not aggregate:
                await self.post_message(
                    f"@{member_name} {member_brief}",
                    channel="main",
                    swarm_id=sid,
                    sender=actor,
                    kind="brief",
                )
        if aggregate:
            mentions = " ".join(f"@{n}" for n in added_names)
            await self.post_message(
                f"{mentions} {brief}\n\n({len(added_names)} shards; each worker's assigned slice is in its own brief.)",
                channel="main",
                swarm_id=sid,
                sender=actor,
                kind="brief",
            )

        status = await self.get_status_projection(sid)
        status["added"] = added_names
        if caution:
            status["caution"] = caution
            status["warnings"] = [caution]
        return status

    async def _handle_model_switch(
        self,
        swarm: dict[str, Any],
        actor: str,
        payload: dict[str, Any],
        *,
        conversation_id: int | None = None,
    ) -> dict[str, Any]:
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        target_name = str(payload.get("name") or actor).strip().lower()
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarm_members WHERE swarm_id = ? AND name = ?",
            (sid, target_name),
        )
        if not rows:
            raise ValueError(f"Member '{target_name}' is not on the swarm roster")
        member = dict(rows[0])
        if actor not in {"coordinator", "user", target_name} and member.get("added_by") != actor:
            raise PermissionError(f"{actor} may not switch the model of '{target_name}'")
        if member["state"] == "killed":
            raise ValueError(f"Member '{target_name}' is killed and cannot be switched; use add instead")
        if member["state"] == "working" and member.get("current_run_id"):
            raise ValueError(
                f"Member '{target_name}' is currently working; wait for it to park or kill it before switching models"
            )

        conv_id = conversation_id or swarm.get("conversation_id")
        conv = await db_mod.get_conversation(int(conv_id)) if conv_id else None
        switch_role = "grinder" if target_name.startswith("grinder") and member["role"] == "worker" else member["role"]
        harness, new_model = await self.resolve_and_validate_model(
            payload.get("model"),
            role=switch_role,
            conversation=conv,
            fallback_model=member["model"],
            fallback_harness=member["harness"],
        )
        caution = _caution_for_model(new_model, harness=harness)
        new_effort = (
            str(payload.get("effort")).strip().lower()
            if payload.get("effort") is not None and str(payload.get("effort")).strip()
            else (member.get("effort") if harness == member.get("harness") else None)
        )
        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "UPDATE swarm_members SET model = ?, harness = ?, effort = ?, updated_at = ? WHERE swarm_id = ? AND name = ?",
                (new_model, harness, new_effort, time.time(), sid, target_name),
            )
        notice_sender = "coordinator" if actor == target_name and target_name != "coordinator" else actor
        await self.post_message(
            f"@{target_name} switched to model `{new_model}` (`{harness}`). Resume any unfinished work.",
            channel="main",
            swarm_id=sid,
            sender=notice_sender,
            kind="system",
        )
        status = await self.get_status_projection(sid)
        if caution:
            status["caution"] = caution
            status["warnings"] = [caution]
        return status

    async def _handle_kill_action(
        self,
        swarm: dict[str, Any],
        actor: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        target_name = str(payload.get("name") or "").strip().lower()
        if not target_name or target_name == "coordinator":
            raise ValueError("Specify a worker name to kill")
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarm_members WHERE swarm_id = ? AND name = ?",
            (sid, target_name),
        )
        if not rows:
            raise ValueError(f"Member '{target_name}' not found")
        member = dict(rows[0])
        if actor not in {"coordinator", "user"} and member.get("added_by") != actor:
            raise PermissionError(f"{actor} can only kill workers it added")

        if not payload.get("force"):
            issue = await swarm_land.member_unlanded(self._run_git, swarm, member)
            if issue:
                raise ValueError(swarm_land.describe_unlanded([issue]))

        if target_name == "narrator":
            ntask = self._narrator_tasks.pop(sid, None)
            if ntask and not ntask.done():
                ntask.cancel()

        run_id = member.get("current_run_id")
        if run_id:
            sup = self._get_supervisor_fn() if self._get_supervisor_fn else None
            await self._cancel_run_before_cleanup(sup, run_id, target_name)

        if not payload.get("force"):
            issue = await swarm_land.member_unlanded(self._run_git, swarm, member)
            if issue:
                raise ValueError(swarm_land.describe_unlanded([issue]))

        await self._cleanup_member_workspace(swarm, member)
        now = time.time()
        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "UPDATE swarm_members SET state = 'killed', current_run_id = NULL, worktree_path = NULL, updated_at = ? "
                "WHERE swarm_id = ? AND name = ?",
                (now, sid, target_name),
            )
            await tx.execute("UPDATE swarms SET updated_at = ? WHERE swarm_id = ?", (now, sid))
        self._pulse_wake(sid)
        await self._sync_baseline_view(sid, write_disk=True)
        await self._broadcast_update(swarm)
        return await self.get_status_projection(sid)

    # ── Board Posting, Reading & Waiting ──

    async def post_message(
        self,
        text: str,
        channel: str = "main",
        *,
        swarm_id: str | None = None,
        conversation_id: int | None = None,
        project_dir: str | None = None,
        run_id: str | None = None,
        sender: str | None = None,
        kind: str = "post",
    ) -> dict[str, Any]:
        clean_text = str(text or "").strip()
        if not clean_text:
            raise ValueError("post_message requires non-empty text")

        swarm, resolved_sender = await self.resolve_caller_context(
            conversation_id=conversation_id,
            project_dir=project_dir,
            run_id=run_id,
            swarm_id=swarm_id,
            caller=sender,
            create_if_missing=True,
        )
        if not swarm:
            raise ValueError("No active swarm for workspace")
        if swarm.get("status") == "archived":
            raise ValueError(
                f"Swarm '{swarm['swarm_id']}' is archived and read-only. Reopen it before posting."
            )
        if resolved_sender == "narrator":
            raise PermissionError(
                "The narrator does not post on the board; write to SWARM_DIR/view.json instead."
            )

        sid = swarm["swarm_id"]
        ch = str(channel or "main").strip().lstrip("#").lower() or "main"
        if ch != "main" and not _NAME_RE.match(ch):
            raise ValueError(f"Invalid channel name '{ch}'")
        db_mod, conn = await self._db()

        members = [
            dict(r)
            for r in await conn.execute_fetchall(
                "SELECT * FROM swarm_members WHERE swarm_id = ?", (sid,)
            )
        ]
        channels = [
            dict(r)
            for r in await conn.execute_fetchall(
                "SELECT * FROM swarm_channels WHERE swarm_id = ?", (sid,)
            )
        ]
        missing_channel = all(c["channel"] != ch for c in channels)
        if missing_channel:
            channels.append({"channel": ch, "subscribers": [resolved_sender], "archived": 0})

        _raw_tokens, resolved_mentions = _resolve_mentions(clean_text, members, channels, resolved_sender)
        refs = _extract_refs(clean_text)
        now = time.time()
        is_closing_done = resolved_sender in {"coordinator", "user"} and bool(_DONE_TOKEN_RE.search(clean_text))

        async with self._lock:
            async with db_mod.write_transaction() as tx:
                if missing_channel:
                    await tx.execute(
                        "INSERT OR IGNORE INTO swarm_channels (swarm_id, channel, topic, created_by, archived, subscribers, created_at) "
                        "VALUES (?, ?, '', ?, 0, ?, ?)",
                        (sid, ch, resolved_sender, json.dumps([resolved_sender]), now),
                    )
                seq_rows = await tx.execute_fetchall(
                    "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM swarm_posts WHERE swarm_id = ?",
                    (sid,),
                )
                next_seq = int(seq_rows[0]["max_seq"] or 0) + 1
                await tx.execute(
                    "INSERT INTO swarm_posts (swarm_id, seq, sender, channel, text, mentions, refs, kind, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sid, next_seq, resolved_sender, ch, clean_text,
                        json.dumps(resolved_mentions), json.dumps(refs), kind, now,
                    ),
                )
                await tx.execute(
                    "UPDATE swarm_members SET last_post_seq = ?, last_post_at = ?, "
                    "last_read_seq = MAX(last_read_seq, ?), wait_since = MAX(wait_since, ?), updated_at = ? "
                    "WHERE swarm_id = ? AND name = ?",
                    (next_seq, now, next_seq, next_seq, now, sid, resolved_sender),
                )
                new_status = swarm.get("status") or "active"
                if is_closing_done:
                    new_status = "completed"
                    await tx.execute(
                        "UPDATE swarm_members SET state = 'waiting', updated_at = ? "
                        "WHERE swarm_id = ? AND name = 'coordinator' AND state != 'killed'",
                        (now, sid),
                    )
                elif "@monitor resume" in clean_text.lower():
                    new_status = "active"
                await tx.execute(
                    "UPDATE swarms SET status = ?, updated_at = ? WHERE swarm_id = ?",
                    (new_status, now, sid),
                )

        swarm = dict(swarm, status=new_status, updated_at=now)
        self._pulse_wake(sid)

        post_record = {
            "swarm_id": sid,
            "seq": next_seq,
            "sender": resolved_sender,
            "channel": ch,
            "text": clean_text,
            "mentions": resolved_mentions,
            "refs": refs,
            "kind": kind,
            "created_at": now,
        }

        await self._sync_baseline_view(sid, write_disk=True)
        await self._broadcast_update(swarm)
        if new_status == "active" and not is_closing_done:
            await self._dispatch_wakes_for_post(swarm, post_record)
        return post_record

    async def read_board(
        self,
        *,
        since: int = 0,
        limit: int = 200,
        channel: str | None = "main",
        status: bool = False,
        swarm_id: str | None = None,
        conversation_id: int | None = None,
        project_dir: str | None = None,
        run_id: str | None = None,
        reader: str | None = None,
        _internal: bool = False,
    ) -> dict[str, Any]:
        if _internal and swarm_id:
            swarm = await self.get_swarm(swarm_id)
            resolved_reader = ""
        else:
            swarm, resolved_reader = await self.resolve_caller_context(
                conversation_id=conversation_id,
                project_dir=project_dir,
                run_id=run_id,
                swarm_id=swarm_id,
                caller=reader,
                create_if_missing=False,
            )
        if not swarm:
            empty_res: dict[str, Any] = {"swarm_id": None, "posts": [], "latest_seq": 0}
            if status:
                empty_res["roster"] = []
                empty_res["channels"] = []
            return empty_res

        sid = swarm["swarm_id"]
        db_mod, conn = await self._db()
        if channel == "":
            ch = "*"
        else:
            ch = str(channel or "main").strip().lstrip("#").lower()
        bounded_limit = max(1, min(int(limit or 200), 500))
        since_seq = int(since or 0)

        if ch in {"*", "all", ""}:
            if _internal and since_seq <= 0:
                rows = await conn.execute_fetchall(
                    "SELECT * FROM (SELECT * FROM swarm_posts WHERE swarm_id = ? ORDER BY seq DESC LIMIT ?) ORDER BY seq ASC",
                    (sid, bounded_limit),
                )
            else:
                rows = await conn.execute_fetchall(
                    "SELECT * FROM swarm_posts WHERE swarm_id = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                    (sid, since_seq, bounded_limit),
                )
        else:
            if _internal and since_seq <= 0:
                rows = await conn.execute_fetchall(
                    "SELECT * FROM (SELECT * FROM swarm_posts WHERE swarm_id = ? AND channel = ? ORDER BY seq DESC LIMIT ?) ORDER BY seq ASC",
                    (sid, ch, bounded_limit),
                )
            else:
                rows = await conn.execute_fetchall(
                    "SELECT * FROM swarm_posts WHERE swarm_id = ? AND channel = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                    (sid, ch, since_seq, bounded_limit),
                )

        posts = [
            {
                "seq": int(r["seq"]),
                "sender": r["sender"],
                "channel": r["channel"],
                "text": r["text"],
                "mentions": json.loads(r["mentions"] or "[]"),
                "refs": json.loads(r["refs"] or "[]"),
                "kind": r["kind"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        max_rows = await conn.execute_fetchall(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM swarm_posts WHERE swarm_id = ?",
            (sid,),
        )
        latest_seq = int(max_rows[0]["max_seq"] or 0)
        if not _internal and resolved_reader and posts:
            last_p_seq = posts[-1]["seq"]
            async with db_mod.write_transaction() as tx:
                await tx.execute(
                    "UPDATE swarm_members SET last_read_seq = MAX(last_read_seq, ?), "
                    "wait_since = MAX(wait_since, ?), updated_at = ? "
                    "WHERE swarm_id = ? AND name = ?",
                    (last_p_seq, last_p_seq, time.time(), sid, resolved_reader),
                )

        result: dict[str, Any] = {
            "swarm_id": sid,
            "title": swarm.get("title") or "",
            "swarm_status": swarm.get("status") or "active",
            "swarm_dir": swarm.get("swarm_dir") or "",
            "reader": resolved_reader,
            "latest_seq": latest_seq,
            "posts": posts,
        }
        if status:
            proj = await self.get_status_projection(sid)
            result["roster"] = proj["members"]
            result["channels"] = proj["channels"]
        return result

    async def swarm_wait(
        self,
        *,
        since: int = 0,
        mentions_only: bool = True,
        timeout_sec: float | None = None,
        swarm_id: str | None = None,
        conversation_id: int | None = None,
        project_dir: str | None = None,
        run_id: str | None = None,
        caller: str | None = None,
    ) -> dict[str, Any]:
        swarm, member_name = await self.resolve_caller_context(
            conversation_id=conversation_id,
            project_dir=project_dir,
            run_id=run_id,
            swarm_id=swarm_id,
            caller=caller,
            create_if_missing=False,
        )
        if not swarm:
            return {"status": "empty", "posts": [], "latest_seq": 0}
        if swarm.get("status") == "archived":
            return {"status": "archived", "swarm_id": swarm["swarm_id"], "posts": [], "latest_seq": 0}

        sid = swarm["swarm_id"]
        db_mod, conn = await self._db()
        wait_since = int(since or 0)
        now = time.time()

        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "UPDATE swarm_members SET wait_since = MAX(wait_since, ?), mentions_only = ?, "
                "last_read_seq = MAX(last_read_seq, ?), updated_at = ? "
                "WHERE swarm_id = ? AND name = ?",
                (wait_since, 1 if mentions_only else 0, wait_since, now, sid, member_name),
            )

        async def _mark_woken(matched_posts: list[dict[str, Any]]) -> dict[str, Any]:
            top_seq = matched_posts[-1]["seq"]
            async with db_mod.write_transaction() as tx:
                if member_name != "coordinator":
                    await tx.execute(
                        "UPDATE swarm_members SET state = 'working', last_read_seq = MAX(last_read_seq, ?), "
                        "wait_since = MAX(wait_since, ?), updated_at = ? "
                        "WHERE swarm_id = ? AND name = ? AND state != 'killed'",
                        (top_seq, top_seq, time.time(), sid, member_name),
                    )
                else:
                    await tx.execute(
                        "UPDATE swarm_members SET last_read_seq = MAX(last_read_seq, ?), "
                        "wait_since = MAX(wait_since, ?), updated_at = ? "
                        "WHERE swarm_id = ? AND name = ?",
                        (top_seq, top_seq, time.time(), sid, member_name),
                    )
            return {
                "status": "woken",
                "member": member_name,
                "latest_seq": top_seq,
                "posts": matched_posts,
            }

        matching = await self._matching_posts_for_member(sid, member_name, wait_since, mentions_only)
        if matching:
            return await _mark_woken(matching)

        if timeout_sec is None:
            timeout_sec = 45.0 if member_name == "coordinator" else 2.5
        else:
            timeout_sec = max(0.1, min(float(timeout_sec), 120.0))

        async with db_mod.write_transaction() as tx:
            await tx.execute(
                "UPDATE swarm_members SET state = 'waiting', updated_at = ? WHERE swarm_id = ? AND name = ? AND state != 'killed'",
                (time.time(), sid, member_name),
            )
        await self._broadcast_update(swarm)

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            matching = await self._matching_posts_for_member(sid, member_name, wait_since, mentions_only)
            if matching:
                return await _mark_woken(matching)
            if member_name == "coordinator":
                w_rows = await conn.execute_fetchall(
                    "SELECT COUNT(*) AS cnt FROM swarm_members WHERE swarm_id = ? AND name != 'coordinator' AND state = 'working'",
                    (sid,),
                )
                narrator_pending = bool(sid in self._narrator_tasks and not self._narrator_tasks[sid].done())
                if int(w_rows[0]["cnt"] or 0) == 0 and not narrator_pending:
                    break
            ev = self._event_for(sid)
            remaining = max(0.05, min(1.0, deadline - time.monotonic()))
            try:
                await asyncio.wait_for(ev.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pass

        # Final post-deadline check to close any race window
        matching = await self._matching_posts_for_member(sid, member_name, wait_since, mentions_only)
        if matching:
            return await _mark_woken(matching)

        proj = await self.get_status_projection(sid)
        if member_name == "coordinator":
            any_working = any(
                m["name"] != "coordinator" and m["state"] == "working"
                for m in proj["members"]
            )
            return {
                "status": "timeout" if any_working else "idle",
                "member": member_name,
                "wait_since": wait_since,
                "latest_seq": proj["latest_seq"],
                "roster": proj["members"],
                "message": (
                    "Workers are still running; call swarm_wait again to continue waiting for board posts."
                    if any_working
                    else "No workers are currently running; inspect the board or roster before closing."
                ),
            }

        return {
            "status": "parked",
            "member": member_name,
            "wait_since": wait_since,
            "latest_seq": proj["latest_seq"],
            "roster": proj["members"],
            "message": (
                "Parked in 'waiting' state at zero cost. End your turn now without further tool calls; "
                "Loom will automatically wake and resume you when a matching post lands on the board."
            ),
        }

    async def _matching_posts_for_member(
        self,
        swarm_id: str,
        member_name: str,
        since: int,
        mentions_only: bool,
    ) -> list[dict[str, Any]]:
        _db_mod, conn = await self._db()
        rows = await conn.execute_fetchall(
            "SELECT * FROM swarm_posts WHERE swarm_id = ? AND seq > ? AND sender != ? ORDER BY seq ASC",
            (swarm_id, int(since), member_name),
        )
        if not rows:
            return []

        ch_rows = await conn.execute_fetchall(
            "SELECT channel, subscribers FROM swarm_channels WHERE swarm_id = ? AND archived = 0",
            (swarm_id,),
        )
        subscribed_channels = {"main"}
        for r in ch_rows:
            subs = json.loads(r["subscribers"] or "[]")
            if member_name == "narrator" or "*" in subs or member_name in subs:
                subscribed_channels.add(r["channel"])

        matched: list[dict[str, Any]] = []
        for r in rows:
            mentions = json.loads(r["mentions"] or "[]")
            is_mentioned = member_name in mentions
            in_channel = r["channel"] in subscribed_channels
            if is_mentioned or (not mentions_only and in_channel):
                matched.append({
                    "seq": int(r["seq"]),
                    "sender": r["sender"],
                    "channel": r["channel"],
                    "text": r["text"],
                    "mentions": mentions,
                    "refs": json.loads(r["refs"] or "[]"),
                    "kind": r["kind"],
                    "created_at": r["created_at"],
                })
        return matched

    # ── Worker Wakeup Dispatch & Child Run Supervision ──

    @staticmethod
    def _member_unread_cursor(member: dict[str, Any]) -> int:
        return max(int(member.get("wait_since") or 0), int(member.get("last_read_seq") or 0))

    async def _dispatch_wakes_for_post(self, swarm: dict[str, Any], post: dict[str, Any]) -> None:
        if swarm.get("status") != "active":
            return
        sid = swarm["swarm_id"]
        _db_mod, conn = await self._db()
        members = [
            dict(r)
            for r in await conn.execute_fetchall(
                "SELECT * FROM swarm_members WHERE swarm_id = ? AND state IN ('waiting', 'stopped')",
                (sid,),
            )
        ]
        for member in members:
            mname = member["name"]
            if mname in {"coordinator", post["sender"]}:
                continue
            matching = await self._matching_posts_for_member(
                sid,
                mname,
                self._member_unread_cursor(member),
                bool(member.get("mentions_only")),
            )
            if not matching:
                continue
            if mname == "narrator":
                self._schedule_narrator_wake(swarm, member)
            else:
                await self._launch_member_turn(swarm, member, matching)

    def _schedule_narrator_wake(self, swarm: dict[str, Any], narrator_member: dict[str, Any]) -> None:
        sid = swarm["swarm_id"]
        existing = self._narrator_tasks.get(sid)
        if existing and not existing.done():
            return

        async def _debounced_narrator():
            try:
                await asyncio.sleep(1.5)
                fresh_swarm = await self.get_swarm(sid)
                if not fresh_swarm or fresh_swarm.get("status") != "active":
                    return
                _db_mod, conn = await self._db()
                rows = await conn.execute_fetchall(
                    "SELECT * FROM swarm_members WHERE swarm_id = ? AND name = 'narrator'",
                    (sid,),
                )
                if not rows or rows[0]["state"] in {"working", "killed"}:
                    return
                member = dict(rows[0])
                matching = await self._matching_posts_for_member(
                    sid, "narrator", self._member_unread_cursor(member), False
                )
                if matching:
                    await self._launch_member_turn(fresh_swarm, member, matching)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.debug("Debounced narrator wake failed for %s", sid, exc_info=True)

        task = asyncio.create_task(_debounced_narrator(), name=f"swarm-narrator-{sid[-6:]}")
        self._narrator_tasks[sid] = task

    async def _collect_fork_context(self, swarm: dict[str, Any], fork_from: str | None, conv_id: int | None) -> str:
        if not fork_from:
            return ""
        _db_mod, conn = await self._db()
        sid = swarm["swarm_id"]
        if fork_from == "coordinator" and conv_id:
            try:
                mrows = await conn.execute_fetchall(
                    "SELECT role, substr(content, 1, 800) AS snippet FROM messages "
                    "WHERE conversation_id = ? AND content != '' ORDER BY id DESC LIMIT 6",
                    (int(conv_id),),
                )
                if mrows:
                    lines = [f"- **{r['role']}**: {str(r['snippet']).strip()}" for r in reversed(mrows)]
                    return "## Forked Coordinator Context\n\n" + "\n".join(lines) + "\n\n"
            except Exception:
                return ""
        src_rows = await conn.execute_fetchall(
            "SELECT brief FROM swarm_members WHERE swarm_id = ? AND name = ?",
            (sid, fork_from),
        )
        post_rows = await conn.execute_fetchall(
            "SELECT seq, channel, substr(text, 1, 600) AS snippet FROM swarm_posts "
            "WHERE swarm_id = ? AND sender = ? ORDER BY seq DESC LIMIT 8",
            (sid, fork_from),
        )
        parts = []
        if src_rows and src_rows[0]["brief"]:
            parts.append(f"- **@{fork_from} Brief**: {src_rows[0]['brief']}")
        for pr in reversed(post_rows):
            parts.append(f"- **#{pr['seq']} [#{pr['channel']}]**: {pr['snippet']}")
        if parts:
            return f"## Forked Context from @{fork_from}\n\n" + "\n".join(parts) + "\n\n"
        return ""

    async def _launch_member_turn(
        self,
        swarm: dict[str, Any],
        member: dict[str, Any],
        unread_posts: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Spawn a durable Loom child run for `member` if it is not already working."""
        async with self._launch_lock:
            db_mod, conn = await self._db()
            sid = swarm["swarm_id"]
            mname = member["name"]

            fresh_swarm = await self.get_swarm(sid)
            if not fresh_swarm or fresh_swarm.get("status") != "active":
                return None

            mrows = await conn.execute_fetchall(
                "SELECT * FROM swarm_members WHERE swarm_id = ? AND name = ?",
                (sid, mname),
            )
            if not mrows:
                return None
            member = dict(mrows[0])
            if member.get("state") == "killed":
                return None

            conv_id = fresh_swarm.get("conversation_id")
            if not conv_id:
                crows = await conn.execute_fetchall(
                    "SELECT id, project_dir FROM conversations ORDER BY updated_at DESC LIMIT 200"
                )
                target_wkey = fresh_swarm["workspace_key"]
                matched_conv = next(
                    (int(r["id"]) for r in crows if normalize_workspace_key(r["project_dir"]) == target_wkey),
                    None,
                )
                if matched_conv is not None:
                    conv_id = matched_conv
                    async with db_mod.write_transaction() as tx:
                        await tx.execute("UPDATE swarms SET conversation_id = ? WHERE swarm_id = ?", (conv_id, sid))
                else:
                    return None

            if self._ensure_supervisor_fn is not None:
                await self._ensure_supervisor_fn()
            sup = self._get_supervisor_fn() if self._get_supervisor_fn else None
            if sup is None:
                return None

            cur_run_id = member.get("current_run_id")
            if cur_run_id:
                cur_run = await db_mod.get_agent_run(cur_run_id)
                if cur_run and cur_run.get("status") in {"queued", "launching", "running"}:
                    return cur_run

            role = member.get("role") or "worker"
            member_cwd = member.get("worktree_path") or fresh_swarm["project_dir"]
            if role == "monitor":
                access = {"read": ["."], "write": [], "execute": False, "sensitive": False}
            elif role == "narrator":
                access = {"read": ["."], "write": ["."], "execute": False, "sensitive": False}
            elif role == "verifier" and member.get("workspace_mode") == "inherit":
                access = {"read": ["."], "write": [], "execute": True, "sensitive": False}
            else:
                access = None

            fork_context = await self._collect_fork_context(fresh_swarm, member.get("fork_from"), int(conv_id))
            prompt = self._build_member_wakeup_prompt(fresh_swarm, member, unread_posts, fork_context=fork_context)
            latest_unread_seq = unread_posts[-1]["seq"] if unread_posts else self._member_unread_cursor(member)

            try:
                run = await sup.spawn(
                    int(conv_id),
                    prompt,
                    harness=_sanitize_child_harness(member.get("harness")),
                    model=member.get("model") or None,
                    effort=member.get("effort") if member.get("harness") == "claude" else None,
                    project_dir=str(member_cwd),
                    access=access,
                    defer_start=True,
                )
            except Exception as exc:
                log.warning("Failed to launch swarm member %s in %s: %s", mname, sid, exc)
                async with db_mod.write_transaction() as tx:
                    await tx.execute(
                        "UPDATE swarm_members SET state = 'stopped', current_run_id = NULL, updated_at = ? "
                        "WHERE swarm_id = ? AND name = ? AND state != 'killed'",
                        (time.time(), sid, mname),
                    )
                return None

            now = time.time()
            async with db_mod.write_transaction() as tx:
                await tx.execute(
                    "UPDATE swarm_members SET state = 'working', current_run_id = ?, "
                    "last_read_seq = MAX(last_read_seq, ?), wait_since = MAX(wait_since, ?), updated_at = ? "
                    "WHERE swarm_id = ? AND name = ? AND state != 'killed'",
                    (run["run_id"], latest_unread_seq, latest_unread_seq, now, sid, mname),
                )
                check_rows = await tx.execute_fetchall(
                    "SELECT state FROM swarm_members WHERE swarm_id = ? AND name = ?",
                    (sid, mname),
                )
            if not check_rows or check_rows[0]["state"] == "killed":
                try:
                    await sup.cancel(run["run_id"])
                except Exception:
                    pass
                return None

            if hasattr(sup, "wake"):
                sup.wake()
            await self._broadcast_update(fresh_swarm)
            return run

    def _build_member_wakeup_prompt(
        self,
        swarm: dict[str, Any],
        member: dict[str, Any],
        unread_posts: list[dict[str, Any]],
        *,
        fork_context: str = "",
    ) -> str:
        from exo.workspace.loom_agent_prompt import load_loom_man_pages

        pages = load_loom_man_pages()
        role = member.get("role") or "worker"
        if role == "narrator":
            guide = pages.get("swarm-narrator", "")
        elif role == "monitor":
            guide = pages.get("swarm-monitor", "")
        else:
            guide = pages.get("swarm-worker", "")

        post_lines = []
        for p in unread_posts[-30:]:
            post_lines.append(f"#{p['seq']} [{p['sender']} -> #{p['channel']}]: {p['text']}")
        board_block = "\n".join(post_lines) if post_lines else "(No new posts; call read_board(since=0, status=True) to inspect.)"

        return (
            f"# Loom Mycelium Swarm Wakeup — @{member['name']} ({role})\n\n"
            f"- **Swarm ID**: `{swarm['swarm_id']}`\n"
            f"- **Swarm Title**: {swarm.get('title') or '(untitled)'}\n"
            f"- **Your Roster Name**: `{member['name']}` (`role={role}`, `workspace={member.get('workspace_mode', 'inherit')}`)\n"
            f"- **Working Directory**: `{member.get('worktree_path') or swarm['project_dir']}`\n"
            f"- **SWARM_DIR**: `{swarm['swarm_dir']}`\n"
            f"- **Your Assignment Brief**: {member.get('brief') or '(see board)'}\n\n"
            f"{fork_context}"
            f"## Unread Board Posts Triggering This Wakeup\n\n"
            f"{board_block}\n\n"
            f"## Role Instructions\n\n"
            f"{guide}\n"
        )

    async def tick(self) -> None:
        """Periodic maintenance called by AgentSupervisor: reconcile finished member runs & 3-min monitor."""
        if self._ticking:
            return
        self._ticking = True
        try:
            await self._tick_inner()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("Swarm maintenance tick skipped", exc_info=True)
        finally:
            self._ticking = False

    async def _tick_inner(self) -> None:
        db_mod, conn = await self._db()

        tracked_rows = await conn.execute_fetchall(
            "SELECT * FROM swarm_members WHERE current_run_id IS NOT NULL AND state IN ('working', 'waiting')"
        )
        for row in tracked_rows:
            member = dict(row)
            run_id = member["current_run_id"]
            run = await db_mod.get_agent_run(run_id)
            if run and run.get("status") in {"queued", "launching", "running"}:
                continue
            sid = member["swarm_id"]
            rstatus = (run or {}).get("status")
            new_state = "waiting" if rstatus == "completed" else "stopped"
            cursor = self._member_unread_cursor(member)
            async with db_mod.write_transaction() as tx:
                await tx.execute(
                    "UPDATE swarm_members SET state = ?, current_run_id = NULL, "
                    "wait_since = MAX(wait_since, ?), last_read_seq = MAX(last_read_seq, ?), updated_at = ? "
                    "WHERE swarm_id = ? AND name = ? AND current_run_id = ? AND state != 'killed'",
                    (new_state, cursor, cursor, time.time(), sid, member["name"], run_id),
                )
            swarm = await self.get_swarm(sid)
            if swarm:
                await self._sync_baseline_view(sid, write_disk=True)
                await self._broadcast_update(swarm)
                if new_state == "waiting" and swarm.get("status") == "active":
                    fresh_rows = await conn.execute_fetchall(
                        "SELECT * FROM swarm_members WHERE swarm_id = ? AND name = ?",
                        (sid, member["name"]),
                    )
                    if fresh_rows and fresh_rows[0]["state"] == "waiting":
                        fresh_member = dict(fresh_rows[0])
                        fresh_cursor = self._member_unread_cursor(fresh_member)
                        matching = await self._matching_posts_for_member(
                            sid, fresh_member["name"], fresh_cursor, bool(fresh_member.get("mentions_only"))
                        )
                        if matching:
                            await self._launch_member_turn(swarm, fresh_member, matching)

        # 3-minute stall monitor tick for active swarms with a registered `monitor` member
        now = time.time()
        monitor_rows = await conn.execute_fetchall(
            "SELECT m.*, s.status AS swarm_status FROM swarm_members m "
            "JOIN swarms s ON s.swarm_id = m.swarm_id "
            "WHERE m.name = 'monitor' AND m.state = 'waiting' AND m.current_run_id IS NULL AND s.status = 'active'"
        )
        for mrow in monitor_rows:
            sid = mrow["swarm_id"]
            last_tick = self._last_monitor_tick.get(sid, float(mrow["created_at"] or 0))
            if now - last_tick < 180.0:
                continue
            self._last_monitor_tick[sid] = now
            swarm = await self.get_swarm(sid)
            if swarm and swarm.get("status") == "active":
                await self._launch_member_turn(swarm, dict(mrow), [])

    # ── Status, Narrator `view.json`, and Mycelium Graph Projections ──

    async def get_status_projection(self, swarm_id: str) -> dict[str, Any]:
        swarm = await self.get_swarm(swarm_id)
        if not swarm:
            return {"swarm_id": swarm_id, "status": "not_found", "members": [], "channels": [], "latest_seq": 0}
        _db_mod, conn = await self._db()
        now = time.time()
        mrows = await conn.execute_fetchall(
            "SELECT * FROM swarm_members WHERE swarm_id = ? ORDER BY CASE WHEN name = 'coordinator' THEN 0 ELSE 1 END, created_at ASC",
            (swarm_id,),
        )
        crows = await conn.execute_fetchall(
            "SELECT * FROM swarm_channels WHERE swarm_id = ? ORDER BY CASE WHEN channel = 'main' THEN 0 ELSE 1 END, created_at ASC",
            (swarm_id,),
        )
        max_rows = await conn.execute_fetchall(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM swarm_posts WHERE swarm_id = ?",
            (swarm_id,),
        )
        latest_seq = int(max_rows[0]["max_seq"] or 0)

        channels = [
            {
                "channel": r["channel"],
                "topic": r["topic"],
                "created_by": r["created_by"],
                "archived": bool(r["archived"]),
                "subscribers": json.loads(r["subscribers"] or "[]"),
            }
            for r in crows
        ]

        members = []
        for r in mrows:
            mname = r["name"]
            m_channels = ["main"] + [
                c["channel"] for c in channels
                if c["channel"] != "main" and not c["archived"] and (mname == "narrator" or "*" in c["subscribers"] or mname in c["subscribers"])
            ]
            last_at = r["last_post_at"]
            members.append({
                "name": mname,
                "role": r["role"],
                "added_by": r["added_by"],
                "model": r["model"],
                "harness": r["harness"],
                "effort": r["effort"],
                "workspace_mode": r["workspace_mode"],
                "worktree_path": r["worktree_path"],
                "channels": m_channels,
                "state": r["state"],
                "mentions_only": bool(r["mentions_only"]),
                "wait_since": int(r["wait_since"] or 0),
                "last_read_seq": int(r["last_read_seq"] or 0),
                "last_post_seq": r["last_post_seq"],
                "last_post_at": last_at,
                "last_post_age_s": round(now - float(last_at), 1) if last_at else None,
                "current_run_id": r["current_run_id"],
                "fork_from": r["fork_from"],
                "brief": r["brief"],
            })

        return {
            "swarm_id": swarm["swarm_id"],
            "workspace_key": swarm["workspace_key"],
            "project_dir": swarm["project_dir"],
            "conversation_id": swarm.get("conversation_id"),
            "title": swarm.get("title") or "",
            "status": swarm.get("status") or "active",
            "swarm_dir": swarm.get("swarm_dir") or "",
            "latest_seq": latest_seq,
            "members": members,
            "channels": channels,
            "created_at": swarm.get("created_at"),
            "updated_at": swarm.get("updated_at"),
        }

    async def _sync_baseline_view(self, swarm_id: str, *, write_disk: bool = True) -> dict[str, Any]:
        """Keep `SWARM_DIR/view.json` live from board & roster state, preserving narrator synthesis."""
        async with self._view_lock:
            swarm = await self.get_swarm(swarm_id)
            if not swarm:
                return {}
            view_path = Path(swarm["swarm_dir"]) / "view.json"
            existing: dict[str, Any] = {}
            if view_path.exists():
                try:
                    loaded = json.loads(view_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    existing = {}

            narrator_authored = bool(existing and not existing.get("_baseline"))
            status_proj = await self.get_status_projection(swarm_id)
            board_proj = await self.read_board(swarm_id=swarm_id, since=0, limit=100, channel="*", _internal=True)
            posts = board_proj.get("posts") or []
            members = status_proj.get("members") or []

            raw_now = existing.get("now")
            now_map: dict[str, Any] = dict(raw_now) if isinstance(raw_now, dict) else {}
            latest_by_sender: dict[str, dict[str, Any]] = {}
            for p in posts:
                latest_by_sender[p["sender"]] = p
            for m in members:
                mname = m["name"]
                if m["state"] == "killed":
                    now_map[mname] = "Completed and retired"
                elif narrator_authored and mname in now_map and str(now_map[mname]).strip():
                    continue
                elif mname in latest_by_sender:
                    lp = latest_by_sender[mname]
                    snippet = lp["text"].replace("\n", " ").strip()[:110]
                    now_map[mname] = f"#{lp['seq']}: {snippet}"
                elif m.get("brief"):
                    now_map[mname] = f"{m['state'].capitalize()} — {m['brief'].splitlines()[0][:90]}"
                else:
                    now_map[mname] = m["state"].capitalize()

            task_workers = [m for m in members if m["role"] in {"worker", "verifier"}]
            raw_ws = existing.get("workstreams")
            valid_existing_ws = (
                [w for w in raw_ws if isinstance(w, dict)]
                if isinstance(raw_ws, list)
                else []
            )
            if narrator_authored and valid_existing_ws:
                workstreams = valid_existing_ws
            elif not valid_existing_ws or len(valid_existing_ws) < len(task_workers):
                workstreams = []
                for m in task_workers:
                    m_posts = [p for p in posts if p["sender"] == m["name"] or m["name"] in (p.get("mentions") or [])]
                    refs = [p["seq"] for p in m_posts[-5:]]
                    w_state = (
                        "done" if m["state"] == "killed" or status_proj["status"] == "completed"
                        else ("verifying" if m["role"] == "verifier" and m["state"] == "working"
                              else ("active" if m["state"] == "working" else "waiting"))
                    )
                    prog = (
                        1.0 if w_state == "done"
                        else (0.75 if m.get("last_post_seq") else (0.35 if m["state"] == "working" else 0.15))
                    )
                    workstreams.append({
                        "id": f"ws-{m['name']}",
                        "title": f"@{m['name']} ({m['role']})",
                        "owner": m["name"],
                        "channel": m["channels"][-1] if m.get("channels") else "main",
                        "state": w_state,
                        "progress": prog,
                        "summary": now_map.get(m["name"]) or m.get("brief", "")[:140],
                        "refs": refs,
                    })
            else:
                workstreams = valid_existing_ws

            raw_reel = existing.get("reel")
            if narrator_authored and isinstance(raw_reel, list) and len(raw_reel) > 0:
                reel = [r for r in raw_reel if isinstance(r, dict)]
            else:
                reel = [
                    {
                        "seq": p["seq"],
                        "by": p["sender"],
                        "channel": p["channel"],
                        "headline": p["text"].replace("\n", " ").strip()[:140],
                    }
                    for p in reversed(posts[-12:])
                ]

            def _safe_float(val: Any, default: float = 0.0) -> float:
                if isinstance(val, bool):
                    return default
                try:
                    return float(val)
                except (TypeError, ValueError):
                    return default

            done_count = sum(1 for w in workstreams if w.get("state") == "done")
            raw_overall = existing.get("overall_progress")
            if status_proj["status"] == "completed":
                overall = 1.0
            elif narrator_authored and isinstance(raw_overall, (int, float)) and not isinstance(raw_overall, bool):
                overall = round(max(0.0, min(1.0, float(raw_overall))), 2)
            elif workstreams:
                overall = round(sum(_safe_float(w.get("progress"), 0.0) for w in workstreams) / len(workstreams), 2)
            else:
                overall = 0.1

            phase = (
                "done" if status_proj["status"] == "completed"
                else ((existing.get("phase") if narrator_authored and isinstance(existing.get("phase"), str) else None)
                      or ("verifying" if any(m["role"] == "verifier" and m["state"] == "working" for m in members)
                          else ("executing" if task_workers else "orienting")))
            )

            first_goal_post = next((p for p in posts if p.get("kind") != "system"), posts[0] if posts else None)
            goal = (existing.get("goal") if narrator_authored and isinstance(existing.get("goal"), str) else None) or (
                first_goal_post["text"].splitlines()[0][:180] if first_goal_post else (status_proj["title"] or "Coordinating workspace swarm")
            )
            running_summary = (
                existing.get("running_summary")
                if narrator_authored and isinstance(existing.get("running_summary"), str)
                else None
            ) or (
                f"{len(members)} members on the roster ({sum(1 for m in members if m['state'] == 'working')} working, "
                f"{sum(1 for m in members if m['state'] == 'waiting')} waiting). "
                f"{status_proj['latest_seq']} board posts across {len(status_proj['channels'])} channel(s); {done_count}/{len(workstreams)} workstreams complete."
            )

            raw_threads = existing.get("threads")
            threads = (
                [t for t in raw_threads if isinstance(t, dict)]
                if narrator_authored and isinstance(raw_threads, list) and raw_threads
                else ([{
                    "id": "t-main",
                    "title": status_proj["title"] or "Main Swarm Execution",
                    "summary": running_summary,
                    "workstream_ids": [str(w.get("id") or "") for w in workstreams],
                }] if workstreams else [])
            )

            view_payload = {
                "_baseline": not narrator_authored,
                "title": status_proj["title"] or (existing.get("title") if isinstance(existing.get("title"), str) else "") or "Mycelium Swarm",
                "goal": goal,
                "phase": phase,
                "overall_progress": overall,
                "running_summary": running_summary,
                "feedback_ack": existing.get("feedback_ack") if isinstance(existing.get("feedback_ack"), str) else "",
                "threads": threads,
                "workstreams": workstreams,
                "attention": existing.get("attention") if isinstance(existing.get("attention"), list) else [],
                "milestones": existing.get("milestones") if isinstance(existing.get("milestones"), list) else [],
                "risks": existing.get("risks") if isinstance(existing.get("risks"), list) else [],
                "now": now_map,
                "reel": reel,
                "updated_at": existing.get("updated_at") if (narrator_authored and not write_disk) else time.time(),
            }
            if write_disk and not narrator_authored:
                try:
                    view_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path = view_path.with_name(f"{view_path.name}.tmp")
                    tmp_path.write_text(json.dumps(view_payload, indent=2, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp_path, view_path)
                except OSError:
                    pass
            elif not view_path.exists():
                try:
                    view_path.parent.mkdir(parents=True, exist_ok=True)
                    view_path.write_text(json.dumps(view_payload, indent=2, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass
            return view_payload

    async def get_full_mycelial_bundle(self, swarm_id: str) -> dict[str, Any]:
        """Return status + narrator view.json + board posts + topology graph for the Mycelium UI."""
        status_proj = await self.get_status_projection(swarm_id)
        if status_proj.get("status") == "not_found":
            return status_proj
        board_proj = await self.read_board(swarm_id=swarm_id, since=0, limit=300, channel="*", _internal=True)
        view_data = await self._sync_baseline_view(swarm_id, write_disk=False)
        posts = board_proj.get("posts") or []
        members = status_proj.get("members") or []
        channels = status_proj.get("channels") or []

        nodes: list[dict[str, Any]] = []
        member_names = {m["name"] for m in members}
        post_counts: dict[str, int] = {}
        for p in posts:
            post_counts[p["sender"]] = post_counts.get(p["sender"], 0) + 1

        for m in members:
            nodes.append({
                "id": m["name"],
                "label": f"@{m['name']}",
                "role": m["role"],
                "state": m["state"],
                "model": m["model"],
                "harness": m["harness"],
                "workspace_mode": m["workspace_mode"],
                "channels": m["channels"],
                "added_by": m["added_by"],
                "fork_from": m["fork_from"],
                "post_count": post_counts.get(m["name"], 0),
                "last_post_seq": m["last_post_seq"],
                "now": (view_data.get("now") or {}).get(m["name"], ""),
            })
        has_user_edges = any(m.get("added_by") == "user" for m in members)
        if (post_counts.get("user", 0) > 0 or has_user_edges) and "user" not in member_names:
            nodes.append({
                "id": "user",
                "label": "@user",
                "role": "human",
                "state": "waiting",
                "model": "human",
                "harness": "browser",
                "workspace_mode": "inherit",
                "channels": ["main"],
                "added_by": "user",
                "fork_from": None,
                "post_count": post_counts.get("user", 0),
                "last_post_seq": None,
                "now": "Human operator",
            })

        node_ids = {n["id"] for n in nodes}
        edges: list[dict[str, Any]] = []
        for m in members:
            if m["name"] != "coordinator" and m.get("added_by") and m["added_by"] in node_ids:
                edges.append({
                    "id": f"spawn:{m['added_by']}->{m['name']}",
                    "source": m["added_by"],
                    "target": m["name"],
                    "kind": "spawn",
                    "weight": 1,
                    "label": m["workspace_mode"],
                })
            if m.get("fork_from") and m["fork_from"] in node_ids:
                edges.append({
                    "id": f"fork:{m['fork_from']}->{m['name']}",
                    "source": m["fork_from"],
                    "target": m["name"],
                    "kind": "fork",
                    "weight": 1,
                    "label": "fork",
                })

        mention_pairs: dict[tuple[str, str], dict[str, Any]] = {}
        seq_author = {p["seq"]: p["sender"] for p in posts}
        citation_pairs: dict[tuple[str, str], dict[str, Any]] = {}

        for p in posts:
            sender = p["sender"]
            for target in p.get("mentions") or []:
                if target != sender and sender in node_ids and target in node_ids:
                    key = (sender, target)
                    entry = mention_pairs.setdefault(key, {"count": 0, "latest_seq": p["seq"], "channel": p["channel"]})
                    entry["count"] += 1
                    entry["latest_seq"] = p["seq"]
            for ref_seq in p.get("refs") or []:
                ref_Owner = seq_author.get(ref_seq)
                if ref_Owner and ref_Owner != sender and sender in node_ids and ref_Owner in node_ids:
                    key = (sender, ref_Owner)
                    entry = citation_pairs.setdefault(key, {"count": 0, "latest_ref": ref_seq, "latest_seq": p["seq"]})
                    entry["count"] += 1
                    entry["latest_ref"] = ref_seq
                    entry["latest_seq"] = p["seq"]

        for (src, dst), info in mention_pairs.items():
            edges.append({
                "id": f"mention:{src}->{dst}",
                "source": src,
                "target": dst,
                "kind": "mention",
                "weight": info["count"],
                "latest_seq": info["latest_seq"],
                "label": f"#{info['latest_seq']}" + (f" (×{info['count']})" if info["count"] > 1 else ""),
            })
        for (src, dst), info in citation_pairs.items():
            edges.append({
                "id": f"ref:{src}->{dst}",
                "source": src,
                "target": dst,
                "kind": "citation",
                "weight": info["count"],
                "latest_seq": info["latest_seq"],
                "label": f"ref #{info['latest_ref']}",
            })

        return {
            **status_proj,
            "view": view_data,
            "posts": posts,
            "graph": {
                "nodes": nodes,
                "edges": edges,
                "clusters": channels,
            },
        }
