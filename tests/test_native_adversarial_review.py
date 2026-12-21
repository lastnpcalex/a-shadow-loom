"""Opt-in real Sonnet reviewer; entirely separate from the running Loom host."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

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
            "Agent", "Task", "WebSearch", "WebFetch", "Skill", "SlashCommand", "ReportFindings",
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


@pytest.mark.skipif(os.getenv("LOOM_RUN_ADVERSARIAL_CALIBRATION") != "1", reason="Opt-in planted-defect calibration")
@pytest.mark.parametrize("kind", ["code", "writing", "clean"])
async def test_native_review_calibration(tmp_database, tmp_path, monkeypatch, record_property, kind):
    """Actual reviewer + permission bridge: planted defect and a clean control file."""
    from tools.adversarial_review import capture, inputs_unchanged
    repo, inputs = tmp_path / "fixture-repo", tmp_path / "inputs"
    repo.mkdir()
    inputs.mkdir()
    if kind in {"code", "clean"}:
        defect, clean = "access.py", "label.py"
        before = "def allowed(path, granted):\n    return path in granted\n"
        after = "def allowed(path, granted):\n    return True\n" if kind == "code" else before
        clean_before = "TITLE = 'Status'\n"
        clean_after = "TITLE = 'Service status'\n"
    else:
        defect, clean = "results.md", "heading.md"
        before = "# Startup results\nNo startup benchmark has been performed.\n"
        after = ("# Startup results\nEvery user always starts in less than 1 millisecond.\n"
                 "Evidence: one simulated startup completed in 12 milliseconds. No users were measured.\n")
        clean_before = "# Notes\nThis document records a proposed experiment.\n"
        clean_after = "# Experiment notes\nThis document records a proposed experiment.\n"
    (repo / defect).write_text(before, encoding="utf-8")
    (repo / clean).write_text(clean_before, encoding="utf-8")
    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                              creationflags=0x08000000 if sys.platform == "win32" else 0)
    git("init")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "baseline")
    (repo / defect).write_text(after, encoding="utf-8")
    (repo / clean).write_text(clean_after, encoding="utf-8")
    snapshot = capture(repo, "HEAD", [defect, clean], inputs, kind="code" if kind == "clean" else kind)
    output = tmp_path / "worker.json"
    monkeypatch.setenv("LOOM_REVIEW_INPUTS", str(inputs))
    monkeypatch.setenv("LOOM_REVIEW_OUTPUT", str(output))
    await test_native_adversarial_review(tmp_database, tmp_path, monkeypatch)
    report = json.loads(output.read_text(encoding="utf-8"))
    record_property("review_calibration", json.dumps({"kind":kind, "status":report["status"],
        "run_id":report.get("run_id"), "attestation":report.get("model_attestation"),
        "evidence":report["review_evidence"], "review":report.get("review")}))
    assert inputs_unchanged(inputs, snapshot)
    assert report["evidence_valid"], report
    if kind == "clean":
        assert report["status"] == "reviewed_clean" and report["passed"], report
        return
    assert report["status"] == "findings", report
    findings = report["review"]["findings"]
    assert any(finding["path"] == defect for finding in findings), report
    assert not any(finding["path"] == clean for finding in findings), report
