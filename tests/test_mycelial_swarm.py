"""Tests for the workspace-scoped Mycelial Swarm manager, Pareto + Quota model selector, HTTP routes, and Mycelial UI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
import pytest
from tests.test_agent_activity_browser import activity_browser, open_conversation


class _FakeSupervisor:
    """In-memory stub for AgentSupervisor used to verify swarm wakeup dispatch without spawning real CLI processes."""

    def __init__(self) -> None:
        self.spawn_calls: list[dict[str, Any]] = []
        self.cancel_calls: list[str] = []
        self.runs_by_id: dict[str, dict[str, Any]] = {}
        self._counter = 0

    async def spawn(self, conversation_id: int, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self._counter += 1
        run_id = f"swarm-child-{self._counter}"
        rec = {
            "run_id": run_id,
            "conversation_id": conversation_id,
            "prompt": prompt,
            "status": "running",
            "model": kwargs.get("model") or "claude-sonnet-4-6",
            "harness": kwargs.get("harness") or "claude",
            **kwargs,
        }
        self.spawn_calls.append(rec)
        self.runs_by_id[run_id] = rec
        return rec

    def wake(self) -> None:
        pass

    async def cancel(self, run_id: str) -> dict[str, Any]:
        self.cancel_calls.append(run_id)
        for item in self.spawn_calls:
            if item["run_id"] == run_id:
                item["status"] = "cancelled"
                return dict(item)
        return {"run_id": run_id, "status": "cancelled"}


@pytest.fixture
def isolated_swarm_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from exo.core import database as db
    from exo.runtime import subagent_usage
    from exo.runtime.swarm_manager import SwarmManager
    from exo.web import model_benchmarks

    fake_sup = _FakeSupervisor()
    broadcasts: list[dict[str, Any]] = []

    monkeypatch.setenv("EXO_STATE_ROOT", str(tmp_path / "exo_state"))
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "exo_state"))

    _orig_get_agent_run = db.get_agent_run

    async def _fake_get_agent_run(run_id: str):
        if run_id in fake_sup.runs_by_id:
            return dict(fake_sup.runs_by_id[run_id])
        return await _orig_get_agent_run(run_id)

    monkeypatch.setattr(db, "get_agent_run", _fake_get_agent_run)

    async def _fake_catalog() -> list[dict[str, Any]]:
        return [
            {
                "group": "Pareto",
                "models": [
                    {"value": "claude-opus-4-6", "label": "Claude Opus 4.6"},
                    {"value": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6"},
                    {"value": "claude-haiku-4-5", "label": "Claude Haiku 4.5 (Fast)"},
                    {"value": "gpt-5.4", "label": "GPT-5.4"},
                ],
            }
        ]

    monkeypatch.setattr(
        model_benchmarks,
        "leaderboard",
        lambda: {
            "models": [
                {"model": "claude-opus-4-6", "aa": 68.0, "cost": 15.0, "status": "frontier"},
                # Below 0.82 x top AA (68): the measured workhorse band, not heavy.
                {"model": "claude-sonnet-4-6", "aa": 52.0, "cost": 3.0, "status": "frontier"},
                {"model": "claude-haiku-4-5", "aa": 49.0, "cost": 0.8, "status": "frontier"},
                {"model": "gpt-5.4", "aa": 67.0, "cost": 10.0, "status": "frontier"},
            ]
        },
    )

    async def _fake_usage_snapshot() -> dict[str, Any]:
        return {
            "providers": [
                {
                    "provider": "claude",
                    "status": "ok",
                    "windows": [{"window": "session", "used_percent": 35.0, "resets_at": "2h"}],
                },
                {
                    "provider": "codex",
                    "status": "ok",
                    "windows": [{"window": "5h", "used_percent": 100.0, "resets_at": "4h"}],
                },
            ]
        }

    monkeypatch.setattr(subagent_usage, "snapshot", _fake_usage_snapshot)

    async def _record_broadcast(payload: dict[str, Any]) -> None:
        broadcasts.append(payload)

    mgr = SwarmManager(
        database_fn=lambda: db,
        get_agent_supervisor_fn=lambda: fake_sup,
        canonical_picker_catalog_fn=_fake_catalog,
        ws_broadcast_fn=_record_broadcast,
    )
    return mgr, fake_sup, broadcasts


@pytest.mark.asyncio
async def test_workspace_scoped_swarm_shared_across_conversations(isolated_swarm_manager, tmp_path: Path):
    from exo.core import database as db

    mgr, _, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_alpha")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)

    conv1 = await db.create_conversation(title="Turn 1", mode="claude", project_dir=workspace_dir)
    conv2 = await db.create_conversation(title="Turn 2", mode="codex", project_dir=workspace_dir)

    res1 = await mgr.swarm_action(
        "title",
        {"title": "Cross-Conversation Swarm"},
        conversation_id=conv1["id"],
        project_dir=workspace_dir,
    )
    swarm_id = res1["swarm_id"]

    # Looking up from conv2 (different harness/conversation, same workspace) resolves the same swarm.
    res2 = await mgr.swarm_action(
        "status",
        {},
        conversation_id=conv2["id"],
        project_dir=workspace_dir,
    )
    assert res2["swarm_id"] == swarm_id
    assert res2["title"] == "Cross-Conversation Swarm"


@pytest.mark.asyncio
async def test_pareto_and_live_quota_model_selection_and_exhaustion_guard(isolated_swarm_manager, tmp_path: Path):
    from exo.core import database as db

    mgr, _, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_models")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)

    models_res = await mgr.swarm_action("models", {"all": True}, project_dir=workspace_dir)
    recs = models_res["tier_recommendations"]
    assert recs["heavy_author"] == "claude-opus-4-6"
    assert recs["bounded_author_or_verifier"] == "claude-sonnet-4-6"
    assert recs["monitor_or_narrator"] == "claude-haiku-4-5"

    # Exhausted model (gpt-5.4 at 100% used) must be flagged status='exhausted' and rejected on add/model.
    gpt_entry = next(m for m in models_res["models"] if m["model"] == "gpt-5.4")
    assert gpt_entry["quota"]["status"] == "exhausted"

    with pytest.raises(ValueError, match="exhausted quota"):
        await mgr.swarm_action(
            "add",
            {
                "name": "blocked-worker",
                "model": "gpt-5.4",
                "brief": "Try to run on exhausted quota pool.",
            },
            project_dir=workspace_dir,
        )


@pytest.mark.asyncio
async def test_unavailable_models_excluded_from_swarm_models_and_recs(
    isolated_swarm_manager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from exo.core import database as db
    from exo.runtime import subagent_usage

    mgr, fake_sup, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_unavailable")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(
        title="Claude Conv", mode="claude", project_dir=workspace_dir,
    )
    await db.update_conversation_fields(conv["id"], cc_model="claude-sonnet-4-6")

    async def _unavail_usage() -> dict[str, Any]:
        return {
            "providers": [
                {"provider": "claude", "status": "unavailable", "windows": []},
                {
                    "provider": "codex",
                    "status": "ok",
                    "windows": [{"window": "5h", "used_percent": 20.0, "resets_at": "4h"}],
                },
            ],
            "openrouter": {"status": "unavailable", "reason": "OpenRouter API key is not configured."},
        }

    monkeypatch.setattr(subagent_usage, "snapshot", _unavail_usage)

    # Default swarm(action="models") omits unavailable models and never recommends them.
    shortlist_res = await mgr.swarm_action("models", {}, project_dir=workspace_dir)
    listed_models = [m["model"] for m in shortlist_res["models"]]
    assert "gpt-5.4" in listed_models
    assert all(not m.startswith("claude-") for m in listed_models)
    recs = shortlist_res["tier_recommendations"]
    assert recs["heavy_author"] == "gpt-5.4"
    assert recs["bounded_author_or_verifier"] == "gpt-5.4"
    assert recs["monitor_or_narrator"] == "gpt-5.4"

    # Explicit all=True retains them with status='unavailable'.
    all_res = await mgr.swarm_action("models", {"all": True}, project_dir=workspace_dir)
    sonnet_entry = next(m for m in all_res["models"] if m["model"] == "claude-sonnet-4-6")
    assert sonnet_entry["quota"]["status"] == "unavailable"

    # Explicit add on an unavailable model is rejected.
    with pytest.raises(ValueError, match="unavailable"):
        await mgr.swarm_action(
            "add",
            {"name": "blocked-claude", "model": "claude-sonnet-4-6", "brief": "Run on unavailable Claude."},
            conversation_id=conv["id"],
            project_dir=workspace_dir,
        )

    # Omitting model skips the unavailable conversation fallback_model and picks an available rec.
    ok_res = await mgr.swarm_action(
        "add",
        {"name": "auto-worker", "brief": "Use available alternative."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    added_worker = next(m for m in ok_res["members"] if m["name"] == "auto-worker")
    assert added_worker["model"] == "gpt-5.4"
    assert added_worker["harness"] == "codex"
    assert fake_sup.spawn_calls[-1]["model"] == "gpt-5.4"


@pytest.mark.asyncio
async def test_claude_provider_exhaustion_is_matched_and_excluded(
    isolated_swarm_manager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from exo.core import database as db
    from exo.runtime import subagent_usage

    mgr, _, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_claude_exhausted")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)

    async def _claude_100_usage() -> dict[str, Any]:
        return {
            "providers": [
                {"provider": "claude", "status": "ok", "windows": [{"label": "5-hour", "used_percent": 100.0}]},
                {"provider": "codex", "status": "ok", "windows": [{"label": "5-hour", "used_percent": 10.0}]},
            ]
        }

    monkeypatch.setattr(subagent_usage, "snapshot", _claude_100_usage)
    res = await mgr.swarm_action("models", {}, project_dir=workspace_dir)
    assert [m["model"] for m in res["models"]] == ["gpt-5.4"]
    assert res["tier_recommendations"]["bounded_author_or_verifier"] == "gpt-5.4"


@pytest.mark.asyncio
async def test_swarm_lifecycle_sharding_board_mentions_and_narrator_guard(isolated_swarm_manager, tmp_path: Path):
    from exo.core import database as db

    mgr, fake_sup, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_lifecycle")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    import subprocess
    subprocess.run(["git", "init"], cwd=workspace_dir, check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=workspace_dir, check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.run(["git", "config", "user.name", "Test"], cwd=workspace_dir, check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    (Path(workspace_dir) / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=workspace_dir, check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.run(["git", "commit", "-m", "init"], cwd=workspace_dir, check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    conv = await db.create_conversation(title="Swarm Main", mode="claude", project_dir=workspace_dir)

    # 1. Title & channel creation
    title_res = await mgr.swarm_action(
        "title",
        {"title": "Auth & Token Verification"},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    swarm_id = title_res["swarm_id"]

    ch_res = await mgr.swarm_action(
        "channel",
        {"channel": "audit", "topic": "Security findings", "members": ["coordinator"]},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert any(c["channel"] == "audit" for c in ch_res["channels"])

    # 2. Sharded worker spawn via tasks=[...]
    add_res = await mgr.swarm_action(
        "add",
        {
            "name": "slice",
            "tasks": ["exo/auth.py", "exo/token.py"],
            "brief": "Inspect module invariants and report findings to @coordinator.",
            "model": "claude-sonnet-4-6",
            "workspace": "share",
        },
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert add_res["added"] == ["slice-1", "slice-2"]
    assert len(fake_sup.spawn_calls) == 2

    # 3. Add narrator and monitor; verify role inference and fast model recommendation
    nar_res = await mgr.swarm_action(
        "add",
        {"name": "narrator", "brief": "You are the swarm's narrator. Maintain view.json."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    mon_res = await mgr.swarm_action(
        "add",
        {"name": "monitor", "brief": "You are the swarm's monitor. Watch for stalls."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    nar_member = next(m for m in nar_res["members"] if m["name"] == "narrator")
    mon_member = next(m for m in mon_res["members"] if m["name"] == "monitor")
    assert nar_member["role"] == "narrator"
    assert mon_member["role"] == "monitor"
    assert nar_member["model"] == "claude-haiku-4-5"

    # 4. Narrator is forbidden from posting on the board
    with pytest.raises(PermissionError, match="narrator does not post on the board"):
        await mgr.post_message(
            "I should not post here.",
            sender="narrator",
            conversation_id=conv["id"],
            project_dir=workspace_dir,
        )

    # 5. Worker posts a finding with #seq citation and @coordinator mention
    post_rec = await mgr.post_message(
        "[done] @coordinator Checked `exo/auth.py` per #2 — no regressions.",
        channel="main",
        sender="slice-1",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert "coordinator" in post_rec["mentions"]
    assert 2 in post_rec["refs"]

    # 6. Park slice-1, then switch worker's model
    await mgr.swarm_wait(
        timeout_sec=0.1,
        since=post_rec["seq"],
        caller="slice-1",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    mod_res = await mgr.swarm_action(
        "model",
        {"name": "slice-1", "model": "claude-opus-4-6"},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    slice1 = next(m for m in mod_res["members"] if m["name"] == "slice-1")
    assert slice1["model"] == "claude-opus-4-6"

    # 7. Read board with channel="*" and status=True
    board_res = await mgr.read_board(
        since=0,
        channel="*",
        status=True,
        reader="coordinator",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert len(board_res["posts"]) >= 5
    assert "roster" in board_res

    # 8. swarm_wait returns immediately when unread matching posts exist
    wait_res = await mgr.swarm_wait(
        timeout_sec=0.1,
        since=1,
        caller="coordinator",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert wait_res["status"] == "woken"
    assert len(wait_res["posts"]) >= 1

    # 9. Kill slice-2 and verify state + cancellation
    kill_res = await mgr.swarm_action(
        "kill",
        {"name": "slice-2"},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    slice2 = next(m for m in kill_res["members"] if m["name"] == "slice-2")
    assert slice2["state"] == "killed"
    assert len(fake_sup.cancel_calls) >= 1

    # 10. Full Mycelial bundle and synthesized view.json
    bundle = await mgr.get_full_mycelial_bundle(swarm_id)
    assert bundle["status"] == "active"
    node_ids = {n["id"] for n in bundle["graph"]["nodes"]}
    assert {"coordinator", "slice-1", "slice-2", "narrator", "monitor"}.issubset(node_ids)
    edge_kinds = {e["kind"] for e in bundle["graph"]["edges"]}
    assert "spawn" in edge_kinds
    assert "mention" in edge_kinds
    assert "citation" in edge_kinds
    view_file = Path(bundle["swarm_dir"]) / "view.json"
    assert view_file.exists()
    disk_view = json.loads(view_file.read_text(encoding="utf-8"))
    assert disk_view["title"] == "Auth & Token Verification"


@pytest.mark.asyncio
async def test_swarm_http_routes_and_mycelial_browser_tab(activity_browser, tmp_path: Path):
    import server
    page, conv, user, assistant, runs = activity_browser
    await page.set_viewport_size({"width": 1600, "height": 950})
    await open_conversation(page, conv, assistant)

    # Seed a swarm in the conversation's workspace via the HTTP API
    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:3000") as client:
        r_title = await client.post(
            "/api/swarms/action",
            json={
                "action": "title",
                "title": "Browser Mycelial Verification",
                "conv_id": conv["id"],
            },
        )
        assert r_title.status_code == 200

        r_post = await client.post(
            "/api/swarms/post",
            json={
                "conv_id": conv["id"],
                "sender": "coordinator",
                "channel": "main",
                "text": "Kickoff post #1 for @all in the Mycelial network.",
            },
        )
        assert r_post.status_code == 200

        r_get = await client.get("/api/swarms", params={"conv_id": conv["id"]})
        assert r_get.status_code == 200
        bundle = r_get.json()
        assert bundle["status"] == "active"
        assert bundle["title"] == "Browser Mycelial Verification"

    # Open the Mycelial workspace tab in the browser
    await page.evaluate("switchView('chat')")
    mycelial_btn = page.locator("#workspace-mycelial")
    await mycelial_btn.wait_for(state="visible")
    await mycelial_btn.click()

    pane = page.locator("#workspace-mycelial-pane")
    await pane.wait_for(state="visible")
    assert await mycelial_btn.get_attribute("aria-expanded") == "true"

    # Wait for the bundle to load and render the SVG graph nodes
    await page.wait_for_function(
        "document.querySelectorAll('#mycelial-graph-svg .mycelial-node').length >= 1"
    )
    assert await page.locator("#mycelial-swarm-title").inner_text() == "Browser Mycelial Verification"

    coordinator = page.locator('#mycelial-graph-svg [data-node-id="coordinator"]')
    icon = coordinator.locator("image.mycelial-node-icon")
    assert await icon.get_attribute("href") == "/static/exoloom/mycelium-fruiting-body.svg"
    assert await icon.evaluate("""async (node) => {
        const image = new Image();
        image.src = node.href.baseVal;
        await image.decode();
        return image.naturalWidth > 0;
    }""")
    await coordinator.locator(".mycelial-node-ring").click()
    await page.locator(".mycelial-inspector-card").wait_for(state="visible")
    assert "@coordinator" in (await page.locator(".mycelial-inspector-card").inner_text())

    # Switch to Overview subtab and verify narrator view.json projection
    await page.locator('.mycelial-tab-btn[data-tab="overview"]').click()
    await page.locator(".mycelial-overview-wrap").wait_for(state="visible")
    assert "Kickoff post #1" in (await page.locator(".mycelial-goal-banner").inner_text())

    # Switch to Board subtab and post a message as user
    await page.locator('.mycelial-tab-btn[data-tab="board"]').click()
    await page.locator(".mycelial-board-wrap").wait_for(state="visible")
    await page.locator("#mycelial-post-input").fill("@coordinator Human check-in on #1")
    await page.locator("#mycelial-post-send").click()

    await page.wait_for_function(
        "document.getElementById('mycelial-board-feed')?.textContent.includes('Human check-in on #1')"
    )

    # Switch to Models subtab and verify Pareto + Quota table renders
    await page.locator('.mycelial-tab-btn[data-tab="models"]').click()
    await page.wait_for_function(
        "document.querySelectorAll('.mycelial-models-table tbody tr').length >= 1"
    )

    # Verify UI uses "Mycelium" label, preserves Board draft across live WS refresh, and applies mobile CSS
    assert "Mycelium" in (await mycelial_btn.inner_text())
    await page.locator('.mycelial-tab-btn[data-tab="board"]').click()
    await page.locator("#mycelial-post-input").fill("Unsent draft while swarm updates")
    await page.evaluate(
        "window.handleSwarmWSUpdate({type: 'swarm_updated', swarm_id: window._mycelialData?.swarm_id, conversation_id: State.currentConvId})"
    )
    await page.wait_for_timeout(150)
    assert await page.locator("#mycelial-post-input").input_value() == "Unsent draft while swarm updates"

    await page.set_viewport_size({"width": 700, "height": 900})
    pos = await page.evaluate("getComputedStyle(document.getElementById('workspace-mycelial-pane')).position")
    assert pos == "absolute"


@pytest.mark.asyncio
async def test_dense_network_member_bounds(activity_browser):
    page, conv, _, assistant, _ = activity_browser
    names = ["coordinator", "narrator", "monitor"] + [
        f"haiku-mobile-worker-{number}" for number in range(12)
    ]
    nodes = [
        dict(id=name, name=name, label=f"@{name}", role=name if i < 3 else "worker",
             model="claude-haiku-5-5", state="waiting")
        for i, name in enumerate(names)
    ]
    edges = [
        dict(source="coordinator", target=name, kind=kind, label=label)
        for name in names[1:] for kind, label in [("mention", "#21 (×3)"), ("citation", "ref #7")]
    ]
    await page.route("**/api/swarms?*", lambda route: route.fulfill(json={
        "swarm_id": "dense", "status": "active", "members": nodes,
        "graph": {"nodes": nodes, "edges": edges},
    }))
    await open_conversation(page, conv, assistant)
    await page.locator("#workspace-mycelial").click()
    members = page.locator("#mycelial-graph-svg .mycelial-node")
    await members.last.wait_for()
    assert await members.count() == len(names)
    for width in [1600, 390]:
        await page.set_viewport_size({"width": width, "height": 900})
        collisions = await members.evaluate_all("""nodes => {
            const boxes = nodes.map(node => node.getBoundingClientRect());
            return nodes.flatMap((node, i) => nodes.slice(i + 1).filter((_, j) => {
                const a = boxes[i], b = boxes[i + j + 1];
                return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
            }).map(other => [node.dataset.nodeId, other.dataset.nodeId]));
        }""")
        assert not collisions, (width, collisions)
    await members.last.focus()
    await members.last.press("Enter")
    inspector = page.locator(".mycelial-inspector-card")
    assert await inspector.get_attribute("data-member") == names[-1]
    await inspector.get_by_text("Connections", exact=False).first.click()
    assert "ref #7" in await inspector.inner_text()
    assert "#21 (×3)" in await inspector.inner_text()
    await page.evaluate("refreshMycelialSwarm({force: true})")
    assert "ref #7" in await inspector.inner_text()


@pytest.mark.asyncio
async def test_status_does_not_create_phantom_swarm_and_archive_clears_state(
    isolated_swarm_manager, tmp_path: Path,
):
    from exo.core import database as db

    mgr, fake_sup, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_status_empty")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(title="Status Check", mode="claude", project_dir=workspace_dir)

    # Read-only status check must NEVER create a phantom swarm on disk or DB
    status_res = await mgr.swarm_action("status", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    assert status_res["status"] == "empty"
    assert await mgr.list_swarms(workspace_dir) == []

    # Create a swarm, add a worker, verify worker cannot reset/archive, then archive as coordinator
    await mgr.swarm_action("title", {"title": "Disposable Swarm"}, conversation_id=conv["id"], project_dir=workspace_dir)
    add_res = await mgr.swarm_action(
        "add",
        {"name": "helper", "brief": "Do bounded work."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    helper_run_id = next(m for m in add_res["members"] if m["name"] == "helper")["current_run_id"]
    assert helper_run_id

    with pytest.raises(PermissionError):
        await mgr.swarm_action(
            "reset",
            {},
            conversation_id=conv["id"],
            project_dir=workspace_dir,
            run_id=helper_run_id,
        )

    arch_res = await mgr.swarm_action("archive", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    assert arch_res["status"] == "empty"
    assert helper_run_id in fake_sup.cancel_calls
    after_status = await mgr.swarm_action("status", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    assert after_status["status"] == "empty"


@pytest.mark.asyncio
async def test_real_pareto_leaderboard_schema_and_gemini_not_misclassified_as_mini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from exo.core import database as db
    from exo.runtime import subagent_usage
    from exo.runtime.swarm_manager import SwarmManager
    from exo.web import model_benchmarks

    monkeypatch.setenv("EXO_STATE_ROOT", str(tmp_path / "exo_state"))
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "exo_state"))
    await db.init_db()

    async def _real_shape_catalog() -> list[dict[str, Any]]:
        return [
            {
                "group": "Antigravity",
                "models": [
                    {"value": "gemini:gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (xhigh)"},
                    {"value": "gemini:gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (high)"},
                ],
            },
            {
                "group": "Local",
                "models": [
                    {"value": "models/qwen3-coder.gguf", "label": "Qwen3 Coder Local"},
                ],
            },
        ]

    # Real model_benchmarks.leaderboard() shape uses "rows" + "id"/"base", NOT "models" + "model"
    monkeypatch.setattr(
        model_benchmarks,
        "leaderboard",
        lambda: {
            "available": True,
            "rows": [
                {
                    "id": "gemini-4-hydrogen-xhigh",
                    "base": "gemini-4-hydrogen",
                    "effort": "xhigh",
                    "aa": 72.0,
                    "cost": 8.0,
                    "status": "frontier",
                },
                {
                    "id": "gemini-3.8-flash-high",
                    "base": "gemini-3.8-flash",
                    "effort": "high",
                    "aa": 55.0,
                    "cost": 0.4,
                    "status": "frontier",
                },
            ],
        },
    )

    async def _agy_usage() -> dict[str, Any]:
        return {
            "providers": [
                {"provider": "antigravity", "status": "ok", "windows": [{"label": "5h", "used_percent": 5.0}]},
            ],
            "openrouter": {"status": "unconfigured"},
        }

    monkeypatch.setattr(subagent_usage, "snapshot", _agy_usage)

    mgr = SwarmManager(
        database_fn=lambda: db,
        get_agent_supervisor_fn=lambda: _FakeSupervisor(),
        canonical_picker_catalog_fn=_real_shape_catalog,
    )
    res = await mgr.swarm_action("models", {"all": True}, project_dir=str(tmp_path))
    by_model = {m["model"]: m for m in res["models"]}

    hydrogen = by_model["gemini:gemini-4-hydrogen-xhigh"]
    assert hydrogen["aa_score"] == 72.0
    assert hydrogen["pareto_status"] == "frontier"
    assert hydrogen["tier"] == "heavy_author"

    flash = by_model["gemini:gemini-3.8-flash-high"]
    assert flash["tier"] == "monitor_or_narrator"

    local_gguf = by_model["models/qwen3-coder.gguf"]
    assert local_gguf["harness"] == "local"


@pytest.mark.asyncio
async def test_wait_since_cursor_no_infinite_relaunch_and_lost_wakeup_recovery(
    isolated_swarm_manager, tmp_path: Path,
):
    from exo.core import database as db

    mgr, fake_sup, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_wakeup")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(title="Wakeup Race", mode="claude", project_dir=workspace_dir)

    add_res = await mgr.swarm_action(
        "add",
        {"name": "worker-a", "brief": "Initial brief."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert len(fake_sup.spawn_calls) == 1
    run1_id = fake_sup.spawn_calls[0]["run_id"]

    # Worker parks at seq=1, then run1 completes
    park1 = await mgr.swarm_wait(
        since=1, timeout_sec=0.1, caller="worker-a", run_id=run1_id,
        conversation_id=conv["id"], project_dir=workspace_dir,
    )
    assert park1["status"] == "parked"
    fake_sup.runs_by_id[run1_id]["status"] = "completed"
    await mgr.tick()

    # Coordinator posts #2 mentioning @worker-a -> launches run2 (last_read_seq=2)
    await mgr.post_message(
        "@worker-a Follow-up task #2",
        sender="coordinator",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert len(fake_sup.spawn_calls) == 2
    run2_id = fake_sup.spawn_calls[1]["run_id"]

    # Worker posts #3 and exits WITHOUT calling swarm_wait; tick() must NOT re-launch on #2!
    await mgr.post_message(
        "@coordinator Completed #2",
        sender="worker-a",
        run_id=run2_id,
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    fake_sup.runs_by_id[run2_id]["status"] = "completed"
    await mgr.tick()
    assert len(fake_sup.spawn_calls) == 2

    # Now test lost-wakeup race: run3 is running, worker calls swarm_wait -> state='waiting',
    # coordinator posts @worker-a BEFORE run3 exits, then run3 completes and tick() runs.
    await mgr.post_message(
        "@worker-a Start phase 3",
        sender="coordinator",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert len(fake_sup.spawn_calls) == 3
    run3_id = fake_sup.spawn_calls[2]["run_id"]

    await mgr.swarm_wait(
        since=4, timeout_sec=0.1, caller="worker-a", run_id=run3_id,
        conversation_id=conv["id"], project_dir=workspace_dir,
    )
    # Post #5 arrives while run3 is still 'running'
    await mgr.post_message(
        "@worker-a Urgent addendum while exiting.",
        sender="coordinator",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert len(fake_sup.spawn_calls) == 3
    # Now run3 finishes and tick() reconciles -> must launch run4 for post #5!
    fake_sup.runs_by_id[run3_id]["status"] = "completed"
    await mgr.tick()
    assert len(fake_sup.spawn_calls) == 4

    # Coordinator swarm_wait timeout must NOT claim Loom will auto-resume coordinator
    coord_wait = await mgr.swarm_wait(
        since=5, timeout_sec=0.1, caller="coordinator",
        conversation_id=conv["id"], project_dir=workspace_dir,
    )
    assert coord_wait["status"] != "parked"


@pytest.mark.asyncio
async def test_narrator_view_preserved_mentions_trailing_dot_and_worktree_failure(
    isolated_swarm_manager, tmp_path: Path,
):
    from exo.core import database as db

    mgr, fake_sup, _ = isolated_swarm_manager
    await db.init_db()
    non_git_dir = str(tmp_path / "plain_folder")
    Path(non_git_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(title="Edge Cases", mode="claude", project_dir=non_git_dir)

    # Non-git directory must reject share/branch worktree rather than spawning in an empty dir
    with pytest.raises(ValueError, match="git"):
        await mgr.swarm_action(
            "add",
            {"name": "bad-wt", "workspace": "share", "brief": "Needs git worktree."},
            conversation_id=conv["id"],
            project_dir=non_git_dir,
        )

    # Worker named 'test-writer' must retain 'worker' role (writable), while 'verifier' gets 'verifier'
    r1 = await mgr.swarm_action(
        "add",
        {"name": "test-writer", "brief": "Author unit tests."},
        conversation_id=conv["id"],
        project_dir=non_git_dir,
    )
    r2 = await mgr.swarm_action(
        "add",
        {"name": "verifier", "brief": "Verify changes."},
        conversation_id=conv["id"],
        project_dir=non_git_dir,
    )
    tw = next(m for m in r1["members"] if m["name"] == "test-writer")
    vf = next(m for m in r2["members"] if m["name"] == "verifier")
    assert tw["role"] == "worker"
    assert vf["role"] == "verifier"

    # Mention followed by sentence-ending period (@verifier.) must resolve 'verifier'
    p_dot = await mgr.post_message(
        "Ready for review by @verifier.",
        sender="coordinator",
        conversation_id=conv["id"],
        project_dir=non_git_dir,
    )
    assert "verifier" in p_dot["mentions"]

    # Narrator-authored view.json with consolidated workstreams, custom now, and reel is preserved
    sid = r2["swarm_id"]
    swarm_row = await mgr.get_swarm(sid)
    view_path = Path(swarm_row["swarm_dir"]) / "view.json"
    narrator_view = {
        "title": "Narrator Custom Title",
        "goal": "Custom narrator goal",
        "phase": "verifying",
        "overall_progress": 0.82,
        "running_summary": "Custom narrator summary",
        "workstreams": [
            {"id": "ws-unified", "title": "Unified Track", "owner": "test-writer", "state": "active", "progress": 0.82, "summary": "Consolidated"}
        ],
        "now": {"test-writer": "Narrator custom status for test-writer"},
        "reel": [{"seq": 1, "by": "test-writer", "headline": "Narrator curated reel item"}],
    }
    view_path.write_text(json.dumps(narrator_view), encoding="utf-8")

    bundle = await mgr.get_full_mycelial_bundle(sid)
    assert len(bundle["view"]["workstreams"]) == 1
    assert bundle["view"]["workstreams"][0]["id"] == "ws-unified"
    assert bundle["view"]["overall_progress"] == 0.82
    assert bundle["view"]["now"]["test-writer"] == "Narrator custom status for test-writer"
    assert bundle["view"]["reel"][0]["headline"] == "Narrator curated reel item"

    # Passive bundle read must not advance coordinator's last_read_seq when coordinator never called read_board
    coord_member = next(m for m in bundle["members"] if m["name"] == "coordinator")
    assert coord_member["last_read_seq"] == 3


def test_named_loom_workspace_isolation_allows_managed_swarm_dirs_and_blocks_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from exo.core.exo_state import state_path
    from exo.web import loom_instances as instances

    reg_path = tmp_path / "instances.json"
    data_root = tmp_path / "workloom-data"
    ws_root = tmp_path / "workloom-workspace"
    data_root.mkdir(parents=True)
    ws_root.mkdir(parents=True)
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "instances": {
                    "workloom": {
                        "label": "WorkLoom",
                        "port": 61234,
                        "data_root": str(data_root),
                        "workspace_root": str(ws_root),
                        "db": str(data_root / "loom.db"),
                        "enable_braid": False,
                        "enable_weave": False,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOM_INSTANCE_REGISTRY", str(reg_path))
    monkeypatch.setenv("LOOM_INSTANCE_ID", "workloom")
    monkeypatch.setenv("EXO_STATE_DIR", str(data_root / "state"))

    swarm_dir = state_path("swarms", "swarm-abc123")
    wt_dir = swarm_dir / "worktrees" / "slice-1"
    wt_dir.mkdir(parents=True)

    # Narrator in swarm_dir can write view.json; worktree worker in wt_dir can edit files
    assert instances.file_tool_error({"file_path": "view.json"}, str(swarm_dir)) == ""
    assert instances.file_tool_error({"file_path": str(swarm_dir / "view.json")}, str(swarm_dir)) == ""
    assert instances.file_tool_error({"file_path": "src/main.py"}, str(wt_dir)) == ""

    # Escaping swarm_dir into data_root/loom.db or sibling swarm is strictly refused
    assert instances.file_tool_error({"file_path": "../../loom.db"}, str(swarm_dir)) != ""
    assert instances.file_tool_error({"file_path": str(data_root / "loom.db")}, str(wt_dir)) != ""

    # Normal conversation in ws_root still cannot read/write data_root/state/swarms directly
    assert instances.file_tool_error({"file_path": str(swarm_dir / "view.json")}, str(ws_root)) != ""


@pytest.mark.asyncio
async def test_level4_regressions_phantom_init_refs_and_goose_openrouter_quota(
    isolated_swarm_manager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from exo.core import database as db

    mgr, _sup, _pdir = isolated_swarm_manager
    await db.init_db()
    non_git_dir = str(tmp_path / "beta_non_git")
    Path(non_git_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(title="Beta Non-Git", mode="claude", project_dir=non_git_dir)

    # 1. Invalid action on empty workspace must raise ValueError rather than silently returning status='empty'
    with pytest.raises(ValueError, match="Unsupported swarm action"):
        await mgr.swarm_action(
            "__probe__",
            conversation_id=conv["id"],
            project_dir=non_git_dir,
        )

    # 2. Failed initial add (non-git share worktree or missing brief) must not leave a lingering active swarm
    with pytest.raises(ValueError, match="git"):
        await mgr.swarm_action(
            "add",
            {"name": "beta-share", "workspace": "share", "brief": "Attempt git worktree on plain dir."},
            conversation_id=conv["id"],
            project_dir=non_git_dir,
        )
    after_failed_add = await mgr.swarm_action(
        "status",
        conversation_id=conv["id"],
        project_dir=non_git_dir,
    )
    assert after_failed_add["status"] == "empty"
    assert after_failed_add["swarm_id"] is None

    # 3. Backend #seq ref extraction must ignore HTML entities (&#39;) and 6-digit hex colors (#999999, #12ab34)
    from exo.runtime.swarm_manager import _extract_refs

    assert _extract_refs("Escaping check: it&#39;s safe and color #999999 or #12ab34 stays literal alongside #1 and #14.") == [1, 14]

    # 4. goose:openrouter:* models must share OpenRouter's budget/quota pool and report total_catalog >= total_available
    from exo.runtime import subagent_usage

    async def _exhausted_or_snapshot():
        return {
            "providers": [
                {"provider": "antigravity", "status": "ok", "windows": [{"label": "5h", "used_percent": 15.0}]},
            ],
            "openrouter": {
                "status": "ok",
                "monthly_used_usd": 79.25,
                "monthly_limit_usd": 50.0,
                "monthly_remaining_usd": -29.25,
            },
        }

    monkeypatch.setattr(subagent_usage, "snapshot", _exhausted_or_snapshot)
    async def _fake_catalog():
        return [
            {
                "group": "All",
                "models": [
                    {"value": "gemini:gemini-4-argon-medium", "label": "Gemini Argon"},
                    {"value": "goose:openrouter:deepseek/deepseek-v4.1-flash-1017", "label": "Goose DeepSeek Flash"},
                    {"value": "openrouter:qwen/qwen3-coder", "label": "Qwen3 Coder"},
                ],
            }
        ]

    mgr._catalog_fn = _fake_catalog
    cat = await mgr.build_pareto_quota_models(all_models=True, conversation=conv)
    goose_or = next(m for m in cat["models"] if m["model"] == "goose:openrouter:deepseek/deepseek-v4.1-flash-1017")
    assert goose_or["quota"]["status"] == "exhausted"
    assert cat["tier_recommendations"]["monitor_or_narrator"] != "goose:openrouter:deepseek/deepseek-v4.1-flash-1017"
    assert cat["total_catalog"] == 3
    assert cat["total_available"] == 1

    with pytest.raises(ValueError, match="exhausted"):
        await mgr.resolve_and_validate_model(
            "goose:openrouter:deepseek/deepseek-v4.1-flash-1017",
            role="narrator",
            conversation=conv,
        )


@pytest.mark.asyncio
async def test_level4_swarm_mcp_permissions_and_child_access(
    isolated_swarm_manager,
    tmp_path: Path,
):
    from exo.core import database as db
    from exo.permissions.permission_policy import (
        ActionBoundary,
        ActionEffect,
        PermissionProfile,
        PolicyDecision,
        decide,
        normalize_permission_request,
    )
    from exo.runtime import agent_access

    ws = str(tmp_path)

    # read_board, swarm_wait, and swarm(status) normalize to READ in WORKSPACE -> AUTO_ALLOW in STRICT & BALANCED
    for tname, tinput in (
        ("mcp__loom-agent-control__read_board", {"channel": "main"}),
        ("loom-agent-control.read_board", {"channel": "main"}),
        ("mcp__loom-agent-control__swarm_wait", {}),
        ("mcp__loom-agent-control__swarm", {"action": "status"}),
        ("mcp__loom-agent-control__mycelium", {"action": "models"}),
    ):
        act = normalize_permission_request(tool_name=tname, tool_input=tinput, workspace_root=ws)
        assert (act.effect, act.boundary) == (ActionEffect.READ, ActionBoundary.WORKSPACE)
        assert decide(PermissionProfile.STRICT, act) is PolicyDecision.AUTO_ALLOW
        assert decide(PermissionProfile.BALANCED, act) is PolicyDecision.AUTO_ALLOW

    # post_message and swarm(title/channel) normalize to WORKSPACE_WRITE in WORKSPACE -> ASK in STRICT, AUTO_ALLOW in BALANCED
    for tname, tinput in (
        ("mcp__loom-agent-control__post_message", {"text": "Checked src/app.py; LGTM!", "channel": "main"}),
        ("loom-agent-control.post_message", {"text": "Done #1", "channel": "main"}),
        ("mcp__loom-agent-control__swarm", {"action": "title", "title": "My Swarm"}),
        ("mcp__loom-agent-control__mycelium", {"action": "channel", "channel": "qa"}),
    ):
        act = normalize_permission_request(tool_name=tname, tool_input=tinput, workspace_root=ws)
        assert (act.effect, act.boundary) == (ActionEffect.WORKSPACE_WRITE, ActionBoundary.WORKSPACE)
        assert decide(PermissionProfile.STRICT, act) is PolicyDecision.ASK
        assert decide(PermissionProfile.BALANCED, act) is PolicyDecision.AUTO_ALLOW

    # swarm(add/kill) normalizes to EXECUTE in WORKSPACE -> ASK in BALANCED, AUTO_ALLOW in TRUSTED
    add_act = normalize_permission_request(
        tool_name="mcp__loom-agent-control__swarm",
        tool_input={"action": "add", "name": "helper", "brief": "Help out."},
        workspace_root=ws,
    )
    assert (add_act.effect, add_act.boundary) == (ActionEffect.EXECUTE, ActionBoundary.WORKSPACE)
    assert decide(PermissionProfile.BALANCED, add_act) is PolicyDecision.ASK
    assert decide(PermissionProfile.TRUSTED, add_act) is PolicyDecision.AUTO_ALLOW

    # Read-only verifier child (write=[], execute=True) can read_board and post_message,
    # whereas execute=False child cannot spawn swarm workers, and sensitive=True child cannot touch shared swarm board
    verifier_run = {
        "project_dir": ws,
        "access": {"read": ["."], "write": [], "execute": True, "sensitive": False},
    }
    assert agent_access.tool_error(
        verifier_run, "mcp__loom-agent-control__read_board", {"channel": "main"}, "read"
    ) == ""
    assert agent_access.tool_error(
        verifier_run, "mcp__loom-agent-control__post_message", {"text": "Verified #1"}, "workspace_write"
    ) == ""

    no_exec_run = {
        "project_dir": ws,
        "access": {"read": ["."], "write": [], "execute": False, "sensitive": False},
    }
    assert agent_access.tool_error(
        no_exec_run, "mcp__loom-agent-control__swarm", {"action": "add", "name": "w", "brief": "x"}, "execute"
    ) != ""

    sensitive_run = {
        "project_dir": ws,
        "access": {"read": ["."], "write": ["."], "execute": True, "sensitive": True},
    }
    assert agent_access.tool_error(
        sensitive_run, "mcp__loom-agent-control__post_message", {"text": "secret"}, "workspace_write"
    ) != ""
    assert agent_access.tool_error(
        sensitive_run, "mcp__loom-agent-control__read_board", {}, "read"
    ) != ""

    # Server-side SwarmManager also blocks sensitive child run_ids from reading or posting to shared boards
    mgr, _sup, pdir = isolated_swarm_manager
    await db.init_db()
    conv = await db.create_conversation(title="Sens Check", mode="local", project_dir=str(pdir))
    await db.create_agent_run(
        "sens-run-001",
        conversation_id=conv["id"],
        parent_run_id="gen:1",
        parent_message_id=None,
        task="Private local task",
        requested_harness="local",
        requested_model="local.gguf",
        project_dir=str(pdir),
        access={"read": ["."], "write": [], "execute": False, "sensitive": True},
    )
    with pytest.raises(PermissionError, match="[Ss]ensitive"):
        await mgr.post_message(
            "Attempt leak",
            conversation_id=conv["id"],
            project_dir=str(pdir),
            run_id="sens-run-001",
        )


@pytest.mark.asyncio
async def test_full_suite_pareto_tiers_grinders_cautions_exogoo_and_paid_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """Tiers, ranks and gates on the real AA v5.0 leaderboard joined with live quota."""
    from exo.core import database as db
    from exo.runtime import subagent_usage
    from exo.runtime.swarm_manager import SwarmManager
    from exo.web import model_benchmarks
    from tests.test_model_benchmarks import v5_board

    monkeypatch.setenv("EXO_STATE_ROOT", str(tmp_path / "exo_state_full"))
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "exo_state_full"))
    await db.init_db()

    async def _full_suite_catalog() -> list[dict[str, Any]]:
        return [
            {
                "group": "Pareto",
                "models": [
                    {"value": "claude-fable-5-2", "label": "Claude Fable 5.2 (Max in CC)", "effort": "max"},
                    {"value": "codex-gpt-6.1-sol", "label": "GPT 6.1 Sol (Max)", "effort": "max"},
                    {"value": "codex-gpt-6.1-terra", "label": "GPT 6.1 Terra (Max)", "effort": "max"},
                    {"value": "claude-haiku-5-5", "label": "Claude Haiku 5.5 (Max in CC)", "effort": "max"},
                    {"value": "goose:openrouter:deepseek/deepseek-v4.1-flash-1017", "label": "DeepSeek V4.1 Flash", "effort": "max"},
                    {"value": "goose:openrouter:z-ai/glm-5.3-flash", "label": "GLM 5.3 Flash", "effort": "xhigh"},
                ],
            },
            {
                "group": "Anthropic",
                "models": [
                    {"value": "opus", "label": "Opus (latest)"},
                    {"value": "sonnet", "label": "Sonnet (latest)"},
                    {"value": "haiku", "label": "Haiku (latest)"},
                    {"value": "claude-opus-5-5", "label": "Claude Opus 5.5"},
                    {"value": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5"},
                    {"value": "claude-fable-5-1", "label": "Claude Fable 5.1"},
                    {"value": "claude-opus-5", "label": "Claude Opus 5"},
                    {"value": "claude-opus-4-5", "label": "Claude Opus 4.5"},
                ],
            },
            {
                "group": "ChatGPT Codex",
                "models": [
                    {"value": "codex-gpt-6.2-astra", "label": "GPT 6.2 Astra"},
                    {"value": "codex-gpt-6.2-sol", "label": "GPT 6.2 Sol"},
                    {"value": "codex-gpt-6-astra", "label": "GPT 6 Astra"},
                    {"value": "codex-gpt-5.6-sol", "label": "GPT 5.6 Sol"},
                ],
            },
            {
                "group": "Antigravity (agy)",
                "models": [
                    {"value": "gemini:gemini-4-neon-xhigh", "label": "Gemini 4 Neon (Extra High)"},
                    {"value": "gemini:gemini-4-argon-high", "label": "Gemini 4 Argon (High)"},
                    {"value": "gemini:gemini-4-argon-medium", "label": "Gemini 4 Argon (Medium)"},
                    {"value": "gemini:gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)"},
                    {"value": "gemini:gemini-4-carbon-low", "label": "Gemini 4 Carbon (Low)"},
                    {"value": "gemini:gemini-pro-orchestrator", "label": "Gemini Pro Orchestrator (Carbon)"},
                    {"value": "gemini:gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (Extra High)", "effort": "xhigh"},
                    {"value": "gemini:gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)"},
                    {"value": "gemini:gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
                    {"value": "gemini:gemini-4-hydrogen-low", "label": "Gemini 4 Hydrogen (Low)"},
                    {"value": "gemini:gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (High)"},
                    {"value": "gemini:gemini-3.8-flash-medium", "label": "Gemini 3.8 Flash (Medium)"},
                    {"value": "gemini:claude-opus-5-5-high", "label": "ExoGoo · Claude Opus 5.5 (High)"},
                    {"value": "gemini:gpt-oss-120b-medium", "label": "ExoGoo · GPT-OSS 120B (Medium)"},
                ],
            },
            {
                "group": "Goose ACP",
                "models": [
                    {"value": "goose:llama:Qwen3.8-27B.gguf", "label": "Goose Llama Server (Qwen3.8-27B.gguf)"},
                    {"value": "goose:openrouter:moonshotai/kimi-k3.1-pro", "label": "Kimi K3.1 Pro (Goose)"},
                ],
            },
            {
                "group": "OpenRouter",
                "models": [
                    {"value": "openrouter:moonshotai/kimi-k3.1-pro", "label": "Kimi K3.1 Pro"},
                ],
            },
        ]

    monkeypatch.setattr(model_benchmarks, "leaderboard", v5_board)

    usage_state: dict[str, Any] = {
        "claude_used": 12.0,
        "gemini_used": 25.0,
        "or_monthly_used": 82.0,
        "or_monthly_limit": 90.0,
    }

    async def _dynamic_usage() -> dict[str, Any]:
        rem_usd = round(usage_state["or_monthly_limit"] - usage_state["or_monthly_used"], 2)
        return {
            "providers": [
                {
                    "provider": "claude",
                    "status": "ok",
                    "windows": [{"label": "5-hour", "used_percent": usage_state["claude_used"]}],
                },
                {
                    "provider": "codex",
                    "status": "ok",
                    "windows": [{"label": "codex: Weekly", "used_percent": 35.0}],
                },
                {
                    "provider": "antigravity",
                    "status": "ok",
                    "windows": [
                        {"label": "Gemini Models: Weekly", "used_percent": usage_state["gemini_used"]},
                        {"label": "Claude and GPT models: Weekly", "used_percent": 88.0},
                    ],
                },
            ],
            "openrouter": {
                "status": "ok",
                "weekly_used_usd": 3.0,
                "weekly_limit_usd": 60.0,
                "monthly_used_usd": usage_state["or_monthly_used"],
                "monthly_limit_usd": usage_state["or_monthly_limit"],
                "monthly_remaining_usd": rem_usd,
                "key_limit_usd": usage_state["or_monthly_limit"],
                "key_remaining_usd": rem_usd,
            },
        }

    monkeypatch.setattr(subagent_usage, "snapshot", _dynamic_usage)
    fake_sup = _FakeSupervisor()
    mgr = SwarmManager(
        database_fn=lambda: db,
        get_agent_supervisor_fn=lambda: fake_sup,
        canonical_picker_catalog_fn=_full_suite_catalog,
    )

    workspace_dir = str(tmp_path / "repo_full_suite")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(title="Carbon Coord", mode="gemini", project_dir=workspace_dir)
    await db.update_conversation_fields(conv["id"], cc_model="gemini:gemini-4-carbon-high")

    # 1. The default list is the launchable suite: only paid OpenRouter routes priced above $1/M drop out.
    launchable = await mgr.swarm_action("models", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    by_model = {m["model"]: m for m in launchable["models"]}
    assert len(launchable["models"]) == 33
    assert "goose:openrouter:moonshotai/kimi-k3.1-pro" not in by_model
    assert "openrouter:moonshotai/kimi-k3.1-pro" not in by_model
    all_cat = await mgr.swarm_action("models", {"all": True}, conversation_id=conv["id"], project_dir=workspace_dir)
    all_by_model = {m["model"]: m for m in all_cat["models"]}
    assert all_by_model["goose:openrouter:moonshotai/kimi-k3.1-pro"]["quota"]["status"] == "restricted"
    assert all_by_model["openrouter:moonshotai/kimi-k3.1-pro"]["paid_tier_restricted"] is True
    assert all_by_model["openrouter:moonshotai/kimi-k3.1-pro"]["cost_per_m"] == 2.7241

    # 2. Every catalog route carries its real leaderboard row (or none).
    for selector, row_id, status in (
        ("opus", "claude-opus-5.5-max-fb", "dominated"),
        ("haiku", "claude-haiku-5.5-max", "frontier"),
        ("codex-gpt-6.2-sol", "gpt-6.2-sol-max", "dent"),
        ("gemini:gemini-4-neon-xhigh", "gemini-4-neon-xhigh", "frontier"),
        ("gemini:claude-opus-5-5-high", "claude-opus-5.5-high-fb", "dominated"),
        ("goose:openrouter:z-ai/glm-5.3-flash", "glm-5.3-flash", "frontier"),
    ):
        assert by_model[selector]["benchmark_id"] == row_id, selector
        assert by_model[selector]["pareto_status"] == status, selector

    # 3. Antigravity native Gemini vs ExoGoo quota pools stay strictly separate; native wins ties.
    assert by_model["gemini:gemini-4-argon-high"]["quota"]["remaining_percent"] == 75.0
    assert by_model["gemini:claude-opus-5-5-high"]["quota"]["remaining_percent"] == 12.0
    assert by_model["gemini:claude-opus-5-5-high"]["quota"]["status"] == "near_cap"
    assert by_model["opus"]["pareto_quota_score"] > by_model["gemini:claude-opus-5-5-high"]["pareto_quota_score"]

    # 4. Tiers come from AA bands relative to the board's top AA (65) and cost.
    for heavy_sel in (
        "opus", "sonnet", "claude-opus-5-5", "codex-gpt-6.2-astra", "codex-gpt-6.2-sol",
        "gemini:gemini-4-neon-xhigh", "gemini:gemini-4-hydrogen-xhigh", "gemini:gemini-4-carbon-high",
        "gemini:gemini-4-carbon-low", "claude-fable-5-2",
    ):
        assert by_model[heavy_sel]["tier"] == "heavy_author", heavy_sel
    for workhorse_sel in (
        "codex-gpt-6.1-terra", "gemini:gemini-4-hydrogen-high", "gemini:gemini-4-argon-high",
        "gemini:gemini-4-hydrogen-medium", "goose:llama:Qwen3.8-27B.gguf",
    ):
        assert by_model[workhorse_sel]["tier"] == "bounded_author_or_verifier", workhorse_sel
    for grinder_sel in (
        "claude-haiku-5-5",
        "haiku",
        "goose:openrouter:deepseek/deepseek-v4.1-flash-1017",
        "goose:openrouter:z-ai/glm-5.3-flash",
        "gemini:gemini-4-hydrogen-low",
        "gemini:gemini-3.8-flash-high",
    ):
        assert by_model[grinder_sel]["is_grinder"] is True, grinder_sel
        assert by_model[grinder_sel]["tier"] == "monitor_or_narrator", grinder_sel
    assert by_model["gemini:gemini-4-carbon-low"]["is_grinder"] is False

    # 5. Newer generations outrank older ones on measured AA, never on a name list.
    assert by_model["codex-gpt-6.2-sol"]["pareto_quota_score"] > by_model["codex-gpt-6.1-sol"]["pareto_quota_score"]
    assert by_model["codex-gpt-6.2-astra"]["pareto_quota_score"] > by_model["codex-gpt-6-astra"]["pareto_quota_score"]

    # 6. The whole Fable family and Carbon stay listed with cautions but are never auto-recommended.
    for fable in ("claude-fable-5-2", "claude-fable-5-1"):
        assert by_model[fable]["subscription_gated"] is True, fable
        assert by_model[fable]["auto_recommend"] is False, fable
        assert "subscription" in (by_model[fable]["caution"] or "").lower(), fable
    for carbon in ("gemini:gemini-4-carbon-high", "gemini:gemini-4-carbon-low", "gemini:gemini-pro-orchestrator"):
        assert by_model[carbon]["auto_recommend"] is False, carbon
        assert "ban" in (by_model[carbon]["caution"] or "").lower(), carbon

    # 7. Unmeasured legacy routes are unranked, opt-in only, and below every measured model in their tier.
    legacy = (
        "claude-opus-4-5", "claude-opus-5", "codex-gpt-5.6-sol", "gemini:gemini-4-argon-medium",
        "gemini:gemini-3.8-flash-medium", "gemini:gpt-oss-120b-medium",
    )
    for sel in legacy:
        entry = by_model[sel]
        assert entry["pareto_status"] == "unranked", sel
        assert entry["benchmarked"] is False and entry["aa_score"] is None, sel
        assert entry["auto_recommend"] is False, sel
        measured_in_tier = [
            m["pareto_quota_score"] for m in launchable["models"]
            if m["tier"] == entry["tier"] and m["benchmarked"]
        ]
        assert measured_in_tier and entry["pareto_quota_score"] < min(measured_in_tier), sel
    local = by_model["goose:llama:Qwen3.8-27B.gguf"]
    assert local["pareto_status"] == "local" and local["auto_recommend"] is True

    # 8. Recommendations: Neon xhigh wins native heavy when healthy, Terra is the Pareto workhorse.
    recs = launchable["tier_recommendations"]
    assert recs["heavy_author"] == "gemini:gemini-4-neon-xhigh"
    assert recs["bounded_author_or_verifier"] == "codex-gpt-6.1-terra"
    assert recs["grinder"] in {"claude-haiku-5-5", "haiku"}
    assert not set(recs.values()) & set(legacy)
    assert all(by_model[sel]["auto_recommend"] and by_model[sel]["benchmarked"] for sel in recs.values())

    # 9. An exhausted native Gemini pool hands heavy to another measured, healthy provider.
    usage_state["gemini_used"] = 100.0
    gemini_out = await mgr.swarm_action("models", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    heavy_now = gemini_out["tier_recommendations"]["heavy_author"]
    assert heavy_now and not heavy_now.startswith("gemini:gemini-")
    assert next(m for m in gemini_out["models"] if m["model"] == heavy_now)["benchmarked"] is True
    usage_state["gemini_used"] = 25.0

    # 10. Grinder balances by remaining usage (Claude nearly spent, OpenRouter refilled).
    usage_state["claude_used"] = 94.0
    usage_state["or_monthly_used"] = 4.5
    flipped = await mgr.swarm_action("models", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    assert flipped["tier_recommendations"]["grinder"] in {
        "goose:openrouter:deepseek/deepseek-v4.1-flash-1017",
        "goose:openrouter:z-ai/glm-5.3-flash",
    }

    # 11. Coordinator on Carbon omitting model does NOT clone Carbon; grinder role picks usage-balanced grinder;
    # explicit Carbon opt-in succeeds with caution; expensive paid OpenRouter route is refused.
    auto_add = await mgr.swarm_action(
        "add",
        {"name": "workhorse-a", "brief": "Implement module A."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    wh_member = next(m for m in auto_add["members"] if m["name"] == "workhorse-a")
    assert "carbon" not in wh_member["model"]
    assert wh_member["model"] == flipped["tier_recommendations"]["bounded_author_or_verifier"]

    grinder_add = await mgr.swarm_action(
        "add",
        {"name": "grinder-batch", "role": "grinder", "brief": "Process batch slice."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    gr_member = next(m for m in grinder_add["members"] if m["name"] == "grinder-batch")
    assert gr_member["model"] == flipped["tier_recommendations"]["grinder"]

    carbon_add = await mgr.swarm_action(
        "add",
        {"name": "carbon-explicit", "model": "gemini:gemini-4-carbon-high", "brief": "Explicit Carbon opt-in."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert "ban" in (carbon_add.get("caution") or "").lower()
    assert carbon_add.get("warnings")

    with pytest.raises(ValueError, match="cheapest flash/grinder tier"):
        await mgr.swarm_action(
            "add",
            {"name": "paid-blocked", "model": "goose:openrouter:moonshotai/kimi-k3.1-pro", "brief": "Blocked paid model."},
            conversation_id=conv["id"],
            project_dir=workspace_dir,
        )


def _synthetic_manager(monkeypatch: pytest.MonkeyPatch, board: Any, catalog: list[dict[str, Any]], usage: dict[str, Any]):
    from exo.runtime import subagent_usage
    from exo.runtime.swarm_manager import SwarmManager
    from exo.web import model_benchmarks

    monkeypatch.setattr(model_benchmarks, "leaderboard", board)

    async def _usage() -> dict[str, Any]:
        return usage

    async def _catalog() -> list[dict[str, Any]]:
        return catalog

    monkeypatch.setattr(subagent_usage, "snapshot", _usage)
    return SwarmManager(
        database_fn=lambda: None,
        get_agent_supervisor_fn=lambda: _FakeSupervisor(),
        canonical_picker_catalog_fn=_catalog,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("aa_scale", [1.0, 0.6])
async def test_future_generation_tiers_come_only_from_pareto_data(monkeypatch: pytest.MonkeyPatch, aa_scale: float):
    """Novel names on a rescaled index: names that hint the wrong tier must not matter once measured."""
    rows = [
        # id, aa, $/M, status
        ("aurora-9-xhigh", 95, 15.0, "frontier"),
        ("lumen-mini-9", 90, 4.0, "frontier"),     # "mini" in the name, heavy by AA
        ("ember-8", 80, 0.30, "frontier"),         # cheap but inside the heavy band
        ("orbit-4", 88, 9.0, "dominated"),         # paid OpenRouter above $1/M
        ("cedar-5", 70, 1.5, "frontier"),
        ("maple-5", 66, 3.0, "dominated"),
        ("titan-max-2", 45, 0.30, "frontier"),     # "max" in the name, a cheap grinder by data
        ("willow-1", 47, 2.5, "dominated"),        # low AA band
    ]
    board = {"available": True, "rows": [
        {"id": i, "aa": aa * aa_scale, "cost": cost, "status": status} for i, aa, cost, status in rows
    ]}
    catalog = [{"group": "Future", "models": [
        {"value": "codex-aurora-9-xhigh", "label": "Aurora 9"},
        {"value": "gemini:lumen-mini-9", "label": "Lumen Mini 9"},
        {"value": "ember-8", "label": "Ember 8"},
        {"value": "openrouter:acme/orbit-4", "label": "Orbit 4"},
        {"value": "codex-cedar-5", "label": "Cedar 5"},
        {"value": "maple-5", "label": "Maple 5"},
        {"value": "openrouter:acme/titan-max-2", "label": "Titan Max 2"},
        {"value": "gemini:willow-1", "label": "Willow 1"},
        {"value": "relic-opus-1", "label": "Relic Opus 1"},   # unmeasured, heavy name hint
        {"value": "codex-relic-2", "label": "Relic 2"},       # unmeasured
    ]}]
    usage: dict[str, Any] = {
        "providers": [
            {"provider": "claude", "status": "ok", "windows": [{"label": "5h", "used_percent": 20.0}]},
            {"provider": "codex", "status": "ok", "windows": [{"label": "5h", "used_percent": 20.0}]},
            {"provider": "antigravity", "status": "ok", "windows": [{"label": "Gemini Models", "used_percent": 20.0}]},
        ],
        "openrouter": {"status": "ok", "weekly_used_usd": 10.0, "weekly_limit_usd": 100.0},
    }
    mgr = _synthetic_manager(monkeypatch, lambda: board, catalog, usage)
    res = await mgr.build_pareto_quota_models(all_models=True)
    by_model = {m["model"]: m for m in res["models"]}

    tiers = {sel: (m["tier"], m["is_grinder"]) for sel, m in by_model.items()}
    assert tiers == {
        "codex-aurora-9-xhigh": ("heavy_author", False),
        "gemini:lumen-mini-9": ("heavy_author", False),
        "ember-8": ("heavy_author", False),
        "openrouter:acme/orbit-4": ("heavy_author", False),
        "codex-cedar-5": ("bounded_author_or_verifier", False),
        "maple-5": ("bounded_author_or_verifier", False),
        "openrouter:acme/titan-max-2": ("monitor_or_narrator", True),
        "gemini:willow-1": ("monitor_or_narrator", True),
        "relic-opus-1": ("heavy_author", False),
        "codex-relic-2": ("bounded_author_or_verifier", False),
    }
    assert by_model["openrouter:acme/orbit-4"]["quota"]["status"] == "restricted"
    assert by_model["openrouter:acme/titan-max-2"]["paid_tier_restricted"] is False
    for relic in ("relic-opus-1", "codex-relic-2"):
        assert by_model[relic]["pareto_status"] == "unranked"
        assert by_model[relic]["auto_recommend"] is False
    assert res["tier_recommendations"] == {
        "heavy_author": "codex-aurora-9-xhigh",
        "bounded_author_or_verifier": "codex-cedar-5",
        "grinder": "openrouter:acme/titan-max-2",
        "monitor_or_narrator": "openrouter:acme/titan-max-2",
    }

    # Quota still steers: with Codex spent, the "mini"-named heavy model leads heavy.
    usage["providers"][1] = {"provider": "codex", "status": "exhausted", "windows": []}
    spent = await mgr.build_pareto_quota_models()
    assert spent["tier_recommendations"]["heavy_author"] == "gemini:lumen-mini-9"
    assert spent["tier_recommendations"]["bounded_author_or_verifier"] == "maple-5"


@pytest.mark.asyncio
@pytest.mark.parametrize("board_mode", ["empty", "raises"])
async def test_selector_degrades_without_any_leaderboard(monkeypatch: pytest.MonkeyPatch, board_mode: str):
    def _board():
        if board_mode == "raises":
            raise RuntimeError("extension down")
        return {"available": False, "rows": [], "reason": "connection refused"}

    catalog = [{"group": "Any", "models": [
        {"value": "opus", "label": "Opus"},
        {"value": "codex-gpt-6.2-sol", "label": "GPT 6.2 Sol"},
        {"value": "haiku", "label": "Haiku"},
        {"value": "gemini:gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)"},
        {"value": "claude-fable-5-2", "label": "Claude Fable 5.2"},
    ]}]
    usage = {"providers": [
        {"provider": "claude", "status": "ok", "windows": [{"label": "5h", "used_percent": 10.0}]},
        {"provider": "codex", "status": "ok", "windows": [{"label": "5h", "used_percent": 10.0}]},
        {"provider": "antigravity", "status": "ok", "windows": [{"label": "Gemini", "used_percent": 10.0}]},
    ]}
    mgr = _synthetic_manager(monkeypatch, _board, catalog, usage)
    res = await mgr.build_pareto_quota_models(all_models=True)
    by_model = {m["model"]: m for m in res["models"]}

    assert res["leaderboard_available"] is False
    assert {m["pareto_status"] for m in res["models"]} == {"unranked"}
    assert by_model["opus"]["auto_recommend"] is True
    assert by_model["claude-fable-5-2"]["auto_recommend"] is False
    assert by_model["gemini:gemini-4-carbon-high"]["auto_recommend"] is False
    assert res["tier_recommendations"] == {
        "heavy_author": "opus",
        "bounded_author_or_verifier": "codex-gpt-6.2-sol",
        "grinder": "haiku",
        "monitor_or_narrator": "haiku",
    }

@pytest.mark.asyncio
async def test_level4_pareto_regressions_goose_auto_llama_exhausted_unranked_and_negative_cost(
    monkeypatch: pytest.MonkeyPatch,
):
    """Level-4 regressions:
    1. goose:auto:llama:* routes are local hardware (`pareto_status="local"`), not `unranked`.
    2. Exhausted unranked legacy models still carry `auto_recommend=False` and `_UNRANKED_NOTE`.
    3. Malformed negative OpenRouter cost never bypasses the paid grinder gate.
    """
    from exo.runtime.swarm_manager import _UNRANKED_NOTE

    board = {
        "available": True,
        "rows": [
            {"id": "neon-xhigh", "aa": 61, "cost": 3.9, "status": "frontier"},
            {"id": "hydrogen-high", "aa": 51, "cost": 2.0, "status": "dominated"},
            {"id": "bad-price", "aa": 46, "cost": -1.5, "status": "dominated"},
        ],
    }
    catalog = [{
        "group": "Mixed",
        "models": [
            {"value": "gemini:neon-xhigh", "label": "Neon XHigh"},
            {"value": "gemini:hydrogen-high", "label": "Hydrogen High"},
            {"value": "goose:auto:llama:Qwen3.8-27B.gguf", "label": "Goose Smart Llama"},
            {"value": "codex-gpt-5.6-legacy", "label": "Legacy Codex 5.6"},
            {"value": "openrouter:acme/bad-price", "label": "Bad Price OR"},
        ],
    }]
    usage = {
        "providers": [
            {"provider": "antigravity", "status": "ok", "windows": [{"label": "Gemini Models", "used_percent": 20.0}]},
            {"provider": "codex", "status": "exhausted", "windows": [{"label": "Weekly", "used_percent": 100.0}]},
        ],
        "openrouter": {"status": "ok", "weekly_used_usd": 1.0, "weekly_limit_usd": 20.0},
    }
    mgr = _synthetic_manager(monkeypatch, lambda: board, catalog, usage)
    res = await mgr.build_pareto_quota_models(all_models=True)
    by_model = {m["model"]: m for m in res["models"]}

    smart_local = by_model["goose:auto:llama:Qwen3.8-27B.gguf"]
    assert smart_local["pareto_status"] == "local"
    assert smart_local["auto_recommend"] is True
    assert "local hardware" in (smart_local["note"] or "").lower()

    legacy_ex = by_model["codex-gpt-5.6-legacy"]
    assert legacy_ex["quota"]["status"] == "exhausted"
    assert legacy_ex["pareto_status"] == "unranked"
    assert legacy_ex["auto_recommend"] is False
    assert legacy_ex["note"] == _UNRANKED_NOTE

    neg_or = by_model["openrouter:acme/bad-price"]
    assert neg_or["paid_tier_restricted"] is True
    assert neg_or["quota"]["status"] == "restricted"
    assert neg_or["auto_recommend"] is False


@pytest.mark.asyncio
async def test_archived_swarm_operations_list_read_guard_reopen_fork_and_delete(
    isolated_swarm_manager,
    tmp_path: Path,
):
    from exo.core import database as db

    mgr, _sup, _ = isolated_swarm_manager
    await db.init_db()
    workspace_dir = str(tmp_path / "repo_archived_ops")
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    conv = await db.create_conversation(title="Archived Ops", mode="claude", project_dir=workspace_dir)

    # 1. Create swarm #1, add a worker, post a message, then archive it
    s1 = await mgr.swarm_action(
        "title",
        {"title": "Alpha Migration"},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    sid1 = s1["swarm_id"]
    add1 = await mgr.swarm_action(
        "add",
        {"name": "worker-a", "brief": "Audit migration scripts."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert any(m["name"] == "worker-a" for m in add1["members"])
    await mgr.post_message(
        "Completed script audit #1.",
        channel="main",
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        sender="coordinator",
    )
    s1_row = await mgr.get_swarm(sid1)
    assert s1_row and Path(s1_row["swarm_dir"]).exists()

    # Active swarm cannot be permanently deleted before archiving
    with pytest.raises(ValueError, match="Only archived swarms can be deleted"):
        await mgr.swarm_action(
            "delete",
            {},
            conversation_id=conv["id"],
            project_dir=workspace_dir,
            swarm_id=sid1,
        )

    await mgr.swarm_action("archive", {}, conversation_id=conv["id"], project_dir=workspace_dir)

    # 2. List & read-only inspection on archived swarm
    listed = await mgr.swarm_action(
        "list",
        {"status": "archived"},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert listed["status"] == "ok"
    assert len(listed["swarms"]) == 1
    assert listed["swarms"][0]["swarm_id"] == sid1
    assert listed["swarms"][0]["status"] == "archived"
    assert listed["swarms"][0]["post_count"] == 2
    assert listed["swarms"][0]["latest_seq"] == 2

    st_arch = await mgr.swarm_action(
        "status",
        {},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid1,
    )
    assert st_arch["status"] == "archived"
    board_arch = await mgr.read_board(
        since=0,
        channel="*",
        status=True,
        swarm_id=sid1,
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert board_arch["swarm_id"] == sid1
    assert board_arch["swarm_status"] == "archived"
    assert len(board_arch["posts"]) == 2
    assert len(board_arch["roster"]) == 2

    # 3. Archived swarm blocks mutations and returns immediately on swarm_wait
    for act_name, act_payload in (
        ("title", {"title": "New Name"}),
        ("channel", {"channel": "qa", "topic": "Testing"}),
        ("add", {"name": "zombie", "brief": "Should fail."}),
        ("model", {"name": "coordinator", "model": "claude-sonnet-4-6"}),
        ("kill", {"name": "worker-a"}),
    ):
        with pytest.raises(ValueError, match="archived and read-only"):
            await mgr.swarm_action(
                act_name,
                act_payload,
                conversation_id=conv["id"],
                project_dir=workspace_dir,
                swarm_id=sid1,
            )

    with pytest.raises(ValueError, match="archived and read-only"):
        await mgr.post_message(
            "@monitor resume",
            channel="main",
            swarm_id=sid1,
            conversation_id=conv["id"],
            project_dir=workspace_dir,
            sender="coordinator",
        )

    wait_arch = await mgr.swarm_wait(
        since=0,
        swarm_id=sid1,
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert wait_arch["status"] == "archived"
    assert wait_arch["posts"] == []

    # 4. Fork creates a fresh active swarm seeded from the archived swarm
    forked = await mgr.swarm_action(
        "fork",
        {"title": "Alpha Migration Phase 2"},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid1,
    )
    sid_fork = forked["swarm_id"]
    assert sid_fork != sid1
    assert forked["status"] == "active"
    assert forked["title"] == "Alpha Migration Phase 2"
    assert forked["forked_from_swarm_id"] == sid1
    fork_board = await mgr.read_board(
        since=0,
        channel="*",
        swarm_id=sid_fork,
        conversation_id=conv["id"],
        project_dir=workspace_dir,
    )
    assert sid1 in fork_board["posts"][0]["text"]

    # Spawn a worker on the forked swarm and verify it cannot reopen/delete archived sid1
    fork_add = await mgr.swarm_action(
        "add",
        {"name": "worker-b", "brief": "Continue phase 2."},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid_fork,
    )
    worker_b_run = next(m for m in fork_add["members"] if m["name"] == "worker-b")["current_run_id"]
    assert worker_b_run
    # Worker from sid_fork CAN read archived sid1, but CANNOT reopen or delete it
    cross_read = await mgr.read_board(
        since=0,
        channel="*",
        swarm_id=sid1,
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        run_id=worker_b_run,
    )
    assert cross_read["swarm_id"] == sid1
    with pytest.raises(PermissionError):
        await mgr.swarm_action(
            "reopen",
            {},
            conversation_id=conv["id"],
            project_dir=workspace_dir,
            swarm_id=sid1,
            run_id=worker_b_run,
        )
    with pytest.raises(PermissionError):
        await mgr.swarm_action(
            "delete",
            {},
            conversation_id=conv["id"],
            project_dir=workspace_dir,
            swarm_id=sid1,
            run_id=worker_b_run,
        )

    # Archive forked swarm before deleting it too
    await mgr.swarm_action(
        "archive",
        {},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid_fork,
    )

    # 5. Reopen archived sid1 cleanly (keeps killed worker retired, coordinator waiting)
    reopened = await mgr.swarm_action(
        "reopen",
        {},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid1,
    )
    assert reopened["swarm_id"] == sid1
    assert reopened["status"] == "active"
    by_name = {m["name"]: m for m in reopened["members"]}
    assert by_name["coordinator"]["state"] == "waiting"
    assert by_name["worker-a"]["state"] == "killed"

    # Archive sid1 again and permanently delete both archived swarms
    await mgr.swarm_action(
        "archive",
        {},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid1,
    )
    del_res = await mgr.swarm_action(
        "delete",
        {},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid1,
    )
    assert del_res == {"deleted": True, "swarm_id": sid1, "status": "deleted"}
    assert await mgr.get_swarm(sid1) is None
    assert not Path(s1_row["swarm_dir"]).exists()

    await mgr.swarm_action(
        "delete",
        {},
        conversation_id=conv["id"],
        project_dir=workspace_dir,
        swarm_id=sid_fork,
    )
    after_list = await mgr.swarm_action("list", {}, conversation_id=conv["id"], project_dir=workspace_dir)
    assert after_list["swarms"] == []


def test_archived_swarm_mcp_tools_and_permissions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from exo.mcp import mcp_loom_agents
    from exo.permissions.permission_policy import (
        ActionBoundary,
        ActionEffect,
        PermissionProfile,
        PolicyDecision,
        decide,
        normalize_permission_request,
    )

    ws = str(tmp_path)
    list_act = normalize_permission_request(
        tool_name="mcp__loom-agent-control__swarm",
        tool_input={"action": "list", "status": "archived"},
        workspace_root=ws,
    )
    assert (list_act.effect, list_act.boundary) == (ActionEffect.READ, ActionBoundary.WORKSPACE)
    assert decide(PermissionProfile.STRICT, list_act) is PolicyDecision.AUTO_ALLOW
    assert decide(PermissionProfile.BALANCED, list_act) is PolicyDecision.AUTO_ALLOW

    reopen_act = normalize_permission_request(
        tool_name="mcp__loom-agent-control__mycelium",
        tool_input={"action": "reopen", "swarm_id": "swarm-123"},
        workspace_root=ws,
    )
    assert (reopen_act.effect, reopen_act.boundary) == (ActionEffect.EXECUTE, ActionBoundary.WORKSPACE)
    assert reopen_act.destructive is False

    del_act = normalize_permission_request(
        tool_name="mcp__loom-agent-control__swarm",
        tool_input={"action": "delete", "swarm_id": "swarm-123"},
        workspace_root=ws,
    )
    assert (del_act.effect, del_act.boundary) == (ActionEffect.EXECUTE, ActionBoundary.WORKSPACE)
    assert del_act.destructive is True
    assert "archived Mycelium swarm" in del_act.destructive_reason
    assert decide(PermissionProfile.TRUST_REVIEW, del_act) is PolicyDecision.ASK_WITH_WARNING
    assert decide(PermissionProfile.BALANCED, del_act) is PolicyDecision.ASK

    calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(mcp_loom_agents, "_config", lambda: (3000, "7", ws, "gen:1", None))
    monkeypatch.setattr(
        mcp_loom_agents,
        "_post",
        lambda port, path, body, timeout=45.0: (calls.append((path, body)) or {"ok": True}),
    )

    mcp_loom_agents.mycelium(action="list", status="archived", limit=15)
    mcp_loom_agents.swarm(action="reopen", swarm_id="swarm-abc")
    mcp_loom_agents.read_board(since=2, channel="*", status=True, swarm_id="swarm-abc")
    mcp_loom_agents.post_message(text="hello", channel="main", swarm_id="swarm-abc")

    assert calls[0][0] == "/api/swarms/action"
    assert calls[0][1]["action"] == "list"
    assert calls[0][1]["status"] == "archived"
    assert calls[0][1]["limit"] == 15
    assert calls[1][1]["action"] == "reopen"
    assert calls[1][1]["swarm_id"] == "swarm-abc"
    assert calls[2] == (
        "/api/swarms/read",
        {
            "since": 2,
            "limit": 200,
            "channel": "*",
            "status": True,
            "swarm_id": "swarm-abc",
            "conv_id": 7,
            "project_dir": ws,
            "run_id": "gen:1",
        },
    )
    assert calls[3][0] == "/api/swarms/post"
    assert calls[3][1]["swarm_id"] == "swarm-abc"


@pytest.mark.asyncio
async def test_archived_swarm_browser_ui(activity_browser):
    import server

    page, conv, _user, assistant, _runs = activity_browser
    await page.set_viewport_size({"width": 1600, "height": 950})
    await open_conversation(page, conv, assistant)

    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:3000") as client:
        r_title = await client.post(
            "/api/swarms/action",
            json={"action": "title", "title": "Archive UI Swarm", "conv_id": conv["id"]},
        )
        assert r_title.status_code == 200
        swarm_id = r_title.json()["swarm_id"]
        r_post = await client.post(
            "/api/swarms/post",
            json={
                "conv_id": conv["id"],
                "sender": "coordinator",
                "channel": "main",
                "text": "Archived milestone #1.",
            },
        )
        assert r_post.status_code == 200

    await page.evaluate("switchView('chat')")
    await page.locator("#workspace-mycelial").click()
    await page.locator("#workspace-mycelial-pane").wait_for(state="visible")
    await page.wait_for_function("document.getElementById('mycelial-swarm-title')?.textContent === 'Archive UI Swarm'")

    # Archive via header button
    assert await page.locator("#mycelial-clear-swarm").inner_text() == "Archive"
    await page.locator("#mycelial-clear-swarm").click()
    await page.locator(f'.mycelial-archived-item[data-swarm-id="{swarm_id}"]').wait_for(state="visible")

    # Inspect archived swarm -> read-only banner + read-only Board tab
    await page.locator(f'[data-swarm-inspect="{swarm_id}"]').click()
    await page.wait_for_function("document.getElementById('mycelial-swarm-status')?.textContent === 'archived'")
    await page.locator("#mycelial-archived-actions").wait_for(state="visible")
    await page.locator('.mycelial-tab-btn[data-tab="board"]').click()
    await page.locator(".mycelial-board-readonly").wait_for(state="visible")
    assert await page.locator("#mycelial-board-form").count() == 0
    assert "Archived milestone #1." in await page.locator("#mycelial-board-feed").inner_text()

    # Fork a fresh swarm from the archived swarm
    await page.locator("#mycelial-fork-swarm").click()
    await page.wait_for_function("document.getElementById('mycelial-swarm-status')?.textContent === 'active'")
    await page.locator("#mycelial-board-form").wait_for(state="visible")
    assert swarm_id in await page.locator("#mycelial-board-feed").inner_text()

    # Switch back to the archived swarm via dropdown and reopen it
    await page.locator("#mycelial-swarm-select").select_option(swarm_id)
    await page.wait_for_function("document.getElementById('mycelial-swarm-status')?.textContent === 'archived'")
    await page.locator("#mycelial-reopen-swarm").click()
    await page.wait_for_function("document.getElementById('mycelial-swarm-status')?.textContent === 'active'")
    await page.locator("#mycelial-board-form").wait_for(state="visible")

    # Archive again; the forked active swarm becomes workspace default, so pick the archived swarm and delete via banner
    await page.locator("#mycelial-clear-swarm").click()
    await page.wait_for_function(
        f"window._mycelialData?.swarm_id && window._mycelialData.swarm_id !== '{swarm_id}'"
    )
    await page.locator("#mycelial-swarm-select").select_option(swarm_id)
    await page.locator("#mycelial-delete-swarm").wait_for(state="visible")
    async def _accept_dialog(dialog):
        await dialog.accept()

    page.once("dialog", _accept_dialog)
    await page.locator("#mycelial-delete-swarm").click()
    await page.wait_for_function(
        f"!document.querySelector('#mycelial-swarm-select option[value=\"{swarm_id}\"]')"
    )
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:3000") as client:
        r_after = await client.get("/api/swarms", params={"conv_id": conv["id"]})
        assert r_after.status_code == 200
        assert all(s["swarm_id"] != swarm_id for s in r_after.json()["swarms"])
