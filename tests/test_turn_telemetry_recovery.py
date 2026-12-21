"""Exact-draft liveness recovery and persisted provider measurements."""
from exo.workspace import turn_preparation
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exo.core import database as db
import server
from exo.runtime.event_router import SubscriptionRouter
from exo.runtime.generation_timing import (
    GenerationTiming, get_current_timing, mark_current, use_generation_timing,
)


async def test_generation_timings_follow_real_snapshot_draft_and_lease(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    document = workspace / "example.txt"
    document.write_text("before", encoding="utf-8")
    monkeypatch.setenv("LOOM_WORKSPACE_RECOVERY_DIR", str(tmp_path / "recovery"))
    conv = await db.create_conversation("Timing integration", mode="claude", project_dir=str(workspace))
    user = await db.add_message(conv["id"], "user", "private prompt")
    records, snapshots = [], []
    real_capture = turn_preparation.capture_workspace_snapshot

    def capture(*args, **kwargs):
        snapshot = real_capture(*args, **kwargs)
        snapshots.append(snapshot)
        return snapshot

    def timing(conv_id, parent_id, generation_id, thread_id):
        return GenerationTiming({"conversation_id": conv_id, "parent_id": parent_id,
                                 "run_id": f"gen:{generation_id}", "loom_thread_id": thread_id},
                                sink=records.append)

    async def provider(websocket, conv_id, payload):
        assert snapshots and snapshots[0] is not None
        assert await db.get_live_generation_lease(conv_id)
        draft = await server._create_generation_draft(conv_id, await db.get_conversation(conv_id), user["id"])
        # Adapters mark through the task binding, without a reference to Main.
        mark_current("turn_submitted")
        await db.update_message_content(draft["id"], content="retained answer", turn_lifecycle_state="completed")
        first = await server._record_first_response(conv_id, draft["id"], asyncio.current_task()._gen_key,
                                                    time.time(), None)
        await server._record_first_response(conv_id, draft["id"], None, time.time(), first)
        document.write_text("after", encoding="utf-8")

    monkeypatch.setattr(server, "_new_generation_timing", timing)
    monkeypatch.setattr(server.config, "turn_start_snapshot", True)
    monkeypatch.setattr(turn_preparation, "capture_workspace_snapshot", capture)
    monkeypatch.setattr(server, "_handle_generation", provider)
    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    previous_background = set(server._application_tasks.tasks)
    key, task = await server._launch_generation_task(None, conv["id"], {"parent_id": user["id"], "loom_thread_id": "timing-thread"})
    try:
        await task
    finally:
        # Done callbacks schedule idle/queue work. Drain this run's real work
        # before fixture DB teardown, including when an assertion later fails.
        await asyncio.sleep(0)
        owned = server._application_tasks.tasks - previous_background
        if owned:
            await asyncio.wait_for(asyncio.gather(*owned), timeout=5)
    stages = [r["stage"] for r in records]
    assert stages == ["launch_admitted", "task_started", "safety_capture", "turn_submitted",
                      "first_provider_event", "provider_handler", "finalize",
                      "provider_exit_acknowledged", "lease_released"]
    assert get_current_timing() is None
    assert all(r["identity"] == {"conversation_id": conv["id"], "parent_id": user["id"],
                                 "run_id": f"gen:{key[2]}", "loom_thread_id": "timing-thread"} for r in records)
    assert all(r["status"] == "ok" and r["elapsed_ms"] >= 0 for r in records)
    assert not await db.get_live_generation_lease(conv["id"])
    assert (await db.get_message(task._draft_msg_id))["content"] == "retained answer"
    assert document.read_text(encoding="utf-8") == "after"
    reports = [call.args[1] for call in server._ws_send.call_args_list if call.args[1].get("changed_count")]
    assert reports, "Production recovery finalization must observe the actual file change"
    import json
    serialized = json.dumps(records)
    assert all(secret not in serialized for secret in ["private prompt", "retained answer", str(workspace), "example.txt"])


@pytest.mark.parametrize("failure,status", [(RuntimeError("private"), "error"), (asyncio.CancelledError(), "cancelled")])
async def test_timed_await_preserves_failure_and_cancellation(failure, status):
    records = []
    task = asyncio.current_task()
    task._generation_timing = GenerationTiming({"run_id": "gen:failure"}, sink=records.append)
    async def operation():
        raise failure
    try:
        with pytest.raises(type(failure)) as error:
            await server._generation_timed_await("safety_capture", operation())
        assert error.value is failure
        assert records[0]["status"] == status
    finally:
        del task._generation_timing


def test_generation_timing_monotonic_independent_spans_and_milestones(monkeypatch):
    import json

    records = []
    now = [100.0]
    monkeypatch.setattr(time, "time", lambda: pytest.fail("timing must not use wall clock"))
    timing = GenerationTiming({"run_id": "gen:7"}, clock=lambda: now[0], sink=records.append)
    timing.mark("launch_admitted")
    now[0] = 101.0
    with timing.span("provider_handler"):
        now[0] = 102.0
        with timing.span("finalize"):
            now[0] = 103.0
        timing.mark("first_provider_event")
        now[0] = 104.0
    assert [r["stage"] for r in records] == [
        "launch_admitted", "finalize", "first_provider_event", "provider_handler",
    ]
    assert records[0]["elapsed_ms"] == 0
    assert records[0]["kind"] == "milestone" and "duration_ms" not in records[0]
    assert records[1]["duration_ms"] == 1000
    assert records[3]["duration_ms"] == 3000  # Includes the nested span, not their sum.
    assert records[3]["elapsed_ms"] == 4000
    assert records[3]["kind"] == "span"
    assert all(r["status"] == "ok" for r in records)
    assert json.loads(json.dumps(records)) == records
    assert not any(r["stage"] == "provider_exit_acknowledged" for r in records)


@pytest.mark.parametrize("exception,status", [
    (RuntimeError("private failure text"), "error"),
    (asyncio.CancelledError("private cancellation text"), "cancelled"),
    (KeyboardInterrupt("private interruption text"), "error"),
])
def test_generation_timing_preserves_original_baseexception(exception, status):
    import json

    records = []
    ticks = iter([0.0, 2.0, 5.0])
    timing = GenerationTiming({"run_id": "gen:7"}, clock=lambda: next(ticks), sink=records.append)
    with pytest.raises(type(exception)) as caught:
        with timing.span("provider_handler"):
            raise exception
    assert caught.value is exception
    assert records[0]["status"] == status
    assert records[0]["duration_ms"] == 3000
    assert records[0]["elapsed_ms"] == 5000
    assert "private" not in json.dumps(records)


@pytest.mark.parametrize("sink_exception", [RuntimeError("sink failed"), asyncio.CancelledError()])
def test_generation_timing_sink_failure_does_not_change_generation(sink_exception):
    def broken_sink(record):
        raise sink_exception

    timing = GenerationTiming({"run_id": "gen:7"}, clock=lambda: 0.0, sink=broken_sink)
    timing.mark("task_started")
    with timing.span("safety_capture"):
        pass
    original = asyncio.CancelledError("original cancellation")
    with pytest.raises(asyncio.CancelledError) as caught:
        with timing.span("provider_handler"):
            raise original
    assert caught.value is original


def test_generation_timing_identity_is_immutable_and_records_are_detached():
    import json
    from dataclasses import FrozenInstanceError

    identity = {"instance_id": "loom-fixture", "conversation_id": 42,
                "run_id": "gen:7", "parent_id": None, "loom_thread_id": "thread-8"}
    expected = dict(identity)
    records = []
    timing = GenerationTiming(identity, clock=lambda: 0.0, sink=records.append)
    identity["run_id"] = "gen:other"
    with pytest.raises(TypeError):
        timing.identity["run_id"] = "gen:other"
    with pytest.raises(FrozenInstanceError):
        timing.identity = {}
    timing.mark("task_started")
    assert json.loads(json.dumps(records[0]["identity"])) == expected
    records[0]["identity"]["run_id"] = "gen:mutated-by-sink"
    timing.mark("lease_released")
    assert records[1]["identity"] == expected
    assert set(records[1]) == {"event", "kind", "identity", "stage", "status", "elapsed_ms"}


@pytest.mark.parametrize("identity", [
    {"prompt": "private"}, {"model_output": "private"}, {"path": "C:/private"},
    {"run_id": "a prompt with spaces"}, {"run_id": "C:/private"},
    {"run_id": "x" * 129}, {"conversation_id": True}, {"parent_id": -1},
    {"run_id": {"text": "private"}},
])
def test_generation_timing_rejects_non_identity_payload(identity):
    with pytest.raises(ValueError):
        GenerationTiming(identity)


def test_generation_timing_rejects_arbitrary_stage_status_and_payload():
    records = []
    timing = GenerationTiming({}, sink=records.append)
    with pytest.raises(ValueError):
        timing.mark("private prompt text")
    with pytest.raises(ValueError):
        timing.mark("task_started", status="exception text")
    with pytest.raises(ValueError):
        with timing.span("private model output"):
            pytest.fail("invalid stage must not enter body")
    with pytest.raises(TypeError):
        timing.mark("task_started", prompt="private")
    assert records == []


async def test_generation_timing_context_isolation_for_concurrent_runs():
    records = []
    release = asyncio.Event()
    entered = [asyncio.Event(), asyncio.Event()]
    timings = [GenerationTiming({"run_id": f"gen:{i}"}, clock=lambda: 0.0, sink=records.append)
               for i in range(2)]
    assert get_current_timing() is None

    async def run(index):
        timing = timings[index]
        with use_generation_timing(timing):
            entered[index].set()
            await release.wait()
            assert get_current_timing() is timing
            get_current_timing().mark("first_provider_event")
            with use_generation_timing(timings[1 - index]):
                assert get_current_timing() is timings[1 - index]
            assert get_current_timing() is timing
        assert get_current_timing() is None

    tasks = [asyncio.create_task(run(i)) for i in range(2)]
    await asyncio.gather(*(event.wait() for event in entered))
    assert get_current_timing() is None
    release.set()
    await asyncio.gather(*tasks)
    assert {r["identity"]["run_id"] for r in records} == {"gen:0", "gen:1"}
    with pytest.raises(RuntimeError):
        with use_generation_timing(timings[0]):
            raise RuntimeError("fixture")
    assert get_current_timing() is None


@pytest.mark.parametrize("state", ["completed", "interrupted", "cancelled", "failed", None])
async def test_probe_recovers_only_persisted_terminal_on_cursor_branch(monkeypatch, state):
    conv = await db.create_conversation("Probe fixture")
    user = await db.add_message(conv["id"], "user", "fixture")
    draft = await db.add_message(conv["id"], "assistant", "retained", parent_id=user["id"])
    queued = await db.add_message(conv["id"], "user", "queued", parent_id=draft["id"])
    await db.update_message_content(draft["id"], generation_ms=2500, turn_lifecycle_state=state)
    cursor = {"leaf_message_id": queued["id"], "thread_id": "fixture-thread"}
    monkeypatch.setattr(db, "get_client_loom_cursor", AsyncMock(return_value=cursor))
    # Another run remains active; it is never completion authority for ours.
    monkeypatch.setattr(server, "_active_generations", {(conv["id"], user["id"], 8): SimpleNamespace(done=lambda: False)})
    monkeypatch.setattr(server, "_generation_snapshots", {})
    sock = SimpleNamespace(_client_instance_id="page", send_json=AsyncMock())
    probe = {"run_id": "gen:7", "draft_msg_id": draft["id"]}
    await server._probe_followed_generation(sock, conv["id"], probe)
    event = sock.send_json.call_args.args[0]
    assert event["type"] == "generation_terminal"
    assert event["run_id"] == "gen:7" and event["message"]["id"] == draft["id"]
    assert cursor == {"leaf_message_id": queued["id"], "thread_id": "fixture-thread"}
    sock.send_json.reset_mock()
    cursor["leaf_message_id"] = user["id"]  # Moved away: no private content replay.
    await server._probe_followed_generation(sock, conv["id"], probe)
    await server._probe_followed_generation(sock, conv["id"] + 1, probe)
    await server._probe_followed_generation(sock, conv["id"], {**probe, "run_id": "gen:invalid"})
    sock.send_json.assert_not_called()


async def test_probe_does_not_invent_completion_or_reuse_another_draft(monkeypatch):
    conv = await db.create_conversation("Probe active fixture")
    draft = await db.add_message(conv["id"], "assistant", "partial")
    sock = SimpleNamespace(_client_instance_id="page", send_json=AsyncMock())
    monkeypatch.setattr(server, "_active_generations", {})
    monkeypatch.setattr(server, "_generation_snapshots", {})
    await server._probe_followed_generation(sock, conv["id"], {"run_id": "gen:7", "draft_msg_id": draft["id"]})
    sock.send_json.assert_not_called()  # No terminal evidence, even with an empty registry.

    key = (conv["id"], None, 7)
    monkeypatch.setattr(server, "_active_generations", {key: SimpleNamespace(done=lambda: False)})
    monkeypatch.setattr(server, "_generation_snapshots", {key: {"draft_msg_id": draft["id"]}})
    allowed = AsyncMock(return_value=True)
    snapshot = AsyncMock()
    monkeypatch.setattr(server, "_websocket_can_subscribe_run", allowed)
    monkeypatch.setattr(server, "_send_active_gen_state", snapshot)
    router = SubscriptionRouter()
    class Socket:
        pass
    sock = Socket()
    router.register(sock, conv["id"])
    monkeypatch.setattr(server, "_event_router", router)
    await server._probe_followed_generation(sock, conv["id"], {"run_id": "gen:7", "draft_msg_id": draft["id"]})
    assert router.subscriptions(sock) == {"gen:7"}
    snapshot.assert_awaited_once()
    await server._probe_followed_generation(sock, conv["id"], {"run_id": "gen:7", "draft_msg_id": draft["id"]})
    snapshot.assert_awaited_once()  # No whole-history polling on a healthy stream.


@pytest.mark.parametrize("first", ["text", "thinking", "none"])
async def test_weave_first_output_and_usage_survive_finalization(monkeypatch, first):
    conv = await db.create_conversation("Local telemetry fixture", mode="weave")
    await db.update_conversation_fields(conv["id"], system_only=1, system_prompt="Fixture")
    conv = await db.get_conversation(conv["id"])
    user = await db.add_message(conv["id"], "user", "fixture")
    sent = []
    async def send(cid, payload):
        sent.append(payload)
    async def stream(*args, **kwargs):
        yield {"type": "thinking_start"}
        yield {"type": "thinking_delta", "text": ""}
        yield ""
        assert not any(e["type"] == "first_token" for e in sent)
        await asyncio.sleep(.015)
        if first != "none":
            yield {"type": "thinking_delta", "text": "reasoning"} if first == "thinking" else "answer"
            measured = next(e["elapsed_ms"] for e in sent if e["type"] == "first_token")
            assert measured >= 10
            await asyncio.sleep(.015)
            yield " final"
        yield {"type": "usage", "input_tokens": 1234, "output_tokens": 56}
    # Weave dispatches through its runtime; retain real event/persistence
    # handling while replacing only the local model transport.
    from tests.test_api import _mock_weave_writer
    _mock_weave_writer(monkeypatch, stream)
    monkeypatch.setattr(server, "_ws_send", send)
    monkeypatch.setattr('exo.context.context_manager.update_rolling_summary', AsyncMock())
    await server._handle_weave_generation(None, conv["id"], conv, {"action": "generate", "parent_id": user["id"]})
    children = await db.get_children(user["id"])
    first_events = [e for e in sent if e["type"] == "first_token"]
    if first == "none":
        assert first_events == []
    else:
        assert len(first_events) == 1
        message = next(m for m in children if m["role"] == "assistant")
        assert message["time_to_first_token_ms"] == first_events[0]["elapsed_ms"]
        assert message["generation_ms"] >= message["time_to_first_token_ms"]
        assert message["turn_input_tokens"] == 1234 and message["turn_output_tokens"] == 56


async def test_first_response_is_persisted_once_and_survives_interrupt(monkeypatch):
    conv = await db.create_conversation("Timing fixture")
    draft = await db.add_message(conv["id"], "assistant", "partial")
    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    first_ms = await server._record_first_response(conv["id"], draft["id"], None, time.time() - 1, None)
    assert await server._record_first_response(conv["id"], draft["id"], None, time.time() - 9, first_ms) == first_ms
    await db.update_message_content(draft["id"], turn_input_tokens=1200, turn_output_tokens=20)
    monkeypatch.setattr(server, "_generation_stop_disposition", lambda: "interrupt")
    await server._finalize_user_stopped_generation(conv["id"], draft["id"], partial_text="partial", generation_ms=2000)
    message = await db.get_message(draft["id"])
    assert message["time_to_first_token_ms"] == first_ms
    assert message["turn_input_tokens"] == 1200 and message["turn_output_tokens"] == 20


async def test_nonstreaming_ooda_records_response_arrival_without_changing_generation(monkeypatch):
    conv = await db.create_conversation("OODA telemetry fixture", mode="weave")
    user = await db.add_message(conv["id"], "user", "fixture")
    async def sync(*args, **kwargs):
        await asyncio.sleep(.015)
        return "<ooda><observe>Fixture only</observe><orient>No tools needed</orient><decide>Answer</decide></ooda>\nFixture answer", {"input_tokens": 100, "output_tokens": 20}
    monkeypatch.setattr(server, "sync_chat", sync)
    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    monkeypatch.setattr('exo.context.context_manager.update_rolling_summary', AsyncMock())
    await server._handle_ooda_generation(None, conv["id"], conv, {"action": "generate", "parent_id": user["id"]})
    message = next(m for m in await db.get_children(user["id"]) if m["role"] == "assistant")
    assert message["content"] == "Fixture answer"
    assert message["time_to_first_token_ms"] >= 10
    assert message["generation_ms"] >= message["time_to_first_token_ms"]
    assert message["turn_input_tokens"] == 100


@pytest.mark.parametrize("harness", ["codex", "goose"])
async def test_interrupted_adapter_keeps_already_reported_tokens(monkeypatch, tmp_path, harness):
    conv = await db.create_conversation("Interrupted telemetry fixture", mode=harness, project_dir=str(tmp_path))
    model = "codex-gpt-5.6-sol" if harness == "codex" else "goose:openrouter:z-ai/glm-5.3-flash"
    # Adapter-only test: scheduling/leases are tested separately.
    await db.update_conversation_fields(conv["id"], cc_model=model, parallel_agents_enabled=True)
    user = await db.add_message(conv["id"], "user", "bounded fixture")
    class Proc:
        pid = 999991
        returncode = 0
        async def wait(self):
            return 0
    async def launch(*args, **kwargs):
        async def events():
            yield {"type": "session_info", "session_id": "fixture-session"}
            yield {"type": "text_delta", "text": "partial result"}
            yield {"type": "usage", "input_tokens": 1234, "output_tokens": 56}
            raise asyncio.CancelledError()
        return Proc(), events()
    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    monkeypatch.setattr(server, "_generation_stop_disposition", lambda: "interrupt")
    monkeypatch.setattr(server.config, "enable_goose", True)
    adapter = server.codex_client if harness == "codex" else server.goose_client
    monkeypatch.setattr(adapter, "run_" + harness, launch)
    monkeypatch.setattr(adapter, "cancel_" + harness, AsyncMock())
    handler = server._handle_claude_generation if harness == "codex" else server._handle_goose_generation
    with pytest.raises(asyncio.CancelledError):
        await handler(None, conv["id"], await db.get_conversation(conv["id"]), {"action": "generate", "parent_id": user["id"]})
    message = next(m for m in await db.get_children(user["id"]) if m["role"] == "assistant")
    assert message["turn_lifecycle_state"] == "interrupted"
    assert message["turn_input_tokens"] == 1234 and message["turn_output_tokens"] == 56
    assert message["time_to_first_token_ms"] is not None


@pytest.mark.parametrize("model,harness", [
    ("codex-gpt-5.6-sol", "codex"),
    ("sonnet", "claude"),
    ("gemini:gemini-3.8-flash-medium", "gemini"),
])
async def test_provider_exception_preserves_partial_turn_duration(monkeypatch, tmp_path, model, harness):
    conv = await db.create_conversation("Failed timing fixture", mode=harness, project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], cc_model=model, parallel_agents_enabled=True)
    user = await db.add_message(conv["id"], "user", "bounded fixture")

    class Proc:
        pid = 999991
        returncode = 0

    async def launch(*args, **kwargs):
        async def events():
            yield {"type": "session_info", "session_id": "fixture-session"}
            yield {"type": "text_delta", "text": "retained partial answer"}
            await asyncio.sleep(.025)
            raise RuntimeError("fixture transport failure")
        return Proc(), events()

    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    adapter = getattr(server, harness + "_client")
    monkeypatch.setattr(adapter, "run_" + harness, launch)
    await server._handle_claude_generation(None, conv["id"], await db.get_conversation(conv["id"]),
                                           {"action": "generate", "parent_id": user["id"]})
    message = next(m for m in await db.get_children(user["id"]) if m["role"] == "assistant")
    assert message["turn_lifecycle_state"] == "partial_failed"
    assert "retained partial answer" in message["content"]
    assert message["generation_ms"] is not None
    assert message["generation_ms"] >= message["time_to_first_token_ms"] + 20
