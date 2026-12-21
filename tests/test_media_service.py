"""Offline contracts use real WAL repositories, HTTP routes and synthetic media."""
import asyncio
import base64
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
import httpx
from PIL import Image
import pytest

from exo.core import database as db
from exo.core.media_budget import MediaBudget
from exo.core.media_contract import MediaContext, MediaError
from exo.providers import media_openrouter as provider
from exo.runtime import media_service as runtime
from exo.runtime.media_service import MediaService
from exo.web.media_routes import create_media_router
from search_space.index import workspace_key
from search_space.scopes import issue_scope, revoke_scope


def png():
    stream = BytesIO()
    Image.new("RGBA", (8, 6), (10, 20, 30, 40)).save(stream, format="PNG")
    return stream.getvalue()


def image_doc():
    return provider.capability({"id": "fixture/image", "supported_parameters": {
        "quality": {"type": "enum", "values": ["low", "high"]},
        "output_format": {"type": "enum", "values": ["png", "svg"]},
        "input_references": {"type": "boolean"}}}, "image", "/images/models")


@pytest.fixture
async def setup_media(tmp_path, monkeypatch):
    conv = await db.create_conversation("Media fixture", mode="codex", project_dir=str(tmp_path))
    ctx = MediaContext(conv["id"], str(tmp_path), workspace_key(str(tmp_path)), "gen:9001")
    approve = AsyncMock(return_value=True)
    adapter = AsyncMock()
    adapter.discover.return_value = ([image_doc()], [])
    adapter.image.return_value = (png(), ".png", "0.02")
    service = MediaService(db, adapter=adapter, authorize=approve, budget=MediaBudget(tmp_path / "budget.db"))
    await service.store.save_capability(image_doc())
    monkeypatch.setattr(runtime.openrouter_client, "media_api_key", lambda: "fixture-key-never-print")
    monkeypatch.setattr(runtime, "paid_headroom", AsyncMock(return_value="10"))
    return service, ctx, adapter, approve


def request(**overrides):
    return {"schema_version": 1, "backend": "openrouter", "model": "fixture/image",
            "operation": "text_to_image", "prompt": "a small synthetic square", "parameters": {},
            "idempotency_key": "first", "max_cost_usd": "0.10", **overrides}


async def run_one(service):
    job = await service.store.claim(now=time.time() + 3)
    assert job is not None
    # claim's comparison clock may be ahead, but its lease remains current.
    await service.work(job)
    return await service.store.job(job["job_id"])


async def test_durable_pin_job_and_verified_output_survive_new_service(setup_media):
    service, ctx, adapter, _ = setup_media
    pin = await service.call(ctx, "create_media_pin", {"name": " Anime ", "backend": "openrouter", "model": "fixture/image",
        "comment": "Preference data", "defaults": {"quality": "high"}})
    submitted = await service.submit(ctx, request(backend=None, model=None, pin="anime"))
    assert submitted["selection"]["pin_revision"] == 1
    await service.pin_save(ctx, {"name": "anime", "scope": "workspace", "expected_revision": 1,
        "patch": {"defaults": {"quality": "low"}, "comment": "updated"}}, update=True)
    fresh = MediaService(db, adapter=adapter, authorize=AsyncMock(return_value=True), budget=service.budget)
    saved = await run_one(fresh)
    result = await fresh.get(ctx, saved["job_id"])
    assert result["state"] == "completed"
    assert result["effective_request"]["parameters"] == {"quality": "high"}
    artifact = result["artifacts"][0]
    from exo.mcp.mcp_loom_agents import attach_to_chat
    assert f"{attach_to_chat.__name__}(" in artifact["attach_hint"]
    assert artifact["available"] and artifact["verified"] and artifact["width"] == 8
    assert (Path(ctx.workspace) / artifact["path"]).read_bytes() == png()
    assert result["actual_cost_usd"] == "0.02"
    assert [e["state"] for e in result["events"]] == ["queued", "submitting", "collecting", "completed"]
    assert "fixture-key" not in json.dumps(result)
    assert adapter.image.await_count == 1


async def test_override_revisions_null_and_delete_preserve_snapshots(setup_media):
    service, ctx, _, _ = setup_media
    for scope, quality in [("global", "low"), ("workspace", "high")]:
        await service.pin_save(ctx, {"scope": scope, "name": "anime", "backend": "openrouter", "model": "fixture/image",
                                    "defaults": {"quality": quality}, "max_cost_usd": "0.2"})
    assert (await service.pin_get(ctx, "anime"))["scope"] == "workspace"
    with pytest.raises(MediaError, match="revision conflict"):
        await service.pin_save(ctx, {"name": "anime", "expected_revision": 2, "patch": {"comment": "lost"}}, update=True)
    updated = await service.pin_save(ctx, {"name": "anime", "expected_revision": 1, "patch": {"max_cost_usd": None}}, update=True)
    assert updated["max_cost_usd"] is None and updated["defaults"] == {"quality": "high"}
    with pytest.raises(MediaError):
        await service.pin_save(ctx, {"name": "anime", "expected_revision": 2, "patch": {"defaults": None}}, update=True)
    receipt = await service.submit(ctx, request(backend=None, model=None, pin="anime"))
    await service.call(ctx, "delete_media_pin", {"name": "anime", "expected_revision": 2})
    assert (await service.pin_get(ctx, "anime"))["scope"] == "global"
    assert (await service.get(ctx, receipt["job_id"]))["selection"]["pin_revision"] == 2


async def test_idempotency_concurrent_and_pin_edit_retry(setup_media):
    service, ctx, _, _ = setup_media
    receipts = await asyncio.gather(*(service.submit(ctx, request()) for _ in range(6)))
    assert len({r["job_id"] for r in receipts}) == 1
    with pytest.raises(MediaError, match="different request"):
        await service.submit(ctx, request(prompt="different"))
    await run_one(service)
    assert (await service.submit(ctx, request()))["job_id"] == receipts[0]["job_id"]


@pytest.mark.parametrize("extra", [{"parameters": {"unknown": True}}, {"parameters": {"quality": "invented"}},
    {"operation": "music_generation"}, {"workspace": "elsewhere"}, {"output_directory": "../outside"},
    {"output_directory": "C:/outside"}, {"max_cost_usd": 0.1}])
async def test_rejected_requests_never_generate_or_reserve(setup_media, extra):
    service, ctx, adapter, approve = setup_media
    with pytest.raises((MediaError, ValueError)):
        await service.submit(ctx, request(**extra))
    assert not await service.store.jobs(ctx)
    adapter.image.assert_not_awaited()
    approve.assert_not_awaited()


async def test_asset_access_mutation_and_encoding(setup_media):
    service, ctx, _, _ = setup_media
    path = Path(ctx.workspace) / "source.png"
    path.write_bytes(png())
    asset = await service.register_asset(ctx, "source.png")
    await service.prepare(ctx, request(operation="image_edit", inputs=[{"asset_id": asset["asset_id"], "role": "source"}]))
    path.write_bytes(b"changed")
    with pytest.raises(MediaError, match="changed"):
        await service.prepare(ctx, request(operation="image_edit", inputs=[{"asset_id": asset["asset_id"], "role": "source"}]))
    path.write_bytes(b"not a png")
    with pytest.raises(ValueError):
        await service.register_asset(ctx, "source.png")


async def test_authorize_before_job_or_asset_disclosure(setup_media):
    service, ctx, _, _ = setup_media
    receipt = await service.submit(ctx, request())
    other = await db.create_conversation("Other", mode="codex", project_dir=ctx.workspace)
    foreign = replace(ctx, conversation_id=other["id"])
    with pytest.raises(MediaError, match="unavailable"):
        await service.get(foreign, receipt["job_id"])
    assert (await service.call(foreign, "list_media_jobs", {}))["items"] == []
    child = replace(ctx, requester="agent:reader", child={"project_dir": ctx.workspace,
        "access": {"read": ["source.png"], "write": [], "sensitive": False}})
    with pytest.raises(MediaError):
        await service.submit(child, request(idempotency_key="child"))
    with pytest.raises(MediaError):
        await service.get(child, receipt["job_id"])


async def test_cancel_queued_never_submits(setup_media):
    service, ctx, adapter, _ = setup_media
    receipt = await service.submit(ctx, request())
    await service.call(ctx, "cancel_media_job", {"job_id": receipt["job_id"]})
    saved = await run_one(service)
    assert saved["state"] == "cancelled" and saved["cancellation"] == "confirmed_not_submitted"
    adapter.image.assert_not_awaited()


async def test_lease_fencing_and_crash_after_submission_do_not_retry(setup_media):
    service, ctx, adapter, _ = setup_media
    receipt = await service.submit(ctx, request())
    first = await service.store.claim()
    await service.store.change(first["job_id"], first["fence"], "submitting", submission_started=True)
    assert await service.store.claim(now=time.time() + 100) is None
    assert (await service.store.job(first["job_id"]))["state"] == "submission_unknown"
    with pytest.raises(MediaError, match="lease expired"):
        await service.store.change(first["job_id"], first["fence"], "collecting")
    assert (await service.submit(ctx, request()))["job_id"] == receipt["job_id"]
    adapter.image.assert_not_awaited()


async def test_submission_timeout_retains_liability_and_no_replay(setup_media):
    service, ctx, adapter, _ = setup_media
    adapter.image.side_effect = httpx.ReadTimeout("private secret MUST NOT leak")
    receipt = await service.submit(ctx, request())
    saved = await run_one(service)
    assert saved["state"] == "submission_unknown"
    assert saved["reserved_cost_usd"] == "0.10"
    assert "private secret" not in json.dumps(await service.get(ctx, receipt["job_id"]))
    assert await service.store.claim(now=time.time() + 100) is None
    assert adapter.image.await_count == 1


@pytest.mark.parametrize("status,category", [
    (400, "provider_rejected"),
    (401, "authentication"),
    (402, "budget_exceeded"),
    (403, "permission_denied"),
    (404, "provider_rejected"),
    (413, "provider_rejected"),
    (415, "provider_rejected"),
    (422, "provider_rejected"),
    (429, "rate_limited"),
    (408, "provider_rejected"),
    (500, "provider_rejected"),
])
async def test_openrouter_http_submission_failure_budget(setup_media, monkeypatch, status, category):
    service, ctx, _, _ = setup_media
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    posts = []

    def handle(req):
        if req.method == "POST":
            posts.append(req.url.path)
            return httpx.Response(status, json={"error": "private provider details"})
        return httpx.Response(200, json={"endpoints": [{
            "provider_tag": "synthetic", "supported_parameters": {},
        }]})

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    receipt = await service.submit(ctx, request())
    saved = await run_one(service)
    rejected = status in provider.CONFIRMED_REJECTION_STATUSES
    assert saved["state"] == ("failed" if rejected else "submission_unknown")
    assert saved["error"]["category"] == category
    assert saved["error"]["retryable"] is (status == 429)
    assert saved["error"]["duplicate_risk"] is not rejected
    assert saved["actual_cost_usd"] is None
    assert "private provider details" not in json.dumps(saved)
    if rejected:
        assert saved["cost_status"] == "rejection_released"
        with service.budget.connection() as conn:
            note = conn.execute("SELECT evidence FROM reconciliations WHERE job_id=?", (receipt["job_id"],)).fetchone()
        assert note and f"HTTP {status}" in note[0]
        # The next reservation fits only when the rejected job stops counting.
        service.budget.reserve("next", provider.auth.media_api_key(), "0.10", "0.11")
    else:
        await service.tick(SimpleNamespace(stopping=False))
        assert (await service.store.job(receipt["job_id"]))["state"] == "submission_unknown"
        with pytest.raises(MediaError, match="cannot cover media liabilities"):
            service.budget.reserve("next", provider.auth.media_api_key(), "0.10", "0.11")
    assert await service.store.claim(now=time.time() + 100) is None
    assert (await service.submit(ctx, request()))["job_id"] == receipt["job_id"]
    assert posts == ["/api/v1/images"]


async def test_legacy_rejection_recovery_is_idempotent_across_databases(setup_media, monkeypatch):
    service, ctx, adapter, _ = setup_media
    receipt = await service.submit(ctx, request())
    job_id = receipt["job_id"]
    job = await service.store.claim()
    fence = job["fence"]
    service.budget.reserve(job_id, provider.auth.media_api_key(), "0.10", "10")
    await service.store.change(job_id, fence, "submitting", submission_started=True,
                               reserved_cost_usd="0.10", cost_status="reserved")
    # Old releases saved the redacted HTTP error under the ambiguous state.
    await service.store.change(job_id, fence, "submission_unknown", error={
        "category": "provider_rejected", "message": "OpenRouter returned HTTP 400; provider payload withheld",
        "retryable": False, "duplicate_risk": False,
    })

    tasks = SimpleNamespace(stopping=False)
    monkeypatch.setattr(service.store, "finish_rejection", AsyncMock(side_effect=sqlite3.OperationalError("busy")))
    restarted = MediaService(db, adapter=adapter, budget=service.budget)
    await service.tick(tasks)
    assert (await service.store.job(job_id))["state"] == "submission_unknown"
    with service.budget.connection() as conn:
        assert conn.execute("SELECT amount,actual,status FROM liabilities").fetchone() == ("0", None, "reconciled")

    await restarted.tick(tasks)
    await restarted.tick(tasks)
    recovered = await restarted.get(ctx, job_id)
    assert recovered["state"] == "failed"
    assert recovered["cost_status"] == "rejection_released"
    assert [event["state"] for event in recovered["events"]] == [
        "queued", "submitting", "submission_unknown", "failed",
    ]
    with service.budget.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reconciliations WHERE job_id=?", (job_id,)).fetchone() == (1,)
    adapter.image.assert_not_awaited()


async def test_budget_atomic_concurrency_and_unknown_charge_retention(tmp_path):
    budget = MediaBudget(tmp_path / "shared-budget.db")
    async def reserve(i):
        try:
            await asyncio.to_thread(budget.reserve, str(i), "test-key", "0.6", "1")
            return True
        except MediaError:
            return False
    assert sum(await asyncio.gather(*(reserve(i) for i in range(8)))) == 1
    with budget.connection() as conn:
        job = conn.execute("SELECT job_id FROM liabilities").fetchone()[0]
    budget.settle(job, None)
    with pytest.raises(MediaError):
        budget.reserve("next", "test-key", "0.6", "1")
    budget.settle(job, "0.1")
    budget.settle(job, "0")  # settlement is exactly once
    with budget.connection() as conn:
        assert conn.execute("SELECT actual FROM liabilities WHERE job_id=?", (job,)).fetchone()[0] == "0.1"
    budget.reconcile(job, "Synthetic provider statement confirms included charges")
    budget.reserve("next", "test-key", "0.6", "1")


async def test_http_capability_wrong_database_and_dead_run_denied(setup_media):
    service, ctx, _, _ = setup_media
    owner = AsyncMock(return_value=(ctx.requester, ctx.workspace, None, None))
    scope = issue_scope(ctx.conversation_id, ctx.workspace, run_id=ctx.requester)
    from search_space.scopes import resolve_scope
    source = resolve_scope(scope).source_id
    app = FastAPI()
    app.include_router(create_media_router(service=service, owner=owner, source_id=lambda: source))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        denied = await client.post("/api/media/list_media_pins", json={})
        assert denied.status_code == 403
        owner.assert_not_awaited()
        okay = await client.post("/api/media/list_media_pins", json={}, headers={"x-loom-media": scope})
        assert okay.status_code == 200
        revoke_scope(scope)
        assert (await client.post("/api/media/list_media_pins", json={}, headers={"x-loom-media": scope})).status_code == 403


async def test_endpoint_fixtures_exact_image_video_speech_and_no_secret_in_results(monkeypatch):
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://provider.fixture/api/v1")
    monkeypatch.setattr(provider.auth, "request_headers", lambda key=None: {"Authorization": "Bearer fixture-secret"})
    seen = []
    def handle(req):
        seen.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        if req.url.path.endswith("/images"):
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}], "usage": {"cost": "0.01"}})
        if req.url.path.endswith("/audio/speech"):
            return httpx.Response(200, content=b"synthetic audio", headers={"content-type": "audio/mpeg"})
        if req.url.path.endswith("/videos"):
            return httpx.Response(202, json={"id": "safe-job", "polling_url": "http://169.254.169.254/credentials"})
        return httpx.Response(200, json={"status": "completed"})
    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    job = {"selection": {"model": "fixture/model"}, "effective_request": {"prompt": "test", "parameters": {}, "inputs": []}}
    raw, suffix, cost = await adapter.image(job, [])
    assert raw == png() and suffix == ".png" and cost == "0.01"
    await adapter.speech(job)
    provider_id = await adapter.submit_video(job, [])
    await adapter.poll_video(provider_id)
    assert seen[0] == ("POST", "/api/v1/images", {"model": "fixture/model", "prompt": "test", "n": 1,
                                                     "stream": False, "provider": {"allow_fallbacks": False}})
    assert seen[1][1] == "/api/v1/audio/speech" and seen[1][2]["input"] == "test"
    assert seen[-1][1] == "/api/v1/videos/safe-job"
    assert len(seen) == 4


async def test_redirect_outputs_never_forward_credentials(monkeypatch):
    monkeypatch.setattr(provider.auth, "media_api_key", lambda: "synthetic-key")
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    calls = []
    def handle(req):
        calls.append(str(req.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/secret"})
    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    with pytest.raises(MediaError):
        await adapter.video_content("safe")
    assert len(calls) == 1


async def test_completed_artifact_tampering_is_reported_unavailable(setup_media):
    service, ctx, _, _ = setup_media
    receipt = await service.submit(ctx, request())
    saved = await run_one(service)
    (Path(ctx.workspace) / saved["artifacts"][0]["path"]).write_bytes(b"tampered")
    result = await service.get(ctx, receipt["job_id"])
    assert result["artifacts"][0]["available"] is False


def test_codex_missing_prerequisite_is_explicit_and_no_paid_fallback():
    document = next(d for d in runtime.native_capabilities() if d["backend"] == "codex")
    assert document["operations"] == [] and document["availability"] == "unavailable"
    assert "no paid fallback" in document["availability_reason"]


def test_media_transitions_fences_and_recovery_match_lean():
    from exo.runtime import media_state
    cases = json.loads((Path(__file__).resolve().parents[1] / "formal/media_jobs/cases.json").read_text())
    assert (len(cases["transitions"]) == 81 and len(cases["fences"]) == 18
            and len(cases["recovery"]) == 18 and len(cases["repairs"]) == 18)
    for case in cases["transitions"]:
        assert media_state.transition_allowed(case["source"], case["target"]) == case["allowed"]
    for case in cases["fences"]:
        assert media_state.fenced_write(case["current"], case["supplied"], case["live"]) == case["allowed"]
    for case in cases["recovery"]:
        assert media_state.recovery_action(case["state"], case["known_id"]) == case["action"]
    for case in cases["repairs"]:
        assert media_state.rejection_repair(case["state"], case["confirmed"]) == case["target"]


async def test_deleted_recreated_pin_rejects_old_revision(setup_media):
    service, ctx, _, _ = setup_media
    args = {"name": "anime", "backend": "openrouter", "model": "fixture/image"}
    original = await service.pin_save(ctx, args)
    await service.call(ctx, "delete_media_pin", {"name": "anime", "expected_revision": 1})
    recreated = await service.pin_save(ctx, args)
    assert recreated["revision"] == 3 and recreated["pin_id"] != original["pin_id"]
    with pytest.raises(MediaError, match="conflict"):
        await service.pin_save(ctx, {"name": "anime", "expected_revision": 1, "patch": {"comment": "stale"}}, update=True)


async def test_supervisor_ticks_media_after_requesting_turn_returns(setup_media):
    from exo.runtime.agent_supervisor import AgentSupervisor
    from exo.runtime.background_tasks import BackgroundTasks
    service, ctx, adapter, _ = setup_media
    tasks = BackgroundTasks()
    tasks.start()
    supervisor = AgentSupervisor(maintenance=lambda: service.tick(tasks))
    await supervisor.start()
    try:
        receipt = await service.submit(ctx, request())
        for _ in range(50):
            saved = await service.store.job(receipt["job_id"])
            if saved["state"] == "completed":
                break
            await asyncio.sleep(0.1)
        assert saved["state"] == "completed"
        assert adapter.image.await_count == 1
    finally:
        await supervisor.stop()
        await tasks.drain()


async def test_mcp_tools_send_only_parameters_not_closure_state(monkeypatch):
    from exo.mcp.media_tools import register_media_tools
    registered, seen = {}, []
    class Registry:
        def tool(self):
            def wrap(fn):
                registered[fn.__name__] = fn
                return fn
            return wrap
    class Client:
        def __init__(self, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def post(self, url, *, json, headers):
            seen.append((url, json))
            return httpx.Response(200, json={"items": []})
    monkeypatch.setenv("LOOM_HISTORY_TOKEN", "synthetic-token")
    monkeypatch.setattr(httpx, "Client", Client)
    register_media_tools(Registry(), lambda port: "http")
    assert len(registered) == 15
    json.loads(registered["list_media_pins"]())
    assert seen[0][1] == {"include_shadowed": False, "limit": 30, "offset": 0}
    json.loads(registered["create_media_pin"]("anime", "openrouter", "fixture/image"))
    assert "call" not in seen[-1][1] and "defaults" not in seen[-1][1]


async def test_main_http_wiring_uses_real_capability_without_provider_calls(client, setup_media, monkeypatch):
    import server
    service, ctx, adapter, _ = setup_media
    # Real Main router, real database and capability; isolate just liveness and
    # paid/native adapter seams. A separate case exercises policy admission.
    owner = AsyncMock(return_value=(ctx.requester, ctx.workspace, None, None))
    monkeypatch.setattr(server._hook_item_router, "_chat_presentation_owner", owner)
    # Router captured the owner callable at composition, so use a genuine live
    # synthetic generation for the captured production resolver instead.
    message = await db.add_message(ctx.conversation_id, "assistant", "Synthetic active reply", parent_id=None)
    gate = asyncio.Event()
    task = asyncio.create_task(gate.wait())
    key = (ctx.conversation_id, None, 9001)
    server._active_generations[key] = task
    server._generation_snapshots[key] = {"draft_msg_id": message["id"], "project_dir": ctx.workspace}
    token = issue_scope(ctx.conversation_id, ctx.workspace, run_id=ctx.requester)
    try:
        response = await client.post("/api/media/list_media_pins", json={}, headers={"x-loom-media": token})
        assert response.status_code == 200 and response.json() == {"items": [], "next_offset": None}
        assert (await client.post("/api/media/list_media_jobs", json={})).status_code == 403
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert (await client.post("/api/media/list_media_pins", json={}, headers={"x-loom-media": token})).status_code == 409
        adapter.image.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server._active_generations.pop(key, None)
        server._generation_snapshots.pop(key, None)
        revoke_scope(token)


async def test_branch_ancestry_and_idempotency_do_not_disclose_siblings(setup_media):
    service, ctx, _, _ = setup_media
    root = await db.add_message(ctx.conversation_id, "user", "Root")
    left = await db.add_message(ctx.conversation_id, "assistant", "Left", parent_id=root["id"])
    right = await db.add_message(ctx.conversation_id, "assistant", "Right", parent_id=root["id"])
    later = await db.add_message(ctx.conversation_id, "assistant", "Later", parent_id=left["id"])
    creator = replace(ctx, anchor_id=left["id"])
    receipt = await service.submit(creator, request())
    next_turn = replace(ctx, requester="gen:9002", anchor_id=later["id"])
    assert (await service.get(next_turn, receipt["job_id"]))["job_id"] == receipt["job_id"]
    sibling = replace(next_turn, anchor_id=right["id"])
    with pytest.raises(MediaError, match="outside this branch"):
        await service.get(sibling, receipt["job_id"])
    with pytest.raises(MediaError, match="outside this branch"):
        await service.submit(sibling, request(prompt="Would conflict if visible"))
    assert (await service.call(sibling, "list_media_jobs", {}))["items"] == []


async def test_recursive_native_media_submission_is_rejected(setup_media):
    service, ctx, adapter, _ = setup_media
    child = replace(ctx, child={"image_request": {"prompt": "native worker"}})
    with pytest.raises(MediaError, match="recursively"):
        await service.submit(child, request())
    adapter.image.assert_not_awaited()


async def test_known_video_collection_retries_never_repeat_generation(setup_media, monkeypatch):
    service, ctx, adapter, _ = setup_media
    document = provider.capability({"id": "fixture/video", "supported_durations": [1]}, "video", "/videos/models")
    await service.store.save_capability(document)
    monkeypatch.setattr(runtime.shutil, "which", lambda name: "synthetic-ffprobe")
    adapter.submit_video.return_value = "provider-video-1"
    adapter.poll_video.return_value = {"status": "completed", "usage": {"cost": "0.02"}}
    adapter.video_content.side_effect = [httpx.ReadTimeout("withheld"), b"synthetic content"]
    receipt = await service.submit(ctx, request(model="fixture/video", operation="text_to_video", parameters={"duration_seconds": 1}))
    assert (await run_one(service))["state"] == "running"
    failed_collection = await run_one(service)
    assert failed_collection["state"] == "collecting" and failed_collection["provider_id"] == "provider-video-1"
    assert failed_collection["error"]["retryable"] is True
    collect = AsyncMock()
    monkeypatch.setattr(service, "collect", collect)
    await run_one(service)
    assert adapter.submit_video.await_count == 1
    assert adapter.video_content.await_count == 2
    collect.assert_awaited_once()
    assert (await service.get(ctx, receipt["job_id"]))["state"] == "collecting"


async def test_cancel_during_image_execution_can_complete_too_late(setup_media):
    service, ctx, adapter, _ = setup_media
    started, finish = asyncio.Event(), asyncio.Event()
    async def image(*args):
        started.set()
        await finish.wait()
        return png(), ".png", "0.02"
    adapter.image.side_effect = image
    receipt = await service.submit(ctx, request())
    claimed = await service.store.claim()
    worker = asyncio.create_task(service.work(claimed))
    await asyncio.wait_for(started.wait(), 3)
    cancelled = await service.call(ctx, "cancel_media_job", {"job_id": receipt["job_id"]})
    assert cancelled["state"] == "cancel_requested" and cancelled["cancellation"] == "requested"
    finish.set()
    await worker
    result = await service.get(ctx, receipt["job_id"])
    assert result["state"] == "completed" and result["cancellation"] == "too_late"


def test_conditional_prices_are_not_remote_caps_or_guessed_token_units():
    from exo.runtime.media_service import estimate_price
    image = provider.capability({"id": "fixture/image", "pricing": [
        {"billable": "output_image", "unit": "image", "cost_usd": "0.05"},
        {"billable": "input_image", "unit": "image", "cost_usd": "0.01"}]}, "image", "/images/models")
    assert estimate_price(image, {}, 2) == "0.07"
    assert image["price_lines"][0]["currency"] == "USD"
    image["pricing_stale"] = True
    assert estimate_price(image, {}, 2) is None
    video = provider.capability({"id": "fixture/video", "pricing_skus": {"per-video-second": "0.1", "per-video-second-hd": "0.2"}},
                                "video", "/videos/models")
    assert estimate_price(video, {"duration_seconds": 5}, 0) == "1.0"
    assert estimate_price(video, {}, 0) is None


async def test_byte_stream_order_and_frame_reference_roles(monkeypatch):
    monkeypatch.setattr(provider.auth, "media_api_key", lambda: "synthetic-key")
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    class AudioStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in (b"first", b"second", b"third"):
                yield chunk
    recorded = []
    def handle(req):
        recorded.append(json.loads(req.content))
        if req.url.path.endswith("/audio/speech"):
            return httpx.Response(200, stream=AudioStream(), headers={"content-type": "audio/mpeg"})
        return httpx.Response(202, json={"id": "video-with-frame"})
    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    job = {"selection": {"model": "fixture/model"}, "effective_request": {"prompt": "test", "parameters": {"voice": "speaker"}, "inputs": []}}
    assert (await adapter.speech(job))[0] == b"firstsecondthird"
    job["effective_request"].update(parameters={"duration_seconds": 5}, inputs=[{"asset_id": "a", "role": "first_frame"}])
    await adapter.submit_video(job, [({"mime": "image/png"}, png())])
    assert recorded[-1]["duration"] == 5 and "duration_seconds" not in recorded[-1]
    assert recorded[-1]["frame_images"][0]["frame_type"] == "first_frame"


async def test_bad_provider_bytes_fail_before_a_healthy_generation_can_pass(setup_media):
    service, ctx, adapter, _ = setup_media
    adapter.image.return_value = (b"provider prose is not an image", ".png", "0.02")
    receipt = await service.submit(ctx, request())
    broken = await run_one(service)
    assert broken["state"] == "failed" and not broken["artifacts"]
    assert (await service.get(ctx, receipt["job_id"]))["error"]["category"] == "collection_failed"
    adapter.image.return_value = (png(), ".png", "0.02")
    await service.submit(ctx, request(idempotency_key="healthy-output"))
    healthy = await run_one(service)
    assert healthy["state"] == "completed" and healthy["artifacts"][0]["verified"]


async def test_main_shutdown_barrier_rejects_media_before_persistence(setup_media, monkeypatch):
    import server
    service, ctx, _, _ = setup_media
    monkeypatch.setattr(server._application_state.tasks, "stopping", True)
    with pytest.raises(MediaError, match="shutting down"):
        await server._admit_media_job(ctx, {}, "digest")
    assert await service.store.jobs(ctx) == []


async def test_wrong_database_capability_is_denied_before_owner_lookup(setup_media):
    service, ctx, _, _ = setup_media
    token = issue_scope(ctx.conversation_id, ctx.workspace, run_id=ctx.requester)
    owner = AsyncMock()
    app = FastAPI()
    app.include_router(create_media_router(service=service, owner=owner, source_id=lambda: "different-database"))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            response = await client.post("/api/media/get_media_job", json={"job_id": "unknown"}, headers={"x-loom-media": token})
        assert response.status_code == 403
        owner.assert_not_awaited()
    finally:
        revoke_scope(token)


async def test_later_turn_attaches_verified_media_via_existing_chat_api(client, setup_media):
    import server
    import uuid
    service, ctx, _, _ = setup_media
    first = await db.add_message(ctx.conversation_id, "assistant", "First synthetic reply")
    original = replace(ctx, anchor_id=first["id"])
    receipt = await service.submit(original, request())
    completed = await run_one(service)
    later = await db.add_message(ctx.conversation_id, "assistant", "Later synthetic reply", parent_id=first["id"])
    key = (ctx.conversation_id, first["id"], 9002)
    task = asyncio.create_task(asyncio.Event().wait())
    server._active_generations[key] = task
    server._generation_snapshots[key] = {"draft_msg_id": later["id"], "project_dir": ctx.workspace}
    token = issue_scope(ctx.conversation_id, ctx.workspace, run_id="gen:9002")
    try:
        result = await client.post("/api/media/get_media_job", json={"job_id": receipt["job_id"]}, headers={"x-loom-media": token})
        assert result.status_code == 200 and result.json()["artifacts"][0]["available"]
        path = completed["artifacts"][0]["path"]
        attached = await client.post(f"/api/conversations/{ctx.conversation_id}/chat-items", json={
            "run_id": "gen:9002", "scope_token": token, "request_id": str(uuid.uuid4()), "mode": "attach", "path": path})
        assert attached.status_code == 200, attached.text
        downloaded = await client.get(attached.json()["url"])
        assert downloaded.status_code == 200 and downloaded.content == png()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server._active_generations.pop(key, None)
        server._generation_snapshots.pop(key, None)
        revoke_scope(token)


async def test_provider_money_is_parsed_without_binary_float_rounding(monkeypatch):
    monkeypatch.setattr(provider.auth, "media_api_key", lambda: "synthetic-key")
    raw = b'{"usage":{"cost":100000000000.100001}}'
    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=raw, headers={"content-type": "application/json"})) ))
    report = await adapter.read("GET", "/synthetic-usage")
    assert provider.actual_cost(report) == "100000000000.100001"


async def test_cancel_unsubmitted_does_not_require_saved_credentials(setup_media, monkeypatch):
    service, ctx, adapter, _ = setup_media
    receipt = await service.submit(ctx, request())
    await service.call(ctx, "cancel_media_job", {"job_id": receipt["job_id"]})
    monkeypatch.setattr(provider.auth, "media_api_key", lambda: "")
    assert (await run_one(service))["state"] == "cancelled"
    adapter.image.assert_not_awaited()


async def test_image_parameters_resolve_and_freeze_a_matching_endpoint(setup_media, monkeypatch):
    service, ctx, _, _ = setup_media
    seen = []
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    def handle(req):
        seen.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        if req.method == "GET":
            return httpx.Response(200, json={"endpoints": [
                {"provider_tag": "low-only", "supported_parameters": {"quality": {"type": "enum", "values": ["low"]}}},
                {"provider_tag": "high-only", "supported_parameters": {"quality": {"type": "enum", "values": ["high"]}}}]})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}], "usage": {"cost": "0.01"}})
    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    receipt = await service.submit(ctx, request(parameters={"quality": "high"}))
    assert receipt["selection"]["provider_endpoint"] == "high-only"
    saved = await run_one(service)
    assert saved["state"] == "completed"
    body = next(body for method, _, body in seen if method == "POST")
    assert body["provider"] == {"allow_fallbacks": False, "only": ["high-only"]}
    assert body["quality"] == "high"


async def test_cross_field_defaults_are_rejected_before_pin_persistence(setup_media):
    service, ctx, _, _ = setup_media
    document = provider.capability({"id": "fixture/cross-fields", "supported_parameters": {
        "size": {"type": "enum", "values": ["1K"]}, "resolution": {"type": "enum", "values": ["1K"]},
        "background": {"type": "enum", "values": ["transparent"]}, "output_format": {"type": "enum", "values": ["png", "jpeg"]}}},
        "image", "/images/models")
    await service.store.save_capability(document)
    for defaults in ({"size": "1K", "resolution": "1K"}, {"background": "transparent", "output_format": "jpeg"}):
        with pytest.raises(MediaError, match="defaults"):
            await service.pin_save(ctx, {"name": "bad-defaults", "backend": "openrouter", "model": document["model"], "defaults": defaults})
    assert await service.pin_list(ctx) == []


def music_wave():
    import wave
    audio = BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(b"\0\0" * 8000)
    return audio.getvalue()


def test_audio_collector_preserves_base64_boundaries_and_requires_terminal_evidence():
    from exo.providers.media_audio import AudioCollector
    encoded = base64.b64encode(music_wave()).decode()
    collector = AudioCollector()
    for i in range(0, len(encoded), 7):
        collector.observe(json.dumps({"choices": [{"delta": {"audio": {"data": encoded[i:i+7]}}}]}).encode())
    with pytest.raises(MediaError, match="incomplete"):
        collector.finish()
    collector.observe(b'{"choices":[{"finish_reason":"stop","delta":{}}],"usage":{"cost":0.003}}')
    collector.observe(b"[DONE]")
    assert collector.finish() == (music_wave(), "0.003")


async def test_music_job_uses_distinct_sse_endpoint_and_verified_wave(setup_media, monkeypatch):
    import shutil
    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe prerequisite unavailable; music artifact decoding unverified")
    service, ctx, _, _ = setup_media
    doc = provider.capability({"id": "google/lyria-3-clip-preview"}, "audio", "/models?output_modalities=audio")
    await service.store.save_capability(doc)
    encoded = base64.b64encode(music_wave()).decode()
    events = ["data: " + json.dumps({"choices": [{"delta": {"audio": {"data": encoded[i:i+13]}}}]}) + "\n\n" for i in range(0, len(encoded), 13)]
    events += ['data: {"choices":[{"finish_reason":"stop","delta":{}}],"usage":{"cost":"0.003"}}\n\n', 'data: [DONE]\n\n']
    wire = "".join(events).encode()
    calls = []
    class Fragmented(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(0, len(wire), 19):
                yield wire[i:i+19]
    def handle(req):
        calls.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, stream=Fragmented(), headers={"content-type": "text/event-stream"})
    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    receipt = await service.submit(ctx, request(model=doc["model"], operation="music_generation"))
    saved = await run_one(service)
    assert saved["state"] == "completed" and saved["actual_cost_usd"] == "0.003"
    assert saved["artifacts"][0]["mime"] == "audio/wav" and saved["artifacts"][0]["duration_seconds"] == 1
    assert (Path(ctx.workspace) / saved["artifacts"][0]["path"]).read_bytes() == music_wave()
    assert calls[0][0].endswith("/chat/completions")
    assert calls[0][1]["audio"] == {"format": "wav"} and calls[0][1]["stream"] is True
    assert (await service.get(ctx, receipt["job_id"]))["artifacts"][0]["available"]


def test_audio_modality_does_not_imply_music_or_voice_conversion():
    generic = provider.capability({"id": "fixture/audio"}, "audio", "/models?output_modalities=audio")
    assert generic["operations"] == ["audio_response"]
    music = provider.capability({"id": "google/lyria-3-clip-preview"}, "audio", "/models?output_modalities=audio")
    assert music["operations"] == ["music_generation"] and music["output_types"] == ["audio/wav"]
    assert "voice" not in music["parameter_schema"]["properties"]


async def test_media_uses_dedicated_media_key_and_never_uses_llm_key(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("OPENROUTER_API_KEY=llm-only-secret\n", encoding="utf-8")
    monkeypatch.setattr(provider.auth, "_dotenv_path", lambda: env_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MEDIA_API_KEY", raising=False)
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")

    seen_auth = []

    def handle(req):
        seen_auth.append((req.method, req.url.path, req.headers.get("authorization", "")))
        if req.url.path.endswith("/images/models"):
            return httpx.Response(200, json={"data": [{"id": "fixture/image", "supported_parameters": {
                "quality": {"type": "enum", "values": ["low", "high"]},
                "output_format": {"type": "enum", "values": ["png", "svg"]},
                "input_references": {"type": "boolean"}}}]})
        if req.url.path.endswith("/videos/models") or req.url.path.startswith("/api/v1/models"):
            return httpx.Response(200, json={"data": []})
        if req.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"endpoints": [{"provider_tag": "tag-1", "supported_parameters": {}}]})
        if req.url.path == "/api/v1/key":
            return httpx.Response(200, json={"data": {"usage_weekly": 0, "usage_monthly": 0, "limit": 10, "limit_remaining": 10}})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}], "usage": {"cost": "0.01"}})

    conv = await db.create_conversation("Media key isolation", mode="codex", project_dir=str(tmp_path))
    ctx = MediaContext(conv["id"], str(tmp_path), workspace_key(str(tmp_path)), "gen:9010")
    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    service = MediaService(db, adapter=adapter, authorize=AsyncMock(return_value=True), budget=MediaBudget(tmp_path / "budget.db"))
    await service.store.save_capability(image_doc())

    # Without OPENROUTER_MEDIA_API_KEY, discovery and submission never touch OPENROUTER_API_KEY.
    assert "authorization" not in {k.lower() for k in provider.auth.request_headers("")}
    await service.models(refresh=True)
    assert any(path == "/api/v1/images/models" for _, path, _ in seen_auth)
    assert all("llm-only-secret" not in header and header == "" for _, _, header in seen_auth)
    await service.submit(ctx, request(idempotency_key="no-media-key"))
    failed = await run_one(service)
    assert failed["state"] == "failed"
    assert failed["error"]["category"] == "authentication"
    assert not any(path == "/api/v1/images" for _, path, _ in seen_auth)

    # Configuring OPENROUTER_MEDIA_API_KEY sends only the media key on discovery, /key check, and generation.
    seen_auth.clear()
    env_path.write_text("OPENROUTER_API_KEY=llm-only-secret\nOPENROUTER_MEDIA_API_KEY=media-only-secret\n", encoding="utf-8")
    await service.submit(ctx, request(idempotency_key="with-media-key"))
    completed = await run_one(service)
    assert completed["state"] == "completed"
    assert any(path == "/api/v1/key" for _, path, _ in seen_auth)
    assert any(path == "/api/v1/images" for _, path, _ in seen_auth)
    assert all(header == "Bearer media-only-secret" for _, _, header in seen_auth)


async def test_openrouter_input_limits_gate_by_model_and_endpoint(setup_media, monkeypatch):
    service, ctx, _, _ = setup_media
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")

    # Descriptor parsing covers range, ceiling clamp, boolean fallback, and fail-closed invalid shapes.
    ranged = provider.capability({"id": "fixture/multi", "supported_parameters": {
        "input_references": {"type": "range", "min": 0, "max": 14}}}, "image", "/images/models")
    assert ranged["min_inputs"] == 0 and ranged["max_inputs"] == 14 and "image_edit" in ranged["operations"]
    clamped = provider.capability({"id": "fixture/huge", "supported_parameters": {
        "input_references": {"type": "range", "min": 1, "max": 99}}}, "image", "/images/models")
    assert clamped["min_inputs"] == 1 and clamped["max_inputs"] == provider.MAX_IMAGE_INPUTS
    for bad_desc in ({"type": "range", "min": 0, "max": 0}, {"type": "range"},
                     {"type": "range", "min": 4, "max": 2}, {"type": "range", "min": True, "max": 2},
                     {"type": "unknown"}):
        bad_doc = provider.capability({"id": "fixture/bad", "supported_parameters": {
            "input_references": bad_desc}}, "image", "/images/models")
        assert bad_doc["max_inputs"] == 0 and "image_edit" not in bad_doc["operations"]

    # Endpoint routing picks an endpoint whose max_inputs accommodates the request count.
    posted = []

    def handle(req):
        body = json.loads(req.content) if req.content else None
        if req.method == "POST":
            posted.append(body)
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}], "usage": {"cost": "0.02"}})
        if req.url.path.endswith("/images/models"):
            return httpx.Response(200, json={"data": [{"id": "fixture/multi", "supported_parameters": {
                "input_references": {"type": "boolean"}}}]})
        if req.url.path.endswith("/endpoints"):
            if "two-min" in req.url.path:
                return httpx.Response(200, json={"endpoints": [
                    {"provider_tag": "two-min-only", "supported_parameters": {"input_references": {"type": "range", "min": 2, "max": 4}}},
                ]})
            return httpx.Response(200, json={"endpoints": [
                {"provider_tag": "single-only", "supported_parameters": {"input_references": {"type": "boolean"}}},
                {"provider_tag": "multi-four", "supported_parameters": {"input_references": {"type": "range", "min": 1, "max": 4}}},
            ]})
        if req.url.path.endswith("/videos/models") or req.url.path.startswith("/api/v1/models"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": {}})

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    await service.models(refresh=True)
    # Refreshing model details reconciles top-level max_inputs with provider_endpoints.
    enriched = await service.model("openrouter", "fixture/multi", refresh=True)
    assert enriched["max_inputs"] == 4 and enriched["min_inputs"] == 0

    # When every image_edit endpoint requires at least 2 inputs, text_to_image (0) still works while 1-input edit fails.
    two_min = provider.capability({"id": "fixture/two-min", "supported_parameters": {
        "input_references": {"type": "range", "min": 2, "max": 4}}}, "image", "/images/models")
    assert two_min["min_inputs"] == 2 and two_min["max_inputs"] == 4
    await service.store.save_capability(two_min)
    await service.prepare(ctx, request(model="fixture/two-min", operation="text_to_image"))

    # image_edit-only pins validate against image_edit endpoints instead of failing on text_to_image.
    pin = await service.call(ctx, "create_media_pin", {
        "name": "multi-edit", "backend": "openrouter", "model": "fixture/multi", "operations": ["image_edit"]})
    assert pin["operations"] == ["image_edit"]

    assets = []
    for name in ("ref1.png", "ref2.png", "ref3.png"):
        (Path(ctx.workspace) / name).write_bytes(png())
        assets.append(await service.register_asset(ctx, name))

    receipt = await service.submit(ctx, request(
        model=None, backend=None, pin="multi-edit", operation="image_edit",
        inputs=[{"asset_id": a["asset_id"], "role": "source"} for a in assets],
    ))
    assert receipt["selection"]["provider_endpoint"] == "multi-four"
    saved = await run_one(service)
    assert saved["state"] == "completed"
    assert len(posted[-1]["input_references"]) == 3
    assert posted[-1]["provider"] == {"allow_fallbacks": False, "only": ["multi-four"]}

    with pytest.raises(MediaError, match="No routable image endpoint"):
        await service.submit(ctx, request(
            model="fixture/multi", operation="image_edit", idempotency_key="too-many",
            inputs=[{"asset_id": assets[0]["asset_id"], "role": "source"} for _ in range(5)],
        ))
    with pytest.raises(MediaError, match="No routable image endpoint"):
        await service.prepare(ctx, request(
            model="fixture/two-min", operation="image_edit",
            inputs=[{"asset_id": assets[0]["asset_id"], "role": "source"}],
        ))
    prepared_two = await service.prepare(ctx, request(
        model="fixture/two-min", operation="image_edit",
        inputs=[{"asset_id": assets[0]["asset_id"], "role": "source"},
                {"asset_id": assets[1]["asset_id"], "role": "source"}],
    ))
    assert prepared_two["selection"]["provider_endpoint"] == "two-min-only"


async def test_openrouter_video_frame_roles_and_duplicate_role_checks(setup_media, monkeypatch):
    service, ctx, adapter, _ = setup_media
    monkeypatch.setattr(runtime.shutil, "which", lambda name: "synthetic-ffprobe")

    both = provider.capability({"id": "fixture/vid-both", "supported_durations": [1],
                                "supported_frame_images": ["first_frame", "last_frame"]}, "video", "/videos/models")
    first_only = provider.capability({"id": "fixture/vid-first", "supported_durations": [1],
                                      "supported_frame_images": ["first_frame"]}, "video", "/videos/models")
    last_only = provider.capability({"id": "fixture/vid-last", "supported_durations": [1],
                                     "supported_frame_images": ["last_frame"]}, "video", "/videos/models")
    empty_frames = provider.capability({"id": "fixture/vid-none", "supported_durations": [1],
                                        "supports_image_to_video": True, "supported_frame_images": []}, "video", "/videos/models")
    legacy_flag = provider.capability({"id": "fixture/vid-legacy", "supported_durations": [1],
                                       "supports_image_to_video": True}, "video", "/videos/models")

    assert both["max_inputs"] == 2 and both["reference_roles"] == ["first_frame", "last_frame"]
    assert first_only["max_inputs"] == 1 and first_only["reference_roles"] == ["first_frame"]
    assert "image_to_video" not in last_only["operations"] and last_only["max_inputs"] == 0
    assert "image_to_video" not in empty_frames["operations"]
    assert legacy_flag["max_inputs"] == 1 and legacy_flag["reference_roles"] == ["first_frame"]

    for doc in (both, first_only):
        await service.store.save_capability(doc)

    (Path(ctx.workspace) / "f1.png").write_bytes(png())
    (Path(ctx.workspace) / "f2.png").write_bytes(png())
    a1 = await service.register_asset(ctx, "f1.png")
    a2 = await service.register_asset(ctx, "f2.png")

    with pytest.raises(MediaError, match="repeat frame roles"):
        await service.prepare(ctx, request(
            model="fixture/vid-both", operation="image_to_video", parameters={"duration_seconds": 1},
            inputs=[{"asset_id": a1["asset_id"], "role": "first_frame"},
                    {"asset_id": a2["asset_id"], "role": "first_frame"}],
        ))
    with pytest.raises(MediaError, match="Input count exceeds"):
        await service.prepare(ctx, request(
            model="fixture/vid-first", operation="image_to_video", parameters={"duration_seconds": 1},
            inputs=[{"asset_id": a1["asset_id"], "role": "first_frame"},
                    {"asset_id": a2["asset_id"], "role": "last_frame"}],
        ))

    adapter.submit_video.return_value = "vid-2-frames"
    prepared = await service.prepare(ctx, request(
        model="fixture/vid-both", operation="image_to_video", parameters={"duration_seconds": 1},
        inputs=[{"asset_id": a1["asset_id"], "role": "first_frame"},
                {"asset_id": a2["asset_id"], "role": "last_frame"}],
    ))
    assert len(prepared["assets"]) == 2


async def test_invalid_inputs_rejected_before_endpoint_lookup_and_combined_bytes_bounded(setup_media, monkeypatch):
    service, ctx, _, approve = setup_media
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    network_calls = []

    def handle(req):
        network_calls.append((req.method, req.url.path))
        return httpx.Response(500)

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    for bad in ({"inputs": "not-a-list"},
                {"operation": "text_to_image", "inputs": [{"asset_id": "a", "role": "source"}]},
                {"operation": "image_edit", "inputs": []}):
        with pytest.raises(MediaError):
            await service.prepare(ctx, request(**bad))
    assert network_calls == []

    # Combined multi-input size must fail before approval/admission.
    from exo.runtime import media_files
    (Path(ctx.workspace) / "a.png").write_bytes(png())
    (Path(ctx.workspace) / "b.png").write_bytes(png())
    a1 = await service.register_asset(ctx, "a.png")
    a2 = await service.register_asset(ctx, "b.png")
    doc = provider.capability({"id": "fixture/multi-cap", "supported_parameters": {
        "input_references": {"type": "range", "min": 0, "max": 4}}}, "image", "/images/models")
    await service.store.save_capability(doc)
    service.adapter = AsyncMock()
    monkeypatch.setattr(media_files, "MAX_BYTES", len(png()))
    await service.prepare(ctx, request(model="fixture/multi-cap", operation="image_edit",
                                       inputs=[{"asset_id": a1["asset_id"], "role": "source"}]))
    with pytest.raises(MediaError, match="Combined reference inputs"):
        await service.submit(ctx, request(model="fixture/multi-cap", operation="image_edit", idempotency_key="too-big",
                                          inputs=[{"asset_id": a1["asset_id"], "role": "source"},
                                                  {"asset_id": a2["asset_id"], "role": "source"}]))
    approve.assert_not_awaited()
    assert await service.store.jobs(ctx) == []


async def test_paid_headroom_uses_media_limits_and_handles_precision_and_negative_remaining(monkeypatch):
    from exo.providers import openrouter_client

    # Media weekly limit is independent of LLM weekly limit.
    monkeypatch.setattr(openrouter_client, "budget_limits", lambda: {"weekly_limit_usd": 0.01, "monthly_limit_usd": 0.01})
    monkeypatch.setattr(openrouter_client, "media_budget_limits", lambda: {"weekly_limit_usd": 10.0, "monthly_limit_usd": 40.0})
    monkeypatch.setattr(openrouter_client, "current_key_status", AsyncMock(return_value={
        "usage_weekly": 0.1234567890123456, "usage_monthly": 1.0, "limit": None, "limit_remaining": None}))
    headroom = await runtime.paid_headroom(key="synthetic-media-key")
    assert headroom == "9.8765432109876544"

    # Negative OpenRouter key limit_remaining clamps to 0 instead of raising invalid observation.
    monkeypatch.setattr(openrouter_client, "current_key_status", AsyncMock(return_value={
        "usage_weekly": 1.0, "usage_monthly": 1.0, "limit": 5.0, "limit_remaining": -0.02}))
    assert await runtime.paid_headroom(key="synthetic-media-key") == "0"

    # Zeroed local media limits defer to the OpenRouter key cap, and fail when no key cap exists.
    monkeypatch.setattr(openrouter_client, "media_budget_limits", lambda: {"weekly_limit_usd": 0.0, "monthly_limit_usd": 0.0})
    monkeypatch.setattr(openrouter_client, "current_key_status", AsyncMock(return_value={
        "usage_weekly": 1.0, "usage_monthly": 1.0, "limit": 5.0, "limit_remaining": 4.5}))
    assert await runtime.paid_headroom(key="synthetic-media-key") == "4.5"

    monkeypatch.setattr(openrouter_client, "current_key_status", AsyncMock(return_value={
        "usage_weekly": 1.0, "usage_monthly": 1.0, "limit": None, "limit_remaining": None}))
    with pytest.raises(MediaError, match="observable media budget limit"):
        await runtime.paid_headroom(key="synthetic-media-key")


async def test_estimate_reports_admission_headroom_and_liabilities(setup_media, monkeypatch):
    service, ctx, _, _ = setup_media
    estimate = await service.call(ctx, "estimate_media_job", {"request": request(max_cost_usd="1.00")})
    admission = estimate["admission"]
    assert admission["status"] == "admitted"
    assert admission["provider_headroom_usd"] == "10"
    assert admission["outstanding_liabilities_usd"] == "0"
    assert admission["suggested_max_cost_usd"] == "9.99"
    assert admission["requested_ceiling_usd"] is not None
    assert "fits" in admission["reason"]

    estimate = await service.call(ctx, "estimate_media_job", {"request": request(max_cost_usd=None)})
    admission = estimate["admission"]
    assert admission["status"] == "ceiling_required"
    assert admission["suggested_max_cost_usd"] == "9.99"

    service.budget.reserve("held", "fixture-key-never-print", "9.95", "10")
    estimate = await service.call(ctx, "estimate_media_job", {"request": request(max_cost_usd="0.10")})
    admission = estimate["admission"]
    assert admission["status"] == "ceiling_too_high"
    assert admission["outstanding_liabilities_usd"] == "9.95"
    assert admission["suggested_max_cost_usd"] == "0.04"
    assert "at most $0.04" in admission["reason"]

    estimate = await service.call(ctx, "estimate_media_job", {"request": request(max_cost_usd="0.04")})
    assert estimate["admission"]["status"] == "admitted"

    monkeypatch.setattr(runtime, "paid_headroom", AsyncMock(return_value="2"))
    estimate = await service.call(ctx, "estimate_media_job", {"request": request(max_cost_usd="0.10")})
    admission = estimate["admission"]
    assert admission["status"] == "no_headroom"
    assert admission["suggested_max_cost_usd"] is None


async def test_budget_refusal_explains_available_ceiling(setup_media):
    service, ctx, adapter, _ = setup_media
    service.budget.reserve("held", "fixture-key-never-print", "9.95", "10")
    await service.submit(ctx, request(max_cost_usd="0.10"))
    saved = await run_one(service)
    assert saved["state"] == "failed"
    assert saved["error"]["category"] == "budget_exceeded"
    message = saved["error"]["message"]
    assert "already outstanding against $10" in message
    assert "$9.95" in message
    assert "at most $0.04" in message
    assert "new idempotency_key" in message
    adapter.image.assert_not_awaited()


def test_budget_outstanding_is_read_only_and_reconciles(tmp_path):
    budget = MediaBudget(tmp_path / "budget.db")
    assert budget.outstanding("synthetic-key") == "0"
    budget.reserve("job", "synthetic-key", "0.10", "1")
    assert budget.outstanding("synthetic-key") == "0.10"
    budget.settle("job", None)
    assert budget.outstanding("synthetic-key") == "0.10"
    budget.settle("job", "0.05")
    assert budget.outstanding("synthetic-key") == "0"
    with budget.connection() as conn:
        assert conn.execute("SELECT amount,actual,status FROM liabilities WHERE job_id='job'").fetchone() == (
            "0.05", "0.05", "settled",
        )
    budget.reconcile("job", "evidence")
    assert budget.outstanding("synthetic-key") == "0"
    with budget.connection() as conn:
        assert conn.execute("SELECT status FROM liabilities WHERE job_id='job'").fetchone() == ("reconciled",)


async def test_settled_jobs_do_not_double_count_against_live_headroom(setup_media, monkeypatch):
    service, ctx, adapter, _ = setup_media
    adapter.image.return_value = (png(), ".png", "0.08")
    monkeypatch.setattr(runtime, "paid_headroom", AsyncMock(return_value="0.15"))

    for i in range(3):
        await service.submit(ctx, request(idempotency_key=f"settled-{i}", max_cost_usd="0.10"))
        saved = await run_one(service)
        assert saved["state"] == "completed"
        assert saved["cost_status"] == "known"
        assert saved["actual_cost_usd"] == "0.08"

    # Cumulative settled cost ($0.24) exceeds remaining live headroom ($0.15),
    # which already reflects OpenRouter's key usage; it must not double-count.
    estimate = await service.call(ctx, "estimate_media_job", {"request": request(max_cost_usd="0.10")})
    assert estimate["admission"]["outstanding_liabilities_usd"] == "0"
    assert estimate["admission"]["status"] == "admitted"


async def test_image_endpoints_prefer_google_ai_studio_before_vertex(setup_media, monkeypatch):
    service, ctx, _, _ = setup_media
    seen = []
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")

    def handle(req):
        body = json.loads(req.content) if req.content else None
        seen.append((req.method, req.url.path, body))
        if req.method == "GET":
            return httpx.Response(200, json={"endpoints": [
                {"provider_tag": "google-vertex/global", "supported_parameters": {
                    "resolution": {"type": "enum", "values": ["1K", "4K"]},
                }},
                {"provider_tag": "google-ai-studio", "supported_parameters": {
                    "resolution": {"type": "enum", "values": ["1K"]},
                }},
            ]})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}], "usage": {"cost": "0.01"}})

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    preferred = await service.submit(ctx, request(parameters={"resolution": "1K"}, idempotency_key="prefer-ai-studio"))
    assert preferred["selection"]["provider_endpoint"] == "google-ai-studio"
    saved = await run_one(service)
    assert saved["state"] == "completed"
    posted = [body for method, _, body in seen if method == "POST"]
    assert posted[-1]["provider"] == {"allow_fallbacks": False, "only": ["google-ai-studio"]}

    # When google-ai-studio lacks a requested option, another matching endpoint still works.
    fallback = await service.submit(ctx, request(parameters={"resolution": "4K"}, idempotency_key="fallback-vertex"))
    assert fallback["selection"]["provider_endpoint"] == "google-vertex/global"


async def test_rate_limit_burst_does_not_jam_budget_and_retries_with_new_key(setup_media, monkeypatch):
    service, ctx, _, _ = setup_media
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    monkeypatch.setattr(runtime, "paid_headroom", AsyncMock(return_value="0.15"))
    attempts = []

    def handle(req):
        if req.method == "GET":
            return httpx.Response(200, json={"endpoints": [{"provider_tag": "synthetic", "supported_parameters": {}}]})
        attempts.append(json.loads(req.content)["prompt"])
        if len(attempts) <= 2:
            return httpx.Response(429, json={"error": "rate limit"})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}], "usage": {"cost": "0.03"}})

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    first = await service.submit(ctx, request(idempotency_key="rate-1", max_cost_usd="0.10"))
    second = await service.submit(ctx, request(idempotency_key="rate-2", max_cost_usd="0.10"))

    saved_first = await run_one(service)
    assert saved_first["state"] == "failed"
    assert saved_first["cost_status"] == "rejection_released"
    assert saved_first["error"]["category"] == "rate_limited"
    assert saved_first["error"]["retryable"] is True
    assert saved_first["error"]["duplicate_risk"] is False
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0"

    saved_second = await run_one(service)
    assert saved_second["state"] == "failed"
    assert saved_second["cost_status"] == "rejection_released"
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0"

    # Reusing the failed job's idempotency key deduplicates without another POST.
    assert (await service.submit(ctx, request(idempotency_key="rate-1", max_cost_usd="0.10")))["job_id"] == first["job_id"]
    assert len(attempts) == 2

    # Retrying with a new idempotency key succeeds immediately under the tight $0.15 limit.
    third = await service.submit(ctx, request(idempotency_key="rate-3", max_cost_usd="0.10"))
    saved_third = await run_one(service)
    assert saved_third["job_id"] == third["job_id"]
    assert saved_third["state"] == "completed"
    assert saved_third["actual_cost_usd"] == "0.03"
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0"
    assert len(attempts) == 3


async def test_rate_limit_across_video_speech_audio_headroom_and_cancel_race(setup_media, monkeypatch):
    service, ctx, _, _ = setup_media
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")
    monkeypatch.setattr(runtime.shutil, "which", lambda name: "synthetic-ffprobe")
    video_doc = provider.capability({"id": "fixture/video", "supported_durations": [1]}, "video", "/videos/models")
    speech_doc = provider.capability({"id": "fixture/speech"}, "speech", "/models?output_modalities=speech")
    music_doc = provider.capability({"id": "google/lyria-3-clip-preview"}, "audio", "/models?output_modalities=audio")
    for doc in (video_doc, speech_doc, music_doc):
        await service.store.save_capability(doc)

    # 1. Submission 429 on video, speech, and chat-audio all release reservations cleanly.
    def reject_429(req):
        if req.url.path == "/api/v1/key":
            return httpx.Response(200, json={"data": {"usage_weekly": 0, "usage_monthly": 0, "limit": 10, "limit_remaining": 10}})
        return httpx.Response(429, json={"error": "rate limit"})

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(reject_429)))
    for key_id, extra in (
        ("vid-429", {"model": "fixture/video", "operation": "text_to_video", "parameters": {"duration_seconds": 1}}),
        ("speech-429", {"model": "fixture/speech", "operation": "speech_synthesis", "parameters": {"voice": "alloy"}}),
        ("audio-429", {"model": "google/lyria-3-clip-preview", "operation": "music_generation"}),
    ):
        await service.submit(ctx, request(idempotency_key=key_id, **extra))
        saved = await run_one(service)
        assert saved["state"] == "failed"
        assert saved["cost_status"] == "rejection_released"
        assert saved["error"]["category"] == "rate_limited"
        assert saved["error"]["duplicate_risk"] is False
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0"

    # 2. Polling/content 429 after video acceptance keeps provider_id and reservation intact.
    def poll_429(req):
        if req.method == "POST" and req.url.path.endswith("/videos"):
            return httpx.Response(202, json={"id": "vid-accepted-1"})
        return httpx.Response(429, json={"error": "poll rate limit"})

    service.adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(poll_429)))
    await service.submit(ctx, request(idempotency_key="vid-poll-429", model="fixture/video",
                                      operation="text_to_video", parameters={"duration_seconds": 1}))
    running = await run_one(service)
    assert running["state"] == "running" and running["provider_id"] == "vid-accepted-1"
    polled = await run_one(service)
    assert polled["state"] == "running" and polled["poll_failures"] == 1
    assert polled["cost_status"] == "reserved"
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0.10"
    service.budget.reconcile(polled["job_id"], "test cleanup")

    # 3. Cancellation racing with an HTTP 429 submission still releases the reservation.
    started, release_response = asyncio.Event(), asyncio.Event()

    async def slow_429_image(*args):
        started.set()
        await release_response.wait()
        raise provider.OpenRouterSubmissionRejected(429)

    mock_adapter = AsyncMock()
    mock_adapter.image.side_effect = slow_429_image
    service.adapter = mock_adapter
    race = await service.submit(ctx, request(idempotency_key="cancel-race-429"))
    claimed = await service.store.claim()
    worker = asyncio.create_task(service.work(claimed))
    await asyncio.wait_for(started.wait(), 3)
    await service.call(ctx, "cancel_media_job", {"job_id": race["job_id"]})
    release_response.set()
    await worker
    raced = await service.get(ctx, race["job_id"])
    assert raced["state"] == "failed"
    assert raced["cost_status"] == "rejection_released"
    assert raced["error"]["category"] == "rate_limited"
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0"


async def test_paid_headroom_429_fails_before_reserving(tmp_path, monkeypatch):
    conv = await db.create_conversation("Headroom 429", mode="codex", project_dir=str(tmp_path))
    ctx = MediaContext(conv["id"], str(tmp_path), workspace_key(str(tmp_path)), "gen:9011")
    monkeypatch.setattr(provider.auth, "media_api_key", lambda: "fixture-key-never-print")
    monkeypatch.setattr(provider.auth, "base_url", lambda: "https://synthetic.invalid/api/v1")

    def handle(req):
        if req.url.path.endswith("/endpoints"):
            return httpx.Response(200, json={"endpoints": [{"provider_tag": "synthetic", "supported_parameters": {}}]})
        return httpx.Response(429, json={"error": "key rate limit"})

    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    service = MediaService(db, adapter=adapter, authorize=AsyncMock(return_value=True), budget=MediaBudget(tmp_path / "budget.db"))
    await service.store.save_capability(image_doc())
    await service.submit(ctx, request(idempotency_key="key-429"))
    failed = await run_one(service)
    assert failed["state"] == "failed"
    assert failed["cost_status"] == "not_reserved"
    assert failed["error"]["category"] == "rate_limited"
    assert failed["error"]["retryable"] is True
    assert service.budget.outstanding("fixture-key-never-print") == "0"


async def test_legacy_mixed_400_and_429_repair_unblocks_waiting_job_in_single_tick(setup_media, monkeypatch):
    service, ctx, adapter, _ = setup_media
    monkeypatch.setattr(runtime, "paid_headroom", AsyncMock(return_value="0.25"))

    stuck = []
    for key_id, status, category in (
        ("old-400", 400, "provider_rejected"),
        ("old-429", 429, "rate_limited"),
    ):
        receipt = await service.submit(ctx, request(idempotency_key=key_id, max_cost_usd="0.10"))
        job = await service.store.claim()
        service.budget.reserve(job["job_id"], provider.auth.media_api_key(), "0.10", "10")
        await service.store.change(job["job_id"], job["fence"], "submitting", submission_started=True,
                                   reserved_cost_usd="0.10", cost_status="reserved")
        await service.store.change(job["job_id"], job["fence"], "submission_unknown", error={
            "category": category,
            "message": f"OpenRouter returned HTTP {status}; provider payload withheld",
            "retryable": status == 429,
            "duplicate_risk": False,
        })
        stuck.append((receipt["job_id"], status))

    assert service.budget.outstanding(provider.auth.media_api_key()) == "0.20"
    waiting = await service.submit(ctx, request(idempotency_key="after-jam", max_cost_usd="0.15"))

    from exo.runtime.background_tasks import BackgroundTasks
    tasks = BackgroundTasks()
    tasks.start()
    try:
        # One tick repairs both stuck rejections before claiming and spawning the waiting job.
        await service.tick(tasks)
        assert service.budget.outstanding(provider.auth.media_api_key()) == "0"
        if tasks.tasks:
            await asyncio.wait_for(asyncio.gather(*list(tasks.tasks)), timeout=5)
    finally:
        await tasks.drain()

    for job_id, status in stuck:
        repaired = await service.get(ctx, job_id)
        assert repaired["state"] == "failed"
        assert repaired["cost_status"] == "rejection_released"
        with service.budget.connection() as conn:
            note = conn.execute("SELECT evidence FROM reconciliations WHERE job_id=?", (job_id,)).fetchone()
        assert note and f"HTTP {status}" in note[0]

    completed = await service.get(ctx, waiting["job_id"])
    assert completed["state"] == "completed"
    assert adapter.image.await_count == 1
    assert service.budget.outstanding(provider.auth.media_api_key()) == "0"
