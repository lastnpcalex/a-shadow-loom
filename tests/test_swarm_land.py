"""Fan-in (`swarm(action="land")`) and unlanded-work guards for Mycelium swarms.

Uses real temporary git repositories and the isolated swarm manager fixture;
no provider processes, production database, or host lifecycle are involved.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest
from tests.test_mycelial_swarm import isolated_swarm_manager  # noqa: F401  (fixture)

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _git(cwd, *args) -> str:
    res = subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True, creationflags=_NOWIN)
    return res.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("# test\n", encoding="utf-8")
    (path / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-m", "init")
    return path


def _commit(cwd, rel: str, text: str, msg: str) -> None:
    target = Path(cwd) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(cwd, "add", "-A")
    _git(cwd, "-c", "user.email=w@example.com", "-c", "user.name=W", "commit", "-m", msg)


async def _setup(mgr, tmp_path: Path, workers: list[tuple[str, str]]):
    from exo.core import database as db

    await db.init_db()
    repo = _init_repo(tmp_path / "repo")
    conv = await db.create_conversation(title="Land", mode="claude", project_dir=str(repo))
    kw = {"conversation_id": conv["id"], "project_dir": str(repo)}
    await mgr.swarm_action("title", {"title": "Land test"}, **kw)
    paths = {}
    for name, mode in workers:
        res = await mgr.swarm_action(
            "add", {"name": name, "brief": f"Own {name}.", "model": "claude-sonnet-4-6", "workspace": mode}, **kw
        )
        member = next(m for m in res["members"] if m["name"] == name)
        paths[name] = Path(member["worktree_path"])
        if mode in {"share", "branch"}:
            sup = mgr._get_supervisor_fn()
            run = next(c for c in sup.spawn_calls if c["run_id"] == member["current_run_id"])
            await mgr.prepare_agent_run(run)
    return repo, kw, paths


@pytest.mark.asyncio
async def test_add_defers_workspaces_and_uses_recorded_base(isolated_swarm_manager, tmp_path):
    from exo.core import database as db

    mgr, sup, _ = isolated_swarm_manager
    await db.init_db()
    repo = _init_repo(tmp_path / "deferred-repo")
    conv = await db.create_conversation(title="Deferred", mode="claude", project_dir=str(repo))
    kw = {"conversation_id": conv["id"], "project_dir": str(repo)}
    await mgr.swarm_action("title", {"title": "Deferred workspaces"}, **kw)
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "before-add.txt", "before add\n", "checkout moved before worker add")
    paths = {}
    for name, mode in (("alpha", "share"), ("beta", "branch")):
        result = await mgr.swarm_action(
            "add", {"name": name, "brief": f"Work on {name}.", "model": "claude-sonnet-4-6", "workspace": mode}, **kw
        )
        member = next(m for m in result["members"] if m["name"] == name)
        paths[name] = Path(member["worktree_path"])
        assert not paths[name].exists()
    swarm = await mgr.get_workspace_swarm(str(repo), conversation_id=conv["id"], create=False)
    assert swarm["base_sha"] == base
    _commit(repo, "later.txt", "later\n", "user moved checkout")

    conn = await db.get_db()
    rows = await conn.execute_fetchall("SELECT name, current_run_id FROM swarm_members WHERE swarm_id = ?", (swarm["swarm_id"],))
    run_ids = {row["name"]: row["current_run_id"] for row in rows}
    await mgr.prepare_agent_run(sup.runs_by_id[run_ids["alpha"]])
    assert paths["alpha"].exists() and not paths["beta"].exists()
    assert _git(paths["alpha"], "rev-parse", "HEAD") == base
    await mgr.prepare_agent_run(sup.runs_by_id[run_ids["beta"]])
    assert _git(paths["beta"], "rev-parse", "HEAD") == base
    assert "later.txt" not in _git(paths["beta"], "ls-tree", "-r", "--name-only", "HEAD").splitlines()
    assert "before-add.txt" not in _git(paths["beta"], "ls-tree", "-r", "--name-only", "HEAD").splitlines()


async def _park(mgr, kw, *names):
    """Mark members waiting, as a finished worker turn would."""
    from exo.core import database as db

    conn = await db.get_db()
    swarm = await mgr.get_workspace_swarm(kw["project_dir"], conversation_id=kw["conversation_id"], create=False)
    for name in names:
        await conn.execute(
            "UPDATE swarm_members SET state = 'waiting', current_run_id = NULL WHERE swarm_id = ? AND name = ?",
            (swarm["swarm_id"], name),
        )
    await conn.commit()


@pytest.mark.asyncio
async def test_land_merges_share_and_branch_snapshots_dirty_and_leaves_checkout(isolated_swarm_manager, tmp_path):
    mgr, _sup, _ = isolated_swarm_manager
    repo, kw, paths = await _setup(mgr, tmp_path, [("alpha", "share"), ("beta", "branch"), ("gamma", "share")])
    await _park(mgr, kw, "alpha", "beta", "gamma")
    base = _git(repo, "rev-parse", "HEAD")

    _commit(paths["alpha"], "a.txt", "alpha\n", "alpha work")
    _commit(paths["beta"], "b.txt", "beta\n", "beta work")
    # gamma forgot to commit: an edit and an untracked file.
    (paths["gamma"] / "README.md").write_text("# gamma edit\n", encoding="utf-8")
    (paths["gamma"] / "g.txt").write_text("gamma\n", encoding="utf-8")

    # The user's checkout moves on while the swarm runs; land must use the recorded base.
    _commit(repo, "user.txt", "user\n", "user work")
    user_head = _git(repo, "rev-parse", "HEAD")

    res = await mgr.swarm_action("land", {}, **kw)
    assert [m["member"] for m in res["merged"]] == ["alpha", "beta", "gamma"]
    assert res["snapshots"] == ["gamma"]
    assert res["conflicts"] == [] and res["applied"] is False
    assert res["base_sha"] == base
    assert res["gate"] is None

    branch = res["integration_branch"]
    files = set(_git(repo, "ls-tree", "-r", "--name-only", branch).splitlines())
    assert {"a.txt", "b.txt", "g.txt"} <= files
    assert "user.txt" not in files  # forked from the recorded base, not the drifted HEAD
    assert _git(repo, "merge-base", branch, base) == base
    # The user's checkout is untouched.
    assert _git(repo, "rev-parse", "HEAD") == user_head
    assert not (repo / "a.txt").exists()

    board = await mgr.read_board(since=0, channel="*", reader="coordinator", **kw)
    land_posts = [p for p in board["posts"] if p.get("kind") == "land"]
    assert land_posts and "No gate ran" in land_posts[-1]["text"]

    # Landed work no longer blocks cleanup.
    killed = await mgr.swarm_action("kill", {"name": "alpha"}, **kw)
    assert next(m for m in killed["members"] if m["name"] == "alpha")["state"] == "killed"


@pytest.mark.asyncio
async def test_land_conflict_is_attributed_skipped_and_rest_continue(isolated_swarm_manager, tmp_path):
    mgr, _sup, _ = isolated_swarm_manager
    repo, kw, paths = await _setup(mgr, tmp_path, [("one", "share"), ("two", "share"), ("three", "share")])
    await _park(mgr, kw, "one", "two", "three")
    _commit(paths["one"], "shared.txt", "one\n", "one edits shared")
    _commit(paths["two"], "shared.txt", "two\n", "two edits shared")
    _commit(paths["three"], "c.txt", "three\n", "three separate")

    res = await mgr.swarm_action("land", {}, **kw)
    assert [m["member"] for m in res["merged"]] == ["one", "three"]
    assert len(res["conflicts"]) == 1
    conflict = res["conflicts"][0]
    assert conflict["member"] == "two"
    assert conflict["files"] == ["shared.txt"]
    assert conflict["conflicts_with"] == ["one"]

    board = await mgr.read_board(since=0, channel="*", reader="coordinator", **kw)
    post = [p for p in board["posts"] if p.get("kind") == "land"][-1]
    assert "two" in post["mentions"]
    assert "@one" in post["text"]

    # two resolves against the integration branch, then lands in a second wave.
    _git(paths["two"], "-c", "user.email=w@example.com", "-c", "user.name=W", "merge", res["integration_branch"], "-X", "ours", "--no-edit")
    await _park(mgr, kw, "two")
    wave = await mgr.swarm_action("land", {"members": ["two"]}, **kw)
    assert [m["member"] for m in wave["merged"]] == ["two"]
    files = set(_git(repo, "ls-tree", "-r", "--name-only", wave["integration_branch"]).splitlines())
    assert "c.txt" in files  # the first wave survived the incremental land


@pytest.mark.asyncio
async def test_land_gate_bisects_ejects_culprit_and_apply_rules(isolated_swarm_manager, tmp_path):
    mgr, _sup, _ = isolated_swarm_manager
    repo, kw, paths = await _setup(mgr, tmp_path, [("w1", "share"), ("w2", "share"), ("w3", "share")])
    await _park(mgr, kw, "w1", "w2", "w3")
    _commit(paths["w1"], "w1.txt", "ok\n", "w1")
    _commit(paths["w2"], "BROKEN", "x\n", "w2 breaks the gate")
    _commit(paths["w3"], "w3.txt", "ok\n", "w3")
    gate = f'"{sys.executable}" -c "import os,sys; sys.exit(1 if os.path.exists(\'BROKEN\') else 0)"'

    res = await mgr.swarm_action("land", {"gate": gate, "apply": True}, **kw)
    assert res["rejected"]["member"] == "w2"
    assert [m["member"] for m in res["merged"]] == ["w1", "w3"]
    assert res["gate"]["passed"] is True and res["gate"]["initial_rc"] == 1
    assert res["bisect"]["baseline_failed"] is False
    files = set(_git(repo, "ls-tree", "-r", "--name-only", res["integration_branch"]).splitlines())
    assert "BROKEN" not in files and {"w1.txt", "w3.txt"} <= files
    # A rejected member blocks apply.
    assert res["applied"] is False and any("rejected" in r for r in res["apply_refused"])
    assert not (repo / "w1.txt").exists()

    # Fix w2, land it; everything green and tracked files clean -> fast-forward.
    _git(paths["w2"], "rm", "-q", "BROKEN")
    _git(paths["w2"], "-c", "user.email=w@example.com", "-c", "user.name=W", "commit", "-m", "w2 fix")
    await _park(mgr, kw, "w2")
    (repo / "scratch.tmp").write_text("untracked user file\n", encoding="utf-8")  # untracked does not block
    again = await mgr.swarm_action("land", {"members": ["w2"], "gate": gate, "apply": True}, **kw)
    assert again["gate"]["passed"] is True
    assert again["applied"] is True, again["apply_refused"]
    assert _git(repo, "rev-parse", "HEAD") == again["head"]
    assert (repo / "w1.txt").exists() and (repo / "scratch.tmp").exists()


@pytest.mark.asyncio
async def test_apply_refused_when_tracked_files_dirty_or_gate_fails_on_base(isolated_swarm_manager, tmp_path):
    mgr, _sup, _ = isolated_swarm_manager
    repo, kw, paths = await _setup(mgr, tmp_path, [("solo", "share")])
    await _park(mgr, kw, "solo")
    _commit(paths["solo"], "s.txt", "s\n", "solo")
    (repo / "README.md").write_text("# user edit in progress\n", encoding="utf-8")

    res = await mgr.swarm_action("land", {"apply": True}, **kw)
    assert res["applied"] is False
    assert any("uncommitted changes to tracked files" in r for r in res["apply_refused"])
    assert (repo / "README.md").read_text(encoding="utf-8") == "# user edit in progress\n"

    failing = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    red = await mgr.swarm_action("land", {"gate": failing, "rebuild": True}, **kw)
    assert red["gate"]["passed"] is False
    assert red["bisect"]["baseline_failed"] is True
    assert red["rejected"] is None  # nobody is blamed for a base that is already red


@pytest.mark.asyncio
async def test_working_members_skipped_unless_named(isolated_swarm_manager, tmp_path):
    mgr, _sup, _ = isolated_swarm_manager
    repo, kw, paths = await _setup(mgr, tmp_path, [("busy", "share")])
    _commit(paths["busy"], "busy.txt", "b\n", "busy")
    # The fake supervisor leaves the member `working` after its brief wakeup.
    status = await mgr.swarm_action("status", {}, **kw)
    assert next(m for m in status["members"] if m["name"] == "busy")["state"] == "working"

    res = await mgr.swarm_action("land", {}, **kw)
    assert res["merged"] == [] and res["skipped"][0]["member"] == "busy"
    named = await mgr.swarm_action("land", {"members": ["busy"]}, **kw)
    assert [m["member"] for m in named["merged"]] == ["busy"]


@pytest.mark.asyncio
async def test_kill_and_archive_refuse_unlanded_work_unless_forced(isolated_swarm_manager, tmp_path, monkeypatch):
    mgr, _sup, _ = isolated_swarm_manager
    repo, kw, paths = await _setup(mgr, tmp_path, [("keep", "share"), ("dirty", "branch"), ("clean", "share")])
    await _park(mgr, kw, "keep", "dirty", "clean")
    _commit(paths["keep"], "k.txt", "k\n", "keep work")
    (paths["dirty"] / "d.txt").write_text("uncommitted\n", encoding="utf-8")

    with pytest.raises(ValueError, match="1 unlanded commit"):
        await mgr.swarm_action("kill", {"name": "keep"}, **kw)
    assert paths["keep"].exists()
    with pytest.raises(ValueError, match="uncommitted file"):
        await mgr.swarm_action("kill", {"name": "dirty"}, **kw)
    assert (paths["dirty"] / "d.txt").exists()

    # A clean worker with nothing to land is killed as before.
    await mgr.swarm_action("kill", {"name": "clean"}, **kw)
    assert not paths["clean"].exists()

    with pytest.raises(ValueError, match="'keep'.*'dirty'"):
        await mgr.swarm_action("archive", {}, **kw)
    with pytest.raises(ValueError, match="unlanded"):
        await mgr.swarm_action("reset", {}, **kw)
    status = await mgr.swarm_action("status", {}, **kw)
    assert status["status"] == "active"

    landed = await mgr.swarm_action("land", {"members": ["keep"]}, **kw)
    branch = landed["integration_branch"]
    await mgr.swarm_action("kill", {"name": "keep"}, **kw)
    await mgr.swarm_action("archive", {"force": True}, **kw)
    assert not paths["dirty"].exists()
    # Archive removes the integration checkout but keeps its branch.
    assert _git(repo, "rev-parse", "--verify", branch)
    assert not Path(landed["integration_worktree"]).exists()


@pytest.mark.asyncio
async def test_kill_rechecks_workspace_after_cancel_before_cleanup(isolated_swarm_manager, tmp_path, monkeypatch):
    from exo.core import database as db

    mgr, sup, _ = isolated_swarm_manager
    _repo, kw, paths = await _setup(mgr, tmp_path, [("writer", "share")])
    conn = await db.get_db()
    swarm = await mgr.get_workspace_swarm(kw["project_dir"], conversation_id=kw["conversation_id"], create=False)
    row = await conn.execute_fetchall(
        "SELECT current_run_id FROM swarm_members WHERE swarm_id = ? AND name = 'writer'",
        (swarm["swarm_id"],),
    )
    run_id = row[0]["current_run_id"]

    async def cancel_and_write(_run_id):
        (paths["writer"] / "late.txt").write_text("written during cancel\n", encoding="utf-8")
        return {"run_id": run_id, "status": "cancelled"}

    monkeypatch.setattr(sup, "cancel", cancel_and_write)
    with pytest.raises(ValueError, match="uncommitted file"):
        await mgr.swarm_action("kill", {"name": "writer"}, **kw)
    assert (paths["writer"] / "late.txt").exists()
    status = await mgr.swarm_action("status", {}, **kw)
    assert next(m for m in status["members"] if m["name"] == "writer")["state"] == "working"


@pytest.mark.asyncio
async def test_sharded_add_posts_one_brief_and_allows_32(isolated_swarm_manager, tmp_path):
    from exo.core import database as db

    mgr, sup, _ = isolated_swarm_manager
    await db.init_db()
    workspace = tmp_path / "plain"
    workspace.mkdir()
    conv = await db.create_conversation(title="Fan", mode="claude", project_dir=str(workspace))
    kw = {"conversation_id": conv["id"], "project_dir": str(workspace)}
    tasks = [f"module_{i}.py" for i in range(32)]
    res = await mgr.swarm_action(
        "add", {"name": "shard", "tasks": tasks, "brief": "Audit your module.", "model": "claude-sonnet-4-6"}, **kw
    )
    assert len(res["added"]) == 32
    board = await mgr.read_board(since=0, channel="*", reader="coordinator", **kw)
    briefs = [p for p in board["posts"] if p["kind"] == "brief"]
    assert len(briefs) == 1
    assert set(briefs[0]["mentions"]) == set(res["added"])
    # Every shard still woke, with its own slice in its prompt.
    assert len(sup.spawn_calls) == 32
    prompt8 = next(c["prompt"] for c in sup.spawn_calls if "Wakeup — @shard-8 (" in c["prompt"])
    assert "Assigned slice: module_7.py" in prompt8
    assert "Assigned slice: module_8.py" not in prompt8

    with pytest.raises(ValueError, match="at most 32"):
        await mgr.swarm_action("add", {"name": "big", "tasks": [str(i) for i in range(33)], "brief": "x"}, **kw)
    with pytest.raises(ValueError, match="between 1 and 32"):
        await mgr.swarm_action("add", {"name": "big", "n": 33, "brief": "x"}, **kw)

    models = await mgr.swarm_action("models", {}, **kw)
    assert models["concurrency"]["max_shards_per_add"] == 32
    assert models["concurrency"]["max_concurrent"] >= 1


def test_admin_settings_bound_concurrency_and_optional_gate():
    from exo.core.machine_settings import FIELDS, validate

    values = validate({"agent_max_concurrent": 32, "swarm_land_gate": "pytest -q"}, FIELDS)
    assert values == {"agent_max_concurrent": 32, "swarm_land_gate": "pytest -q"}
    assert validate({"agent_max_concurrent": 0}, FIELDS)["agent_max_concurrent"] == 0
    with pytest.raises(ValueError, match="Maximum concurrent child agents"):
        validate({"agent_max_concurrent": 33}, FIELDS)


def test_concurrency_resolution_env_config_and_clamp(monkeypatch):
    from exo.core.config import config
    from exo.runtime import agent_supervisor

    monkeypatch.delenv("LOOM_AGENT_MAX_CONCURRENT", raising=False)
    monkeypatch.setattr(config, "agent_max_concurrent", 0)
    assert agent_supervisor.resolve_concurrency_limits()["max_concurrent"] == 8
    monkeypatch.setattr(config, "agent_max_concurrent", 20)
    assert agent_supervisor.resolve_concurrency_limits()["max_concurrent"] == 20
    monkeypatch.setattr(config, "agent_max_concurrent", 500)
    assert agent_supervisor.resolve_concurrency_limits()["max_concurrent"] == 32
    monkeypatch.setenv("LOOM_AGENT_MAX_CONCURRENT", "12")
    assert agent_supervisor.resolve_concurrency_limits()["max_concurrent"] == 12
    monkeypatch.setenv("LOOM_AGENT_MAX_CONCURRENT", "0")
    assert agent_supervisor.resolve_concurrency_limits()["max_concurrent"] == 1
    monkeypatch.setenv("LOOM_AGENT_MAX_CONCURRENT", "junk")
    assert agent_supervisor.resolve_concurrency_limits()["max_concurrent"] == 8
    assert agent_supervisor.AgentSupervisor().max_concurrent == 8


@pytest.mark.parametrize(
    ("tool_input", "destructive"),
    [
        ({"action": "land"}, False),
        ({"action": "land", "apply": True}, True),
        ({"action": "kill", "name": "x"}, False),
        ({"action": "kill", "name": "x", "force": True}, True),
        ({"action": "archive", "force": "true"}, True),
        ({"action": "reset", "force": False}, False),
    ],
)
def test_land_and_force_permission_classification(tool_input, destructive):
    from exo.permissions.permission_policy import ActionEffect, normalize_permission_request

    action = normalize_permission_request(
        tool_name="mcp__loom-agent-control__swarm", tool_input=tool_input, workspace_root="C:/ws"
    )
    assert action.effect is ActionEffect.EXECUTE
    assert action.destructive is destructive
