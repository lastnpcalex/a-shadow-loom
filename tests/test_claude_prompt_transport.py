"""Exercise the adapter's argv and real stdin pipe without model calls."""
import asyncio
import json
import sys
from unittest.mock import AsyncMock

import pytest

from exo.providers import claude_client


@pytest.mark.parametrize("size", [20000, 20001, 90000])
@pytest.mark.parametrize("resume", [None, "prior-session"])
async def test_prompt_survives_launch_boundary(monkeypatch, tmp_path, size, resume):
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
    handle, stream = await claude_client.run_claude(
        prompt, str(tmp_path), resume_session_id=resume, fork_session=bool(resume),
    )
    async for _ in stream:
        pass
    assert await handle.wait() == 0
    received = json.loads(evidence.read_text(encoding="utf-8"))
    if size > 20000:
        assert received["positional"] is None
        assert received["stdin"] == prompt
    else:
        assert received["positional"] == prompt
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
