"""Sensitive recovery, exact child controls and bounded retry negative controls.

All databases/providers are disposable fixtures; never operate a live host.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import httpx
from starlette.requests import Request

from exo.runtime import agent_access as access
from exo.runtime.agent_supervisor import AgentSupervisor, AgentTeardownError
from exo.runtime.agent_tool_guard import ChildToolFailureGuard
from exo.core import database as db
from exo.mcp import mcp_loom_agents as control
import server
from exo.web import loom_auth


@pytest.mark.parametrize("status,pid,eligible", [
    ("completed", None, True), ("failed", None, True), ("paused", None, True),
    ("failed", 123, False), ("completed", 123, False), ("paused", 123, False),
    ("running", None, False), ("cancel_requested", None, False), ("cancelled", None, False),
])
async def test_reviewed_release_requires_stopped_eligible_child(tmp_database, tmp_path, monkeypatch, status, pid, eligible):
    conv = await db.create_conversation("Synthetic private recovery", mode="local")
    run = await db.create_agent_run("private-repair", conv["id"], "SECRET task", project_dir=str(tmp_path),
        access={"read": [], "write": [], "sensitive": True})
    await db.update_agent_run(run["run_id"], status=status, pid=pid, error="SECRET error",
                              result={"text": "SECRET result"})
    monkeypatch.setattr(server.loom_auth, "browser_request", lambda scope: True)
    request = Request({"type": "http", "headers": []})
    if eligible:
        await server.api_release_agent_result(run["run_id"], {"text": "Human reviewed the failure; change strategy"}, request)
    else:
        with pytest.raises(server.HTTPException) as denied:
            await server.api_release_agent_result(run["run_id"], {"text": "Human note"}, request)
        assert denied.value.status_code == 409
    raw = await db.get_agent_run(run["run_id"])
    assert raw["status"] == status
    projected = access.public_run(raw)
    assert projected["release_allowed"] is eligible
    assert projected["disclosure_state"] == ("released" if eligible else "withheld")
    assert "SECRET" not in json.dumps(projected)


async def test_failed_release_still_rejects_native_caller(tmp_database, monkeypatch):
    conv = await db.create_conversation("Private")
    await db.create_agent_run("native-cannot-release", conv["id"], "private", access={"sensitive": True})
    await db.update_agent_run("native-cannot-release", status="failed")
    monkeypatch.setattr(server.loom_auth, "browser_request", lambda scope: False)
    with pytest.raises(server.HTTPException) as denied:
        await server.api_release_agent_result("native-cannot-release", {"text": "not human reviewed"},
                                              Request({"type": "http", "headers": []}))
    assert denied.value.status_code == 403
    assert not (await db.get_agent_run("native-cannot-release"))["released_result"]


def test_private_status_has_explicit_disclosure_and_allowlisted_failure_kind():
    row = {"status": "paused", "pid": None, "access": {"sensitive": True},
           "task": "SECRET", "error": "SECRET", "result": {"failure_kind": "SECRET"},
           "failure_kind": "repeated_tool_error"}
    projected = access.public_run(row)
    assert projected["disclosure_state"] == "awaiting_human_release"
    assert projected["recovery_allowed"] and not projected["human_review_available"]
    assert projected["failure_kind"] == "repeated_tool_error"
    row["failure_kind"] = "SECRET arbitrary diagnostic"
    assert access.public_run(row)["failure_kind"] is None
    assert "SECRET" not in json.dumps(access.public_run(row))
    assert access.event_status({"failure_kind": "SECRET"})["failure_kind"] is None
    assert access.event_status({"status": ["SECRET"], "failure_kind": {"SECRET": True}}) == {
        "status": None, "queue_reason": None, "failure_kind": None}


async def test_resume_clears_previous_release_and_failure_guidance(tmp_database):
    conv = await db.create_conversation("Recover")
    await db.create_agent_run("resume-private", conv["id"], "task", access={"sensitive": True})
    await db.update_agent_run("resume-private", status="paused", failure_kind="repeated_tool_error",
                              released_result="Approved prior attempt")
    row = await db.request_agent_resume("resume-private")
    assert row["status"] == "queued" and row["failure_kind"] is None
    projected = access.public_run(row)
    assert projected["disclosure_state"] == "withheld" and projected["result"] is None


@pytest.mark.parametrize("status", ["queued", "running", "cancel_requested", "completed", "failed", "paused"])
def test_wait_distinguishes_deadline_from_terminal_without_mutation(monkeypatch, status):
    monkeypatch.setattr(control, "_config", lambda: ("fixture", "1", "fixture", None, None))
    row = access.public_run({"status": status, "pid": None, "access": {"sensitive": True}})
    monkeypatch.setattr(control, "_get", lambda *args: row)
    response = json.loads(control.wait_agent("child", timeout_sec=0))
    assert response["status"] == status and "wait_outcome" not in row
    assert response["wait_outcome"] == ("terminal" if status in {"completed", "failed", "paused"} else "deadline_elapsed")


async def test_admin_sees_unverified_teardown_and_bounded_private_history(tmp_database, monkeypatch):
    conv = await db.create_conversation("Monitor")
    for name in ("stopping", "paused"):
        await db.create_agent_run(name, conv["id"], "SECRET task", access={"sensitive": True})
    await db.update_agent_run("stopping", status="cancel_requested", pid=123,
                              failure_kind="teardown_unverified", error="SECRET error")
    await db.update_agent_run("paused", status="paused", failure_kind="repeated_tool_error",
                              result={"text": "SECRET result"})
    monkeypatch.setattr(server, "_require_admin_relay", lambda request: None)
    monkeypatch.setattr(server, "_active_generations", {})
    monkeypatch.setattr(server, "_pending_hook_permissions", {
        "pending-stop": {"conv_id": conv["id"], "run_id": "agent:stopping", "response": None}})
    snapshot = json.loads((await server.api_admin_supervision(None)).body)
    child = next(row for row in snapshot["generations"] if row["run_id"] == "agent:stopping")
    assert child["status"] == "cancel_requested" and child["execution_state"] == "exit_unverified"
    assert not child["recovery_allowed"]
    assert snapshot["child_history"][0]["recovery_allowed"]
    assert "SECRET" not in json.dumps(snapshot)
    # The database bound also covers history callers outside this projection.
    assert len(await db.list_agent_runs(limit=1)) == 1


async def test_admin_child_actions_require_exact_owner_and_metadata_only(tmp_database, monkeypatch):
    conv = await db.create_conversation("Owner")
    await db.create_agent_run("owned", conv["id"], "SECRET task", access={"sensitive": True})
    await db.update_agent_run("owned", status="running", result={"text": "SECRET result"})
    async def stopped(run_id):
        return await db.update_agent_run(run_id, status="cancelled", cancel_requested=1)
    cancel = AsyncMock(side_effect=stopped)
    monkeypatch.setattr(server, "_agent_supervisor", SimpleNamespace(cancel=cancel))
    monkeypatch.setattr(server, "_require_admin_relay", lambda request: None)
    with pytest.raises(server.HTTPException) as wrong:
        await server.api_admin_child_action("owned", "cancel", None, {"conv_id": conv["id"] + 1})
    assert wrong.value.status_code == 409
    cancel.assert_not_awaited()
    response = await server.api_admin_child_action("agent:owned", "cancel", None, {"conv_id": conv["id"]})
    cancel.assert_awaited_once_with("owned")
    assert response["run_id"] == "agent:owned" and "SECRET" not in json.dumps(response)


@pytest.mark.parametrize("action", ["cancel", "resume"])
async def test_admin_child_controls_reject_constant_header_without_relay(action):
    request = Request({"type": "http", "scheme": "http", "client": ("127.0.0.1", 1),
                       "headers": [(b"host", b"localhost"), (b"x-loom-admin", b"1")]})
    with pytest.raises(server.HTTPException) as denied:
        await server.api_admin_child_action("unknown", action, request, {"conv_id": 1})
    assert denied.value.status_code == 403


def tool_events(tool_id, args, *, error=True):
    encoded = json.dumps(args)
    return [{"type": "tool_start", "tool_id": tool_id, "name": "Read"},
            {"type": "tool_input_delta", "tool_id": tool_id, "json": encoded[:3]},
            {"type": "tool_input_delta", "tool_id": tool_id, "json": encoded[3:]},
            {"type": "tool_result", "tool_id": tool_id, "is_error": error, "content": "arbitrary data"}]


def test_retry_guard_matches_arguments_and_resets_after_progress():
    guard = ChildToolFailureGuard()
    for n in range(2):
        assert not any(guard.observe(e) for e in tool_events(str(n), {"file_path": "large.py", "limit": 1}))
    # A successful edit/read can change the world: do not punish a later test retry.
    for e in tool_events("success", {"file_path": "other.py"}, error=False):
        assert not guard.observe(e)
    for n in range(2):
        assert not any(guard.observe(e) for e in tool_events("retry" + str(n), {"limit": 1, "file_path": "large.py"}))
    outcomes = [guard.observe(e) for e in tool_events("last", {"file_path": "large.py", "limit": 1})]
    assert outcomes == [False, False, False, True]
    assert not any(guard.observe(e) for e in tool_events("changed", {"file_path": "large.py", "limit": 20}))


def test_retry_guard_ignores_unrecorded_duplicate_or_unknown_outcomes():
    guard = ChildToolFailureGuard()
    for n in range(8):
        assert not guard.observe({"type": "tool_result", "tool_id": "orphan", "is_error": True})
        events = tool_events(str(n), {"path": "x"})
        for e in events[:-1]:
            assert not guard.observe(e)
        assert not guard.observe({**events[-1], "outcome_recorded": False})
        assert not guard.observe({**events[-1], "is_error": False, "content": "error failed timeout"})
        assert not guard.observe(events[-1])  # a duplicate result has no new call identity


def test_agy_empty_completion_markers_do_not_hide_later_recorded_failures():
    from exo.providers.gemini_client import _AgyEventJoin, _agy_step_events
    guard, joined = ChildToolFailureGuard(), _AgyEventJoin()
    stopped = []
    for n in range(3):
        events = _agy_step_events({"event": "step_update", "step_update": {
            "step_index": n, "state": "DONE", "tool_info": {
                "name": "view_file", "arguments": {"AbsolutePath": "large.py"}}}}, {})
        events.append({"type": "tool_result", "tool_id": str(n), "content": "Synthetic denied read",
                       "is_error": True, "outcome_recorded": True})
        for event in events:
            if joined.accept(event) and guard.observe(event):
                stopped.append(n)
    assert stopped == [2]


@pytest.mark.parametrize("metadata,accepted", [
    ({"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}, True),
    ({"sec-fetch-site": "same-origin", "sec-fetch-mode": "same-origin", "sec-fetch-dest": "empty"}, True),
    ({"sec-fetch-site": "cross-site", "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}, False),
    ({"sec-fetch-site": "same-site", "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}, False),
    ({"sec-fetch-site": "same-origin", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}, False),
    ({"sec-fetch-site": "same-origin"}, False), ({}, False),
    ({"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors", "sec-fetch-dest": "empty", "origin": "https://other.invalid"}, False),
])
@pytest.mark.parametrize("pairing", [False, True])
def test_referrerless_fetch_metadata_preserves_native_and_pairing_boundaries(monkeypatch, metadata, accepted, pairing):
    monkeypatch.setattr(loom_auth, "auth_enabled", lambda: pairing)
    monkeypatch.setattr(loom_auth, "credential", lambda scope: None)
    scope = {"type": "http", "scheme": "https", "client": ("127.0.0.1", 1),
             "headers": [(k.encode(), v.encode()) for k, v in {"host": "loom.fixture", **metadata}.items()]}
    assert loom_auth.browser_request(scope) is (accepted and not pairing)


@pytest.mark.parametrize("harness", ["claude", "local", "codex", "gemini", "goose"])
@pytest.mark.parametrize("teardown_fails", [False, True])
async def test_repeated_failure_pauses_only_after_verified_teardown(tmp_database, tmp_path, monkeypatch, harness, teardown_fails):
    from exo.context import child_context
    monkeypatch.setattr(child_context, "prepare", AsyncMock(side_effect=lambda row, prompt, **kw: prompt))
    conv = await db.create_conversation("Retry fixture", mode=harness, project_dir=str(tmp_path))
    row = await db.create_agent_run("loop-worker", conv["id"], "SECRET task", requested_harness=harness,
        project_dir=str(tmp_path), access={"read": ["input"], "write": [], "sensitive": harness == "local"})
    cleaning, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def launch(*args, **kwargs):
        async def stream():
            try:
                for n in range(3):
                    for e in tool_events(str(n), {"file_path": "input/large.py"}):
                        yield e
                pytest.fail("Run continued after the repeated failure boundary")
            finally:
                closed.set()
        return SimpleNamespace(pid=987654321, returncode=None), stream()
    adapter = {"claude": "claude_client", "local": "claude_client", "codex": "codex_client",
               "gemini": "gemini_client", "goose": "goose_client"}[harness]
    method = "run_claude" if harness == "local" else "run_" + harness
    monkeypatch.setattr(getattr(server, adapter), method, launch)
    async def cleanup(*args):
        cleaning.set()
        await release.wait()
        if teardown_fails:
            raise AgentTeardownError("SECRET process diagnostics")
    monkeypatch.setattr(server, "_teardown_child_provider", cleanup)
    task = asyncio.create_task(AgentSupervisor(launcher=server._launch_agent_run)._run_one(row))
    try:
        await asyncio.wait_for(cleaning.wait(), 5)
        during = await db.get_agent_run(row["run_id"])
        assert during["status"] == "running" and during["pid"] is not None
        assert not access.release_allowed(during) and not access.recovery_allowed(during)
        release.set()
        await asyncio.wait_for(task, 5)
        after = await db.get_agent_run(row["run_id"])
        assert after["status"] == ("cancel_requested" if teardown_fails else "paused")
        assert after["failure_kind"] == ("teardown_unverified" if teardown_fails else "repeated_tool_error")
        assert (after["pid"] is None) is not teardown_fails
        assert access.recovery_allowed(after) is not teardown_fails
        if not teardown_fails:
            assert closed.is_set()
        history = await db.list_agent_events(row["run_id"])
        assert sum(e["event_kind"] == "tool_result" for e in history) == 3
        assert history[-1]["event_kind"] == ("agent_stop_failed" if teardown_fails else "agent_paused")
        if harness == "local":
            assert "SECRET" not in json.dumps(access.public_run(after))
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_unexpected_worker_exception_retains_unverified_process_scope(tmp_database):
    conv = await db.create_conversation("Unexpected worker crash")
    row = await db.create_agent_run("unverified-worker", conv["id"], "task")
    async def launch(run, emit):
        await db.update_agent_run(run["run_id"], pid=987654321)
        raise RuntimeError("synthetic worker failure before teardown")
    await AgentSupervisor(launcher=launch)._run_one(row)
    saved = await db.get_agent_run(row["run_id"])
    assert saved["status"] == "cancel_requested" and saved["pid"] == 987654321
    assert saved["completed_at"] is None and saved["failure_kind"] == "teardown_unverified"
    assert not access.recovery_allowed(saved)


async def test_release_and_resume_cannot_label_new_private_attempt_as_released(tmp_database, monkeypatch):
    conv = await db.create_conversation("Serialized review")
    parent = await db.add_message(conv["id"], "assistant", "delegated")
    await db.create_agent_run("share-resume", conv["id"], "private", parent_message_id=parent["id"],
                              access={"sensitive": True})
    await db.update_agent_run("share-resume", status="paused")
    entered, finish = asyncio.Event(), asyncio.Event()
    async def send(*args):
        entered.set()
        await finish.wait()
        return {"id": 123}
    monkeypatch.setattr(server, "api_add_message", send)
    monkeypatch.setattr(server.loom_auth, "browser_request", lambda scope: True)
    monkeypatch.setattr(server, "_agent_supervisor", SimpleNamespace(resume=db.request_agent_resume))
    share = asyncio.create_task(server.api_release_agent_result("share-resume",
        {"text": "Approved prior evidence", "continuation": {"parent_id": parent["id"]}},
        Request({"type": "http", "headers": []})))
    resume = None
    try:
        await asyncio.wait_for(entered.wait(), 3)
        resume = asyncio.create_task(server.api_resume_agent_run("share-resume"))
        await asyncio.sleep(0)
        assert not resume.done()
        finish.set()
        assert (await share)["released"]
        recovered = await resume
        assert recovered["status"] == "queued"
        assert recovered["disclosure_state"] == "withheld" and recovered["result"] is None
    finally:
        finish.set()
        await asyncio.gather(share, *([resume] if resume else []), return_exceptions=True)


async def test_recent_child_history_orders_by_finish_and_is_bounded(tmp_database):
    conv = await db.create_conversation("Recent failures")
    for name, finished in [("old-task-recent-finish", 9999), ("new-task-old-finish", 100)]:
        await db.create_agent_run(name, conv["id"], "task")
        await db.update_agent_run(name, status="failed", completed_at=finished)
    rows = await db.list_agent_runs(statuses=["failed"], limit=1, recently_finished=True)
    assert [row["run_id"] for row in rows] == ["old-task-recent-finish"]


@pytest.mark.parametrize("supported_scheme", ["http", "https"])
def test_control_protocol_probe_never_replays_ambiguous_mutation(monkeypatch, supported_scheme):
    requests = []
    real_client = httpx.Client
    def transport(request):
        requests.append(request)
        if request.method == "GET":
            if request.url.scheme != supported_scheme:
                raise httpx.RemoteProtocolError("unsupported fixture transport", request=request)
            return httpx.Response(200, json={"source": "fixture"})
        raise httpx.ReadTimeout("synthetic uncertain mutation", request=request)
    monkeypatch.setattr(control, "_protocols", {})
    monkeypatch.setattr(control.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(transport)))
    with pytest.raises(RuntimeError, match="outcome is unconfirmed"):
        control._post("61011", "/api/agent-runs/fixture/cancel")
    *probes, action = requests
    assert all(r.method == "GET" and r.url.path == "/api/build-identity" for r in probes)
    assert any(r.url.scheme == supported_scheme for r in probes)
    assert (action.method, action.url.scheme, action.url.path) == (
        "POST", supported_scheme, "/api/agent-runs/fixture/cancel",
    )


def test_control_get_reuses_cached_scheme_without_reprobing_http(monkeypatch):
    schemes = []
    real_client = httpx.Client
    def transport(request):
        schemes.append(request.url.scheme)
        if request.url.scheme != "https":
            raise httpx.RemoteProtocolError("plain http rejected on https port", request=request)
        return httpx.Response(200, json={"status": "running"})
    monkeypatch.setattr(control, "_protocols", {"61011": "https"})
    monkeypatch.setattr(control.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(transport)))
    result = control._get("61011", "/api/agent-runs/child-1")
    assert result == {"status": "running"}
    assert schemes == ["https"]


async def test_admin_proxy_to_main_uses_real_child_identity_and_relay_gate(tmp_database, monkeypatch):
    import admin_server as admin
    conv = await db.create_conversation("Actual relay fixture")
    await db.create_agent_run("real-child-id", conv["id"], "SECRET task", access={"sensitive": True})
    await db.update_agent_run("real-child-id", status="running")
    async def stopped(run_id):
        assert run_id == "real-child-id"
        return await db.update_agent_run(run_id, status="cancelled", cancel_requested=1)
    monkeypatch.setattr(server, "_agent_supervisor", SimpleNamespace(cancel=stopped))
    monkeypatch.setattr(loom_auth, "machine_secret", lambda: "synthetic-relay-secret")
    monkeypatch.setattr(admin, "INSTANCES", {"fixture": {"port": 61011, "label": "Fixture"}})
    monkeypatch.setattr(admin, "_supervision_schemes", {"fixture": "http"})
    real_client = httpx.AsyncClient
    main_transport = httpx.ASGITransport(app=server.app, client=("127.0.0.1", 1))
    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **kwargs: real_client(transport=main_transport))
    # Exercise the actual Admin handler and Main HTTP/relay gate. Browser login
    # into Admin is covered separately by test_admin_auth, not bypassed in Main.
    request = Request({"type": "http", "scheme": "http", "path": "/", "client": ("127.0.0.1", 1),
        "headers": [(b"host", b"admin.fixture"), (b"origin", b"http://admin.fixture"), (b"x-loom-admin", b"1")]})
    response = await admin.api_supervision_child_action("fixture", "agent:real-child-id", "cancel", request,
                                                       {"conv_id": conv["id"]})
    assert response.status_code == 200, response.body
    body = json.loads(response.body)
    assert body["status"] == "cancelled" and body["run_id"] == "agent:real-child-id"
    assert "SECRET" not in json.dumps(body)


async def test_failure_kind_migration_preserves_existing_child_evidence(tmp_database):
    conv = await db.create_conversation("Migration fixture")
    await db.create_agent_run("pre-migration-child", conv["id"], "Retained task")
    await db.update_agent_run("pre-migration-child", status="failed", result={"text": "Retained evidence"})
    connection = await db.get_db()
    # Emulate the previous schema only in this fixture's disposable database.
    assert str(db.DB_PATH) == str(tmp_database)
    await connection.execute("ALTER TABLE agent_runs DROP COLUMN failure_kind")
    await connection.commit()
    await db.init_db()
    row = await db.get_agent_run("pre-migration-child")
    assert row["failure_kind"] is None and row["status"] == "failed"
    assert row["result"] == {"text": "Retained evidence"}


async def test_optional_child_history_failure_preserves_live_supervision(tmp_database, monkeypatch):
    conv = await db.create_conversation("Monitoring survives history failure")
    await db.create_agent_run("visible-worker", conv["id"], "task")
    await db.update_agent_run("visible-worker", status="running")
    listing = db.list_agent_runs
    async def fail_history(*args, **kwargs):
        if kwargs.get("recently_finished"):
            raise RuntimeError("SECRET fixture storage details")
        return await listing(*args, **kwargs)
    monkeypatch.setattr(db, "list_agent_runs", fail_history)
    monkeypatch.setattr(server, "_require_admin_relay", lambda request: None)
    monkeypatch.setattr(server, "_active_generations", {})
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    data = json.loads((await server.api_admin_supervision(None)).body)
    assert data["child_history"] is None
    assert data["generations"][0]["run_id"] == "agent:visible-worker"
    assert "SECRET" not in json.dumps(data)
