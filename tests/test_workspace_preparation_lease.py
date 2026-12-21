"""Real recovery finalization retains the production generation lane."""
import asyncio
import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock

import pytest

from exo.core import database as db
from exo.workspace import turn_preparation
import server


@pytest.mark.parametrize("cancellation", ["none", "finalize", "provider_then_finalize", "all_owned_tasks"])
async def test_completed_answer_keeps_lease_until_recovery_report_finishes(monkeypatch, tmp_path, cancellation):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    document = workspace / "feature.txt"
    document.write_text("before", encoding="utf-8")
    monkeypatch.setenv("LOOM_WORKSPACE_RECOVERY_DIR", str(tmp_path / "recovery"))
    conv = await db.create_conversation("Finalization lane", mode="claude", project_dir=str(workspace))
    user = await db.add_message(conv["id"], "user", "controlled edit")
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_finalize = turn_preparation.finalize_workspace_snapshot
    reports, calls = [], []
    provider_entered = asyncio.Event()

    def finalize(snapshot):
        entered.set()
        try:
            assert release.wait(10), "Test did not release its finalization worker"
            return real_finalize(snapshot)
        finally:
            finished.set()

    async def provider(websocket, conv_id, payload):
        calls.append(payload["_gen_id"])
        draft = await server._create_generation_draft(conv_id, await db.get_conversation(conv_id), user["id"])
        document.write_text("after", encoding="utf-8")
        await db.update_message_content(draft["id"], content="completed answer", turn_lifecycle_state="completed")
        provider_entered.set()
        if cancellation == "provider_then_finalize":
            await asyncio.Event().wait()

    async def send(conv_id, event):
        if event.get("type") == "workspace_change_report":
            assert await db.get_live_generation_lease(conv_id), "Release must follow report delivery"
            reports.append(event)

    monkeypatch.setattr(server.config, "turn_start_snapshot", True)  # opt-in path
    monkeypatch.setattr(turn_preparation, "finalize_workspace_snapshot", finalize)
    monkeypatch.setattr(server, "_handle_generation", provider)
    monkeypatch.setattr(server, "_ws_send", send)
    previous_background = set(server._application_tasks.tasks)
    previous_tasks = asyncio.all_tasks()
    key, task = await server._launch_generation_task(None, conv["id"], {"parent_id": user["id"]})
    try:
        await asyncio.wait_for(provider_entered.wait(), timeout=10)
        if cancellation == "provider_then_finalize":
            task.cancel("provider stop")
        assert await asyncio.to_thread(entered.wait, 10)
        if cancellation != "none":
            for index in range(3):
                targets = asyncio.all_tasks() - previous_tasks if cancellation == "all_owned_tasks" else {task}
                for target in targets:
                    target.cancel(f"finalization stop {index}")
                await asyncio.wait({task}, timeout=0.05)
        assert await db.get_live_generation_lease(conv["id"]), "Filesystem work still owns the generation lane"
        assert not task.done()
        assert not finished.is_set(), "Cancellation must not be mistaken for filesystem worker exit"
        assert (await db.get_message(task._draft_msg_id))["content"] == "completed answer"
        assert await db.get_live_generation_lease(conv["id"])
        with pytest.raises(server.GenerationLaneOccupied):
            await server._launch_generation_task(None, conv["id"], {"parent_id": user["id"]})
        assert calls == [key[2]], "A completed answer must not admit a second provider during finalization"
    finally:
        release.set()
        outcomes = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)
        assert await asyncio.to_thread(finished.wait, 10)
        await asyncio.sleep(0)
        owned = server._application_tasks.tasks - previous_background
        if owned:
            await asyncio.wait_for(asyncio.gather(*owned), timeout=5)

    assert not await db.get_live_generation_lease(conv["id"])
    if cancellation == "none":
        assert outcomes == [None]
        assert len(reports) == 1
        report = reports[0]
    else:
        assert isinstance(outcomes[0], asyncio.CancelledError)
        # A stopped caller need not deliver a live event, but recovery evidence
        # must have finished on disk before the generation lane is released.
        report_path, = (tmp_path / "recovery").rglob("change-report.json")
        report = json.loads(report_path.read_text(encoding="utf-8"))
    change = next(item for item in report["changed_files"] if item["path"] == "feature.txt")
    assert Path(change["recovery_blob"]).read_text(encoding="utf-8") == "before"
    assert Path(change["after_recovery_blob"]).read_text(encoding="utf-8") == "after"


@pytest.mark.parametrize("mode,recovery_enabled", [("claude", True), ("codex", True), ("weave", False)])
async def test_root_mode_gate_reaches_real_capture_only_for_agent_workspaces(monkeypatch, tmp_path, mode, recovery_enabled):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    path = workspace / "feature.txt"
    path.write_bytes(b"before")
    recovery = tmp_path / "recovery"
    monkeypatch.setenv("LOOM_WORKSPACE_RECOVERY_DIR", str(recovery))
    conv = await db.create_conversation("Mode boundary", mode=mode, project_dir=str(workspace))
    calls = []

    async def provider(websocket, conv_id, payload):
        manifests = list(recovery.rglob("manifest.json"))
        assert bool(manifests) is recovery_enabled
        assert not (workspace / "canvas").exists(), "Disabled Canvas must stay disabled"
        calls.append(conv_id)
        path.write_bytes(b"after")

    # With the opt-in snapshot enabled, only agent modes may reach capture.
    monkeypatch.setattr(server.config, "turn_start_snapshot", True)
    monkeypatch.setattr(server, "_handle_generation", provider)
    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    await server._handle_generation_with_workspace_safety(None, conv["id"], {"_gen_id": 77})
    assert calls == [conv["id"]]
    reports = list(recovery.rglob("change-report.json"))
    assert bool(reports) is recovery_enabled


async def test_missing_conversation_does_not_bootstrap_workspace_or_canvas(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOM_WORKSPACE_RECOVERY_DIR", str(tmp_path / "recovery"))
    assert await db.get_conversation(987654) is None
    provider = AsyncMock()
    monkeypatch.setattr(server, "_handle_generation", provider)
    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    await server._handle_generation_with_workspace_safety(None, 987654, {})
    provider.assert_awaited_once_with(None, 987654, {})
    assert not (tmp_path / "recovery").exists()
