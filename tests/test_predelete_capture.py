"""Pre-delete captures for destructive shell commands."""

import json
import subprocess
from pathlib import Path

import pytest

from exo.workspace import predelete_capture as pc
from exo.workspace.workspace_integrity import prepare_integrity_check, revalidate_integrity


def _workspace(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    sub = workspace / "sub"
    (sub / ".git").mkdir(parents=True)
    (sub / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (sub / "app.py").write_text("print('one')\n", encoding="utf-8")
    (sub / "ignored.log").write_text("ignored but precious\n", encoding="utf-8")
    keep = workspace / "keep.txt"
    keep.write_text("keep\n", encoding="utf-8")
    return workspace, (tmp_path / "recovery").resolve()


def _manifests(recovery, conversation_id):
    folder = recovery / "captures" / f"conversation-{conversation_id}"
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def test_tree_delete_captures_git_and_ignored_files(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    capture = pc.capture_predelete("rmdir /s /q sub", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=3)
    assert capture.reasons == []
    files = [e for e in capture.entries if e["kind"] == "predelete"]
    trees = [e for e in capture.entries if e["kind"] == "predelete_tree"]
    assert {Path(e["path"]).name for e in files} == {"HEAD", "app.py", "ignored.log"}
    assert len(trees) == 1 and trees[0]["file_count"] == 3
    for entry in files:
        blob = Path(entry["recovery_blob"])
        assert blob.is_file()
        assert blob.read_bytes() == Path(entry["path"]).read_bytes()
    manifest = json.loads(Path(capture.manifest_path).read_text(encoding="utf-8"))
    assert manifest["coverage"] == "complete"
    assert _manifests(recovery, 3)


def test_pattern_delete_captures_only_matching_files(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    (workspace / "a.tmp").write_text("a", encoding="utf-8")
    (workspace / "b.tmp").write_text("b", encoding="utf-8")
    capture = pc.capture_predelete("del *.tmp", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=4)
    captured = {e["path"] for e in capture.entries}
    assert captured == {str(workspace / "a.tmp"), str(workspace / "b.tmp")}
    assert capture.reasons == []


def test_unbounded_command_reports_not_backed_up(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    capture = pc.capture_predelete("find . -name '*.tmp' -delete", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=5)
    assert any(reason.startswith("NOT BACKED UP") and "find-driven deletion" in reason for reason in capture.reasons)


def test_target_outside_workspace_is_not_captured(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    outside = (tmp_path / "elsewhere").resolve()
    outside.mkdir()
    (outside / "private.txt").write_text("not ours to copy", encoding="utf-8")
    capture = pc.capture_predelete(f'rmdir /s /q "{outside}"', str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=6)
    assert capture.entries == []
    assert any("outside the workspace" in reason for reason in capture.reasons)


def test_oversized_file_is_reported_not_copied(tmp_path, monkeypatch):
    workspace, recovery = _workspace(tmp_path)
    monkeypatch.setattr(pc, "MAX_RECOVERY_FILE_BYTES", 4)
    capture = pc.capture_predelete("del keep.txt", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=7)
    assert capture.entries == []
    assert any("per-file recovery limit" in reason for reason in capture.reasons)


def test_budget_exhaustion_is_partial_coverage(tmp_path, monkeypatch):
    workspace, recovery = _workspace(tmp_path)
    monkeypatch.setattr(pc, "PREDELETE_MAX_FILES", 1)
    capture = pc.capture_predelete("rmdir /s /q sub", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=8)
    assert any("pre-delete budget" in reason for reason in capture.reasons)
    assert json.loads(open(capture.manifest_path, encoding="utf-8").read())["coverage"] == "partial"


def test_over_budget_tree_is_refused_before_any_copy(tmp_path, monkeypatch):
    workspace, recovery = _workspace(tmp_path)
    monkeypatch.setattr(pc, "PREDELETE_MAX_FILES", 1)
    capture = pc.capture_predelete("rmdir /s /q sub", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=13)
    assert capture.entries == []
    assert any("pre-delete budget" in reason for reason in capture.reasons)
    assert not (recovery / "blobs").exists()


def test_git_restore_captures_only_named_path(tmp_path):
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    recovery = (tmp_path / "recovery").resolve()
    git = ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    try:
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (repo / "a.txt").write_text("a1", encoding="utf-8")
        (repo / "b.txt").write_text("b1", encoding="utf-8")
        subprocess.run(git + ["add", "a.txt", "b.txt"], check=True, capture_output=True)
        subprocess.run(git + ["commit", "-q", "-m", "init"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")
    (repo / "a.txt").write_text("a2", encoding="utf-8")
    (repo / "b.txt").write_text("b2", encoding="utf-8")
    capture = pc.capture_predelete("git restore -- a.txt", str(repo), workspace=repo,
                                   recovery=recovery, conversation_id=14)
    assert {Path(e["path"]).name for e in capture.entries} == {"a.txt"}
    assert capture.reasons == []


def test_benign_command_produces_nothing(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    capture = pc.capture_predelete("ls -la", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=9)
    assert capture.entries == [] and capture.reasons == [] and capture.manifest_path == ""


def test_link_target_is_not_followed(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    outside = (tmp_path / "elsewhere").resolve()
    outside.mkdir()
    (outside / "private.txt").write_text("private", encoding="utf-8")
    link = workspace / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        # Directory junctions need no privilege on Windows.
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
        if made.returncode != 0:
            pytest.skip("neither symlink nor junction creation is available on this machine")
    capture = pc.capture_predelete("rmdir /s /q linked", str(workspace), workspace=workspace,
                                   recovery=recovery, conversation_id=10)
    assert all("private" not in e["path"] for e in capture.entries)
    assert any("is a link" in reason for reason in capture.reasons)


def test_git_clean_captures_untracked_files(tmp_path):
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    recovery = (tmp_path / "recovery").resolve()
    git = ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    try:
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (repo / "tracked.txt").write_text("v1", encoding="utf-8")
        subprocess.run(git + ["add", "tracked.txt"], check=True, capture_output=True)
        subprocess.run(git + ["commit", "-q", "-m", "init"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")
    (repo / "scratch.txt").write_text("untracked work", encoding="utf-8")
    capture = pc.capture_predelete("git clean -fd", str(repo), workspace=repo,
                                   recovery=recovery, conversation_id=11)
    assert any(e["path"].endswith("scratch.txt") for e in capture.entries)
    assert capture.reasons == []


def test_git_clean_captures_untracked_nested_repository(tmp_path):
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    recovery = (tmp_path / "recovery").resolve()
    git = ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    try:
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (repo / "tracked.txt").write_text("v1", encoding="utf-8")
        subprocess.run(git + ["add", "tracked.txt"], check=True, capture_output=True)
        subprocess.run(git + ["commit", "-q", "-m", "init"], check=True, capture_output=True)
        nested = repo / "nested"
        nested.mkdir()
        subprocess.run(["git", "init", "-q", str(nested)], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")
    (nested / "inner.txt").write_text("nested work", encoding="utf-8")
    capture = pc.capture_predelete("git clean -fd", str(repo), workspace=repo,
                                   recovery=recovery, conversation_id=12)
    assert any(e["path"].endswith("inner.txt") for e in capture.entries)
    assert capture.reasons == []


def test_prepare_covers_shell_tree_delete_and_revalidates(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    check = prepare_integrity_check("Bash", {"command": "rmdir /s /q sub", "cwd": str(workspace)},
                                    workspace=str(workspace), conversation_id=20, scope="gen:20",
                                    recovery_root=str(recovery))
    assert check.error == ""
    assert check.review_reason == ""
    assert check.manifest_path
    assert revalidate_integrity(check) == ""


def test_revalidate_rejects_changed_backed_up_file(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    check = prepare_integrity_check("Bash", {"command": "rmdir /s /q sub", "cwd": str(workspace)},
                                    workspace=str(workspace), conversation_id=21, scope="gen:21",
                                    recovery_root=str(recovery))
    (workspace / "sub" / "app.py").write_text("print('changed while approval waited')\n", encoding="utf-8")
    assert revalidate_integrity(check) != ""


def test_revalidate_rejects_file_added_to_deleted_tree(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    check = prepare_integrity_check("Bash", {"command": "rmdir /s /q sub", "cwd": str(workspace)},
                                    workspace=str(workspace), conversation_id=22, scope="gen:22",
                                    recovery_root=str(recovery))
    (workspace / "sub" / "new.txt").write_text("written after capture", encoding="utf-8")
    assert revalidate_integrity(check) != ""


def test_unbounded_shell_command_asks_with_warning_instead_of_erroring(tmp_path):
    workspace, recovery = _workspace(tmp_path)
    check = prepare_integrity_check("Bash", {"command": "find . -name '*.tmp' -delete", "cwd": str(workspace)},
                                    workspace=str(workspace), conversation_id=23, scope="gen:23",
                                    recovery_root=str(recovery))
    assert check.error == ""
    assert check.review_reason.startswith("NOT BACKED UP")


def test_recovery_inside_workspace_still_fails_closed(tmp_path):
    workspace, _ = _workspace(tmp_path)
    check = prepare_integrity_check("Bash", {"command": "rmdir /s /q sub", "cwd": str(workspace)},
                                    workspace=str(workspace), conversation_id=24, scope="gen:24",
                                    recovery_root=str(workspace / "recovery"))
    assert "outside the workspace" in check.error
