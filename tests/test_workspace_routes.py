"""Workspace browsing and preview routes read only, stay inside the project, and cache nothing."""

import pytest

from exo.core import database as db


@pytest.fixture
async def workspace(tmp_path):
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "main.py").write_text("print(1)", encoding="utf-8")
    (root / ".hidden").mkdir()
    (root / "task.md").write_text("# task", encoding="utf-8")
    (root / ".claude" / "plans").mkdir(parents=True)
    (root / ".claude" / "plans" / "plan.md").write_text("# plan", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    conv = await db.create_conversation("Workspace routes fixture", mode="claude", project_dir=str(root))
    return conv["id"], root


async def test_browse_dirs_lists_visible_directories_only(client, workspace):
    conv_id, root = workspace
    response = await client.get("/api/browse-dirs", params={"path": str(root)})
    assert response.status_code == 200
    body = response.json()
    assert body["current"].endswith("ws")
    names = [entry["name"] for entry in body["dirs"]]
    assert "src" in names
    assert ".hidden" not in names
    assert body["parent"] == str(root.parent)


async def test_browse_dirs_refuses_a_file_path(client, workspace):
    conv_id, root = workspace
    response = await client.get("/api/browse-dirs", params={"path": str(root / "task.md")})
    assert response.status_code == 400
    assert response.json()["detail"] == "Not a directory"


async def test_artifacts_list_plan_and_task_files_sorted(client, workspace):
    conv_id, root = workspace
    response = await client.get(f"/api/conversations/{conv_id}/artifacts")
    assert response.status_code == 200
    paths = [item["path"] for item in response.json()["artifacts"]]
    assert paths == [".claude/plans/plan.md", "task.md"]


async def test_workspace_files_are_no_store_and_hide_private_entries(client, workspace):
    conv_id, root = workspace
    response = await client.get(f"/api/conversations/{conv_id}/workspace-files")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    entries = {entry["name"]: entry for entry in body["entries"]}
    assert entries["src"]["directory"] is True
    assert entries["task.md"]["directory"] is False
    # .env and key material stay private; .claude remains browsable for plan previews.
    assert ".env" not in entries
    assert entries[".claude"]["directory"] is True
    assert body["complete"] is True


async def test_workspace_files_refuse_traversal(client, workspace):
    conv_id, root = workspace
    response = await client.get(f"/api/conversations/{conv_id}/workspace-files", params={"path": "../"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Workspace directory unavailable"


async def test_workspace_git_reports_absent_repository(client, workspace):
    conv_id, root = workspace
    response = await client.get(f"/api/conversations/{conv_id}/workspace-git")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["repository"] is False


@pytest.mark.parametrize("route", ["file", "artifacts", "workspace-files", "workspace-git"])
async def test_unknown_conversation_is_not_found(client, route):
    response = await client.get(f"/api/conversations/999999/{route}")
    assert response.status_code == 404
