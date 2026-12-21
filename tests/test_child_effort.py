"""Child effort reaches the actual adapter; unsupported requests fail closed."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from exo.core import database as db
import server
from exo.mcp import mcp_loom_agents as control
from exo.runtime.agent_supervisor import AgentSupervisor


@pytest.mark.parametrize("effort", ["low", "medium", "high", None])
async def test_child_effort_is_persisted_and_passed_to_claude(tmp_path, monkeypatch, effort):
    from exo.context import child_context
    monkeypatch.setattr(child_context, "prepare", AsyncMock(side_effect=lambda row, prompt, **kw: prompt))
    conv = await db.create_conversation("Effort", mode="claude", project_dir=str(tmp_path))
    supervisor = AgentSupervisor(server._launch_agent_run, target_resolver=server._resolve_agent_target)
    row = await supervisor.spawn(conv["id"], "review", harness="claude", model="claude-sonnet-5-5",
                                 effort=effort, project_dir=str(tmp_path), access={"read": ["."], "write": []})
    captured = {}
    async def launch(*a, **kwargs):
        captured.update(kwargs)
        async def stream():
            yield {"type": "result", "result_text": "done", "is_error": False}
        return SimpleNamespace(pid=None, returncode=0), stream()
    monkeypatch.setattr(server.claude_client, "run_claude", launch)
    monkeypatch.setattr(server, "_teardown_child_provider", AsyncMock())
    await supervisor._run_one(row)
    assert (await db.get_agent_run(row["run_id"]))["requested_effort"] == effort
    assert captured.get("effort") == effort
    if effort is None:
        assert "effort" not in captured  # retain the adapter's existing default


@pytest.mark.parametrize("harness,effort", [("claude", "max"), ("claude", []), ("local", "medium"),
                                           ("codex", "medium"), ("gemini", "medium")])
async def test_invalid_child_effort_never_queues(harness, effort, tmp_path):
    conv = await db.create_conversation("Reject effort", mode=harness)
    with pytest.raises(ValueError, match="effort"):
        await AgentSupervisor(server._launch_agent_run).spawn(conv["id"], "review", harness=harness,
                                                              effort=effort, project_dir=str(tmp_path))
    assert not await db.list_agent_runs(conv["id"])


async def test_nested_effort_validates_against_child_harness_not_conversation(tmp_path):
    conv = await db.create_conversation("Codex parent", mode="codex")
    parent = await db.create_agent_run("sonnet-coordinator", conv["id"], "coordinate", requested_harness="claude",
                                      requested_model="claude-sonnet-5-5", project_dir=str(tmp_path))
    await db.update_agent_run(parent["run_id"], status="running")
    row = await AgentSupervisor(server._launch_agent_run).spawn(conv["id"], "nested review",
                                                               parent_run_id=parent["run_id"], effort="medium")
    assert row["requested_effort"] == "medium" and row["requested_harness"] == "claude"


def test_mcp_spawn_transports_effort(monkeypatch, tmp_path):
    import json
    monkeypatch.setattr(control, "_config", lambda: (3000, 1, str(tmp_path), None, None))
    payloads = []
    def post(port, path, payload):
        payloads.append(payload)
        return {"run_id": "reviewer", "requested_effort": payload["effort"]}
    monkeypatch.setattr(control, "_post", post)
    assert json.loads(control.spawn_agent("review", harness="claude", effort="medium"))["requested_effort"] == "medium"
    assert payloads[0]["effort"] == "medium"


async def test_spawn_route_retains_effort_and_rejects_unsupported_harness(tmp_path, monkeypatch):
    # Effort admission is independent of this machine's discovered model cache.
    # Offer both requested models so the negative case reaches effort validation.
    catalog = AsyncMock(return_value=[
        {"group": "Anthropic", "models": [{"value": "claude-sonnet-5-5"}]},
        {"group": "ChatGPT Codex", "models": [{"value": "codex-gpt-6.1-sol"}]},
    ])
    monkeypatch.setattr(server, "_canonical_picker_catalog", catalog)
    monkeypatch.setattr(server, "_subagent_model_preferences",
                        lambda: {"disabled_harnesses": [], "disabled_models": [], "disfavored_harnesses": []})
    conv = await db.create_conversation("Route effort", mode="claude", project_dir=str(tmp_path))
    supervisor = AgentSupervisor(server._launch_agent_run, target_resolver=server._resolve_agent_target)
    monkeypatch.setattr(server, "_agent_supervisor", supervisor)
    payload = {"task": "review", "harness": "claude", "model": "claude-sonnet-5-5", "effort": "medium",
               "access": {"read": ["."], "write": [], "sensitive": False}}
    response = await server.api_spawn_agent_run(conv["id"], payload)
    assert response["requested_effort"] == "medium"
    assert response["requested_harness"] == "claude"
    assert response["requested_model"] == payload["model"]
    with pytest.raises(server.HTTPException) as rejected:
        await server.api_spawn_agent_run(conv["id"], {**payload, "harness": "codex", "model": "gpt-6.1-sol"})
    assert rejected.value.status_code == 400
    assert "effort" in rejected.value.detail
    assert len(await db.list_agent_runs(conv["id"])) == 1
    assert catalog.await_count == 2


async def test_existing_database_gains_optional_effort_without_changing_old_runs():
    conv = await db.create_conversation("Old run")
    await db.create_agent_run("old-effort", conv["id"], "task")
    connection = await db.get_db()
    await connection.execute("ALTER TABLE agent_runs DROP COLUMN requested_effort")
    await db._run_migrations(connection)
    assert (await db.get_agent_run("old-effort"))["requested_effort"] is None


@pytest.mark.parametrize("recover", ["cancel", "restart"])
async def test_verified_exit_clears_old_teardown_failure(tmp_path, monkeypatch, recover):
    conv = await db.create_conversation("Verified cancellation")
    row = await db.create_agent_run("old-teardown", conv["id"], "task", project_dir=str(tmp_path))
    await db.update_agent_run(row["run_id"], status="cancel_requested", cancel_requested=1,
                              failure_kind="teardown_unverified", error="old exit uncertainty", pid=None)
    supervisor = AgentSupervisor(server._launch_agent_run)
    if recover == "cancel":
        await supervisor.cancel(row["run_id"])
    else:
        await supervisor.start()
        await supervisor.stop()
    after = await db.get_agent_run(row["run_id"])
    assert after["status"] == "cancelled" and after["failure_kind"] is None and after["error"] is None


def test_running_worker_does_not_wait_for_model_attestation_to_report_lifecycle():
    from exo.runtime import agent_access
    row = {"status": "running", "model_attestation": {"status": "configured", "verification_level": "launch_config"}}
    assert agent_access.run_metadata(row)["execution_state"] == "running"
