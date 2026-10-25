"""Opt-in real Sonnet reviewer; entirely separate from the running Loom host."""
import asyncio
import json
import os
from pathlib import Path
import socket

import pytest

pytestmark = pytest.mark.skipif(os.getenv("LOOM_RUN_ADVERSARIAL_REVIEW") != "1",
                              reason="Opt-in paid Sonnet 5.5 medium adversarial review")


async def test_native_adversarial_review(tmp_database, tmp_path, monkeypatch):
    from exo.core import database as db
    import server
    from exo.mcp import mcp_loom_agents as control
    import uvicorn
    from exo.runtime.agent_supervisor import AgentSupervisor
    from tools.adversarial_review import MODEL, EFFORT, review_task, assess, review_evidence

    inputs = Path(os.environ["LOOM_REVIEW_INPUTS"]).resolve()
    output = Path(os.environ["LOOM_REVIEW_OUTPUT"])
    snapshot = json.loads((inputs / "manifest.json").read_text(encoding="utf-8"))
    # Bind an OS-assigned fixture listener; do not contact/control a live host.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    monkeypatch.setattr(server.config, "port", port)
    certs = Path(server.__file__).parent / "certs"
    tls = all((certs / name).is_file() for name in ("cert.pem", "key.pem"))
    ssl = {"ssl_certfile": str(certs / "cert.pem"), "ssl_keyfile": str(certs / "key.pem")} if tls else {}
    instance = uvicorn.Server(uvicorn.Config(server.app, lifespan="off", log_level="warning", **ssl))
    serving = asyncio.create_task(instance.serve(sockets=[listener]))
    supervisor = AgentSupervisor(server._launch_agent_run, target_resolver=server._resolve_agent_target)
    monkeypatch.setattr(server, "_agent_supervisor", supervisor)
    launch_config = {}
    original = server.claude_client.run_claude
    async def launch(*args, **kwargs):
        launch_config.update(model=kwargs["model"], effort=kwargs["effort"])
        # No delegation or external tools in this reviewer. Structured Reads
        # still cross the actual Loom hook and declared path checks.
        kwargs["extra_disallowed_tools"] = sorted(set(kwargs.get("extra_disallowed_tools") or []) | {
            "Agent", "Task", "WebSearch", "WebFetch", "Skill", "SlashCommand",
            "Bash", "PowerShell", "Write", "Edit", "NotebookEdit",
            "mcp__loom-agent-control__spawn_agent", "mcp__web-tools__web_search", "mcp__web-tools__web_fetch"})
        return await original(*args, **kwargs)
    monkeypatch.setattr(server.claude_client, "run_claude", launch)
    run = None
    try:
        for _ in range(100):
            if instance.started:
                break
            await asyncio.sleep(.05)
        assert instance.started
        conv = await db.create_conversation("Isolated adversarial review", mode="claude", project_dir=str(inputs))
        monkeypatch.setattr(control, "_config", lambda: (str(port), str(conv["id"]), str(inputs), None, None))
        await supervisor.start()
        run = await supervisor.spawn(conv["id"], review_task(snapshot), harness="claude", model=MODEL,
                                     effort=EFFORT, project_dir=str(inputs),
                                     access={"read": ["."], "write": [], "sensitive": False})
        # Exercise the actual control tools against this fixture's listener.
        async with asyncio.timeout(600):
            while True:
                waited = json.loads(await asyncio.to_thread(control.wait_agent, run["run_id"], 30))
                if waited.get("wait_outcome") == "terminal":
                    break
        row = json.loads(await asyncio.to_thread(control.get_agent, run["run_id"]))
        events = await db.list_agent_events(run["run_id"], limit=5000)
        row["review_evidence"] = review_evidence(events, inputs)
        report = assess(row, snapshot)
        report["launch_configuration"] = launch_config
        report["tool_calls"] = len({(e.get("payload") or {}).get("tool_id") for e in events if e["event_kind"] == "tool_start"})
        report["tool_names"] = sorted({(e.get("payload") or {}).get("name", "") for e in events if e["event_kind"] == "tool_start"})
        report["events_scanned"] = len(events)
        report["event_scan_limit"] = 5000
        report["tool_errors"] = sum(e["event_kind"] == "tool_result" and (e.get("payload") or {}).get("is_error") is True for e in events)
        report["raw_result"] = (row.get("result") or {}).get("text")
        report["final_result"] = ((row.get("result") or {}).get("result") or {}).get("result_text")
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        assert launch_config == {"model": MODEL, "effort": EFFORT}
    finally:
        await supervisor.stop()
        instance.should_exit = True
        await asyncio.wait_for(serving, 15)
        listener.close()
