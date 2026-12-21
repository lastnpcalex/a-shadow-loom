"""Codex registration and real stdio MCP/HTTP/file access; no model inference."""
import asyncio
import json
import os
import sys
import tomllib
import uuid

import pytest
import uvicorn

from exo.core import database as db
from exo.providers import codex_client as codex
from tests.test_fullstack_queue_isolation import _eventually, _free_port
import server


@pytest.fixture
def own_servers(monkeypatch):
    monkeypatch.setattr(codex, "_agent_control_mcp_config", lambda *a, **k: {})
    monkeypatch.setattr(codex, "_extension_mcp_configs", lambda *a, **k: {})


@pytest.mark.parametrize("owner,scope,expected_agent", [
    ("worker-1", None, "worker-1"),
    ("worker-1", "agent:worker-1", "worker-1"),
])
def test_owned_codex_run_receives_required_workspace_bridge(own_servers, tmp_path, owner, scope, expected_agent):
    spec = codex._thread_mcp_servers(
        9, 48127, workspace_root=str(tmp_path), agent_run_id=owner,
        permission_scope=scope, parent_run_id="gen:7", client_instance_id="window-1",
    )["loom-workspace"]
    args = codex._mcp_server_config_args("loom-workspace", spec)
    restored = tomllib.loads("\n".join(args[1::2]))["mcp_servers"]["loom-workspace"]
    assert restored == spec
    env = spec["env"]
    assert env["LOOM_PERMISSION_SCOPE"] == (scope or (owner if owner.startswith("gen:") else f"agent:{owner}"))
    assert env.get("LOOM_AGENT_RUN_ID") == expected_agent
    assert env["LOOM_PARENT_RUN_ID"] == "gen:7"
    assert env["LOOM_CLIENT_INSTANCE_ID"] == "window-1"
    assert env["LOOM_WORKSPACE_ROOT"] == str(tmp_path)
    assert spec["required"] is True


@pytest.mark.parametrize("extra", [
    {"nrol_operator": True}, {"backstage_parent_id": 27},
])
def test_role_restrictions_exclude_workspace_bridge(own_servers, tmp_path, extra):
    servers = codex._thread_mcp_servers(
        9, 48127, workspace_root=str(tmp_path), agent_run_id="worker-1", **extra,
    )
    assert "loom-workspace" not in servers


@pytest.mark.parametrize("owner", [None, "gen:42"])
def test_top_level_and_control_sessions_do_not_start_workspace_bridge(own_servers, tmp_path, owner):
    assert "loom-workspace" not in codex._thread_mcp_servers(
        9, 48127, workspace_root=str(tmp_path), agent_run_id=owner,
    )


async def test_registered_reader_obeys_real_declared_access_and_lifecycle(own_servers, tmp_path):
    allowed = tmp_path / "allowed.txt"
    forbidden = tmp_path / "forbidden.txt"
    nonce = uuid.uuid4().hex
    forbidden_nonce = uuid.uuid4().hex
    allowed.write_text(nonce, encoding="utf-8")
    forbidden.write_text(forbidden_nonce, encoding="utf-8")
    prefix = "\u03bb" * 210_000
    (tmp_path / "large.txt").write_text(prefix + nonce, encoding="utf-8")
    conv = await db.create_conversation("Scoped MCP fixture", mode="codex", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], permission_profile="trust_review")
    user = await db.add_message(conv["id"], "user", "Inspect one fixture file")
    run = await db.create_agent_run(
        "scoped-reader", conv["id"], "Read the fixture", project_dir=str(tmp_path),
        parent_message_id=user["id"], access={"read": ["allowed.txt", "large.txt"], "write": [], "sensitive": False},
    )
    await db.update_agent_run(run["run_id"], status="running")
    port = _free_port()
    host = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port,
                                       log_level="warning", lifespan="off"))
    host_task = asyncio.create_task(host.serve())
    proc = None
    errors = None
    try:
        await _eventually(lambda: host.started)
        spec = codex._thread_mcp_servers(
            conv["id"], port, workspace_root=str(tmp_path), agent_run_id=run["run_id"],
            parent_run_id="gen:7", client_instance_id="fixture-window",
        )["loom-workspace"]
        proc = await asyncio.create_subprocess_exec(
            spec["command"], *spec["args"], cwd=str(tmp_path), env={**os.environ, **spec["env"]},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        errors = asyncio.create_task(proc.stderr.read())

        async def rpc(request_id, method, params):
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": request_id,
                                         "method": method, "params": params}) + "\n").encode())
            await proc.stdin.drain()
            while True:
                raw = await asyncio.wait_for(proc.stdout.readline(), 15)
                assert raw, "MCP process exited before answering"
                reply = json.loads(raw)
                if reply.get("id") == request_id:
                    assert "error" not in reply, reply
                    return reply["result"]

        await rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                   "clientInfo": {"name": "Loom fixture", "version": "1"}})
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        await proc.stdin.drain()
        tools = await rpc(2, "tools/list", {})
        assert "read_text_file" in {tool["name"] for tool in tools["tools"]}

        async def call(request_id, name, arguments):
            result = await rpc(request_id, "tools/call", {"name": name, "arguments": arguments})
            return "\n".join(item["text"] for item in result["content"] if item["type"] == "text")

        assert await call(3, "read_text_file", {"file_path": "allowed.txt"}) == nonce
        denial = await call(4, "read_text_file", {"file_path": "forbidden.txt"})
        assert denial.startswith("Denied:") and "outside its declared access" in denial
        assert forbidden_nonce not in denial
        missing_denial = await call(7, "read_text_file", {"file_path": "missing-forbidden.txt"})
        assert missing_denial == denial, "Unauthorized reads must not reveal whether a file exists"
        write_denial = await call(5, "write_file", {"file_path": "allowed.txt", "content": "unwanted"})
        assert write_denial.startswith("Denied:") and "outside its declared access" in write_denial
        assert allowed.read_text(encoding="utf-8") == nonce
        first = await call(8, "read_text_file", {"file_path": "large.txt", "max_chars": 1000})
        assert nonce not in first and "truncated" in first
        page = await call(9, "read_text_file", {"file_path": "large.txt", "max_chars": 1000,
                                               "offset_chars": len(prefix)})
        assert page == nonce, "Paging uses Unicode characters rather than encoded bytes"
        invalid = await call(10, "read_text_file", {"file_path": "allowed.txt", "offset_chars": -1})
        assert invalid == "Error: offset_chars must be nonnegative"
        await db.update_agent_run(run["run_id"], status="completed")
        stale = await call(6, "read_text_file", {"file_path": "allowed.txt"})
        assert stale.startswith("Denied:") and "no matching conversation/run owner" in stale
        stale_missing = await call(11, "read_text_file", {"file_path": "missing-forbidden.txt"})
        assert stale_missing == stale
    finally:
        if proc is not None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()
                await asyncio.wait_for(proc.wait(), 5)
            if errors is not None:
                await errors
        host.should_exit = True
        await asyncio.wait_for(host_task, 10)
