"""Unit, ASGI/HTTP integration, and Playwright browser tests for the File Push Airlock."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import time

import pytest

from exo.core import database as db
from exo.permissions import acp_permissions, cc_hook
from exo.permissions import bridge as permission_bridge
from exo.runtime import agent_access
from exo.web import loom_instances
from exo.workspace import file_push
from search_space.scopes import issue_scope
import server


playwright = pytest.importorskip("playwright.async_api")

# Same-origin browser transport hint for the in-process ASGI client
# (base_url http://test) under LOOM_AUTH=off; see loom_auth.browser_request.
BROWSER_HEADERS = {"Origin": "http://test"}
XSS_PATH_FRAGMENT = 'x" autofocus onfocus="alert(1)'


@pytest.fixture(autouse=True)
def isolated_push_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_permission_rules", {})
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    monkeypatch.setattr(server, "_active_generations", {})
    monkeypatch.setattr(server, "_generation_snapshots", {})
    monkeypatch.setenv("LOOM_WORKSPACE_RECOVERY_DIR", str(tmp_path / "recovery"))


def _setup_registry(monkeypatch, tmp_path):
    registry = tmp_path / "registry.json"
    monkeypatch.setenv("LOOM_INSTANCE_REGISTRY", str(registry))
    work_root = tmp_path / "work-loom"
    work_data = work_root / "data"
    work_ws = work_data / "workspace"
    other_data = tmp_path / "other-data"
    other_ws = tmp_path / "other-ws"
    for p in (work_ws, other_data, other_ws):
        p.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "version": 1,
                "instances": {
                    "loom-work": {
                        "label": "Work Agents",
                        "port": 3101,
                        "data_root": str(work_data),
                        "workspace_root": str(work_ws),
                        "db": str(work_data / "loom.db"),
                        "enable_braid": False,
                        "enable_weave": False,
                        "theme": "exoloom",
                    },
                    "loom-other": {
                        "label": "Other Loom",
                        "port": 3102,
                        "data_root": str(other_data),
                        "workspace_root": str(other_ws),
                        "db": str(other_data / "loom.db"),
                        "enable_braid": False,
                        "enable_weave": False,
                        "theme": "exoloom",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    return {
        "work_data": work_data,
        "work_ws": work_ws,
        "other_data": other_data,
        "other_ws": other_ws,
    }


async def _wait_pending(task: asyncio.Task, timeout: float = 2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server._pending_hook_permissions:
            request_id = next(iter(server._pending_hook_permissions))
            return request_id, server._pending_hook_permissions[request_id]
        if task.done():
            raise AssertionError(f"Task finished without queuing a permission prompt: {task.result()}")
        await asyncio.sleep(0.01)
    raise AssertionError("Timed out waiting for pending push approval")


async def _start_live_gen(conv_id: int, workspace: str, gen_num: int = 101):
    user_msg = await db.add_message(conv_id, "user", "push please")
    draft = await db.add_message(conv_id, "assistant", "working", parent_id=user_msg["id"])
    run_id = f"gen:{gen_num}"
    key = (conv_id, user_msg["id"], gen_num)
    gate = asyncio.Event()
    task = asyncio.create_task(gate.wait())
    server._active_generations[key] = task
    server._generation_snapshots[key] = {
        "parent_id": user_msg["id"],
        "draft_msg_id": draft["id"],
        "project_dir": workspace,
        "client_instance_id": "push-win-1",
    }
    token = issue_scope(conv_id, workspace, run_id=run_id)
    return run_id, token, draft["id"], key, gate, task


async def _answer_via_ws(conv_id: int, request_id: str, *, allow: bool, always: bool = False,
                          feedback: str = "", grant_dir: str | None = None):
    from starlette.websockets import WebSocketDisconnect

    payload = {
        "action": "permission_response",
        "request_id": request_id,
        "allow": allow,
        "always": always,
        "feedback": feedback,
    }
    if grant_dir is not None:
        payload["grant_dir"] = grant_dir

    class Socket:
        _client_instance_id = "push-win-1"
        sent = False

        async def send_json(self, _data):
            pass

        async def receive_text(self):
            if self.sent:
                raise WebSocketDisconnect()
            self.sent = True
            return json.dumps(payload)

    await server._continue_ws_chat(Socket(), conv_id, "push-win-1")


# ── Unit Tests ──


def test_elevated_workspace_and_file_tool_isolation(monkeypatch, tmp_path):
    reg = _setup_registry(monkeypatch, tmp_path)
    code_root = loom_instances.CODE_ROOT
    main_exohome = code_root / "ExoHome"
    ordinary_main = tmp_path / "ordinary-project"
    ordinary_main.mkdir()

    monkeypatch.delenv("LOOM_INSTANCE_ID", raising=False)
    assert loom_instances.is_elevated_workspace(str(code_root)) is True
    assert loom_instances.is_elevated_workspace(str(main_exohome)) is True
    assert loom_instances.is_elevated_workspace(str(code_root.parent)) is False
    assert loom_instances.is_elevated_workspace(str(ordinary_main)) is False

    # Elevated Main workspaces skip cross-instance hard blocks; ordinary Main does not.
    assert loom_instances.file_tool_error({"file_path": str(reg["work_ws"] / "notes.md")}, str(code_root)) == ""
    assert loom_instances.file_tool_error({"file_path": str(reg["work_data"] / "loom.db")}, str(main_exohome)) == ""
    assert loom_instances.file_tool_error({"file_path": str(reg["work_ws"] / "notes.md")}, str(ordinary_main)) != ""

    # Named Loom is never elevated, even if checked against CODE_ROOT.
    monkeypatch.setenv("LOOM_INSTANCE_ID", "loom-work")
    assert loom_instances.is_elevated_workspace(str(code_root)) is False
    assert loom_instances.is_elevated_workspace(str(reg["work_ws"])) is False
    assert loom_instances.file_tool_error({"file_path": str(reg["other_ws"] / "x.txt")}, str(reg["work_ws"])) != ""


def test_push_destination_policy_three_tiers_and_warnings(monkeypatch, tmp_path):
    reg = _setup_registry(monkeypatch, tmp_path)
    external = tmp_path / "OneDrive" / "Course"
    external.mkdir(parents=True)
    ordinary_main = tmp_path / "ordinary"
    ordinary_main.mkdir()

    # 1. Named Loom: allows external, blocks own data_root, CODE_ROOT, and other instances.
    monkeypatch.setenv("LOOM_INSTANCE_ID", "loom-work")
    assert loom_instances.push_destination_policy_error(external, str(reg["work_ws"])) == ("", "")
    assert loom_instances.push_destination_policy_error(reg["work_data"], str(reg["work_ws"]))[0]
    assert loom_instances.push_destination_policy_error(loom_instances.CODE_ROOT, str(reg["work_ws"]))[0]
    assert loom_instances.push_destination_policy_error(reg["other_ws"], str(reg["work_ws"]))[0]
    assert loom_instances.push_destination_policy_error(reg["other_data"], str(reg["work_ws"]))[0]

    # 2. Ordinary Main Loom: allows external, blocks CODE_ROOT and named instances.
    monkeypatch.delenv("LOOM_INSTANCE_ID", raising=False)
    assert loom_instances.push_destination_policy_error(external, str(ordinary_main)) == ("", "")
    assert loom_instances.push_destination_policy_error(loom_instances.CODE_ROOT, str(ordinary_main))[0]
    assert loom_instances.push_destination_policy_error(reg["work_ws"], str(ordinary_main))[0]
    assert loom_instances.push_destination_policy_error(reg["work_data"], str(ordinary_main))[0]

    # 3. Elevated Main Loom (CODE_ROOT & Main ExoHome): allows named instances with explicit warnings.
    err_ws, warn_ws = loom_instances.push_destination_policy_error(
        reg["work_ws"], str(loom_instances.CODE_ROOT), filenames=["notes.md"]
    )
    assert err_ws == "" and "Targets Loom instance 'Work Agents' workspace." in warn_ws
    err_db, warn_db = loom_instances.push_destination_policy_error(
        reg["work_data"], str(loom_instances.CODE_ROOT / "ExoHome"), filenames=["loom.db"]
    )
    assert err_db == ""
    assert "internal storage" in warn_db
    assert "live SQLite database" in warn_db


def test_grant_covers_scope_options_links_toctou_and_onedrive_retry(monkeypatch, tmp_path):
    drop = tmp_path / "OneDrive" / "PHYS210"
    drop2 = tmp_path / "OneDrive" / "PHYS2100"
    sub = drop / "Week05" / "Slides"
    assert file_push.grant_covers(str(drop), drop)
    assert file_push.grant_covers(str(drop), sub)
    assert file_push.grant_covers(str(drop).upper(), sub)
    assert not file_push.grant_covers(str(drop), drop2)

    ws = tmp_path / "workspace"
    ws.mkdir()
    src = ws / "deck.txt"
    src.write_text("v1", encoding="utf-8")

    # Scope options walk up safely and stop before home/root.
    opts = file_push.compute_grant_scope_options([sub], str(ws))
    assert opts[0] == str(sub.resolve())
    assert str(drop.resolve()) in opts
    assert all(Path(p) != Path(p).parent and Path(p) != Path.home().resolve() for p in opts)

    # Symlink / junction check (skip gracefully if unprivileged OS refuses symlink creation).
    real_ext = tmp_path / "real-ext"
    real_ext.mkdir()
    link_dir = tmp_path / "link-ext"
    try:
        link_dir.symlink_to(real_ext, target_is_directory=True)
    except OSError:
        link_dir = None
    if link_dir is not None:
        with pytest.raises(file_push.PushPolicyError, match="symlink or junction"):
            file_push.plan_push(str(ws), destination_dir=str(link_dir), sources=["deck.txt"])

    # Source TOCTOU check detects file modification after planning.
    plan = file_push.plan_push(str(ws), destination_dir=str(drop), sources=["deck.txt"])
    src.write_text("tampered-after-plan", encoding="utf-8")
    with pytest.raises(file_push.PushValidationError, match="Source file changed"):
        file_push.execute_push(plan, conv_id=1, run_id="gen:1")

    # Overwrite backup + transient OneDrive lock retry on os.replace.
    src.write_text("v2", encoding="utf-8")
    drop.mkdir(parents=True, exist_ok=True)
    existing_dest = drop / "deck.txt"
    existing_dest.write_text("old-content", encoding="utf-8")
    plan2 = file_push.plan_push(str(ws), destination_dir=str(drop), sources=["deck.txt"])

    real_replace = os.replace
    attempts = {"n": 0}

    def flaky_replace(a, b):
        if Path(b) == existing_dest:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise PermissionError("OneDrive sync lock")
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(file_push.time, "sleep", lambda _s: None)
    results = file_push.execute_push(plan2, conv_id=1, run_id="gen:1")
    assert attempts["n"] == 3
    assert results[0]["overwritten"] is True
    assert results[0]["backup_id"]
    assert existing_dest.read_text(encoding="utf-8") == "v2"
    manifest = (
        Path(os.environ["LOOM_WORKSPACE_RECOVERY_DIR"])
        / "push-overwrites"
        / "manifests"
        / f"{results[0]['backup_id']}.json"
    )
    assert manifest.is_file()


def test_push_stages_and_verifies_entire_batch_before_overwriting(monkeypatch, tmp_path):
    ws = tmp_path / "workspace"
    destination = tmp_path / "OneDrive"
    ws.mkdir()
    destination.mkdir()
    sources = ["first.txt", "second.txt"]
    for name in sources:
        (ws / name).write_bytes(b"approved")
        (destination / name).write_bytes(b"original")
    plan = file_push.plan_push(str(ws), destination_dir=str(destination), sources=sources)

    second_source = plan.items[1].source_path
    real_fsync = os.fsync

    def mutate_during_batch_copy(fd):
        real_fsync(fd)
        if list(destination.glob(".loom-push-*.tmp")):
            second_source.write_bytes(b"tampered")

    monkeypatch.setattr(os, "fsync", mutate_during_batch_copy)
    with pytest.raises(file_push.PushValidationError, match="Source file changed while copying"):
        file_push.execute_push(plan, conv_id=1, run_id="gen:1")

    assert second_source.read_bytes() == b"tampered"
    assert [(destination / name).read_bytes() for name in sources] == [b"original", b"original"]
    assert not list(destination.glob(".loom-push-*.tmp"))
    assert not (tmp_path / "recovery" / "push-overwrites").exists()


def test_push_refuses_entire_batch_when_overwrite_exceeds_backup_cap(monkeypatch, tmp_path):
    ws = tmp_path / "workspace"
    destination = tmp_path / "OneDrive"
    ws.mkdir()
    destination.mkdir()
    sources = ["first.txt", "second.txt"]
    for name in sources:
        (ws / name).write_bytes(b"approved")
    small_file = destination / sources[0]
    large_file = destination / sources[1]
    small_file.write_bytes(b"original")
    large_file.write_bytes(b"x" * 17)
    plan = file_push.plan_push(str(ws), destination_dir=str(destination), sources=sources)
    monkeypatch.setattr(file_push, "MAX_PUSH_BACKUP_BYTES", 16)

    with pytest.raises(file_push.PushValidationError, match="existing file exceeds .* recovery backup cap"):
        file_push.execute_push(plan, conv_id=1, run_id="gen:1")

    assert small_file.read_bytes() == b"original"
    assert large_file.read_bytes() == b"x" * 17
    assert not list(destination.glob(".loom-push-*.tmp"))
    assert not (tmp_path / "recovery" / "push-overwrites").exists()


# ── Integration Tests (HTTP + SQLite + Approval Bridge + Child Scope) ──


async def test_full_trust_non_bypass_allow_once_always_deny_and_restart(client, tmp_path):
    ws = tmp_path / "work-ws"
    ws.mkdir()
    other_ws = tmp_path / "other-ws"
    other_ws.mkdir()
    (ws / "a.txt").write_text("alpha", encoding="utf-8")
    (ws / "b.txt").write_text("beta-v1", encoding="utf-8")
    (other_ws / "a.txt").write_text("other", encoding="utf-8")

    onedrive = tmp_path / "OneDrive" / "Course"
    week5 = onedrive / "Week05"
    week6 = onedrive / "Week06"

    conv1 = await db.create_conversation("Work 1", mode="codex", project_dir=str(ws))
    await db.update_conversation_fields(conv1["id"], permission_profile="trust_review")
    run1, tok1, _, key1, gate1, task1 = await _start_live_gen(conv1["id"], str(ws), 201)

    try:
        # 1. Under Full Trust *, unapproved push STILL prompts; Deny is one-off.
        req = asyncio.create_task(
            client.post(
                f"/api/conversations/{conv1['id']}/push-files",
                json={"run_id": run1, "scope_token": tok1, "destination_dir": str(week5), "sources": ["a.txt"]},
            )
        )
        rid, pending = await _wait_pending(req)
        assert pending["approval_method"] == "loom_file_push"
        assert pending["supports_allow_all"] is True
        await _answer_via_ws(conv1["id"], rid, allow=False, feedback="Not Week05 yet")
        resp = (await asyncio.wait_for(req, 2)).json()
        assert resp["status"] == "denied"
        assert resp["feedback"] == "Not Week05 yet"
        assert not (week5 / "a.txt").exists()

        # 2. Same push prompts again (Deny was one-off); Allow once copies without saving grant.
        req2 = asyncio.create_task(
            client.post(
                f"/api/conversations/{conv1['id']}/push-files",
                json={"run_id": run1, "scope_token": tok1, "destination_dir": str(week5), "sources": ["a.txt"]},
            )
        )
        rid2, _ = await _wait_pending(req2)
        await _answer_via_ws(conv1["id"], rid2, allow=True, always=False)
        resp2 = (await asyncio.wait_for(req2, 2)).json()
        assert resp2["status"] == "pushed" and resp2["approved_by"] == "user_once"
        assert (week5 / "a.txt").read_text(encoding="utf-8") == "alpha"
        assert await db.list_workspace_push_grants(str(ws)) == []

        # 3. Allow always choosing parent breadcrumb saves grant for workspace.
        req3 = asyncio.create_task(
            client.post(
                f"/api/conversations/{conv1['id']}/push-files",
                json={"run_id": run1, "scope_token": tok1, "destination_dir": str(week5), "sources": ["b.txt"]},
            )
        )
        rid3, pending3 = await _wait_pending(req3)
        assert str(onedrive.resolve()) in pending3["push_request"]["grant_scope_options"]
        await _answer_via_ws(conv1["id"], rid3, allow=True, always=True, grant_dir=str(onedrive.resolve()))
        resp3 = (await asyncio.wait_for(req3, 2)).json()
        assert resp3["status"] == "pushed"
        assert resp3["approved_by"] == "user_always"
        assert resp3["granted_folder"] == str(onedrive.resolve())

        # 4. Subsequent subfolder push + overwrite auto-allows AND creates recovery backup.
        (ws / "b.txt").write_text("beta-v2", encoding="utf-8")
        resp4 = (
            await client.post(
                f"/api/conversations/{conv1['id']}/push-files",
                json={"run_id": run1, "scope_token": tok1, "destination_dir": str(week5), "sources": ["b.txt"]},
            )
        ).json()
        assert resp4["status"] == "pushed" and resp4["approved_by"] == "workspace_grant"
        assert resp4["files"][0]["overwritten"] is True and resp4["files"][0]["backup_id"]
        assert (week5 / "b.txt").read_text(encoding="utf-8") == "beta-v2"

        resp5 = (
            await client.post(
                f"/api/conversations/{conv1['id']}/push-files",
                json={"run_id": run1, "scope_token": tok1, "destination_dir": str(week6), "sources": ["a.txt"]},
            )
        ).json()
        assert resp5["status"] == "pushed" and resp5["approved_by"] == "workspace_grant"
        assert (week6 / "a.txt").read_text(encoding="utf-8") == "alpha"

        # 5. Persists across DB close/reopen and across a second conversation in the same workspace.
        await db.close_db()
        await db.init_db()
        conv2 = await db.create_conversation("Work 2", mode="claude", project_dir=str(ws))
        run2, tok2, _, key2, gate2, task2 = await _start_live_gen(conv2["id"], str(ws), 202)
        try:
            resp6 = (
                await client.post(
                    f"/api/conversations/{conv2['id']}/push-files",
                    json={"run_id": run2, "scope_token": tok2, "destination_dir": str(week6), "sources": ["b.txt"]},
                )
            ).json()
            assert resp6["status"] == "pushed" and resp6["approved_by"] == "workspace_grant"
        finally:
            gate2.set()
            await task2
            server._active_generations.pop(key2, None)

        # 6. Does NOT apply to a different workspace.
        conv_other = await db.create_conversation("Other", mode="codex", project_dir=str(other_ws))
        run_o, tok_o, _, key_o, gate_o, task_o = await _start_live_gen(conv_other["id"], str(other_ws), 203)
        try:
            req_other = asyncio.create_task(
                client.post(
                    f"/api/conversations/{conv_other['id']}/push-files",
                    json={"run_id": run_o, "scope_token": tok_o, "destination_dir": str(week5), "sources": ["a.txt"]},
                )
            )
            rid_o, _ = await _wait_pending(req_other)
            await _answer_via_ws(conv_other["id"], rid_o, allow=False)
            assert (await asyncio.wait_for(req_other, 2)).json()["status"] == "denied"
        finally:
            gate_o.set()
            await task_o
            server._active_generations.pop(key_o, None)
    finally:
        gate1.set()
        await task1
        server._active_generations.pop(key1, None)


@pytest.mark.parametrize("surface", ("notification", "admin"))
async def test_push_approval_validates_grant_dir_and_preserves_metadata(client, monkeypatch, tmp_path, surface):
    from exo.web import loom_auth

    monkeypatch.setattr(loom_auth, "credential", lambda _scope: "browser")
    monkeypatch.setattr(server, "_require_admin_relay", lambda _req: None)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "report.pdf").write_text("pdf", encoding="utf-8")
    dest = tmp_path / "External" / "Exports"

    conv = await db.create_conversation("Tamper test", mode="codex", project_dir=str(ws))
    run_id, tok, _, key, gate, task = await _start_live_gen(conv["id"], str(ws), 301)

    try:
        req = asyncio.create_task(
            client.post(
                f"/api/conversations/{conv['id']}/push-files",
                json={"run_id": run_id, "scope_token": tok, "destination_dir": str(dest), "sources": ["report.pdf"]},
            )
        )
        rid, pending = await _wait_pending(req)

        # Pending metadata is exposed on notification-permissions and admin supervision.
        notif = await client.get(f"/api/notification-permissions/{rid}")
        assert notif.status_code == 200
        notif_json = notif.json()
        assert notif_json["approval_method"] == "loom_file_push"
        assert notif_json["push_request"]["files"][0]["source_rel"] == "report.pdf"

        sup = await client.get("/api/admin/supervision")
        assert sup.status_code == 200
        sup_perm = next(p for p in sup.json()["permissions"] if p["request_id"] == rid)
        assert sup_perm["approval_method"] == "loom_file_push"
        assert sup_perm["push_request"]["files"][0]["source_rel"] == "report.pdf"

        # Socket replay preserves push_request too.
        replayed = []

        class ReplaySocket:
            _client_instance_id = "push-win-1"
            scope = {}

            async def send_json(self, data):
                replayed.append(data)

        await server._send_pending_permissions_to_socket(ReplaySocket(), conv["id"])
        assert any(msg.get("request_id") == rid and msg.get("push_request") for msg in replayed)

        # Tampered grant_dir outside grant_scope_options is rejected everywhere.
        tampered_dir = str(tmp_path.anchor or (tmp_path.parent))
        if tampered_dir in pending["push_request"]["grant_scope_options"]:
            tampered_dir = str(Path(pending["push_request"]["grant_scope_options"][-1]).parent)
        approval_path = {
            "notification": f"/api/notification-permissions/{rid}",
            "admin": f"/api/admin/permissions/{rid}",
        }[surface]
        approval = {"conv_id": conv["id"], "run_id": run_id, "allow": True, "always": True}
        resolve = server._answer_pending_permission
        forwarded = []

        async def record_resolution(request_id, data, *, channel):
            forwarded.append((channel, data.get("grant_dir")))
            return await resolve(request_id, data, channel=channel)

        monkeypatch.setattr(server, "_answer_pending_permission", record_resolution)
        for invalid_dir in (tampered_dir, 42, None):
            rejected = await client.post(approval_path, json={**approval, "grant_dir": invalid_dir})
            assert rejected.status_code == 422, (invalid_dir, rejected.text)
        assert forwarded == []

        bad_direct = await resolve(
            rid,
            {"conv_id": conv["id"], "run_id": run_id, "allow": True, "always": True, "grant_dir": tampered_dir},
        )
        assert bad_direct is False
        assert await db.list_workspace_push_grants(str(ws)) == []

        grant_dir = pending["push_request"]["grant_scope_options"][-1]
        good_http = await client.post(approval_path, json={**approval, "grant_dir": f" \t{grant_dir} \n"})
        assert good_http.status_code == 200
        assert forwarded == [(surface, grant_dir)]
        assert (await asyncio.wait_for(req, 2)).json()["status"] == "pushed"
        assert [g["destination_dir"] for g in await db.list_workspace_push_grants(str(ws))] == [grant_dir]
    finally:
        gate.set()
        await task
        server._active_generations.pop(key, None)


@pytest.mark.parametrize("outcome", ("winner", "waiter_cancelled", "responder_cancelled", "lifecycle_preexisting"))
async def test_push_grant_resolution_owns_pending_request(client, monkeypatch, tmp_path, outcome):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "deck.txt").write_bytes(b"deck")
    destination = tmp_path / "OneDrive"
    conv = await db.create_conversation("Grant race", mode="codex", project_dir=str(ws))
    conv_id = conv["id"]
    run_id, token, _, key, gate, live_task = await _start_live_gen(conv_id, str(ws))
    real_add = db.add_workspace_push_grant
    grant_saved = asyncio.Event()
    finish_add = asyncio.Event()
    add_calls = []

    async def pause_after_grant_commit(*args, **kwargs):
        add_calls.append(args)
        grant = await real_add(*args, **kwargs)
        grant_saved.set()
        await finish_add.wait()
        return grant

    monkeypatch.setattr(db, "add_workspace_push_grant", pause_after_grant_commit)
    request = asyncio.create_task(client.post(
        f"/api/conversations/{conv_id}/push-files",
        json={"run_id": run_id, "scope_token": token, "destination_dir": str(destination), "sources": ["deck.txt"]},
    ))
    responder = None
    try:
        request_id, pending = await _wait_pending(request)
        existing = []
        if outcome == "lifecycle_preexisting":
            existing = [await real_add(str(ws), str(destination), label="From Settings")]
        responder = asyncio.create_task(server._answer_pending_permission(
            request_id, {"allow": True, "always": True}, channel="admin",
        ))
        await asyncio.wait_for(grant_saved.wait(), 2)
        assert not await server._answer_pending_permission(request_id, {"allow": False}, channel="browser")
        assert pending["response"] is None
        if outcome == "waiter_cancelled":
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert request_id not in server._pending_hook_permissions
        elif outcome == "responder_cancelled":
            responder.cancel()
            with pytest.raises(asyncio.CancelledError):
                await responder
            assert pending["response"] is None
        elif outcome == "lifecycle_preexisting":
            await server._resolve_pending_permissions_for_scope(conv_id, run_id, message="Turn ended")
            assert pending["response"]["decision_source"] == "loom_lifecycle"
        finish_add.set()
        if outcome == "winner":
            assert await responder is True
            assert (await asyncio.wait_for(request, 2)).json()["approved_by"] == "user_always"
            grants = await db.list_workspace_push_grants(str(ws))
            assert [grant["destination_dir"] for grant in grants] == [str(destination.resolve())]
        else:
            if outcome != "responder_cancelled":
                assert await responder is False
            else:
                assert await server._answer_pending_permission(request_id, {"allow": False}, channel="browser")
            assert await db.list_workspace_push_grants(str(ws)) == existing
            assert not (destination / "deck.txt").exists()
        assert len(add_calls) == 1
        assert "resolving" not in pending
    finally:
        finish_add.set()
        if responder is not None:
            await asyncio.gather(responder, return_exceptions=True)
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        gate.set()
        await live_task
        server._active_generations.pop(key, None)


async def test_subagent_read_scope_and_sensitive_child_push(client, tmp_path):
    ws = tmp_path / "ws"
    (ws / "allowed").mkdir(parents=True)
    (ws / "secret").mkdir(parents=True)
    (ws / "allowed" / "ok.txt").write_text("ok", encoding="utf-8")
    (ws / "secret" / "no.txt").write_text("no", encoding="utf-8")
    dest = tmp_path / "Outbox"

    conv = await db.create_conversation("Subagent push", mode="claude", project_dir=str(ws))
    await db.add_workspace_push_grant(str(ws), str(dest), label="Outbox")

    # 1. Non-sensitive child within read scope auto-allows when destination is granted.
    child_ok = await db.create_agent_run(
        "child-ok",
        conv["id"],
        "Allowed child",
        project_dir=str(ws),
        access={"read": ["allowed"], "write": [], "sensitive": False},
    )
    await db.update_agent_run(child_ok["run_id"], status="running")
    run_ok = f"agent:{child_ok['run_id']}"
    tok_ok = issue_scope(conv["id"], str(ws), run_id=run_ok)

    res_ok = await client.post(
        f"/api/conversations/{conv['id']}/push-files",
        json={"run_id": run_ok, "scope_token": tok_ok, "destination_dir": str(dest), "sources": ["allowed/ok.txt"]},
    )
    assert res_ok.status_code == 200
    assert (dest / "ok.txt").read_text(encoding="utf-8") == "ok"

    # 2. Non-sensitive child outside declared read scope is refused (403).
    res_oob = await client.post(
        f"/api/conversations/{conv['id']}/push-files",
        json={"run_id": run_ok, "scope_token": tok_ok, "destination_dir": str(dest), "sources": ["secret/no.txt"]},
    )
    assert res_oob.status_code == 403
    assert "outside child read scope" in res_oob.json()["detail"]

    # 3. Sensitive child is refused (403).
    child_sens = await db.create_agent_run(
        "child-sens",
        conv["id"],
        "Sensitive child",
        project_dir=str(ws),
        access={"read": ["allowed"], "write": [], "sensitive": True},
    )
    await db.update_agent_run(child_sens["run_id"], status="running")
    run_sens = f"agent:{child_sens['run_id']}"
    tok_sens = issue_scope(conv["id"], str(ws), run_id=run_sens)
    res_sens = await client.post(
        f"/api/conversations/{conv['id']}/push-files",
        json={"run_id": run_sens, "scope_token": tok_sens, "destination_dir": str(dest), "sources": ["allowed/ok.txt"]},
    )
    assert res_sens.status_code == 403


async def test_settings_push_grants_api_lifecycle(client, monkeypatch, tmp_path):
    reg = _setup_registry(monkeypatch, tmp_path)
    monkeypatch.setenv("LOOM_INSTANCE_ID", "loom-work")
    dest = tmp_path / "OneDrive" / "Teaching"
    dest.mkdir(parents=True)

    conv = await db.create_conversation("Settings API", mode="codex", project_dir=str(reg["work_ws"]))
    listing = await client.get(f"/api/conversations/{conv['id']}/push-grants", headers=BROWSER_HEADERS)
    assert listing.status_code == 200
    assert listing.json()["elevated"] is False
    assert listing.json()["grants"] == []

    # Policy-blocked destinations (CODE_ROOT / own data_root / other Loom) are refused with 403.
    bad = await client.post(
        f"/api/conversations/{conv['id']}/push-grants",
        json={"destination_dir": str(reg["work_data"]), "label": "Bad"},
        headers=BROWSER_HEADERS,
    )
    assert bad.status_code == 403

    created = await client.post(
        f"/api/conversations/{conv['id']}/push-grants",
        json={"destination_dir": str(dest), "label": "Teaching OneDrive"},
        headers=BROWSER_HEADERS,
    )
    assert created.status_code == 201
    grant_id = created.json()["id"]

    # Revoking restores the prompt requirement.
    revoked = await client.delete(
        f"/api/conversations/{conv['id']}/push-grants/{grant_id}", headers=BROWSER_HEADERS,
    )
    assert revoked.status_code == 200 and revoked.json()["revoked"] is True

    run_id, tok, _, key, gate, task = await _start_live_gen(conv["id"], str(reg["work_ws"]), 401)
    src = reg["work_ws"] / "handout.txt"
    src.write_text("hi", encoding="utf-8")
    try:
        req = asyncio.create_task(
            client.post(
                f"/api/conversations/{conv['id']}/push-files",
                json={"run_id": run_id, "scope_token": tok, "destination_dir": str(dest), "sources": ["handout.txt"]},
            )
        )
        rid, _ = await _wait_pending(req)
        await _answer_via_ws(conv["id"], rid, allow=False)
        assert (await asyncio.wait_for(req, 2)).json()["status"] == "denied"
    finally:
        gate.set()
        await task
        server._active_generations.pop(key, None)


async def test_push_grant_management_requires_browser_or_live_run_capability(client, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    dest = tmp_path / "OneDrive" / "Teaching"
    dest.mkdir(parents=True)
    conv = await db.create_conversation("Grant auth", mode="claude", project_dir=str(ws))
    base = f"/api/conversations/{conv['id']}/push-grants"

    # Headerless local processes (agent shells) cannot list, add or revoke grants.
    assert (await client.get(base)).status_code == 403
    denied_add = await client.post(base, json={"destination_dir": str(dest), "label": "Self"})
    assert denied_add.status_code == 403
    assert "browser session" in denied_add.json()["detail"]
    assert await db.list_workspace_push_grants(str(ws.resolve())) == []

    created = await client.post(base, json={"destination_dir": str(dest)}, headers=BROWSER_HEADERS)
    assert created.status_code == 201
    grant_id = created.json()["id"]
    assert (await client.delete(f"{base}/{grant_id}")).status_code == 403
    assert len(await db.list_workspace_push_grants(str(ws.resolve()))) == 1
    listing = await client.get(base, headers=BROWSER_HEADERS)
    assert listing.status_code == 200
    assert [g["id"] for g in listing.json()["grants"]] == [grant_id]

    # Agent MCP callers list with their exact live run capability.
    child = await db.create_agent_run(
        "grant-reader", conv["id"], "Reader", project_dir=str(ws),
        access={"read": ["."], "write": [], "sensitive": False},
    )
    await db.update_agent_run(child["run_id"], status="running")
    run_id = f"agent:{child['run_id']}"
    token = issue_scope(conv["id"], str(ws), run_id=run_id)
    ok = await client.get(base, params={"run_id": run_id, "scope_token": token})
    assert ok.status_code == 200, ok.text
    assert [g["id"] for g in ok.json()["grants"]] == [grant_id]
    missing = await client.get(base, params={"run_id": run_id})
    assert missing.status_code == 403
    assert "run capability" in missing.json()["detail"]
    invalid = await client.get(base, params={"run_id": run_id, "scope_token": "forged-token"})
    assert invalid.status_code == 403

    sensitive = await db.create_agent_run(
        "grant-sensitive", conv["id"], "Sensitive", project_dir=str(ws),
        access={"read": ["."], "write": [], "sensitive": True},
    )
    await db.update_agent_run(sensitive["run_id"], status="running")
    sensitive_run = f"agent:{sensitive['run_id']}"
    sensitive_token = issue_scope(conv["id"], str(ws), run_id=sensitive_run)
    refused = await client.get(base, params={"run_id": sensitive_run, "scope_token": sensitive_token})
    assert refused.status_code == 403
    assert (await client.delete(f"{base}/{grant_id}", headers=BROWSER_HEADERS)).status_code == 200


@pytest.mark.parametrize("bad", (
    XSS_PATH_FRAGMENT, "x<img src=x>", "x>y", "x|y", "x?y", "x*y", "x\ty", "x\ny", "x\x1by",
))
def test_push_paths_reject_markup_and_control_characters(tmp_path, bad):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "deck.txt").write_text("deck", encoding="utf-8")
    hostile_dir = str(tmp_path / "OneDrive" / bad)
    refusal = r"cannot contain"
    with pytest.raises(file_push.PushValidationError, match=refusal):
        file_push.validate_grant_dir_for_settings(str(ws), hostile_dir)
    with pytest.raises(file_push.PushValidationError, match=refusal):
        file_push.plan_push(str(ws), destination_dir=hostile_dir, sources=["deck.txt"], grants=[])
    with pytest.raises(file_push.PushValidationError, match=refusal):
        file_push.plan_push(
            str(ws), items=[{"source": "deck.txt", "destination": hostile_dir + "\\deck.txt"}], grants=[],
        )
    with pytest.raises(file_push.PushValidationError, match=refusal):
        file_push.plan_push(
            str(ws), destination_dir=str(tmp_path / "Out"), sources=["deck" + bad + ".txt"], grants=[],
        )


# ── Browser Tests (Playwright Chromium) ──


async def test_push_card_and_notification_browser_flow():
    static = Path(__file__).resolve().parents[1] / "static"
    perm_src = (static / "chat" / "permissions.js").read_text(encoding="utf-8")
    notif_src = (static / "chat" / "notifications.js").read_text(encoding="utf-8")
    css_src = (static / "style.css").read_text(encoding="utf-8")

    show_fn = perm_src[perm_src.index("function showPermissionPrompt("):perm_src.index("function _permissionPromptHost(")]
    add_fn = notif_src[notif_src.index("function addPermissionNotification("):notif_src.index("function resolvePermissionNotification(")]
    render_fn = notif_src[notif_src.index("function _renderPermissionNotifItem("):notif_src.index("// Wire up bell")]

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 412, "height": 860})
            await page.set_content('<div id="host"></div><div id="notif"></div>')
            await page.add_style_tag(content=css_src)
            await page.add_script_tag(content="""
                var streamingDiv = null;
                var sent = [];
                var _notifications = [];
                var State = {currentConvId: 1, agentRuns: [], conversations: [], ws: {readyState: 1, send: s => sent.push(JSON.parse(s))}};
                var escapeHtml = s => { const x = document.createElement('span'); x.textContent = String(s); return x.innerHTML; };
                var _sameConvId = (a, b) => String(a) === String(b);
                var _permissionBelongsToVisibleBranch = () => true;
                var _permissionPromptHost = () => document.getElementById('host');
                var scrollToBottom = () => {};
                var resolvePermissionNotification = () => {};
                var resolvePermissionPrompt = () => {};
                var _renderNotifDropdown = () => {};
                var _renderNotifBell = () => {};
                var _scheduleAgentRender = () => {};
                var showToast = () => {};
                function permissionSupportsAllowAll(t) { return t !== 'ExitPlanMode' && t !== 'exit_plan_mode'; }
                function _isSubagentNotification(n) { return !!(n && n.agentRunId); }
                function _subagentRunForNotification() { return null; }
                function _convTitleForNotification() { return ''; }
            """ + show_fn + "\n" + add_fn + "\n" + render_fn)

            await page.evaluate("""() => {
                showPermissionPrompt({
                    request_id: 'push-ui-1',
                    tool_name: 'PushFiles',
                    approval_method: 'loom_file_push',
                    supports_allow_all: true,
                    risk_level: 'destructive',
                    risk_reason: "Targets Loom instance 'Work Agents' workspace.",
                    push_request: {
                        workspace: 'C:\\\\src\\\\loom',
                        files: [
                            {source_rel: 'dist/a.txt', destination: 'C:\\\\OneDrive\\\\Course\\\\Week05\\\\a.txt', bytes: 2048, will_overwrite: true, will_create_dir: false},
                            {source_rel: 'dist/b.txt', destination: 'C:\\\\OneDrive\\\\Course\\\\Week05\\\\b.txt', bytes: 512, will_overwrite: false, will_create_dir: true},
                        ],
                        grant_scope_options: ['C:\\\\OneDrive\\\\Course\\\\Week05', 'C:\\\\OneDrive\\\\Course'],
                        default_grant_dir: 'C:\\\\OneDrive\\\\Course\\\\Week05',
                    }
                });
            }""")
            host_text = await page.locator("#host").inner_text()
            assert "OVERWRITE" in host_text and "NEW" in host_text and "+FOLDER" in host_text
            assert "Targets Loom instance 'Work Agents' workspace." in host_text

            # Click parent breadcrumb pill and Allow always.
            await page.locator('#host .push-scope-pill', has_text='C:\\OneDrive\\Course').nth(1).click()
            assert "C:\\OneDrive\\Course" in await page.locator("#host .push-scope-hint code").inner_text()
            await page.locator("#host").get_by_role("button", name="Allow always", exact=True).click()
            assert await page.evaluate("sent[0]") == {
                "action": "permission_response",
                "request_id": "push-ui-1",
                "allow": True,
                "always": True,
                "feedback": "",
                "grant_dir": "C:\\OneDrive\\Course",
            }

            # Notification bell item with a scope dropdown and an approval note.
            await page.evaluate("""() => {
                addPermissionNotification({
                    request_id: 'push-notif-1',
                    conv_id: 1,
                    tool_name: 'PushFiles',
                    approval_method: 'loom_file_push',
                    supports_allow_all: true,
                    push_request: {
                        files: [{source_rel: 'deck.pptx', destination: 'C:\\\\OneDrive\\\\Course\\\\Week05\\\\deck.pptx', will_overwrite: false}],
                        grant_scope_options: ['C:\\\\OneDrive\\\\Course\\\\Week05', 'C:\\\\OneDrive\\\\Course'],
                        default_grant_dir: 'C:\\\\OneDrive\\\\Course\\\\Week05',
                    }
                });
                document.getElementById('notif').appendChild(_renderPermissionNotifItem(_notifications[0]));
            }""")
            await page.locator("#notif .notif-push-scope").select_option("C:\\OneDrive\\Course")
            await page.evaluate("""() => {
                document.getElementById('notif').replaceChildren(_renderPermissionNotifItem(_notifications[0]));
            }""")
            assert await page.locator("#notif .notif-push-scope").input_value() == "C:\\OneDrive\\Course"
            await page.locator("#notif .permission-feedback-input").fill("Save to course root")
            await page.locator("#notif").get_by_role("button", name="Allow always", exact=True).click()
            assert await page.evaluate("sent[1]") == {
                "action": "permission_response",
                "request_id": "push-notif-1",
                "allow": True,
                "always": True,
                "feedback": "Save to course root",
                "grant_dir": "C:\\OneDrive\\Course",
            }
        finally:
            await browser.close()


@pytest.mark.parametrize("width", (320, 390))
async def test_admin_push_scope_survives_refresh_and_submits_selected_folder(width):
    admin = Path(__file__).resolve().parents[1] / "static" / "admin"
    parent = "C:\\OneDrive\\" + "LongFolderName\\" * 8 + "Course"
    default = parent + "\\Week05"
    instance = {
        "instance": "fixture", "available": True, "generations": [],
        "scheme": "https", "port": 61011,
        "permissions": [{
            "request_id": "push-1", "conv_id": 1, "run_id": "gen:1",
            "title": "File Push", "tool_name": "PushFiles", "approval_method": "loom_file_push",
            "supports_allow_all": True,
            "push_request": {"grant_scope_options": [default, parent], "default_grant_dir": default},
        }],
    }
    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": width, "height": 860})
            await page.route("http://admin.fixture/", lambda route: route.fulfill(body="""
                <section id="view-activity"><div class="card" id="permissions-list"></div></section>
                <div id="generations-list"></div><div id="activity-status"></div>
                <div id="permissions-empty"></div><div id="generations-empty"></div>
                <div id="permissions-count"></div><div id="activity-count"></div>
                <div id="gens-count"></div><div id="activity-summary"></div>
            """, content_type="text/html"))
            await page.goto("http://admin.fixture/")
            await page.add_style_tag(path=admin / "admin.css")
            await page.add_script_tag(path=admin / "admin-supervision.js")
            await page.evaluate("""instance => {
                window.esc = String;
                window.updateLandedSupervision = () => {};
                window.fetch = async (url, options) => {
                    if (options.method === 'POST') {
                        window.approval = JSON.parse(options.body);
                        instance.permissions = [];
                        return Response.json({resolved: true});
                    }
                    return Response.json({instances: [instance]});
                };
                return refreshSupervision();
            }""", instance)
            card = page.locator(".permission-card")
            scope = card.get_by_role("combobox", name="Save folder")
            assert await scope.input_value(timeout=2000) == default
            await scope.select_option(parent)
            await page.evaluate("refreshSupervision()")
            assert await scope.input_value() == parent
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await card.get_by_role("button", name="Allow always", exact=True).click()
            await card.wait_for(state="detached")
            assert await page.evaluate("window.approval") == {
                "conv_id": 1, "run_id": "gen:1", "allow": True, "always": True,
                "feedback": "", "grant_dir": parent,
            }
        finally:
            await browser.close()


@pytest.mark.parametrize("width", [320, 390, 900])
async def test_settings_push_grants_ui_layout_add_and_revoke(width):
    static = Path(__file__).resolve().parents[1] / "static"
    app_src = (static / "app.js").read_text(encoding="utf-8")
    html = (static / "index.html").read_text(encoding="utf-8")
    css_src = (static / "style.css").read_text(encoding="utf-8")

    section = html[html.index('<div class="form-group" id="cfg-push-grants-group">'):
                   html.index('<div class="settings-overrides" id="cfg-overrides-loom">')]
    api = app_src[app_src.index("const API = {"):app_src.index("// ── Application State")]
    helpers = app_src[app_src.index("    function _renderPushGrantRow("):app_src.index("    // Per-render cache")]

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": width, "height": 900})
            await page.set_content('<main style="padding: 16px; max-width: 620px">' + section + "</main>")
            await page.add_style_tag(content=css_src)
            await page.add_script_tag(content="""
                var State = {currentConvId: 7, currentConv: {id: 7, mode: 'codex'}};
                var _settingsLoadSeq = 1;
                var calls = [];
                var showToast = () => {};
                var fetch = async (url, options = {}) => {
                    calls.push({url, method: options.method || 'GET'});
                    if (options.method === 'POST') {
                        return new Response(JSON.stringify({
                            id: 'grant-2', destination_dir: 'C:\\\\OneDrive\\\\Lab', label: 'Lab'
                        }), {status: 201});
                    }
                    if (options.method === 'DELETE') {
                        return new Response(JSON.stringify({revoked: true}), {status: 200});
                    }
                    return new Response(JSON.stringify({
                        elevated: true,
                        grants: [{id: 'grant-1', destination_dir: 'C:\\\\OneDrive\\\\VeryLongFolderName\\\\' + 'Subfolder\\\\'.repeat(6), label: 'Teaching'}]
                    }), {status: 200});
                };
            """ + api + helpers + "\n_loadWorkspacePushGrants(State.currentConv, 1);")
            await page.locator("#cfg-push-grants .push-grant-row").wait_for()
            assert await page.locator("#cfg-push-elevated-badge").is_visible()

            overflow = await page.evaluate("""() => {
                const group = document.getElementById('cfg-push-grants-group');
                const bounds = group.getBoundingClientRect();
                for (const el of group.querySelectorAll('input, button, div, span')) {
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0) continue;
                    if (rect.left < bounds.left - 1 || rect.right > bounds.right + 1) {
                        return el.tagName + ':' + el.id + ':' + el.className;
                    }
                }
                return '';
            }""")
            assert overflow == "", f"Overflow detected at width {width}: {overflow}"

            await page.locator("#cfg-push-grant-path").fill("C:\\OneDrive\\Lab")
            await page.locator("#cfg-push-grant-label").fill("Lab")
            await page.locator("#btn-add-push-grant").click()
            await page.wait_for_function("calls.some(c => c.method === 'POST')")
            await page.locator("#cfg-push-grants .push-grant-row button", has_text="Revoke").first.click()
            await page.wait_for_function("calls.some(c => c.method === 'DELETE')")
        finally:
            await browser.close()


async def test_push_card_renders_quote_bearing_paths_as_inert_text():
    """Hostile grant/file text must never become markup or attributes."""
    static = Path(__file__).resolve().parents[1] / "static"
    perm_src = (static / "chat" / "permissions.js").read_text(encoding="utf-8")
    notif_src = (static / "chat" / "notifications.js").read_text(encoding="utf-8")
    app_src = (static / "app.js").read_text(encoding="utf-8")
    show_fn = perm_src[perm_src.index("function showPermissionPrompt("):perm_src.index("function _permissionPromptHost(")]
    add_fn = notif_src[notif_src.index("function addPermissionNotification("):notif_src.index("function resolvePermissionNotification(")]
    render_fn = notif_src[notif_src.index("function _renderPermissionNotifItem("):notif_src.index("// Wire up bell")]
    # The production escaper (text content only; it does not escape quotes).
    escape_fn = app_src[app_src.index("function escapeHtml(str)"):app_src.index("function scrollToBottom(")]
    hostile_dir = "C:\\OneDrive\\" + XSS_PATH_FRAGMENT.replace("alert(1)", "window.__xssFired=1") + ' x="'
    # Request IDs are server-issued UUIDs; the card still sets them via DOM properties.
    hostile_request = "push-xss-1"
    payload = {
        "request_id": hostile_request,
        "tool_name": "PushFiles",
        "approval_method": "loom_file_push",
        "supports_allow_all": True,
        "risk_reason": '<img src=x onerror="window.__xssFired=3">',
        "push_request": {
            "files": [{
                "source_rel": '<img src=x onerror="window.__xssFired=4">.txt',
                "destination": hostile_dir + "\\deck.txt",
                "bytes": 4, "will_overwrite": False, "will_create_dir": True,
            }],
            "grant_scope_options": [hostile_dir, "C:\\OneDrive"],
            "default_grant_dir": hostile_dir,
        },
    }

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 390, "height": 860})
            await page.set_content('<div id="host"></div><div id="notif"></div>')
            await page.add_script_tag(content="""
                var streamingDiv = null;
                var sent = [];
                var _notifications = [];
                var State = {currentConvId: 1, agentRuns: [], conversations: [], ws: {readyState: 1, send: s => sent.push(JSON.parse(s))}};
                var _sameConvId = (a, b) => String(a) === String(b);
                var _permissionBelongsToVisibleBranch = () => true;
                var _permissionPromptHost = () => document.getElementById('host');
                var scrollToBottom = () => {};
                var resolvePermissionNotification = () => {};
                var resolvePermissionPrompt = () => {};
                var _renderNotifDropdown = () => {};
                var _renderNotifBell = () => {};
                var _scheduleAgentRender = () => {};
                var showToast = () => {};
                function permissionSupportsAllowAll(t) { return t !== 'ExitPlanMode' && t !== 'exit_plan_mode'; }
                function _isSubagentNotification(n) { return !!(n && n.agentRunId); }
                function _subagentRunForNotification() { return null; }
                function _convTitleForNotification() { return ''; }
            """ + escape_fn + "\n" + show_fn + "\n" + add_fn + "\n" + render_fn)
            await page.evaluate("payload => showPermissionPrompt(payload)", payload)
            await page.evaluate("""payload => {
                addPermissionNotification(payload);
                document.getElementById('notif').appendChild(
                    _renderPermissionNotifItem(_notifications[_notifications.length - 1]));
            }""", payload)
            await page.wait_for_timeout(150)

            pills = page.locator("#host .push-scope-pill")
            assert await pills.count() == 2
            first = pills.first
            assert await first.get_attribute("data-grant-dir") == hostile_dir
            assert await first.get_attribute("title") == hostile_dir
            assert await first.inner_text() == hostile_dir
            await first.focus()
            await first.click()
            assert await page.locator("#host .push-scope-hint code").inner_text() == hostile_dir
            for btn in await page.locator("#host .btn-permission").all():
                assert await btn.get_attribute("data-request-id") == hostile_request
            notif_values = await page.locator("#notif .notif-push-scope option").evaluate_all(
                "options => options.map(o => o.value)")
            assert notif_values == [hostile_dir, "C:\\OneDrive"]
            inert = await page.evaluate("""() => ({
                handlers: document.querySelectorAll('[onfocus], [onerror], [autofocus], img').length,
                fired: typeof window.__xssFired,
            })""")
            assert inert == {"handlers": 0, "fired": "undefined"}

            await page.locator("#host").get_by_role("button", name="Allow always", exact=True).click()
            sent = await page.evaluate("sent[0]")
            assert sent["request_id"] == hostile_request
            assert sent["grant_dir"] == hostile_dir
            assert await page.evaluate("typeof window.__xssFired") == "undefined"
        finally:
            await browser.close()


def test_mcp_push_tools_forward_run_identity_and_capability(monkeypatch, tmp_path):
    from exo.mcp import mcp_loom_agents as mcp

    monkeypatch.setenv("LOOM_PORT", "3999")
    monkeypatch.setenv("LOOM_CONV_ID", "42")
    monkeypatch.setenv("LOOM_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("LOOM_AGENT_RUN_ID", "gen:88")
    monkeypatch.setenv("LOOM_HISTORY_TOKEN", "scope-tok")

    recorded = []

    def fake_get(port, path):
        recorded.append(("GET", port, path))
        return {"workspace": str(tmp_path), "elevated": False, "grants": []}

    def fake_post(port, path, payload=None, *, timeout=45.0):
        recorded.append(("POST", port, path, payload, timeout))
        return {"status": "pushed", "approved_by": "user_once", "files": []}

    monkeypatch.setattr(mcp, "_get", fake_get)
    monkeypatch.setattr(mcp, "_post", fake_post)

    listed = json.loads(mcp.list_push_destinations())
    assert listed["workspace"] == str(tmp_path)
    assert recorded[0] == (
        "GET", "3999", "/api/conversations/42/push-grants?run_id=gen%3A88&scope_token=scope-tok",
    )

    pushed = json.loads(mcp.push_files(destination_dir=str(tmp_path / "Out"), sources=["a.txt"]))
    assert pushed["status"] == "pushed"
    assert recorded[1][0:3] == ("POST", "3999", "/api/conversations/42/push-files")
    assert recorded[1][3]["run_id"] == "gen:88"
    assert recorded[1][3]["scope_token"] == "scope-tok"
    assert recorded[1][4] is None


@pytest.mark.parametrize("profile", ("strict", "balanced", "trusted", "trust_review"))
async def test_named_loom_dispatches_push_airlock_tools_without_generic_prompt(
    client, monkeypatch, tmp_path, profile,
):
    workspace = _setup_registry(monkeypatch, tmp_path)["work_ws"]
    monkeypatch.setenv("LOOM_INSTANCE_ID", "loom-work")
    assert loom_instances.current_instance() is not None
    destination = str(tmp_path / "OneDrive" / "Teaching" / "deck.txt")
    push_input = {"items": [{"source": "deck.txt", "destination": destination}]}
    file_tool_error = loom_instances.file_tool_error
    isolation_error = file_tool_error({"file_path": destination}, str(workspace))
    assert destination in isolation_error

    def check_ordinary_file_tool(args, workspace):
        assert "file_path" in args, "Push Airlock dispatch reached generic file isolation"
        return file_tool_error(args, workspace)

    async def unexpected_prompt(**kwargs):
        pytest.fail(f"Unexpected generic permission prompt for {kwargs['tool_name']}")

    monkeypatch.setattr(loom_instances, "file_tool_error", check_ordinary_file_tool)
    monkeypatch.setattr(cc_hook, "_dispatch_and_wait_permission", unexpected_prompt)
    conv = await db.create_conversation("Push dispatch", mode="claude_code", project_dir=str(workspace))
    await db.update_conversation_fields(conv["id"], permission_profile=profile)
    deps = server._cc_hook_turn_deps()

    for name, args in (("push_files", push_input), ("list_push_destinations", {})):
        response = await cc_hook.run_cc_permission_hook({
            "loom_conv_id": conv["id"],
            "tool_name": f"mcp__loom-agent-control__{name}",
            "tool_input": args,
        }, deps=deps)
        assert response["allow"] is True, response
        assert response["policy"]["profile"] == profile
        assert response["policy"]["effective_decision"] == "auto_allow"
        assert response["policy"]["action"]["effect"] == "read"
        assert response["policy"]["action"]["boundary"] == "workspace"

    for name in ("Write", "Read"):
        response = await cc_hook.run_cc_permission_hook({
            "loom_conv_id": conv["id"],
            "tool_name": name,
            "tool_input": {"file_path": destination},
        }, deps=deps)
        assert response["allow"] is False, response
        assert response["message"] == isolation_error


@pytest.mark.parametrize("name", ("list_push_destinations", "push_files"))
@pytest.mark.parametrize("prefix", ("", "loom-agent-control__"))
def test_goose_push_airlock_identity_comes_from_extension_metadata(name, prefix):
    tool_call = {"kind": "other", "_meta": {"goose": {"toolCall": {
        "extensionName": "loom-agent-control", "toolName": prefix + name,
    }}}}
    tool_name, payload = acp_permissions.permission_action({"toolCall": tool_call})
    assert tool_name == f"mcp__loom-agent-control__{name}"
    assert payload["acp_identity"]["source"] == "goose_tool_metadata"

    tool_call["_meta"]["goose"]["toolCall"]["extensionName"] = "other-extension"
    tool_name, _ = acp_permissions.permission_action({"toolCall": tool_call})
    assert tool_name == "Unknown"


@pytest.mark.parametrize("name", ("list_push_destinations", "push_files"))
def test_antigravity_push_airlock_identity_comes_from_mcp_wrapper(name):
    tool_call = {"name": "call_mcp_tool", "rawInput": {
        "ServerName": "loom-agent-control", "ToolName": name, "Arguments": {},
    }}
    tool_name, payload = acp_permissions.permission_action(
        {"toolCall": tool_call}, harness="antigravity",
    )
    assert tool_name == f"mcp__loom-agent-control__{name}"
    assert payload["acp_identity"]["source"] == "acp_tool_name"


@pytest.mark.parametrize("prefix", (
    "mcp__loom-agent-control__", "mcp__loom_agent_control__", "mcp_loom-agent-control_",
    "loom-agent-control.", "loom-agent-control__",
))
def test_push_airlock_respects_child_sensitivity_and_exact_tool_identity(prefix):
    child = {"access": {"read": ["deck.txt"], "write": [], "execute": False, "sensitive": False}}
    sensitive_child = {"access": {**child["access"], "sensitive": True}}
    for name in ("list_push_destinations", "push_files"):
        assert agent_access.tool_error(child, prefix + name, {}, "unknown") == ""
        assert agent_access.tool_error(sensitive_child, prefix + name, {}, "read") == (
            "Sensitive child runs cannot push files or inspect external push destinations."
        )
        assert "no write grant" in agent_access.tool_error(child, prefix + name + "_other", {}, "unknown")

