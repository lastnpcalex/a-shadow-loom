from pathlib import Path


def test_loom_agent_contract_is_role_neutral():
    from exo.workspace.loom_agent_prompt import load_loom_agent_full

    text = load_loom_agent_full()

    assert "inside Loom" in text
    assert "Do not assume the task is software engineering" in text
    assert "Claude Code backed by a local model" in text
    assert "inside the active Loom instance" in text
    assert "Do not stop, restart, kill, replace, or reconfigure either host" in text
    assert "leave that lifecycle action to the human" in text
    assert "files currently on disk are the canonical workspace state" in text
    assert "never use them as a substitute for reading the live file" in text
    assert "Destructive Git operations are allowed only after Loom presents" in text
    assert "normally end in a focused local commit" in text
    assert "A dirty worktree is not a reason" in text
    assert "Stage only the files or hunks attributable to the current task" in text
    assert "Pushing, force-pushing, rebasing shared history" in text
    assert "renders responses as GitHub-flavored Markdown" in text
    assert "loom-agent-control.attach_to_chat" in text
    assert "loom-agent-control.link_file" in text
    assert "Creating, reading or mentioning a filename does not attach it" in text
    assert "filesystem path as literal, copyable text" in text
    assert "loom-agent-control" in text
    assert "provider-native children remain owned by this provider process" in text
    assert "does not automatically inherit this conversation transcript" in text
    assert "call `wait_agent` and then `get_agent`" in text
    assert "use `profile=\"local\"` only when a local model is intentional" in text
    assert "Pick a child model from `list_subagent_models`, not from memory" in text
    assert "exo-extension.json" in text
    assert "\"dashboard\"" in text
    assert "focused code agent" not in text.lower()


def test_contract_reads_agents_md_and_separates_refusal_sources():
    from exo.workspace.loom_agent_prompt import load_loom_agent_prompt

    text = load_loom_agent_prompt()

    assert "read its root `AGENTS.md` and the nearest subsystem `AGENTS.md` if they exist" in text
    assert "`[Loom policy]`" in text
    assert "`Denied by user in Loom UI`" in text
    assert "Do not repeat a refused call with the same tool and path" in text
    assert "load its schema with a tool-search tool" in text


def test_always_on_contract_states_lifecycle_and_delegation_rules():
    from exo.workspace.loom_agent_prompt import load_loom_agent_prompt

    text = load_loom_agent_prompt()

    assert "You run headlessly, so native subagents, background agents and wakeups you started" in text
    assert "may be cut off with no result when your turn ends" in text
    assert "not a provider-native Task or subagent tool" in text
    assert "Use subagents only for independent, parallel, or isolated workstreams" in text


def test_contract_documents_execute_and_external_grants():
    from exo.workspace.loom_agent_prompt import load_loom_agent_full

    text = load_loom_agent_full()
    assert "access.execute=True" in text
    assert "Children with neither write nor execute cannot run" in text
    assert "Absolute paths outside the workspace are accepted only with `sensitive=true`" in text


def test_always_on_contract_stays_within_budget():
    from exo.workspace.loom_agent_prompt import load_loom_agent_prompt

    # The core is sent on every turn, so any growth is paid on every turn.
    assert len(load_loom_agent_prompt()) <= 6000


def test_core_points_only_at_pages_that_exist():
    import re

    from exo.workspace.loom_agent_prompt import load_loom_agent_prompt, load_loom_man_pages

    pages_section = load_loom_agent_prompt().split("## Pages", 1)[1].split("## Handoff", 1)[0]
    named = set(re.findall(r"`([a-z][a-z0-9-]+)`", pages_section)) - {"loom_man"}
    assert named
    assert named <= set(load_loom_man_pages())


def test_loom_man_lists_topics_and_reads_pages():
    from exo.mcp import mcp_loom_agents
    from exo.workspace.loom_agent_prompt import load_loom_man_pages

    index = mcp_loom_agents.loom_man()
    for topic in load_loom_man_pages():
        assert f"{topic} - " in index
    assert mcp_loom_agents.loom_man("permissions").startswith("# Permissions and refusals")
    assert "A refusal names its source" in mcp_loom_agents.loom_man(" permissions ")
    assert mcp_loom_agents.loom_man("workspace-isolation").startswith("# Workspace isolation refusals")
    assert mcp_loom_agents.loom_man("../../secrets").startswith("Unknown topic")


def test_spawn_agent_docstring_matches_the_access_rules():
    source = (Path(__file__).resolve().parents[1] / "exo/mcp/mcp_loom_agents.py").read_text(encoding="utf-8")
    assert "an empty write list alone is" in source
    assert "access={\"read\":[...],\"execute\":True}" in source
    assert "Absolute paths outside the workspace are" in source
    assert "accepted only with sensitive=True" in source



def test_claude_ordinary_sessions_append_loom_contract():
    from exo.providers import claude_client

    appended = claude_client._loom_append_system_prompt("Extra provider note")

    assert appended is not None
    assert "inside Loom" in appended
    assert "Extra provider note" in appended


def test_claude_special_roles_do_not_get_generic_contract():
    from exo.providers import claude_client

    assert claude_client._loom_append_system_prompt(
        None, backstage_parent_id=12
    ) is None
    assert claude_client._loom_append_system_prompt(
        "Operator", nrol_operator=True
    ) == "Operator"


def test_codex_contract_uses_developer_instructions_without_agents_md(tmp_path):
    from exo.providers import codex_client

    instructions = codex_client._codex_developer_instructions("Project rules")

    assert "Project rules" in instructions
    assert "<loom_agent_contract provider=\"codex\">" in instructions
    assert "<user_task>" not in instructions
    assert not (tmp_path / "AGENTS.md").exists()


def test_codex_special_roles_do_not_get_generic_developer_override():
    from exo.providers import codex_client

    assert codex_client._codex_developer_instructions(
        "Project rules", backstage_parent_id=99
    ) is None
    assert codex_client._codex_developer_instructions(
        "Project rules", nrol_operator=True
    ) is None


def test_codex_config_read_developer_instructions_are_preserved():
    from exo.providers import codex_client

    response = {"result": {"config": {"developer_instructions": "Project rules"}}}
    assert codex_client._configured_developer_instructions(response) == "Project rules"
    assert codex_client._configured_developer_instructions({"error": {}}) is None


def test_codex_thread_request_uses_additive_instructions_on_start_and_fork():
    from exo.providers import codex_client

    args = ("C:/workspace", "gpt-5.6-sol", "on-request", "workspace-write")
    method, fresh = codex_client._codex_thread_request(
        *args, developer_instructions="Loom contract"
    )
    assert method == "thread/start"
    assert fresh["developerInstructions"] == "Loom contract"
    assert "baseInstructions" not in fresh

    method, forked = codex_client._codex_thread_request(
        *args,
        resume_session_id="thread-1",
        fork_session=True,
        developer_instructions="Loom contract",
    )
    assert method == "thread/fork"
    assert forked["developerInstructions"] == "Loom contract"
    assert "baseInstructions" not in forked


def test_agy_ordinary_prompt_gets_loom_contract_without_gemini_md(tmp_path):
    from exo.providers import gemini_client

    prompt = gemini_client._prepare_agy_prompt("run the script")

    assert "<loom_agent_contract provider=\"agy\">" in prompt
    assert "<loom_turn_rules provider=\"agy\">" in prompt
    assert "ignore any built-in" not in prompt.lower()
    assert "WaitMsBeforeAsync=10000" in prompt
    assert "NEVER take Option B" in prompt
    assert "Always take Option A" in prompt
    assert "<user_task>\nrun the script\n</user_task>" in prompt
    assert not (tmp_path / "GEMINI.md").exists()


def test_agy_acp_session_meta_respects_capability_and_roles():
    from exo.providers import gemini_client

    caps_supported = {
        "agentCapabilities": {
            "_meta": {"antigravity": {"tier": True, "systemPrompt": {"append": True}}}
        }
    }
    meta = gemini_client._agy_acp_session_meta(caps_supported)
    assert meta == {"antigravity": {"systemPrompt": {"append": gemini_client._AGY_TURN_RULES}}}
    assert gemini_client._agy_acp_session_meta({}) is None
    assert gemini_client._agy_acp_session_meta({"agentCapabilities": {}}) is None
    assert gemini_client._agy_acp_session_meta(caps_supported, preparation=True) is None
    assert gemini_client._agy_acp_session_meta(caps_supported, nrol_operator=True) is None
    assert gemini_client._agy_acp_session_meta(caps_supported, backstage_parent_id=99) is None


def test_agy_special_roles_keep_original_prompt():
    from exo.providers import gemini_client

    assert gemini_client._prepare_agy_prompt(
        "edit cards", backstage_parent_id=99
    ) == "edit cards"
    assert gemini_client._prepare_agy_prompt(
        "audit topic", nrol_operator=True
    ) == "audit topic"
    assert gemini_client._prepare_agy_prompt(
        "prepare context", preparation=True
    ) == "prepare context"
    resumed = gemini_client._prepare_agy_prompt("resume task", is_first_turn=False)
    assert "<loom_agent_contract" not in resumed
    assert '<loom_turn_rules provider="agy">' in resumed
    assert resumed.endswith("\n\nresume task")


def test_goose_ordinary_prompt_gets_loom_host_safety_contract():
    from exo.providers import goose_client

    prompt = goose_client._prepare_goose_prompt("inspect the workspace")

    assert '<loom_agent_contract provider="goose">' in prompt
    assert "inside the active Loom instance" in prompt
    assert "leave that lifecycle action to the human" in prompt
    assert "ExoHome casual chat" in prompt
    assert "new blank conversation branch as a fresh start" in prompt
    assert "not a project you must orient in before answering" in prompt
    assert "An empty or excluded history scope is normal on a fresh start" in prompt
    assert goose_client._prepare_goose_prompt(
        "resume task", is_first_turn=False
    ) == "resume task"


def test_dedicated_roles_identify_loom_and_forbid_host_restart():
    repo = Path(__file__).resolve().parent.parent
    role_prompts = [(repo / "docs/agents/backstage.md").read_text(encoding="utf-8")]
    operator_path = repo / "extensions" / "nrol-ao" / "nrol_ao" / "OPERATOR.md"
    if operator_path.is_file():
        role_prompts.append(operator_path.read_text(encoding="utf-8"))

    for role_prompt in role_prompts:
        assert "active Loom instance" in role_prompt
        assert "restart" in role_prompt
        assert "human operator" in role_prompt


def test_existing_operator_file_landing_still_uses_dedicated_role(tmp_path, monkeypatch):
    from exo.providers import codex_client
    from exo.extensions.managed_extensions import ExtensionRegistry

    operator_path = (
        codex_client.ROOT / "extensions" / "nrol-ao" / "nrol_ao" / "OPERATOR.md"
    )
    operator_md = (
        operator_path.read_text(encoding="utf-8")
        if operator_path.is_file()
        else (
            "# Operator Role\n\n"
            "You are running inside the active Loom instance.\n"
            "Never restart the host; leave restarts to the human operator.\n"
        )
    )
    monkeypatch.setattr(ExtensionRegistry, 'operator_profiles', lambda self, provider=None: [{}])
    monkeypatch.setattr(ExtensionRegistry, 'operator_instructions', lambda self, provider: operator_md)
    codex_client._ensure_operator_instructions(tmp_path)

    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == operator_md


def test_missing_operator_profile_preserves_workspace_instructions(tmp_path, monkeypatch):
    from exo.providers import codex_client
    from exo.extensions.managed_extensions import ExtensionRegistry
    instructions = tmp_path / 'AGENTS.md'
    instructions.write_text('Existing workspace instructions', encoding='utf-8')
    monkeypatch.setattr(ExtensionRegistry, 'operator_profiles', lambda self, provider=None: [])
    import pytest
    with pytest.raises(ValueError, match='No approved Codex operator'):
        codex_client._ensure_operator_instructions(tmp_path)
    assert instructions.read_text(encoding='utf-8') == 'Existing workspace instructions'


def test_claude_llama_sessions_append_image_warning():
    from exo.providers import claude_client

    normal = claude_client._loom_append_system_prompt("Extra note", use_llama=False)
    llama = claude_client._loom_append_system_prompt("Extra note", use_llama=True)

    assert "Never use file-reading tools" not in normal
    assert "Never use file-reading tools" in llama


def test_claude_session_injects_model_identity():
    from exo.providers import claude_client

    without = claude_client._loom_append_system_prompt("Extra note")
    with_model = claude_client._loom_append_system_prompt(
        "Extra note", use_umans=True, cc_model="umans-glm-5.2"
    )
    llama_model = claude_client._loom_append_system_prompt(
        "Extra note", use_llama=True, cc_model="qwen-27b"
    )
    api_model = claude_client._loom_append_system_prompt(
        "Extra note", cc_model="claude-opus-4-7"
    )

    # No model arg → no identity block (existing tests' default path unchanged)
    assert "Operating model" not in without
    # Umans: identifies provider + flags cache accounting
    assert "Operating model" in with_model
    assert "`umans-glm-5.2`" in with_model
    assert "Umans AI" in with_model
    # Llama: routes to local llama-server
    assert "`qwen-27b`" in llama_model
    assert "local llama-server" in llama_model
    # API: routes to Anthropic
    assert "`claude-opus-4-7`" in api_model
    assert "Anthropic API" in api_model


def test_claude_special_roles_skip_model_identity():
    from exo.providers import claude_client

    # nrol_operator and backstage use dedicated prompts, not the contract
    assert claude_client._loom_append_system_prompt(
        "Op", nrol_operator=True, cc_model="umans-glm-5.2"
    ) == "Op"
    assert claude_client._loom_append_system_prompt(
        None, backstage_parent_id=5, cc_model="umans-glm-5.2"
    ) is None


def test_swarm_man_page_uses_live_pareto_and_avoids_hardcoded_model_versions():
    from exo.mcp import mcp_loom_agents

    text = mcp_loom_agents.loom_man("swarm")
    low = text.lower()

    assert 'swarm(action="models")' in text
    assert "tier_recommendations" in text
    assert "never pick a model from memory" in low
    assert "unranked" in low
    assert "cross-family" in low
    assert "claude-fable-*" in text
    assert "*carbon*" in text

    forbidden_stale_slugs = (
        "gpt-5.4",
        "gemini-3.1",
        "gpt-6-astra",
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "claude-fable-5-1",
        "claude-fable-5-2",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
        "gemini-4-argon",
        "gemini-4-hydrogen",
        "gemini-4-carbon",
        "3.8-flash",
        "deepseek-v4.1",
        "glm-5.3",
    )
    for slug in forbidden_stale_slugs:
        assert slug not in low, f"Stale model slug leaked into swarm.md: {slug}"

