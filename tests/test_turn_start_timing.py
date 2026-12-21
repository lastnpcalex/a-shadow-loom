"""Turn-start milestones split the wait before the first provider event."""
import asyncio
import json

import pytest

from exo.core import database as db
from exo.providers import claude_client
from exo.runtime.generation_timing import (
    GenerationTiming, bind_task_timing, get_current_timing, mark_current,
)
from tests.test_codex_tool_capabilities import inventory, run_adapter
from tests.test_codex_workspace_reader import own_servers  # noqa: F401 - fixture


async def _in_bound_run(records, operation):
    """Run ``operation`` in its own task, as Main does for each generation."""
    async def entry():
        bind_task_timing(GenerationTiming({"run_id": "gen:1"}, sink=records.append))
        return await operation()
    result = await asyncio.create_task(entry())
    assert get_current_timing() is None, "a run's binding must not reach its creator"
    return result


def _stages(records):
    return [record["stage"] for record in records]


def test_unbound_marks_are_noops_and_unknown_stages_still_fail():
    assert get_current_timing() is None
    mark_current("turn_submitted")


async def test_unknown_stage_is_rejected_when_bound():
    records = []

    async def operation():
        try:
            mark_current("private prompt text")
        except ValueError:
            return True
        return False

    assert await _in_bound_run(records, operation)
    assert records == []


async def test_main_marks_context_and_spawn_before_adapter_and_first_event(monkeypatch, tmp_database, tmp_path):
    import server

    conv = await db.create_conversation("Turn-start timing", mode="codex", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], cc_model="gpt-6-astra", parallel_agents_enabled=1)
    conv = await db.get_conversation(conv["id"])
    user = await db.add_message(conv["id"], "user", "private prompt")
    records = []

    async def fake_run_codex(prompt, *args, **kwargs):
        assert _stages(records)[-1] == "context_prepared"

        class Proc:
            pid = 9125
            returncode = 0

            async def wait(self):
                return 0

        async def events():
            # Stands in for the adapter's own native boundaries.
            mark_current("turn_submitted")
            yield {"type": "session_info", "session_id": "codex-next", "model": "gpt-6-astra",
                   "model_confirmed": True}
            yield {"type": "text_delta", "text": "private answer"}
            yield {"type": "result", "session_id": "codex-next", "is_error": False,
                   "result_text": "private answer"}

        return Proc(), events()

    monkeypatch.setattr(server.codex_client, "run_codex", fake_run_codex)
    await _in_bound_run(records, lambda: server._handle_claude_generation(
        websocket=None, conv_id=conv["id"], conv=conv,
        data={"action": "generate", "parent_id": user["id"], "cc_model": "gpt-6-astra"},
    ))
    assert _stages(records) == ["context_prepared", "provider_spawned", "turn_submitted", "first_provider_event"]
    elapsed = [record["elapsed_ms"] for record in records]
    assert elapsed == sorted(elapsed)
    assert "private" not in str(records)


async def test_codex_adapter_marks_native_boundaries_in_protocol_order(own_servers, tmp_path, monkeypatch):
    records = []
    proc, events = await _in_bound_run(records, lambda: run_adapter(monkeypatch, tmp_path, inventory("read_text_file")))
    assert any(message.get("method") == "turn/start" for message in proc.requests)
    assert _stages(records) == ["native_initialized", "context_admitted", "native_session_ready",
                                "required_tools_checked", "turn_submitted"]


async def test_codex_missing_reader_never_reports_tools_checked_or_submission(own_servers, tmp_path, monkeypatch):
    records = []
    proc, events = await _in_bound_run(records, lambda: run_adapter(monkeypatch, tmp_path, inventory("write_file")))
    assert not any(message.get("method") == "turn/start" for message in proc.requests)
    assert _stages(records) == ["native_initialized", "context_admitted", "native_session_ready"]


async def test_codex_unattested_thread_is_not_reported_ready(own_servers, tmp_path, monkeypatch):
    from tests import test_codex_tool_capabilities as harness

    class WrongModelServer(harness.AppServer):
        def write(self, payload):
            message = json.loads(payload)
            if message.get("method") in {"thread/start", "thread/fork", "thread/resume"}:
                self.requests.append(message)
                self.feed({"id": message["id"], "result": {"thread": {"id": "child-thread"},
                                                           "model": "another-model", "modelProvider": "openai"}})
                return
            super().write(payload)

    monkeypatch.setattr(harness, "AppServer", WrongModelServer)
    records = []
    proc, events = await _in_bound_run(records, lambda: run_adapter(monkeypatch, tmp_path, inventory("read_text_file")))
    assert not any(message.get("method") == "turn/start" for message in proc.requests)
    assert next(event for event in events if event["type"] == "result")["is_error"]
    assert _stages(records) == ["native_initialized", "context_admitted"]


async def test_a_run_without_timing_launched_inside_another_run_does_not_inherit_it():
    outer = []

    async def nested():
        bind_task_timing(None)
        mark_current("context_prepared")
        return get_current_timing()

    async def operation():
        return await asyncio.create_task(nested())

    assert await _in_bound_run(outer, operation) is None
    assert outer == [], "the nested run's mark must not enter the outer timeline"


def test_report_reads_main_log_lines_into_per_run_gaps(tmp_path):
    import json
    from tools import turn_start_report

    lines = ["[CC] unrelated", "[GENERATION-TIMING] {not json"]
    for run, scale in (("gen:1", 1), ("gen:2", 3)):
        now = [0.0]
        timing = GenerationTiming({"run_id": run}, clock=lambda: now[0],
                                  sink=lambda record: lines.append("[GENERATION-TIMING] " + json.dumps(record)))
        for stage, at in (("task_started", .01), ("context_prepared", .1), ("provider_spawned", .3),
                          ("native_initialized", 1.3), ("first_provider_event", 2.0)):
            now[0] = at * scale
            timing.mark(stage)
        with timing.span("provider_handler"):
            now[0] += 1
    log = tmp_path / "main_server.log"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report, medians, counts = turn_start_report.summarize(turn_start_report.parse(log.open(encoding="utf-8")))
    assert [run["run_id"] for run in report] == ["gen:1", "gen:2"]
    first = dict(report[0]["transitions"])
    assert round(first["native_initialized"]) == 1000 and round(first["context_prepared"]) == 90
    assert report[0]["spans"] == [("provider_handler", 1000.0, "ok")]
    assert round(medians["native_initialized"]) == 2000 and counts["native_initialized"] == 2
    assert turn_start_report.main([str(log), "--last", "1"]) == 0


async def test_claude_marks_only_the_first_init_of_a_turn():
    records = []

    async def operation():
        state = {}
        init = {"type": "system", "subtype": "init", "session_id": "s1", "model": "claude-opus-5-5"}
        claude_client._process_event(init, state)
        # An auto-continue relaunch in the same turn re-initializes.
        claude_client._process_event({**init, "session_id": "s2"}, state)
        claude_client._process_event({"type": "system", "subtype": "api_retry"}, state)

    await _in_bound_run(records, operation)
    assert _stages(records) == ["native_initialized"]


@pytest.mark.parametrize('effort', ['max', 'low'])
async def test_claude_wait_reports_observed_startup_and_effort_without_claiming_output(
        monkeypatch, tmp_database, tmp_path, effort):
    import server

    conv = await db.create_conversation('Slow thinking fixture', mode='claude', project_dir=str(tmp_path))
    await db.update_conversation_fields(conv['id'], parallel_agents_enabled=1)
    conv = await db.get_conversation(conv['id'])
    user = await db.add_message(conv['id'], 'user', 'Fixture question')
    sent, snapshots = [], []

    async def capture(conv_id, event):
        sent.append(event)

    async def fake_run(*args, **kwargs):
        assert kwargs['effort'] == effort

        class Proc:
            pid = 9126
            returncode = 0

            async def wait(self):
                return 0

        async def events():
            for source, expected in [
                ('claude_code_system_init', 'Claude Code initialized'),
                ('anthropic_compatible_message_start', 'Provider response started'),
            ]:
                yield {'type': 'session_info', 'session_id': 'slow-session',
                       'model': 'claude-haiku-5-5', 'model_confirmed': True,
                       'model_attestation': claude_client._claude_model_attestation(
                           'claude-haiku-5-5', 'claude-haiku-5-5', 'claude-haiku-5-5',
                           source=source)}
                status = next((e['text'] for e in reversed(sent) if e['type'] == 'status'), '')
                assert expected in status
                assert f'{effort.capitalize()} effort' in status
                assert 'waiting for model output' in status
                assert not any(e['type'] == 'first_token' for e in sent)
                assert any(s.get('status_text') == status for s in snapshots)
            yield {'type': 'thinking_delta', 'text': 'Fixture thinking summary'}
            assert sum(e['type'] == 'first_token' for e in sent) == 1
            status_count = sum(e['type'] == 'status' for e in sent)
            # Later API calls must not put the turn back into its initial wait.
            yield {'type': 'session_info', 'session_id': 'slow-session',
                   'model': 'claude-haiku-5-5', 'model_attestation': claude_client._claude_model_attestation(
                       'claude-haiku-5-5', 'claude-haiku-5-5', 'claude-haiku-5-5',
                       source='anthropic_compatible_message_start')}
            assert sum(e['type'] == 'status' for e in sent) == status_count
            yield {'type': 'text_delta', 'text': 'Fixture answer'}
            yield {'type': 'result', 'session_id': 'slow-session', 'is_error': False,
                   'result_text': 'Fixture answer'}

        return Proc(), events()

    monkeypatch.setattr(server.claude_client, 'run_claude', fake_run)
    monkeypatch.setattr(server, '_ws_send', capture)
    monkeypatch.setattr(server, '_update_gen_snapshot', lambda key, **fields: snapshots.append(fields))

    async def operation():
        asyncio.current_task()._gen_key = (conv['id'], user['id'], 999)
        await server._handle_claude_generation(None, conv['id'], conv, {
            'action': 'generate', 'parent_id': user['id'],
            'cc_model': 'claude-haiku-5-5', 'cc_effort': effort,
        })

    await asyncio.create_task(operation())
    assert any(e['type'] == 'stream_end' for e in sent), sent
