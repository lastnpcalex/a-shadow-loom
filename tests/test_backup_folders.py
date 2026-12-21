"""Backup folder selection: discovery, narrow defaults, nesting, opt-in for new folders."""
import asyncio
import os

import httpx
import pytest

from exo.backup import backrest, folders
from exo.web import admin_backups

GIB = 1024 ** 3


def _item(path, *, messages=0, root=False):
    return {"path": str(path), "sources": ["main"], "conversations": 1, "messages": messages,
            "updated_at": 0.0, "instance_root": root}


def _size(gib, complete=True):
    return {"bytes": int(gib * GIB), "files": 10, "complete": complete, "measured_at": 0}


def test_merge_combines_instances_and_flags_workspace_roots(tmp_path):
    a = str(tmp_path / "a")
    merged = folders.merge_catalogs({
        "main": {"rows": [{"project_dir": a, "conversation_count": 2, "message_count": 30, "updated_at": 5}],
                 "workspace_root": None},
        "work": {"rows": [{"project_dir": a + os.sep, "conversation_count": 1, "message_count": 15, "updated_at": 9}],
                 "workspace_root": str(tmp_path / "work")},
    })
    shared = merged[folders.norm(a)]
    assert shared["sources"] == ["main", "work"]
    assert (shared["conversations"], shared["messages"], shared["updated_at"]) == (3, 45, 9)
    assert merged[folders.norm(tmp_path / "work")]["instance_root"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows drive semantics")
def test_corrupt_paths_are_invalid():
    assert not folders.valid(r":\OneDrive - District\SP26")
    assert not folders.valid("relative\\x")
    assert folders.valid(r"G:\Work Agents")


def test_onedrive_detection_uses_environment_and_folder_names(tmp_path):
    od = tmp_path / "OneDriveRoot"
    env = {"OneDrive": str(od)}
    assert folders.on_onedrive(str(od / "Documents" / "x"), env)
    assert folders.on_onedrive(str(tmp_path / "OneDrive - Some District" / "FA26"), {})
    assert not folders.on_onedrive(str(tmp_path / "Work Agents"), env)


def test_defaults_choose_only_highly_agentic_non_onedrive_folders(tmp_path):
    work, busy, chat, synced = (tmp_path / n for n in ("work", "busy", "chat", "OneDrive - X"))
    catalog = {folders.norm(p): _item(p, messages=m, root=r) for p, m, r in [
        (work, 0, True), (busy, 900, False), (chat, 120, False), (synced, 5000, False)]}
    sizes = {folders.norm(p): _size(1) for p in (work, busy, chat, synced)}
    result = folders.apply_defaults(catalog, sizes, {}, 20 * GIB, exists=lambda p: True, environ={})
    d, r = result["decisions"], result["reasons"]
    assert d[folders.norm(work)] == "on" and r[folders.norm(work)] == "Loom workspace"
    assert d[folders.norm(busy)] == "on" and r[folders.norm(busy)] == "Highly agentic"
    assert d[folders.norm(chat)] == "off" and "agent activity" in r[folders.norm(chat)]
    assert d[folders.norm(synced)] == "off" and "OneDrive" in r[folders.norm(synced)]


def test_defaults_fill_the_cap_by_priority(tmp_path):
    """Named Loom workspaces first, then most messages, while the total fits."""
    loom, top, mid, low = (tmp_path / n for n in ("loom", "top", "mid", "low"))
    catalog = {folders.norm(loom): _item(loom, root=True),
               folders.norm(top): _item(top, messages=5000),
               folders.norm(mid): _item(mid, messages=2000),
               folders.norm(low): _item(low, messages=600)}
    sizes = {folders.norm(loom): _size(10), folders.norm(top): _size(8),
             folders.norm(mid): _size(5), folders.norm(low): _size(1.5)}
    result = folders.apply_defaults(catalog, sizes, {}, 20 * GIB, exists=lambda p: True, environ={})
    d, r = result["decisions"], result["reasons"]
    assert [d[folders.norm(p)] for p in (loom, top, mid, low)] == ["on", "on", "off", "on"]
    assert r[folders.norm(mid)].startswith("Would exceed the cap (5.0 GiB; 18.0 GiB already chosen)")


def test_a_busy_child_does_not_double_count_its_parent(tmp_path):
    parent, child = tmp_path / "code", tmp_path / "code" / "nrol"
    catalog = {folders.norm(parent): _item(parent, messages=1000),
               folders.norm(child): _item(child, messages=2600)}
    sizes = {folders.norm(parent): _size(12), folders.norm(child): _size(9)}
    result = folders.apply_defaults(catalog, sizes, {}, 20 * GIB, exists=lambda p: True, environ={})
    assert result["decisions"] == {folders.norm(parent): "on", folders.norm(child): "on"}
    assert result["reasons"][folders.norm(child)] == "Covered by parent"


def test_unmeasurable_and_missing_folders_default_off(tmp_path):
    huge, gone = tmp_path / "huge", tmp_path / "gone"
    catalog = {folders.norm(huge): _item(huge, messages=999), folders.norm(gone): _item(gone, messages=999)}
    result = folders.apply_defaults(catalog, {folders.norm(huge): _size(1, complete=False)}, {},
                                    20 * GIB, exists=lambda p: p == str(huge), environ={})
    assert result["decisions"] == {folders.norm(huge): "off", folders.norm(gone): "off"}


def test_nested_folders_are_covered_and_unchecking_excludes_them(tmp_path):
    parent, child, grandchild = tmp_path / "p", tmp_path / "p" / "c", tmp_path / "p" / "c" / "g"
    catalog = {folders.norm(x): _item(x, messages=0, root=(x == parent)) for x in (parent, child, grandchild)}
    sizes = {folders.norm(parent): _size(1)}
    decisions = folders.apply_defaults(catalog, sizes, {}, 20 * GIB, exists=lambda p: True,
                                       environ={})["decisions"]
    assert set(decisions.values()) == {"on"}, "children follow an on parent despite low activity"
    roots, excludes = folders.plans(catalog, decisions, exists=lambda p: True)
    assert roots == [str(parent)] and excludes == {}
    decisions[folders.norm(child)] = "off"
    roots, excludes = folders.plans(catalog, decisions, exists=lambda p: True)
    assert roots == [str(parent)] and excludes == {str(parent): [str(child)]}
    rows = {row["path"]: row for row in folders.describe(catalog, decisions, {}, {},
                                                         exists=lambda p: True, environ={})}
    assert rows[str(parent)]["state"] == "backed_up"
    assert rows[str(child)]["state"] == "excluded" and rows[str(child)]["parent"] == str(parent)
    assert rows[str(grandchild)]["state"] == "covered"


def test_rows_list_children_directly_under_their_parent(tmp_path):
    parent, sibling, child = tmp_path / "code", tmp_path / "code-at-home", tmp_path / "code" / "ams"
    catalog = {folders.norm(p): _item(p) for p in (sibling, child, parent)}
    rows = folders.describe(catalog, {}, {}, {}, exists=lambda p: True, environ={})
    assert [r["path"] for r in rows] == [str(parent), str(child), str(sibling)]


def test_folders_seen_after_defaults_stay_new(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    catalog = {folders.norm(a): _item(a, root=True)}
    decisions = {folders.norm(a): "on"}
    catalog[folders.norm(b)] = _item(b, messages=999)
    assert folders.new_folders(catalog, decisions) == [str(b)]
    row = next(r for r in folders.describe(catalog, decisions, {}, {}, exists=lambda p: True, environ={})
               if r["path"] == str(b))
    assert row["state"] == "new" and row["decision"] is None


def test_measure_skips_default_excludes_and_is_bounded(tmp_path):
    tmp_path = tmp_path / "ws"  # the fixture database also lives in tmp_path
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_bytes(b"x" * 100)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "big.js").write_bytes(b"y" * 10_000)
    (tmp_path / ".tmp-run").mkdir()
    (tmp_path / ".tmp-run" / "junk").write_bytes(b"z" * 10_000)
    assert folders.measure(str(tmp_path)) == {"bytes": 100, "files": 1, "complete": True}
    for i in range(5):
        (tmp_path / "src" / f"f{i}").write_bytes(b"1")
    assert folders.measure(str(tmp_path), max_files=3)["complete"] is False


def test_build_config_appends_unchecked_subfolders_to_the_parent_plan(tmp_path):
    parent, child = tmp_path / "p", tmp_path / "p" / "c"
    config = backrest.build_config(instance="loom", repository=tmp_path / "repo", password="x",
                                   workspaces=[parent], login_hash="aA==",
                                   plan_excludes={str(parent): [str(child)]})
    plan, = config["plans"]
    assert plan["excludes"][-1] == str(child.resolve())
    assert "node_modules" in plan["excludes"]


async def test_service_discovers_instances_applies_defaults_and_flags_new(tmp_path):
    work = tmp_path / "work"
    chat = tmp_path / "chat"
    later = tmp_path / "later"
    for folder in (work, chat, later):
        folder.mkdir()
    (work / "a.txt").write_text("hello")
    catalogs = {
        3000: [{"project_dir": str(chat), "conversation_count": 1, "message_count": 2, "updated_at": 1}],
        3010: [],
    }

    async def get_instance(port, path, **kwargs):
        if path == "/api/search-space/workspaces":
            return httpx.Response(200, json=catalogs[port])
        return httpx.Response(200, json=[])

    clock = {"now": 1_000_000.0}
    service = admin_backups.BackupService(
        list_instances=lambda: {"main": {"port": 3000}, "work": {"port": 3010, "workspace_root": str(work)}},
        get_instance=get_instance, root=tmp_path / "backrest", key="windows-x86_64",
        fetch=lambda url: pytest.fail("no downloads"), clock=lambda: clock["now"], environ={})
    await service.refresh_catalog(force=True)
    await service._measure_task
    state = service.load_state()
    assert state["defaults_applied"] is True
    assert state["workspaces"] == [str(work)], "only the agentic instance workspace is on"
    assert state["decisions"][folders.norm(chat)] == "off"
    assert service.summary()["new_count"] == 0

    catalogs[3000].append({"project_dir": str(later), "conversation_count": 1,
                           "message_count": 500, "updated_at": 2})
    clock["now"] += 3600
    await service.refresh_catalog()
    if service._measure_task:
        await service._measure_task
    state = service.load_state()
    assert folders.norm(later) not in state["decisions"], "new folders wait for the owner"
    assert state["workspaces"] == [str(work)]
    assert service.summary()["new_count"] == 1

    updated = service.validate_settings({"decisions": {str(later): "on"}}, state)
    assert updated["workspaces"] == sorted([str(work), str(later)], key=folders.norm)
    with pytest.raises(ValueError, match="Unknown folder"):
        service.validate_settings({"decisions": {str(tmp_path / "nope"): "on"}}, state)
    with pytest.raises(ValueError, match="on or off"):
        service.validate_settings({"decisions": {str(later): "maybe"}}, state)


async def test_a_protected_folder_survives_its_conversations_disappearing(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    rows = [{"project_dir": str(work), "conversation_count": 1, "message_count": 999, "updated_at": 1}]

    async def get_instance(port, path, **kwargs):
        return httpx.Response(200, json=rows if path.endswith("workspaces") else [])

    clock = {"now": 1_000_000.0}
    service = admin_backups.BackupService(
        list_instances=lambda: {"main": {"port": 3000}}, get_instance=get_instance,
        root=tmp_path / "backrest", key="windows-x86_64", fetch=lambda url: b"",
        clock=lambda: clock["now"], environ={})
    await service.refresh_catalog(force=True)
    await service._measure_task
    assert service.load_state()["workspaces"] == [str(work)]
    rows.clear()
    await service.refresh_catalog(force=True)
    assert service.load_state()["workspaces"] == [str(work)]
