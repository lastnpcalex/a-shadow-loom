"""Exercise the adapter's argv and real stdin pipe without model calls."""
import asyncio
import base64
import json
import sys
from unittest.mock import AsyncMock

import pytest

from exo.providers import claude_client


@pytest.mark.parametrize("size", [20000, 20001, 90000])
@pytest.mark.parametrize("resume", [None, "prior-session"])
@pytest.mark.parametrize("replacement_size", [None, 1000, 30000])
async def test_prompt_survives_launch_boundary(monkeypatch, tmp_path, capsys, size, resume, replacement_size):
    # Include Unicode, newlines, branch evidence, and the current request.
    prefix = "Canonical branch evidence: α\n" + "x" * size
    prompt = prefix[:size - 40] + "\nCurrent request: thoughts on Codex?"
    prompt += "x" * (size - len(prompt))
    evidence = tmp_path / "received.json"
    child = tmp_path / "capture.py"
    child.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[2:]\n"
        "i = args.index('-p')\n"
        "positional = args[i+1] if i+1 < len(args) and not args[i+1].startswith('--') else None\n"
        "piped = sys.stdin.buffer.read().decode('utf-8')\n"
        "Path(sys.argv[1]).write_text(json.dumps({'argv': args, 'positional': positional, 'stdin': piped}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    original_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        assert args[0] == "claude"
        return await original_spawn(sys.executable, str(child), str(evidence), *args[1:], **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(claude_client, "_configure_permission_hook", lambda *_: None)
    monkeypatch.setattr(claude_client, "_loom_append_system_prompt", lambda *_, **__: None)
    monkeypatch.setattr('exo.providers.codex_client._agent_control_mcp_config', lambda *_, **__: None)
    monkeypatch.setattr('exo.context.replay_budget.check_fresh_payload', AsyncMock())
    expected = prompt
    if replacement_size is not None:
        expected = 'Admitted retrieval-backed prompt\n' + 'a' * replacement_size
        admission = AsyncMock(return_value=expected)
        monkeypatch.setattr('exo.context.context_runtime.admit_rendered', admission)
    handle, stream = await claude_client.run_claude(
        prompt, str(tmp_path), resume_session_id=resume, fork_session=bool(resume),
    )
    async for _ in stream:
        pass
    assert await handle.wait() == 0
    assert expected not in capsys.readouterr().out, 'Launch logging must not expose prompt content'
    received = json.loads(evidence.read_text(encoding="utf-8"))
    if replacement_size is not None:
        admission.assert_awaited_once()
        assert admission.call_args.args == (prompt,)
        assert admission.call_args.kwargs['resume_session_id'] == resume
    if len(expected) > 20000:
        assert received["positional"] is None
        assert received["stdin"] == expected
    else:
        assert received["positional"] == expected
        assert received["stdin"] == ""
    args = received["argv"]
    assert args[args.index("--output-format") + 1] == "stream-json"
    if resume:
        assert args[args.index("--resume") + 1] == resume
        assert "--fork-session" in args


@pytest.mark.parametrize("prompt_args", [[], ["old prompt"], ["-"]])
def test_continue_after_stdin_launch_preserves_options(prompt_args):
    original = ["claude", "-p", *prompt_args, "--output-format", "stream-json",
                "--resume", "old-session", "--fork-session", "--model", "sonnet"]
    result = claude_client._build_continue_cmd(original, "new-session", "Continue")
    assert result == ["claude", "-p", "Continue", "--output-format", "stream-json",
                      "--resume", "new-session", "--model", "sonnet"]
    assert original[2:2 + len(prompt_args)] == prompt_args


@pytest.mark.parametrize("position", ["before-text", "after-text"])
@pytest.mark.parametrize("terminal", ["success", "error", "missing"])
async def test_task_notification_result_does_not_end_user_turn(monkeypatch, tmp_path, position, terminal):
    # Claude 2.1.301 can emit a task-notification result before the submitted
    # user turn's result. Exercise the actual reader and child process exit,
    # rather than just the NDJSON-to-event mapper.
    notification = {"type": "result", "subtype": "success", "is_error": False,
                    "origin": {"kind": "task-notification"}, "num_turns": 0,
                    "result": "", "session_id": "resumed-session",
                    "duration_ms": 37, "total_cost_usd": 0}
    delta = {"type": "stream_event", "event": {
        "type": "content_block_delta", "index": 0,
        "delta": {"type": "text_delta", "text": "RESUME_OK"}}}
    records = [notification, delta] if position == "before-text" else [delta, notification]
    if terminal != "missing":
        records.append({"type": "result", "subtype": "success" if terminal == "success" else "error_during_execution",
                        "is_error": terminal == "error", "num_turns": 1,
                        "result": "RESUME_OK", "errors": ["User turn failed"] if terminal == "error" else [],
                        "duration_ms": 123, "total_cost_usd": 0.02,
                        "session_id": "resumed-session"})
    child = tmp_path / "notification_stream.py"
    child.write_text("import sys\nsys.stdout.write(" + repr(
        "\n".join(json.dumps(record) for record in records) + "\n") + ")\nsys.stdout.flush()\n",
        encoding="utf-8")
    original_spawn = asyncio.create_subprocess_exec
    launches = []

    async def spawn(*args, **kwargs):
        launches.append(args)
        return await original_spawn(sys.executable, str(child), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(claude_client, "_loom_append_system_prompt", lambda *_, **__: None)
    monkeypatch.setattr('exo.providers.codex_client._agent_control_mcp_config', lambda *_, **__: None)
    handle, stream = await claude_client.run_claude(
        "Continue", str(tmp_path), resume_session_id="prior-session", fork_session=True)
    try:
        events = [event async for event in stream]
    finally:
        await claude_client.cancel_claude(handle)
    assert await handle.wait() == 0
    assert len(launches) == 1, "Notifications must not launch a continuation or recovery"
    assert [event["text"] for event in events if event["type"] == "text_delta"] == ["RESUME_OK"]
    results = [event for event in events if event["type"] == "result"]
    if terminal == "missing":
        assert results == [], "A notification cannot establish user-turn completion at EOF"
    else:
        assert len(results) == 1
        assert results[0]["terminal_confirmed"] is True
        assert results[0]["is_error"] == (terminal == "error")
        assert results[0]["result_text"] == "RESUME_OK"
        assert results[0]["duration_ms"] == 123
        assert results[0]["cost_usd"] == 0.02
        assert results[0]["num_turns"] == 1


async def test_stream_logging_is_per_block_and_never_contains_model_output(monkeypatch, tmp_path, capsys):
    # Main's stdout is a persistent host log. Per-delta lines grew it to GBs
    # and copied model output into it.
    nonce = "PRIVATE_DELTA_NONCE"
    deltas = [{"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
               "delta": {"type": kind, kind.split("_")[0]: nonce}}}
              for kind in ["text_delta", "thinking_delta"] * 200]
    records = [{"type": "system", "subtype": "init", "session_id": "s", "model": "claude-opus-5-5"},
               {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                                  "content_block": {"type": "text", "text": ""}}},
               *deltas,
               {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
               {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
                "result": "done", "session_id": "s", "duration_ms": 1}]
    child = tmp_path / "delta_stream.py"
    child.write_text("import sys\nsys.stdout.write(" + repr(
        "\n".join(json.dumps(record) for record in records) + "\n") + ")\nsys.stdout.flush()\n",
        encoding="utf-8")
    original_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        return await original_spawn(sys.executable, str(child), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(claude_client, "_loom_append_system_prompt", lambda *_, **__: None)
    monkeypatch.setattr('exo.providers.codex_client._agent_control_mcp_config', lambda *_, **__: None)
    monkeypatch.setattr('exo.context.replay_budget.check_fresh_payload', AsyncMock())
    capsys.readouterr()
    handle, stream = await claude_client.run_claude("Say it", str(tmp_path))
    try:
        events = [event async for event in stream]
    finally:
        await claude_client.cancel_claude(handle)
    out = capsys.readouterr().out
    assert sum(event["type"] == "text_delta" for event in events) == 200, "deltas still reach the stream"
    assert nonce not in out
    assert len(out.splitlines()) < 40, "log volume must not scale with streamed tokens"


def test_task_notification_result_does_not_change_stream_session():
    state = {"session_id": "user-session", "stop_reason": "end_turn"}
    assert claude_client._process_event({
        "type": "result", "origin": {"kind": "task-notification"},
        "session_id": "notification-session", "result": "Background task finished",
        "is_error": True,
    }, state) == []
    assert state["session_id"] == "user-session"
    assert state["stop_reason"] == "end_turn"


async def test_native_images_use_stream_json_stdin(monkeypatch, tmp_path):
    png = tmp_path / "red.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nfixture-image-bytes")
    evidence = tmp_path / "received.json"
    child = tmp_path / "capture.py"
    child.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[2:]\n"
        "i = args.index('-p')\n"
        "positional = args[i+1] if i+1 < len(args) and not args[i+1].startswith('--') else None\n"
        "piped = sys.stdin.buffer.read().decode('utf-8')\n"
        "Path(sys.argv[1]).write_text(json.dumps({'argv': args, 'positional': positional, 'stdin': piped}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    original_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        assert args[0] == "claude"
        return await original_spawn(sys.executable, str(child), str(evidence), *args[1:], **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(claude_client, "_configure_permission_hook", lambda *_: None)
    monkeypatch.setattr(claude_client, "_loom_append_system_prompt", lambda *_, **__: None)
    monkeypatch.setattr('exo.providers.codex_client._agent_control_mcp_config', lambda *_, **__: None)
    monkeypatch.setattr(
        'exo.context.context_runtime.admit_rendered',
        AsyncMock(return_value="What single color?"),
    )

    handle, stream = await claude_client.run_claude(
        "What single color?", str(tmp_path), image_paths=[str(png)],
    )
    async for _ in stream:
        pass
    assert await handle.wait() == 0

    received = json.loads(evidence.read_text(encoding="utf-8"))
    assert received["positional"] is None
    args = received["argv"]
    assert args[args.index("--input-format") + 1] == "stream-json"

    payload = json.loads(received["stdin"])
    assert payload["type"] == "user"
    assert payload["message"]["role"] == "user"
    text, image = payload["message"]["content"]
    assert text == {"type": "text", "text": "What single color?"}
    assert image["type"] == "image"
    assert image["source"]["media_type"] == "image/png"
    assert base64.b64decode(image["source"]["data"]) == png.read_bytes()


def test_continue_after_stream_json_launch_drops_input_format():
    original = [
        "claude", "-p", "--input-format", "stream-json",
        "--output-format", "stream-json", "--resume", "old-session",
        "--fork-session", "--model", "sonnet",
    ]
    result = claude_client._build_continue_cmd(original, "new-session", "Continue")
    assert "--input-format" not in result
    assert result[result.index("-p") + 1] == "Continue"
    assert result[result.index("--resume") + 1] == "new-session"
    assert "--fork-session" not in result
