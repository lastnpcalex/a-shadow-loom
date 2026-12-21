"""Required child reader discovery through the production app-server transport."""
import asyncio
import json

import pytest

from exo.providers import codex_client as codex
from exo.providers import codex_capabilities
from tests.test_codex_workspace_reader import own_servers


class AppServer:
    """Only the external process/protocol is replaced; adapter startup is real."""
    pid = None
    returncode = None

    def __init__(self, inventory):
        self.inventory = inventory
        self.requests = []
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stdin = self
        self.closed = False

    def feed(self, event):
        self.stdout.feed_data((json.dumps(event) + "\n").encode())

    def write(self, payload):
        message = json.loads(payload)
        self.requests.append(message)
        method, request_id = message.get("method"), message.get("id")
        if request_id is None:
            return
        if method == "initialize":
            result = {"userAgent": "codex-fixture/1"}
        elif method == "config/read":
            result = {"config": {}}
        elif method in {"thread/start", "thread/fork", "thread/resume"}:
            result = {"thread": {"id": "child-thread"}, "model": "gpt-6.1-sol", "modelProvider": "openai"}
        elif method == "mcpServerStatus/list":
            response = self.inventory(message["params"]) if callable(self.inventory) else self.inventory
            if response is None:
                return  # Simulate a provider that never answers discovery.
            self.feed({"id": request_id, **response})
            return
        elif method == "turn/start":
            result = {"turn": {"id": "child-turn"}}
            self.feed({"id": request_id, "result": result})
            self.feed({"method": "item/agentMessage/delta", "params": {
                "threadId": "child-thread", "turnId": "child-turn", "delta": "Fixture completed"}})
            self.feed({"method": "turn/completed", "params": {
                "threadId": "child-thread", "turn": {"id": "child-turn", "status": "completed", "items": []}}})
            return
        else:
            result = {}
        self.feed({"id": request_id, "result": result})

    async def drain(self):
        await asyncio.sleep(0)

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True

    async def wait(self):
        assert self.returncode is not None
        return self.returncode

    def terminate(self):
        if self.returncode is None:
            self.returncode = 0
            self.stdout.feed_eof()
            self.stderr.feed_eof()


def inventory(*names, status="connected"):
    return {"result": {"data": [{"name": "loom-workspace", "runtimeStatus": status,
        "tools": {"mcp__loom-workspace__" + name: {"name": name} for name in names},
        "authStatus": "unsupported", "resources": [], "resourceTemplates": []}], "nextCursor": None}}


async def run_adapter(monkeypatch, tmp_path, response, *, processes=None, **options):
    proc = AppServer(response)
    if processes is not None:
        processes.append(proc)

    async def spawn(*args, **kwargs):
        return proc

    async def cancel(child):
        assert child is proc
        child.terminate()

    monkeypatch.setattr(codex, "_find_codex_exe", lambda: "fixture-codex")
    monkeypatch.setattr(codex.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(codex, "cancel_codex", cancel)
    _proc, stream = await codex.run_codex(
        "Read only the granted fixture", str(tmp_path), model="codex-gpt-6.1-sol",
        conv_id=9, server_port=48127, agent_run_id="reader-child", **options)
    async with asyncio.timeout(3):
        events = [event async for event in stream]
    assert proc.returncode is not None, "Preflight failures must also clean up the owned provider"
    return proc, events


@pytest.mark.parametrize("response", [
    inventory("write_file"), inventory("read_text_file", status="disabled"),
    {"result": {"data": [], "nextCursor": None}},
    {"error": {"code": -32601, "message": "unsupported PRIVATE_DIAGNOSTIC"}},
])
async def test_child_without_advertised_reader_fails_before_task_submission(own_servers, tmp_path, monkeypatch, response):
    proc, events = await run_adapter(monkeypatch, tmp_path, response)
    assert not any(message.get("method") == "turn/start" for message in proc.requests)
    report, = [event for event in events if event["type"] == "tool_capabilities"]
    assert report["status"] == "unavailable"
    result, = [event for event in events if event["type"] == "result"]
    assert result["is_error"] and result["error_code"] == "required_tool_unavailable"
    assert result["terminal_confirmed"] is False
    assert "PRIVATE_DIAGNOSTIC" not in json.dumps(events)


@pytest.mark.parametrize("options,thread_method", [
    ({}, "thread/start"),
    ({"resume_session_id": "prior-thread", "fork_session": True}, "thread/fork"),
    ({"resume_session_id": "prior-thread", "fork_session": False}, "thread/resume"),
])
async def test_reader_is_checked_on_fresh_forked_and_resumed_threads(own_servers, tmp_path, monkeypatch, options, thread_method):
    proc, events = await run_adapter(monkeypatch, tmp_path, inventory("read_text_file"), **options)
    methods = [message.get("method") for message in proc.requests]
    assert methods.index(thread_method) < methods.index("mcpServerStatus/list") < methods.index("turn/start")
    discovery = next(message["params"] for message in proc.requests if message.get("method") == "mcpServerStatus/list")
    assert discovery["threadId"] == "child-thread" and discovery["serverName"] == "loom-workspace"
    report, = [event for event in events if event["type"] == "tool_capabilities"]
    assert report["status"] == "advertised"
    assert report["advertised_tools"] == {"loom-workspace": ["read_text_file"]}
    assert report["execution_verified"] is False
    assert not next(event for event in events if event["type"] == "result")["is_error"]


@pytest.mark.parametrize("response", [
    None,
    {"result": {"data": [], "nextCursor": "repeat"}},
    inventory("read_text_file", status=None),
    {"result": {"data": [{"name": "another-server", "runtimeStatus": "connected",
                          "tools": {"read_text_file": {"name": "read_text_file"}}}]}},
])
async def test_inventory_is_bounded_and_requires_the_configured_thread_reader(own_servers, tmp_path, monkeypatch, response):
    monkeypatch.setattr(codex_capabilities, "WORKSPACE_READER_TIMEOUT", 0.08)
    proc, events = await run_adapter(monkeypatch, tmp_path, response)
    assert not any(message.get("method") == "turn/start" for message in proc.requests)
    assert next(event for event in events if event["type"] == "result")["error_code"] == "required_tool_unavailable"
    assert sum(message.get("method") == "mcpServerStatus/list" for message in proc.requests) <= 2


async def test_starting_reader_and_paginated_inventory_can_become_ready(own_servers, tmp_path, monkeypatch):
    calls = []

    def response(params):
        calls.append(params)
        if len(calls) == 1:
            return inventory(status="starting")
        if params.get("cursor") is None:
            return {"result": {"data": [], "nextCursor": "page-two"}}
        return inventory("read_text_file")

    proc, events = await run_adapter(monkeypatch, tmp_path, response)
    assert len(calls) == 3
    assert all(params["threadId"] == "child-thread" for params in calls)
    assert any(message.get("method") == "turn/start" for message in proc.requests)
    assert next(event for event in events if event["type"] == "tool_capabilities")["status"] == "advertised"


async def test_cancellation_during_reader_discovery_cleans_provider_without_submitting_task(own_servers, tmp_path, monkeypatch):
    entered, processes = asyncio.Event(), []

    def blocked(params):
        entered.set()
        return None

    task = asyncio.create_task(run_adapter(monkeypatch, tmp_path, blocked, processes=processes))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert processes[0].returncode is not None
    assert not any(message.get("method") == "turn/start" for message in processes[0].requests)
