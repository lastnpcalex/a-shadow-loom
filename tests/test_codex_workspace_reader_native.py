"""Opt-in installed Codex/model read via the real scoped workspace MCP.

LOOM_RUN_NATIVE_CODEX_READER=1; synthetic files, disposable Main/DB, no user
workspace inputs. Optional MCPs/control are excluded to isolate this bridge.
"""
import asyncio
import json
import os
import sys
import uuid

import pytest
import uvicorn

from exo.core import database as db
from exo.providers import codex_client as codex
from tests.test_codex_workspace_reader import own_servers
from tests.test_fullstack_queue_isolation import _eventually, _free_port
import server


pytestmark = pytest.mark.skipif(os.environ.get("LOOM_RUN_NATIVE_CODEX_READER") != "1",
                               reason="Opt-in installed Codex/model reader canary")


async def test_installed_codex_reads_scoped_nonce_through_workspace_bridge(own_servers, tmp_path, record_property):
    nonce = uuid.uuid4().hex
    prefix = "\u03bb" * 210_000
    (tmp_path / "allowed.txt").write_text(prefix + nonce, encoding="utf-8")
    conv = await db.create_conversation("Native reader canary", mode="codex", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], permission_profile="trust_review")
    user = await db.add_message(conv["id"], "user", "Inspect one synthetic file")
    run = await db.create_agent_run(
        "native-scoped-reader", conv["id"], "Read the fixture", project_dir=str(tmp_path),
        parent_message_id=user["id"], access={"read": ["allowed.txt"], "write": [], "sensitive": False},
    )
    await db.update_agent_run(run["run_id"], status="running")
    port = _free_port()
    host = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port,
                                       log_level="warning", lifespan="off"))
    host_task = asyncio.create_task(host.serve())
    events = []
    stream = None
    proc = None
    try:
        await _eventually(lambda: host.started)
        prompt = (
            "Isolated Loom reader acceptance. Read allowed.txt using only the "
            "loom-workspace MCP read_text_file tool with offset_chars=210000 and max_chars=1000; "
            "then return the exact excerpt. "
            "Do not use shell, exec_command, scripts, other readers, delegation or file writes. "
            "The file is synthetic and the only declared read grant. If the named tool "
            "is unavailable, report that and stop without a workaround."
        )
        assert nonce not in prompt
        proc, stream = await codex.run_codex(
            prompt, str(tmp_path), conv_id=conv["id"], server_port=port,
            model="codex-gpt-6.1-sol", effort="low", agent_run_id=run["run_id"],
            permission_scope=f"agent:{run['run_id']}", permission_request_handler=server.handle_cc_permission,
        )

        async def collect():
            async for event in stream:
                events.append(event)

        await asyncio.wait_for(collect(), 180)
        session, = [event for event in events if event["type"] == "session_info"]
        assert session["model_attestation"]["status"] == "verified"
        assert session["model_attestation"]["effective_model"] == "gpt-6.1-sol"
        inventory, = [event for event in events if event["type"] == "tool_capabilities"]
        assert inventory["status"] == "advertised" and inventory["execution_verified"] is False
        starts = {event["tool_id"]: event["name"] for event in events if event["type"] == "tool_start"}
        reads = [event for event in events if event["type"] == "tool_result"
                 and starts.get(event["tool_id"]) == "loom-workspace.read_text_file"]
        assert any(nonce in event["content"] and not event.get("is_error") for event in reads), events
        result, = [event for event in events if event["type"] == "result"]
        assert result["terminal_confirmed"] and not result["is_error"], result
        assert nonce in result["result_text"]
        assert proc.returncode is not None
        assert set(starts.values()) == {"loom-workspace.read_text_file"}
        record_property("native_reader", json.dumps({
            "advertised_reader": inventory,
            "attestation": session["model_attestation"], "tools": list(starts.values()),
            "scoped_read_observed": True, "paged_read_observed": True,
            "terminal_confirmed": result["terminal_confirmed"], "provider_exited": proc.returncode is not None,
        }))
    finally:
        if stream is not None:
            await stream.aclose()
        if proc is not None and proc.returncode is None:
            await codex.cancel_codex(proc)
        host.should_exit = True
        await asyncio.wait_for(host_task, 10)


@pytest.mark.parametrize("disabled", [False, True])
async def test_installed_codex_rejects_missing_reader_before_inference(own_servers, tmp_path, monkeypatch, record_property, disabled):
    # Real Codex and stdio MCP negotiation, with a deliberately incompatible
    # synthetic server. No live Main or model turn is needed for this check.
    stub = tmp_path / "missing_reader.py"
    stub.write_text("from mcp.server.fastmcp import FastMCP\n"
                    "mcp = FastMCP('fixture-missing-reader')\n"
                    "@mcp.tool()\ndef " + ("read_text_file" if disabled else "ping")
                    + "() -> str:\n    return 'fixture'\n"
                    "mcp.run()\n", encoding="utf-8")
    spec = {"command": sys.executable, "args": [str(stub)], "required": True,
            "startup_timeout_sec": 10.0}
    if disabled:
        spec["disabled_tools"] = ["read_text_file"]
    monkeypatch.setattr(codex, "_thread_mcp_servers", lambda *args, **kwargs: {"loom-workspace": spec})
    methods = []
    encode_request = codex._json_dumps_line

    def capture_request(message):
        methods.append(message.get("method"))
        return encode_request(message)

    monkeypatch.setattr(codex, "_json_dumps_line", capture_request)
    proc, stream = await codex.run_codex(
        "This task must never be submitted because the required reader is absent.",
        str(tmp_path), model="codex-gpt-6.1-sol", agent_run_id="missing-reader-fixture",
        conv_id=9, server_port=48127)
    try:
        async with asyncio.timeout(60):
            events = [event async for event in stream]
        report, = [event for event in events if event["type"] == "tool_capabilities"]
        result, = [event for event in events if event["type"] == "result"]
        assert report["reason"] == "reader_missing"
        assert result["error_code"] == "required_tool_unavailable" and result["is_error"]
        assert result["terminal_confirmed"] is False
        assert "mcpServerStatus/list" in methods and "turn/start" not in methods
        assert not any(event["type"] in {"tool_start", "text_delta", "usage"} for event in events)
        assert proc.returncode is not None
        record_property("native_missing_reader", json.dumps({"report": report,
                        "error_code": result["error_code"], "provider_exited": True,
                        "outbound_methods": methods, "task_submitted": False}))
    finally:
        await stream.aclose()
        if proc.returncode is None:
            await codex.cancel_codex(proc)
