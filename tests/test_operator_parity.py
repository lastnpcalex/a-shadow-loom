"""Generic operator-mode parity across providers, driven by registered extension profiles.

Unit layer only: launch-parameter builders, the provider guard and registry
scope isolation, using fixture extensions. Live acceptance checks stay manual
per provider.
"""

import json
from pathlib import Path

import pytest


# --- Image-gate invariant ----------------------------------------------------
# The describe_image pre-flight (server.py ~5025 & ~5646) and the "use
# describe_image, don't Read images" system-prompt warning
# (claude_client._loom_append_system_prompt, use_llama-only) are THREE legs of
# one stool: a provider needs the text-summary detour IFF it lacks native
# Anthropic image-content transport. umans rides the same transport as Claude
# (api.code.umans.ai via claude_client.run_claude), so Read delivers image
# bytes to it directly — the pre-flight would replace pixels with a worse text
# note AND inject a "do NOT read image files" header (server.py ~5083),
# blinding the model. The bug was the two gates disagreeing for umans:
# warning=use_llama only, pre-flight=use_llama OR use_umans. This invariant
# would have caught it. See [[loom-recurring-bug-shapes]] (multi-file
# invariant class) and [[ground-claims-in-code]].

def _describe_preflight_gates() -> dict[str, bool]:
    """Static source check: which use_* flag each describe gate keys on.

    Reads server.py text rather than driving the websocket generation flow —
    the invariant is about the *source-level agreement* between the pre-flight
    gates and the system-prompt warning, not runtime dispatch. A brittle
    end-to-end harness would couple to message persistence and break on
    unrelated changes; this catches the drift class directly.
    """
    import server

    src = Path(server.__file__).read_text(encoding="utf-8")
    # Both pre-flight gates must be `use_llama`-only, matching the warning.
    # The original bug had `use_llama or use_umans` here.
    has_umans_gate = "use_llama or use_umans" in src
    return {
        "preflight_has_umans_gate": has_umans_gate,
        "primary_gate_llama_only": "if use_llama and image_files:" in src,
        "resume_gate_llama_only": src.count("if use_llama and image_files:") >= 2,
    }


def test_image_describe_preflight_excludes_umans():
    """umans takes the Claude path: native image content blocks via Read, no
    describe_image pre-flight. The pre-flight gates must NOT mention use_umans."""
    gates = _describe_preflight_gates()
    assert not gates["preflight_has_umans_gate"], (
        "describe_image pre-flight is gated on use_umans — umans uses the same "
        "Anthropic transport as Claude (Read delivers pixels natively), so a "
        "pre-flight text summary both replaces the image and injects a "
        "'do NOT read image files' header that blinds the model. See "
        "[[loom-recurring-bug-shapes]] multi-file invariant."
    )
    assert gates["primary_gate_llama_only"], (
        "primary pre-flight gate no longer reads `if use_llama and image_files:` — "
        "the gate was restructured; update this invariant test deliberately"
    )
    assert gates["resume_gate_llama_only"], (
        "resume/re-attach pre-flight gate (the second `if use_llama and image_files:`) "
        "is missing or restructured — both gates must stay in lockstep"
    )


def _image_warning_gate_is_llama_only() -> bool:
    """True iff the 'use describe_image, don't Read images' system-prompt
    warning is gated on `use_llama` only (not also use_umans).

    Scoped to the image_warning block specifically. `use_llama or use_umans`
    appears LEGITIMATELY elsewhere in claude_client.py (the WebSearch/WebFetch
    block and MCP web-tools registration — umans genuinely lacks built-in web
    search, same as llama). Those shared gates are correct; only the image
    warning must be llama-only, because umans takes native image content blocks
    through the same Anthropic transport as Claude.
    """
    from exo.providers import claude_client
    import re

    src = Path(claude_client.__file__).read_text(encoding="utf-8")
    # The warning lives in _loom_append_system_prompt. Extract the if-block that
    # assigns image_warning so we only judge the image gate, not the web gates.
    m = re.search(r"(if use_llama[^:\n]*:\s*\n\s*image_warning\s*=\s*\()", src)
    if not m:
        return False  # warning block restructured — investigate deliberately
    # Take the block from the `if` through the contract append that closes it.
    start = m.start()
    end = src.find("return merge_system_prompts", start)
    block = src[start:end] if end != -1 else src[start:]
    return "use_umans" not in block


def test_image_warning_gate_matches_preflight_gate():
    """The invariant: the set of providers warned (use_llama) MUST equal the
    set of providers pre-described (use_llama). The two gates live in different
    files (claude_client.py vs server.py) with no call linking them — this
    assertion is the only enforcement that they agree.

    The warning block must be `use_llama`-only AND the pre-flight must be
    `use_llama`-only. Asserting both keeps a new visionless provider from being
    added to one gate and not the other.
    """
    warning_is_llama_only = _image_warning_gate_is_llama_only()
    preflight_is_llama_only = not _describe_preflight_gates()["preflight_has_umans_gate"]

    assert warning_is_llama_only, (
        "system-prompt image warning in claude_client is no longer `use_llama`-only "
        "or also fires for umans — the warning and the pre-flight must agree on "
        "which providers get the visionless text-summary detour"
    )
    assert preflight_is_llama_only, (
        "describe pre-flight in server.py is not `use_llama`-only — see "
        "test_image_describe_preflight_excludes_umans for the transport rationale"
    )



# --- Generic operator fixtures ----------------------------------------------

OPERATOR_TEXT = "# Fixture operator\nRead-only role rules from the fixture extension.\n"


def _write_extension(root, ext_id, mcp_name, scope, providers=None):
    """Write a stdio MCP extension manifest (optionally with an operator profile)."""
    ext = root / ext_id
    ext.mkdir(parents=True)
    (ext / "server.py").write_text("# fixture MCP server; never launched in tests\n", encoding="utf-8")
    manifest = {
        "schema_version": 1, "id": ext_id, "name": ext_id, "kind": "mcp",
        "workspace_root": ".", "cwd": ".",
        "mcp": {"name": mcp_name, "transport": "stdio", "attach": True, "scope": scope,
                "command": ["{python}", "server.py"]},
    }
    if providers is not None:
        (ext / "OPERATOR.md").write_text(OPERATOR_TEXT, encoding="utf-8")
        manifest["operator"] = {"label": "Fixture", "instructions": "OPERATOR.md",
                                "providers": providers}
    path = ext / "exo-extension.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


@pytest.fixture
def state_env(tmp_path, monkeypatch):
    """Isolated external state root with an empty extension registry."""
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "state"))
    from exo.extensions.managed_extensions import ExtensionRegistry
    return ExtensionRegistry()


@pytest.fixture
def operator_registry(tmp_path, state_env):
    """Approved operator extension plus an unrelated ordinary-scope extension."""
    state_env.register(_write_extension(
        tmp_path / "exts", "fixture-ops", "fixture-ops-mcp", ["operator"],
        providers=["claude", "codex", "gemini", "umans"]))
    state_env.register(_write_extension(
        tmp_path / "exts", "fixture-ordinary", "fixture-ordinary-mcp", ["ordinary"]))
    return state_env


# --- Step 0: provider guard ------------------------------------------------

def test_operator_guard_allows_claude_family(operator_registry):
    import server

    assert server._operator_block_reason("sonnet") is None
    assert server._operator_block_reason("claude-opus-4-6") is None
    # Local llama reuses the claude_client launch profile, so it stays allowed.
    assert server._operator_block_reason("some-model.gguf") is None


def test_operator_guard_allows_umans(operator_registry):
    """umans launches through claude_client (same lockdown), so a profile may
    list it as its own provider entry."""
    import server

    assert server._operator_block_reason("umans-glm-5.2") is None
    assert server._operator_block_reason("umans-coder") is None
    assert "umans" in operator_registry.operator_providers()


def test_operator_guard_blocks_providers_outside_profiles(tmp_path, state_env):
    import server

    state_env.register(_write_extension(
        tmp_path / "exts", "claude-only", "claude-only-mcp", ["operator"], providers=["claude"]))
    blocked = server._operator_block_reason("gpt-5.5")
    assert blocked and "'codex'" in blocked and "claude" in blocked
    blocked = server._operator_block_reason("gemini 3.5 flash")
    assert blocked and "'gemini'" in blocked
    # Explicit Umans routing must be checked against Umans profiles even
    # when the stored selector has no umans prefix.
    assert server._operator_block_reason("third-party-model") is None
    blocked = server._operator_block_reason("third-party-model", use_umans=True)
    assert blocked and "'umans'" in blocked


def test_operator_guard_fails_closed_without_profile(state_env, tmp_path):
    import server

    blocked = server._operator_block_reason("sonnet")
    assert blocked and "approved operator extension profile" in blocked
    assert server._operator_mcp_names() == []
    # An approved extension with no operator profile does not satisfy the guard.
    state_env.register(_write_extension(
        tmp_path / "exts", "no-profile", "no-profile-mcp", ["operator", "ordinary"]))
    assert server._operator_block_reason("sonnet")


def test_operator_guard_ignores_edited_unapproved_manifest(operator_registry, tmp_path):
    """A manifest edited after approval stops granting operator access."""
    import server

    path = tmp_path / "exts" / "fixture-ops" / "exo-extension.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["mcp"]["command"] = ["{python}", "other.py"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert server._operator_block_reason("sonnet")


async def test_operator_creation_refuses_unported_provider(client, tmp_path, state_env):
    state_env.register(_write_extension(
        tmp_path / "exts", "claude-only", "claude-only-mcp", ["operator"], providers=["claude"]))
    resp = await client.post("/api/conversations", json={
        "title": "operator", "operator_mode": True, "cc_model": "gpt-5.5",
    })
    assert resp.status_code == 400
    assert "'codex'" in resp.json()["detail"]


async def test_operator_creation_requires_profile_and_creates_nothing(client, tmp_path, state_env):
    for body in ({"operator_mode": True}, {"nrol_operator": True}):
        resp = await client.post("/api/conversations", json={
            "title": "operator", "cc_model": "sonnet", **body})
        assert resp.status_code == 400
        assert "approved operator extension profile" in resp.json()["detail"]
    # Failing closed must not provision the default workspace.
    assert not (tmp_path / "state" / "operator-workspace").exists()
    from exo.core import database as db
    assert [c for c in await db.list_conversations() if c.get("operator_mode")] == []


async def test_operator_creation_uses_neutral_workspace_outside_checkout(
        client, operator_registry, tmp_path):
    resp = await client.post("/api/conversations", json={
        "title": "operator", "operator_mode": True, "cc_model": "sonnet",
    })
    assert resp.status_code == 200
    conv = resp.json()
    assert conv["operator_mode"] == 1 and conv["nrol_operator"] == 1
    workspace = Path(conv["project_dir"]).resolve()
    assert workspace == (tmp_path / "state" / "operator-workspace").resolve()
    assert not workspace.is_relative_to(Path(__file__).resolve().parents[1])
    # Nothing extension-specific is provisioned by core.
    assert list(workspace.iterdir()) == []


async def test_legacy_nrol_operator_alias_still_creates_operator(client, operator_registry):
    resp = await client.post("/api/conversations", json={
        "title": "operator", "nrol_operator": True, "cc_model": "sonnet",
    })
    assert resp.status_code == 200
    assert resp.json()["operator_mode"] == 1


async def test_operator_mode_is_fixed_after_creation(client, operator_registry):
    created = (await client.post("/api/conversations", json={
        "title": "operator", "operator_mode": True, "cc_model": "sonnet"})).json()
    ordinary = (await client.post("/api/conversations", json={
        "title": "plain", "cc_model": "sonnet"})).json()
    assert ordinary["operator_mode"] == 0

    assert (await client.put(f"/api/conversations/{created['id']}",
                             json={"operator_mode": False})).status_code == 400
    assert (await client.put(f"/api/conversations/{ordinary['id']}",
                             json={"nrol_operator": True})).status_code == 400
    # Echoing the current value is a no-op round-trip.
    assert (await client.put(f"/api/conversations/{created['id']}",
                             json={"operator_mode": True, "title": "renamed"})).status_code == 200


async def test_legacy_operator_rows_keep_identity_without_migration(tmp_database, tmp_path):
    from exo.core import database as db

    conv = await db.create_conversation("Legacy", mode="claude", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], nrol_operator=1)
    stored = await db.get_conversation(conv["id"])
    assert stored["nrol_operator"] == 1 and stored["operator_mode"] == 1
    assert any(c["operator_mode"] == 1 for c in await db.list_conversations())

    other = await db.create_conversation("Alias", mode="claude", project_dir=str(tmp_path))
    await db.update_conversation_fields(other["id"], operator_mode=1)
    assert (await db.get_conversation(other["id"]))["nrol_operator"] == 1
    # An explicit legacy key wins when both are supplied.
    await db.update_conversation_fields(other["id"], operator_mode=1, nrol_operator=0)
    assert (await db.get_conversation(other["id"]))["nrol_operator"] == 0


async def test_fork_inherits_operator_flag(tmp_database, tmp_path):
    # Observed live (conv 172): forking an operator conversation dropped
    # nrol_operator, so the fork launched codex with no lockdown — a silent
    # privilege escalation. The flag is identity and must survive the fork.
    from exo.core import database as db

    conv = await db.create_conversation(
        "Operator", mode="claude", project_dir=str(tmp_path)
    )
    await db.update_conversation_fields(conv["id"], nrol_operator=1)
    msg = await db.add_message(conv["id"], "user", "hello")

    fork = await db.fork_conversation(conv["id"], msg["id"])
    forked = await db.get_conversation(fork["id"])
    assert forked["nrol_operator"] == 1
    assert forked["operator_mode"] == 1


async def test_old_operator_conversation_fails_closed_before_launch(
        tmp_database, state_env, monkeypatch):
    """A pre-existing operator conversation must not launch any provider when
    its extension is gone, whatever provider its model routes to."""
    from exo.core import database as db
    import server

    launched = []

    async def fake_launch(*args, **kwargs):
        launched.append(kwargs)
        raise AssertionError("provider launched without an approved operator profile")

    monkeypatch.setattr(server.gemini_client, "run_gemini", fake_launch)
    monkeypatch.setattr(server.claude_client, "run_claude", fake_launch)
    monkeypatch.setattr(server.codex_client, "run_codex", fake_launch)

    for model, mode in (("gemini-3.5-flash", "gemini"), ("sonnet", "claude"), ("gpt-5.5", "codex")):
        conv = await db.create_conversation("Old operator", mode=mode, project_dir=".")
        await db.update_conversation_fields(conv["id"], nrol_operator=1, cc_model=model)
        user = await db.add_message(conv["id"], "user", "scan")
        await server._handle_claude_generation(
            websocket=None, conv_id=conv["id"],
            conv=await db.get_conversation(conv["id"]),
            data={"action": "generate", "parent_id": user["id"], "cc_model": model},
        )
    assert launched == []


async def test_explicit_umans_operator_route_is_rejected_at_server_guard(tmp_database, tmp_path, state_env, monkeypatch):
    from exo.core import database as db
    import server
    from unittest.mock import AsyncMock

    state_env.register(_write_extension(tmp_path / "profiles", "claude-only", "claude-mcp",
                                       ["operator"], providers=["claude"]))
    conv = await db.create_conversation("Umans operator", mode="umans", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], nrol_operator=1, cc_model="third-party-model")
    user = await db.add_message(conv["id"], "user", "scan")
    launched = AsyncMock(side_effect=AssertionError("server guard must reject before launch"))
    sent = AsyncMock()
    monkeypatch.setattr(server.claude_client, "run_claude", launched)
    monkeypatch.setattr(server, "_ws_send", sent)
    await server._handle_umans_generation(
        websocket=None, conv_id=conv["id"], conv=await db.get_conversation(conv["id"]),
        data={"action": "generate", "parent_id": user["id"], "cc_model": "third-party-model"})
    launched.assert_not_called()
    assert any(call.args[1].get("type") == "error" and "'umans'" in call.args[1].get("error", "")
               for call in sent.call_args_list)


# --- Codex port --------------------------------------------------------------

def test_codex_operator_launch_policies():
    from exo.providers import codex_client

    assert codex_client._codex_launch_policies("default", nrol_operator=True) == (
        "never", "read-only",
    )
    assert codex_client._codex_launch_policies("default") == (
        "on-request", "workspace-write",
    )


def test_codex_operator_sandbox_policy_is_read_only(tmp_path):
    from exo.providers import codex_client

    assert codex_client._app_sandbox_policy(str(tmp_path), nrol_operator=True) == {
        "type": "readOnly",
    }
    default = codex_client._app_sandbox_policy(str(tmp_path))
    assert default["type"] == "workspaceWrite"
    assert default["writableRoots"] == [str(tmp_path)]


def test_registry_scopes_isolate_operator_and_ordinary_surfaces(operator_registry):
    operator = operator_registry.mcp_servers(scope="operator", provider="claude", conv_id=7, loom_port=8000)
    ordinary = operator_registry.mcp_servers(scope="ordinary", conv_id=7, loom_port=8000)
    assert set(operator) == {"fixture-ops-mcp"}
    assert set(ordinary) == {"fixture-ordinary-mcp"}
    assert operator["fixture-ops-mcp"]["env"]["LOOM_CONV_ID"] == "7"
    assert operator["fixture-ops-mcp"]["env"]["LOOM_SESSION_SCOPE"] == "operator"
    assert operator_registry.operator_instructions("claude") == OPERATOR_TEXT
    assert operator_registry.operator_providers() == {"claude", "codex", "gemini", "umans"}


def test_codex_thread_mcp_surface_is_strict(operator_registry):
    from exo.providers import codex_client

    # Ordinary threads: ordinary extensions plus the child-run control surface;
    # operator-scoped extensions never leak in.
    ordinary = codex_client._thread_mcp_servers(7, 8000)
    assert set(ordinary) == {"fixture-ordinary-mcp", "loom-agent-control"}
    assert ordinary["loom-agent-control"]["env"]["LOOM_CONV_ID"] == "7"

    servers = codex_client._thread_mcp_servers(7, 8000, nrol_operator=True)
    assert set(servers) == {"fixture-ops-mcp", "web-tools"}
    assert servers["fixture-ops-mcp"]["env"]["LOOM_CONV_ID"] == "7"
    # Backstage threads never receive extension surfaces.
    backstage = codex_client._thread_mcp_servers(7, 8000, backstage_parent_id=3)
    assert "fixture-ordinary-mcp" not in backstage and "fixture-ops-mcp" not in backstage


def test_codex_operator_instructions_land_as_agents_md(operator_registry, tmp_path):
    from exo.providers import codex_client

    workspace = tmp_path / "ws"
    workspace.mkdir()
    codex_client._ensure_operator_instructions(workspace)
    assert (workspace / "AGENTS.md").read_text(encoding="utf-8") == OPERATOR_TEXT


@pytest.mark.parametrize("operator_mode", [False, True])
async def test_codex_goal_control_launch_preserves_operator_boundary(operator_registry, tmp_path, monkeypatch, operator_mode):
    import asyncio
    from exo.providers import codex_client

    monkeypatch.setattr(codex_client, "_find_codex_exe", lambda: "fixture-codex")
    captured = {}
    class CapturedLaunch(Exception):
        pass
    async def capture(*args, **kwargs):
        captured.update(args=args, **kwargs)
        raise CapturedLaunch()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    with pytest.raises(CapturedLaunch):
        await codex_client.manage_codex_goal("set", str(tmp_path), nrol_operator=operator_mode,
                                             objective="Fixture goal", model="gpt-5.5")
    # This reaches the real launch boundary rather than mocking the entire
    # controller, including the ordinary path that formerly raised NameError.
    assert captured["env"].get("LOOM_OPERATOR_MODE") == ("1" if operator_mode else None)
    config_text = " ".join(captured["args"])
    assert ("fixture-ops-mcp" in config_text) is operator_mode
    assert ("fixture-ordinary-mcp" in config_text) is not operator_mode


async def test_codex_operator_goal_control_refuses_missing_profile(state_env, tmp_path, monkeypatch):
    import asyncio
    from exo.providers import codex_client
    from unittest.mock import AsyncMock

    launched = AsyncMock(side_effect=AssertionError("goal controller must not launch"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launched)
    with pytest.raises(ValueError, match="No approved Codex operator"):
        await codex_client.manage_codex_goal("set", str(tmp_path), nrol_operator=True)
    launched.assert_not_called()


async def test_operator_goal_api_refuses_unapproved_profile(client, state_env, tmp_path, monkeypatch):
    from exo.core import database as db
    import server
    from unittest.mock import AsyncMock

    conv = await db.create_conversation("Operator goal", mode="codex", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], nrol_operator=1, cc_model="gpt-5.5")
    control = AsyncMock(side_effect=AssertionError("unapproved operator goal launch"))
    monkeypatch.setattr(server.codex_client, "manage_codex_goal", control)
    response = await client.post(f"/api/conversations/{conv['id']}/codex-goal",
                                 json={"action": "set", "objective": "Fixture goal"})
    assert response.status_code == 400
    assert "approved operator extension profile" in response.json()["detail"]
    control.assert_not_called()


@pytest.mark.parametrize("action", ["set", "pause", "resume"])
@pytest.mark.parametrize("role_kind", ["file", "directory"])
async def test_operator_goal_api_reports_role_file_refusal(client, operator_registry, tmp_path, monkeypatch, action, role_kind):
    import asyncio
    from exo.core import database as db
    from unittest.mock import AsyncMock

    conv = await db.create_conversation("Operator goal", mode="codex", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], nrol_operator=1, cc_model="gpt-5.5")
    role = tmp_path / "AGENTS.md"
    if role_kind == "directory":
        role.mkdir()
        preserved = role / "user-notes.md"
    else:
        preserved = role
    preserved.write_text("User's existing instructions", encoding="utf-8")
    launched = AsyncMock(side_effect=AssertionError("refused role must not launch"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launched)
    response = await client.post(f"/api/conversations/{conv['id']}/codex-goal",
                                 json={"action": action, "objective": "Fixture goal"})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert ("Unable to prepare operator role AGENTS.md" if role_kind == "directory"
            else "Refusing to replace existing AGENTS.md") in detail
    assert preserved.read_text(encoding="utf-8") == "User's existing instructions"
    launched.assert_not_called()


def test_codex_diagnostics_include_shared_operator_mcp_without_profile(operator_registry, tmp_path):
    import server
    from exo.providers import codex_client

    operator_registry.register(_write_extension(tmp_path / "shared", "shared-tools", "shared-mcp", ["operator"]))
    assert server._operator_mcp_names() == sorted(codex_client._thread_mcp_servers(7, 8123, nrol_operator=True))


async def test_codex_diagnostics_reports_operator_lockdown(
        tmp_database, tmp_path, operator_registry):
    from exo.core import database as db
    import server

    conv = await db.create_conversation(
        "Operator Diag", mode="claude", project_dir=str(tmp_path)
    )
    await db.update_conversation_fields(conv["id"], nrol_operator=1)

    result = await server.codex_diagnostics(conv_id=conv["id"])

    assert result["expected_launch"]["sandbox"] == "read-only"
    assert result["expected_launch"]["approval_policy"] == "never"
    assert result["expected_launch"]["writable_roots"] == []
    assert result["expected_launch"]["mcp_servers"] == ["fixture-ops-mcp", "web-tools"]


# --- agy port ----------------------------------------------------------------


@pytest.fixture
def provider_profiles(tmp_path, state_env):
    for provider in ("claude", "codex", "gemini", "umans"):
        path = _write_extension(tmp_path / "profiles", provider + "-only", provider + "-mcp",
                                ["operator"], providers=[provider])
        (path.parent / "OPERATOR.md").write_text(provider + " instructions", encoding="utf-8")
        state_env.register(path)
    return state_env


@pytest.mark.parametrize("provider", ["claude", "codex", "gemini", "umans"])
def test_operator_profiles_tools_and_instructions_follow_destination(provider_profiles, provider):
    registry = provider_profiles
    assert set(registry.mcp_servers(scope="operator", provider=provider)) == {provider + "-mcp"}
    assert registry.operator_instructions(provider) == provider + " instructions"
    assert [p["extension_id"] for p in registry.operator_profiles(provider)] == [provider + "-only"]


def test_duplicate_operator_names_fail_closed_across_provider_routes(tmp_path, state_env):
    import server

    for provider in ("claude", "codex"):
        state_env.register(_write_extension(tmp_path / "profiles", provider + "-only", "shared-name",
                                           ["operator"], providers=[provider]))
    # Global uniqueness is the documented manifest contract, even when the
    # duplicate profiles target different providers. Guard and launch agree.
    assert state_env.operator_profiles() == []
    for provider, model in (("claude", "sonnet"), ("codex", "gpt-5.5")):
        assert server._operator_block_reason(model)
        assert state_env.mcp_servers(scope="operator", provider=provider) == {}
        assert state_env.operator_instructions(provider) == ""


def test_codex_and_agy_operator_launch_select_only_matching_profiles(provider_profiles, tmp_path):
    from exo.providers import codex_client
    from exo.providers import gemini_client
    import server

    workspace = tmp_path / "operator"
    (workspace / ".git").mkdir(parents=True)
    codex_client._ensure_operator_instructions(workspace)
    assert (workspace / "AGENTS.md").read_text(encoding="utf-8") == "codex instructions"
    assert set(codex_client._thread_mcp_servers(7, 8123, nrol_operator=True)) == {"codex-mcp", "web-tools"}
    assert server._operator_mcp_names() == ["codex-mcp", "web-tools"]
    gemini_client._configure_operator(str(workspace), 7, 8123)
    assert (workspace / "GEMINI.md").read_text(encoding="utf-8") == "gemini instructions"
    config = json.loads((workspace / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    assert set(config["mcpServers"]) == {"gemini-mcp", "web-tools"}


@pytest.mark.parametrize("provider", ["claude", "umans"])
async def test_claude_operator_launch_selects_destination_profile(provider_profiles, tmp_path, monkeypatch, provider):
    import asyncio
    from exo.providers import claude_client
    from exo.context import replay_budget
    from unittest.mock import AsyncMock

    monkeypatch.setattr(claude_client, "_configure_permission_hook", lambda *a, **k: None)
    monkeypatch.setattr(replay_budget, "check_fresh_payload", AsyncMock())
    captured = []
    class CapturedLaunch(Exception):
        pass
    async def capture(*args, **kwargs):
        captured.extend(args)
        raise CapturedLaunch()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    with pytest.raises(CapturedLaunch):
        await claude_client.run_claude("hello", str(tmp_path), nrol_operator=True,
                                       use_umans=provider == "umans")
    configs = [json.loads(captured[i + 1])["mcpServers"]
               for i, arg in enumerate(captured) if arg == "--mcp-config"]
    attached = {name for config in configs for name in config}
    assert attached & {p + "-mcp" for p in ("claude", "codex", "gemini", "umans")} == {provider + "-mcp"}
    prompts = [captured[i + 1] for i, arg in enumerate(captured) if arg == "--append-system-prompt"]
    assert provider + " instructions" in prompts
    assert not any(p + " instructions" in text for p in ("claude", "codex", "gemini", "umans")
                   if p != provider for text in prompts)


@pytest.mark.parametrize("provider", ["codex", "gemini"])
def test_instructionless_operator_profile_clears_previous_role(state_env, tmp_path, provider):
    from exo.providers import codex_client
    from exo.providers import gemini_client

    path = _write_extension(tmp_path / "profiles", provider + "-only", "blank-mcp",
                            ["operator"], providers=[provider])
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["operator"].pop("instructions")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    state_env.register(path)
    workspace = tmp_path / "operator"
    (workspace / ".git").mkdir(parents=True)
    name = "AGENTS.md" if provider == "codex" else "GEMINI.md"
    from exo.extensions.managed_extensions import write_operator_role
    write_operator_role(workspace, name, "Stale role from another profile")
    if provider == "codex":
        codex_client._ensure_operator_instructions(workspace)
    else:
        gemini_client._configure_operator(str(workspace), 7, 8123)
    assert (workspace / name).read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("provider", ["codex", "gemini"])
@pytest.mark.parametrize("edited", [False, True])
def test_operator_role_preserves_unowned_or_edited_files(state_env, tmp_path, provider, edited):
    from exo.providers import codex_client
    from exo.providers import gemini_client
    from exo.extensions.managed_extensions import ExtensionError, write_operator_role

    path = _write_extension(tmp_path / "profiles", provider + "-only", "blank-mcp",
                            ["operator"], providers=[provider])
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["operator"].pop("instructions")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    state_env.register(path)
    workspace = tmp_path / "operator"
    (workspace / ".git").mkdir(parents=True)
    name = "AGENTS.md" if provider == "codex" else "GEMINI.md"
    if edited:
        write_operator_role(workspace, name, "Generated role")
    (workspace / name).write_text("User's instructions must survive", encoding="utf-8")
    with pytest.raises(ExtensionError, match="Refusing to replace existing"):
        if provider == "codex":
            codex_client._ensure_operator_instructions(workspace)
        else:
            gemini_client._configure_operator(str(workspace), 7, 8123)
    assert (workspace / name).read_text(encoding="utf-8") == "User's instructions must survive"


def test_identical_legacy_role_is_reused_without_claiming_ownership(state_env, tmp_path):
    from exo.extensions.managed_extensions import ExtensionError, write_operator_role

    role = tmp_path / "AGENTS.md"
    role.write_text("Legacy approved role", encoding="utf-8")
    write_operator_role(tmp_path, "AGENTS.md", "Legacy approved role")
    with pytest.raises(ExtensionError, match="Refusing to replace existing"):
        write_operator_role(tmp_path, "AGENTS.md", "")
    assert role.read_text(encoding="utf-8") == "Legacy approved role"


@pytest.mark.parametrize("use_umans", [False, True])
async def test_claude_operator_launch_refuses_missing_destination_profile(state_env, tmp_path, monkeypatch, use_umans):
    import asyncio
    from exo.providers import claude_client
    from exo.context import replay_budget
    from unittest.mock import AsyncMock

    # A profile for the other Claude transport cannot satisfy this launch,
    # including when a caller's model classification disagrees with use_umans.
    other = "claude" if use_umans else "umans"
    state_env.register(_write_extension(tmp_path / "profiles", other + "-only", "other-mcp",
                                       ["operator"], providers=[other]))
    monkeypatch.setattr(claude_client, "_configure_permission_hook", lambda *a, **k: None)
    monkeypatch.setattr(replay_budget, "check_fresh_payload", AsyncMock())
    launched = AsyncMock(side_effect=AssertionError("must not launch without the destination profile"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launched)
    with pytest.raises(ValueError, match="No approved .* operator extension profile"):
        await claude_client.run_claude("hello", str(tmp_path), nrol_operator=True, use_umans=use_umans)
    launched.assert_not_called()


@pytest.mark.parametrize("routes", [
    {"use_umans": True, "use_llama": True},
    {"use_umans": True, "use_openrouter": True},
    {"use_dream": True},
])
async def test_operator_refuses_conflicting_or_unsupported_claude_routes(tmp_path, monkeypatch, routes):
    from exo.providers import claude_client
    from unittest.mock import AsyncMock

    probe = AsyncMock(side_effect=AssertionError("invalid operator route must not probe a provider"))
    monkeypatch.setattr(claude_client.openrouter_client, "ensure_budget_available", probe)
    workspace = tmp_path / "operator-workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="one supported provider route"):
        await claude_client.run_claude("hello", str(workspace), nrol_operator=True, **routes)
    probe.assert_not_called()
    assert list(workspace.iterdir()) == []

def test_agy_operator_workspace_config(operator_registry, tmp_path):
    from exo.providers import gemini_client

    workspace = tmp_path / "ws"
    (workspace / ".git").mkdir(parents=True)  # its own agy workspace root
    gemini_client._configure_operator(str(workspace), conv_id=7, server_port=8123)

    mcp = json.loads(
        (workspace / ".agents" / "mcp_config.json").read_text(encoding="utf-8")
    )
    assert set(mcp["mcpServers"]) == {"fixture-ops-mcp", "web-tools"}
    assert mcp["mcpServers"]["fixture-ops-mcp"]["env"]["LOOM_CONV_ID"] == "7"
    assert mcp["mcpServers"]["fixture-ops-mcp"]["env"]["LOOM_PORT"] == "8123"
    # agy's mcp_config.json format carries no codex-only keys.
    assert "default_tools_approval_mode" not in mcp["mcpServers"]["fixture-ops-mcp"]
    assert (workspace / "GEMINI.md").read_text(encoding="utf-8") == OPERATOR_TEXT


def test_agy_operator_never_writes_role_into_enclosing_repo_root(operator_registry, tmp_path):
    """An operator workspace nested in a repo must not leak its read-only role
    (GEMINI.md) or MCP surface into the repo root, where every ordinary agy
    session in that repo would load it."""
    from exo.providers import gemini_client

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    workspace = repo / "workspaces" / "operator"
    workspace.mkdir(parents=True)

    with pytest.raises(ValueError):
        gemini_client._configure_operator(str(workspace), conv_id=7, server_port=8123)

    assert not (repo / "GEMINI.md").exists()
    assert not (repo / ".agents").exists()
    assert not (workspace / "GEMINI.md").exists()


def test_agy_operator_without_profile_fails_closed(state_env, tmp_path):
    from exo.providers import gemini_client

    workspace = tmp_path / "ws"
    (workspace / ".git").mkdir(parents=True)
    with pytest.raises(ValueError):
        gemini_client._configure_operator(str(workspace), conv_id=7, server_port=8123)
    assert not (workspace / ".agents").exists()


@pytest.mark.parametrize("env_name", ["LOOM_OPERATOR_MODE", "LOOM_NROL_OPERATOR"])
def test_agy_operator_hook_denies_shell_without_prompt(monkeypatch, env_name):
    """The hook is agy's only tool-blocking surface — a run_command under
    operator mode must deny locally, never reaching the Loom prompt. The legacy
    env spelling still locks down sessions launched before the rename."""
    import io
    import sys as _sys

    import cc_permission_hook

    def fail_urlopen(req, timeout=None, context=None):
        if req.full_url.endswith("/api/cc-permission"):
            raise AssertionError("operator shell deny must not reach the Loom prompt")

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"{}"

        return _Resp()

    stdin = io.StringIO(json.dumps({
        "hook_event_name": "PreToolUse",
        "tool_name": "run_command",
        "tool_input": {"command": "echo 0.99 > topic.json"},
    }))
    stdout = io.StringIO()

    monkeypatch.setenv("LOOM_CONV_ID", "42")
    monkeypatch.setenv("LOOM_PORT", "3000")
    monkeypatch.delenv("LOOM_OPERATOR_MODE", raising=False)
    monkeypatch.delenv("LOOM_NROL_OPERATOR", raising=False)
    monkeypatch.setenv(env_name, "1")
    monkeypatch.setattr(_sys, "argv", ["cc_permission_hook.py", "--event", "PreToolUse"])
    monkeypatch.setattr(_sys, "stdin", stdin)
    monkeypatch.setattr(_sys, "stdout", stdout)
    monkeypatch.setattr(cc_permission_hook.urllib.request, "urlopen", fail_urlopen)

    with pytest.raises(SystemExit):
        cc_permission_hook.main()

    out = json.loads(stdout.getvalue())
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "operator mode" in out["hookSpecificOutput"]["permissionDecisionReason"]


# --- Resume and Fork tests --------------------------------------------------

@pytest.mark.asyncio
async def test_gemini_client_resume_and_fork_args(monkeypatch, tmp_path):
    from exo.providers import gemini_client
    import asyncio

    args_captured = []

    class MockProcess:
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = 0
        async def wait(self):
            return 0

    mock_proc = MockProcess()
    # Feed dummy data to stdin/stdout so it initializes successfully and exits
    mock_proc.stdout.feed_data(b'{"type":"session_info"}\n')
    mock_proc.stdout.feed_eof()
    mock_proc.stderr.feed_eof()

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)

    # Override HOME / USERPROFILE env variables to direct brain path to tmp_path
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    brain_path = tmp_path / ".gemini" / "antigravity-cli" / "brain"
    conversations_path = tmp_path / ".gemini" / "antigravity-cli" / "conversations"
    conversations_path.mkdir(parents=True, exist_ok=True)

    # Create dummy source session
    src_session = brain_path / "src_session"
    logs_dir = src_session / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    (logs_dir / "transcript.jsonl").write_text('{"type":"step"}\n', encoding="utf-8")

    # Create dummy source SQLite DB
    import sqlite3
    db_src_path = conversations_path / "src_session.db"
    conn = sqlite3.connect(db_src_path)
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE trajectory_meta (trajectory_id TEXT, cascade_id TEXT)")
    cursor.execute("INSERT INTO trajectory_meta VALUES ('traj-123', 'src_session')")
    conn.commit()
    conn.close()

    # Create dummy source Protobuf file
    pb_src_path = conversations_path / "src_session.pb"
    pb_src_path.write_bytes(b"some prefix src_session suffix")

    # Run with resume and fork
    await gemini_client.run_gemini(
        prompt="hello",
        cwd=str(tmp_path),
        conv_id=123,
        resume_session_id="src_session",
        fork_session=True,
    )

    # Check the CLI args carried the destination session ID
    assert len(args_captured) == 1
    cmd_args = args_captured[0]
    assert cmd_args[0] == "agy"
    assert "--output-format" in cmd_args
    assert cmd_args[cmd_args.index("--output-format") + 1] == "stream-json"
    assert "--model" in cmd_args
    assert "--effort" in cmd_args
    idx = cmd_args.index("--conversation")
    dst_session_id = cmd_args[idx + 1]
    assert dst_session_id != "src_session"
    assert dst_session_id != "123"

    # Check that it forked (copied) the directory to the new destination session ID
    dst_dir = brain_path / dst_session_id
    assert dst_dir.exists()
    assert (dst_dir / ".system_generated" / "logs" / "transcript.jsonl").exists()

    # Check that the DB was copied and cascade_id updated
    db_dst_path = conversations_path / f"{dst_session_id}.db"
    assert db_dst_path.exists()
    conn = sqlite3.connect(db_dst_path)
    cursor = conn.cursor()
    cursor.execute("SELECT cascade_id FROM trajectory_meta")
    rows = cursor.fetchall()
    assert len(rows) == 1
    assert rows[0][0] == dst_session_id
    conn.close()

    # Check that the PB file was copied and updated
    pb_dst_path = conversations_path / f"{dst_session_id}.pb"
    assert pb_dst_path.exists()
    assert pb_dst_path.read_bytes() == f"some prefix {dst_session_id} suffix".encode("utf-8")


@pytest.mark.asyncio
async def test_gemini_client_replay_args_do_not_attach_conversation(monkeypatch, tmp_path):
    """Full Loom-history replay must be fresh-conv for normal agy too.

    If run_gemini receives no resume_session_id, the prompt is the source of
    truth (first turn, cross-provider handoff, compact-marker replay, or
    stale-session fallback). Passing --conversation <conv_id> here layers that
    replay on top of agy's persistent memory and makes the turn behave like a
    confused handoff/resume hybrid.
    """
    import asyncio
    from exo.providers import gemini_client

    args_captured = []

    class MockProcess:
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = 0

        async def wait(self):
            return 0

    mock_proc = MockProcess()
    mock_proc.stdout.feed_data(
        b'{"event":"init","init":{"conversation_id":"fresh-agy-session"}}\n'
    )
    mock_proc.stdout.feed_eof()
    mock_proc.stderr.feed_eof()

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    await gemini_client.run_gemini(
        prompt="Human: prior turn\n\nHuman: latest turn",
        cwd=str(tmp_path),
        conv_id=321,
        resume_session_id=None,
        fork_session=False,
        nrol_operator=False,
    )

    assert len(args_captured) == 1
    cmd_args = args_captured[0]
    assert cmd_args[0] == "agy"
    assert "--conversation" not in cmd_args
    assert "--output-format" in cmd_args
    assert "--print-timeout" not in cmd_args


@pytest.mark.asyncio
async def test_gemini_client_print_timeout_configuration(monkeypatch, tmp_path):
    """Verify print timeout is omitted by default, but respects parameter and env var."""
    import asyncio
    from exo.providers import gemini_client

    args_captured = []

    class MockProcess:
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = 0

        async def wait(self):
            return 0

    def make_mock():
        m = MockProcess()
        m.stdout.feed_data(b'{"event":"init","init":{"conversation_id":"fresh-agy-session"}}\n')
        m.stdout.feed_eof()
        m.stderr.feed_eof()
        return m

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return make_mock()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LOOM_AGY_PRINT_TIMEOUT", raising=False)

    # 1. Default: no --print-timeout
    await gemini_client.run_gemini(prompt="test 1", cwd=str(tmp_path), conv_id=101)
    assert "--print-timeout" not in args_captured[-1]

    # 2. Explicit argument: --print-timeout passed
    await gemini_client.run_gemini(prompt="test 2", cwd=str(tmp_path), conv_id=102, print_timeout="45m")
    args2 = args_captured[-1]
    assert "--print-timeout" in args2
    assert args2[args2.index("--print-timeout") + 1] == "45m"

    # 3. Environment variable fallback
    monkeypatch.setenv("LOOM_AGY_PRINT_TIMEOUT", "120m")
    await gemini_client.run_gemini(prompt="test 3", cwd=str(tmp_path), conv_id=103)
    args3 = args_captured[-1]
    assert "--print-timeout" in args3
    assert args3[args3.index("--print-timeout") + 1] == "120m"


@pytest.mark.asyncio
async def test_gemini_operator_turn2_forces_fresh_conv(operator_registry, monkeypatch, tmp_path):
    """The launch/poller-mode invariant for agy operator turns.

    Operator turns are fresh-conv-by-design: the launch suppresses
    --conversation so each turn reads a fresh tool registry. The poller MUST
    match the launch. Before the fix, turn 2 inherited the turn-1
    cc_session_id (via server.py's resume walk), so use_resume/fork_session
    stayed True while --conversation was suppressed — the poller pinned to
    the OLD session's transcript and structurally skipped the new-UUID
    scan, while agy wrote its real output to a fresh folder the poller
    never inspected. Result: "Antigravity (agy) exited with no response".

    This test is the structural prevention that was missing for three
    operator-parity bugs. It would have caught the regression at commit
    time. See [[agy-operator-turn2-no-response]] and
    [[agy-conversation-resume-gotcha]].
    """
    from exo.providers import gemini_client
    import asyncio

    # A repository-local --basetemp must still represent an independent
    # operator workspace, not inherit the enclosing Loom repository's root.
    (tmp_path / '.git').mkdir()

    args_captured = []

    class MockProcess:
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = 0
        async def wait(self):
            return 0

    mock_proc = MockProcess()
    mock_proc.stdout.feed_data(b'{"type":"session_info"}\n')
    mock_proc.stdout.feed_eof()
    mock_proc.stderr.feed_eof()

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)

    # Redirect brain path to tmp_path (operator override relies on no real
    # ~/.gemini state; the new-UUID scan reads brain_path.iterdir()).
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    brain_path = tmp_path / ".gemini" / "antigravity-cli" / "brain"
    brain_path.mkdir(parents=True, exist_ok=True)

    # A pre-existing turn-1 session with a transcript — the state that makes
    # turn 2 die in the unfixed code. The override must NOT pin to this file.
    stale_session = brain_path / "turn1-session-id"
    stale_logs = stale_session / ".system_generated" / "logs"
    stale_logs.mkdir(parents=True)
    (stale_logs / "transcript.jsonl").write_text(
        '{"type":"step","step_index":0,"content":"turn 1 output"}\n',
        encoding="utf-8",
    )

    # Simulate the real agy writing a fresh UUID folder after launch. The
    # new-UUID scan (else branch) finds this because its name is not in
    # existing_dirs at launch time and its mtime is newer than launch_ts.
    fresh_session = brain_path / "fresh-uuid-from-agy"
    fresh_logs = fresh_session / ".system_generated" / "logs"

    # Register a project id so --project lands in cc_args (operator turns
    # pass --project; without it the launch-invariant assertion is weaker).
    cache_path = tmp_path / ".gemini" / "antigravity-cli" / "cache"
    cache_path.mkdir(parents=True, exist_ok=True)
    import json as _json
    (cache_path / "projects.json").write_text(
        _json.dumps({str(tmp_path.resolve()): "proj-op-123"}), encoding="utf-8"
    )

    # Write the fresh transcript *after* run_gemini records existing_dirs
    # but before the poller scans. We schedule it on the running loop so it
    # lands after launch and before the first poll iteration.
    async def _seed_fresh_transcript():
        await asyncio.sleep(0.05)
        fresh_logs.mkdir(parents=True)
        (fresh_logs / "transcript.jsonl").write_text(
            '{"type":"step","step_index":0,"content":"turn 2 real output"}\n',
            encoding="utf-8",
        )

    # Turn 2 of an operator session: server.py passes the turn-1 session id
    # and fork_session=True. The override must neutralize BOTH.
    async with asyncio.timeout(30):
        task = asyncio.create_task(_seed_fresh_transcript())
        await gemini_client.run_gemini(
            prompt="run a scan",
            cwd=str(tmp_path),
            conv_id=456,
            resume_session_id="turn1-session-id",
            fork_session=True,
            nrol_operator=True,
        )
        await task

    # --- Launch-side invariant: fresh-conv launch ---
    assert len(args_captured) == 1
    cmd_args = args_captured[0]
    assert cmd_args[0] == "agy"
    assert "--conversation" not in cmd_args, (
        "operator turns must not resume an agy conversation (tool registry "
        "freeze + cross-turn compaction) — see [[agy-conversation-resume-gotcha]]"
    )
    assert "--project" in cmd_args, (
        "operator turns must set --project so .agents/mcp_config.json loads"
    )
    # --dangerously-skip-permissions stays (hook is the tool-blocking layer).
    assert "--dangerously-skip-permissions" in cmd_args
    assert "--output-format" in cmd_args
    assert cmd_args[cmd_args.index("--output-format") + 1] == "stream-json"

    # --- Poller-side invariant: did NOT pin to the stale turn-1 transcript ---
    # No forked brain folder was created (fork-copy block was skipped).
    forked_dirs = [
        p.name for p in brain_path.iterdir()
        if p.is_dir() and p.name not in ("turn1-session-id", "fresh-uuid-from-agy")
    ]
    assert forked_dirs == [], (
        f"operator override must skip fork-copy; found forked dirs: {forked_dirs}"
    )

    # The fresh folder agy actually wrote to exists (the poller's job is to
    # find it, not the stale turn-1 folder).
    assert fresh_logs.exists()
    assert (fresh_logs / "transcript.jsonl").exists()


@pytest.mark.asyncio
async def test_agy_operator_turn2_server_builds_full_history_prompt(
        tmp_database, operator_registry, monkeypatch):
    """Server-side half of the agy-operator memory invariant.

    The client-side test above (test_gemini_operator_turn2_forces_fresh_conv)
    locks the launch: operator turns drop --conversation so each turn reads
    a fresh tool registry. But that fix ran too late — server.py builds the
    PROMPT before run_gemini is called. For non-agy providers the resume
    short-circuit (latest_user_content only) is correct: codex holds
    history in a stateful thread/fork, claude in --resume. agy has neither
    (fresh stdio process per turn), so the one-line prompt landed on a
    process with zero conversation history → amnesia ("what was the first
    message I sent?" could not be answered).

    This test locks the server-side fix: for an agy-operator turn 2, the
    prompt passed to gemini_client.run_gemini must contain the FULL rebuilt
    branch history, not just the latest user message. It would have caught
    the amnesia regression when --conversation was dropped for operators.

    See [[agy-operator-turn2-no-response]].
    """
    import asyncio
    import server
    from exo.core import database as db
    from exo.providers import gemini_client

    # --- Seed a 2-turn operator conversation in the branch ---
    conv = await db.create_conversation(
        "Hormuz Operator", mode="gemini", project_dir="."
    )
    await db.update_conversation_fields(
        conv["id"],
        nrol_operator=1,
        cc_model="gemini-3.5-flash",
        parallel_agents_enabled=1,
    )
    conv = await db.get_conversation(conv["id"])

    # Turn 1: user asks for a scan, assistant replies with a briefing.
    u1 = await db.add_message(conv["id"], "user", "run a news scan on topic slug-hormuz")
    # Persist a turn-1 session id + gemini model so the resume walk finds it
    # and the cross-provider check (server.py ~4872-4886) sees prev_is_gemini.
    a1 = await db.add_message(
        conv["id"], "assistant", "Scan complete: 3 articles parked for slug-hormuz.",
        parent_id=u1["id"], cc_session_id="turn1-agy-session",
    )
    await db.update_message_content(
        a1["id"],
        cc_model_used="gemini-3.5-flash",
        cc_session_mode="gemini",
    )

    # Turn 2: user references prior context — amnesia check.
    u2 = await db.add_message(
        conv["id"], "user", "commit the parked matches for slug-hormuz", parent_id=a1["id"]
    )

    # --- Stub run_gemini at the server module's reference, capture prompt ---
    captured: dict = {}

    async def fake_run_gemini(prompt, *args, **kwargs):
        captured["prompt"] = prompt
        captured["kwargs"] = kwargs

        class _Proc:
            returncode = 0
            pid = 12345

            async def wait(self):
                return 0

        async def _events():
            # Minimal terminal event so the handler's stream loop completes.
            yield {"type": "result", "is_error": False, "result_text": "done",
                   "session_id": "turn2-agy-session"}

        return _Proc(), _events()

    monkeypatch.setattr(server.gemini_client, "run_gemini", fake_run_gemini)
    # Avoid touching the real filesystem for model settings writes.
    monkeypatch.setattr(gemini_client, "_set_agy_model", lambda *_a, **_k: None)
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *_a, **_k: None)
    monkeypatch.setattr(gemini_client, "_configure_operator", lambda *_a, **_k: None)

    # --- Drive the generation handler (websocket=None: _ws_send skips silently) ---
    await server._handle_claude_generation(
        websocket=None,
        conv_id=conv["id"],
        conv=await db.get_conversation(conv["id"]),
        data={"action": "generate", "parent_id": u2["id"], "cc_model": "gemini-3.5-flash"},
    )

    # --- The invariant: prompt contains FULL history, not just the one-liner ---
    assert "prompt" in captured, "run_gemini was never called — handler exited early"
    prompt = captured["prompt"]

    # Prior-turn content is present (the amnesia bug would have dropped these).
    assert "run a news scan on topic slug-hormuz" in prompt, (
        "turn-1 user message missing from prompt — agy-operator amnesia: "
        "server.py sent only the latest user message instead of full history"
    )
    assert "Scan complete: 3 articles parked" in prompt, (
        "turn-1 assistant output missing from prompt — full history not rebuilt"
    )
    # And the latest turn-2 message is present too.
    assert "commit the parked matches for slug-hormuz" in prompt

    # resume_session_id still propagates to the client (the client-side
    # override at gemini_client.py:489 relies on it for logging + the
    # fresh-conv invariant test above depends on it being passed).
    assert captured["kwargs"].get("resume_session_id") == "turn1-agy-session"
    assert captured["kwargs"].get("nrol_operator") is True


def test_codex_client_resume_and_fork(tmp_path):
    from exo.providers import codex_client

    method, params = codex_client._codex_thread_request(
        cwd=str(tmp_path),
        codex_model="gpt-4o",
        approval_policy="on-request",
        sandbox_mode="workspace-write",
        thread_config={"mcp_servers": {"web-tools": {}}},
        resume_session_id="parent_session",
        fork_session=True,
    )

    assert method == "thread/fork"
    assert params["threadId"] == "parent_session"
    assert params["config"] == {"mcp_servers": {"web-tools": {}}}
    assert "sessionStartSource" not in params
    assert "threadSource" not in params

    method, params = codex_client._codex_thread_request(
        cwd=str(tmp_path),
        codex_model="gpt-4o",
        approval_policy="on-request",
        sandbox_mode="workspace-write",
        resume_session_id="parent_session",
        fork_session=False,
    )
    assert method == "thread/resume"
    assert params["threadId"] == "parent_session"

    method, params = codex_client._codex_thread_request(
        cwd=str(tmp_path),
        codex_model="gpt-4o",
        approval_policy="on-request",
        sandbox_mode="workspace-write",
    )
    assert method == "thread/start"
    assert params["sessionStartSource"] == "startup"
    assert params["threadSource"] == "user"


# --------------------------------------------------------------------------- #
# --- agy planner-loop / sustained-dead detection -----------------------------
# Regression coverage for the "agy dies but Loom hangs forever" fix in
# gemini_client.py. agy's planner-loop shutdown logs "Language server shutting
# down" but the OS process never exits (proc.returncode stays None), so the
# EOF break never fires and Loom would hang emitting "Working (Ns)" forever.
# The fix detects the stall signature in _scan_agy_log_for_error and a
# sustained-dead-log condition in the heartbeat. These tests mock the agy
# subprocess and write fake CLI logs + transcripts; agy is never invoked.

def _agy_log_filename_for_now():
    """Build a cli-YYYYMMDD_HHMMSS.log filename whose parsed ts is ~now."""
    import time
    t = time.localtime()
    return time.strftime("cli-%Y%m%d_%H%M%S.log", t)


def _write_fake_agy_log(tmp_path, body: str):
    """Write a fake agy cli log so _scan_agy_log_for_error / _is_agy_alive find it."""
    log_dir = tmp_path / ".gemini" / "antigravity-cli" / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    p = log_dir / _agy_log_filename_for_now()
    p.write_text(body, encoding="utf-8")
    return p


def _write_fake_transcript(tmp_path, conv_id, lines):
    """Write a fake transcript.jsonl under the brain/<conv_id>/ path the tailer scans."""
    base = tmp_path / ".gemini" / "antigravity-cli" / "brain" / str(conv_id)
    logs = base / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    p = logs / "transcript.jsonl"
    p.write_text("".join(l + "\n" for l in lines), encoding="utf-8")
    return p


class _StuckMockProcess:
    """Mock agy process whose returncode stays None (simulates agy's
    stuck-but-not-exited state after planner-loop graceful shutdown)."""

    def __init__(self):
        import asyncio
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.returncode = None  # never exits — the bug's core shape

    async def wait(self):
        # Hangs forever (as the real agy does); the kill path uses proc.kill()
        import asyncio
        await asyncio.Future()

    def kill(self):
        self.returncode = -9


def _patch_agy_subprocess(monkeypatch, mock_proc):
    import asyncio
    from exo.providers import gemini_client

    async def mock_create_subprocess_exec(*args, **kwargs):
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    return gemini_client


def test_scan_agy_log_detects_planner_stall(tmp_path, monkeypatch):
    """_scan_agy_log_for_error returns a planner-stall message when >=10
    'PlannerResponse without ModifiedResponse' lines + both shutdown-cascade
    lines are present, and returns None for a benign log."""
    import time
    from exo.providers import gemini_client

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    # Benign log: a few stall lines, no shutdown cascade → not fatal
    benign = ("PlannerResponse without ModifiedResponse encountered\n" * 5)
    _write_fake_agy_log(tmp_path, benign)
    launch_ts = time.time()
    assert gemini_client._scan_agy_log_for_error(launch_ts) is None

    # Fatal log: >=10 stall lines + both cascade lines → planner-stall error
    fatal = (
        "PlannerResponse without ModifiedResponse encountered\n" * 50
        + "conversation_manager.go:478] Stopping conversation stream\n"
        + "server.go:2308] Language server shutting down\n"
    )
    _write_fake_agy_log(tmp_path, fatal)
    err = gemini_client._scan_agy_log_for_error(launch_ts)
    assert err is not None
    assert "planner loop stalled" in err.lower()
    assert "50" in err  # stall count surfaced


@pytest.mark.asyncio
async def test_tailer_breaks_on_planner_stall_signature(tmp_path, monkeypatch):
    """When agy's log shows the planner-stall shutdown signature, the tailer
    breaks (doesn't hang) and the result event carries is_error with the
    planner-stall message — even though proc.returncode stays None."""
    import asyncio
    import time

    mock_proc = _StuckMockProcess()
    gemini_client = _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    # A transcript with one PLANNER_RESPONSE step so full_text gets content
    # (verifies the error scan runs even after partial text). Then the tailer
    # hits EOF and the heartbeat fires every ~1.5s.
    _write_fake_transcript(tmp_path, conv_id=7, lines=[
        '{"type":"PLANNER_RESPONSE","step_index":1,"content":"partial thinking"}',
    ])

    # Pre-write the fatal agy log (stall signature already present).
    fatal = (
        "PlannerResponse without ModifiedResponse encountered\n" * 50
        + "conversation_manager.go:478] Stopping conversation stream\n"
        + "server.go:2308] Language server shutting down\n"
    )
    _write_fake_agy_log(tmp_path, fatal)

    # Drive run_gemini with an outer timeout — must complete, not hang.
    proc, event_stream = await asyncio.wait_for(
        gemini_client.run_gemini(
            prompt="test",
            cwd=str(tmp_path),
            conv_id=7,
        ),
        timeout=20,
    )

    events = []
    async for evt in event_stream:
        events.append(evt)
        if evt is None:
            break
        if isinstance(evt, dict) and evt.get("type") == "result":
            break

    result = next(e for e in events if isinstance(e, dict) and e.get("type") == "result")
    assert result["is_error"] is True
    assert "planner loop stalled" in (result.get("error") or "").lower()


def _collect_until_result():
    async def _collect(event_stream):
        events = []
        async for evt in event_stream:
            if evt is None:
                break
            events.append(evt)
            if isinstance(evt, dict) and evt.get("type") == "result":
                break
        return events
    return _collect


def _stale_log(path, age_s: float):
    import os
    import time
    stale = time.time() - age_s
    os.utime(path, (stale, stale))


@pytest.mark.asyncio
async def test_stdout_producer_breaks_on_sustained_dead_log(tmp_path, monkeypatch):
    """A quiet log without agy's teardown lines is still bounded: past the
    hard ceiling the producer stops agy instead of hanging forever."""
    import asyncio
    import time
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 2)
    monkeypatch.setattr(gemini_client, "_AGY_QUIET_CEILING_S", 150.0)

    # A benign log with stale mtime: not fresh, no teardown markers.
    log_path = _write_fake_agy_log(tmp_path, "I0706 20:00:00.000000 1 server.go:1322] Starting\n")
    _stale_log(log_path, 70)

    # Fast-forward time so the (shortened) hard ceiling elapses quickly.
    real_time = time.time
    t0 = real_time()

    def fast_time():
        return t0 + (real_time() - t0) * 35.0

    monkeypatch.setattr(time, "time", fast_time)

    proc, event_stream = await asyncio.wait_for(
        gemini_client.run_gemini(
            prompt="test",
            cwd=str(tmp_path),
            conv_id=8,
        ),
        timeout=20,
    )

    events = []
    async for evt in event_stream:
        events.append(evt)
        if evt is None:
            break
        if isinstance(evt, dict) and evt.get("type") == "result":
            break

    result = next(e for e in events if isinstance(e, dict) and e.get("type") == "result")
    assert result["is_error"] is True
    error = (result.get("error") or "").lower()
    assert "loom stopped antigravity" in error and "hard limit" in error
    assert mock_proc.returncode == -9


@pytest.mark.asyncio
async def test_quiet_log_mid_generation_is_not_killed(tmp_path, monkeypatch):
    """Regression (2026-09-24): agy writes nothing to its log or stdout while a
    long model call runs, so a log quiet past the old ~60s dead window must
    not get agy killed. A later stream-json result completes normally."""
    import asyncio
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 2)

    # Shape of the killed logs: last line is a model call, no teardown lines.
    log_path = _write_fake_agy_log(tmp_path, (
        "I0924 15:49:52.097392   40694 command_hook_executor.go:75] JSON hook "
        "command stderr: [PERM-HOOK] Hook started for event PostToolUse\n"
        "I0924 13:52:38.341858    2806 http_helpers.go:305] URL: https://daily-"
        "cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse\n"
    ))
    _stale_log(log_path, gemini_client._AGY_ZOMBIE_QUIET_S + 10)

    async def _answer_later():
        # Several heartbeat checks (~3s each) run against the quiet log first.
        await asyncio.sleep(8)
        mock_proc.stdout.feed_data(("\n".join([
            json.dumps({"event": "step_update", "step_update": {"delta": "final answer"}}),
            json.dumps({"event": "result", "result": {
                "conversation_id": "agy-conv-quiet", "status": "OK", "response": ""}}),
        ]) + "\n").encode("utf-8"))

    feeder = asyncio.create_task(_answer_later())
    proc, event_stream = await gemini_client.run_gemini(
        prompt="test", cwd=str(tmp_path), conv_id=10)
    events = await asyncio.wait_for(_collect_until_result()(event_stream), timeout=30)
    await feeder

    result = next(e for e in events if e.get("type") == "result")
    assert result["is_error"] is False, result.get("error")
    assert result["result_text"] == "final answer"
    assert mock_proc.returncode is None, "Loom killed a live agy mid-generation"
    statuses = [e.get("text", "") for e in events if e.get("type") == "status"]
    assert any("model likely generating" in s for s in statuses)


@pytest.mark.asyncio
async def test_quiet_log_after_teardown_is_stopped_as_zombie(tmp_path, monkeypatch):
    """The planner-loop zombie (agy tears down its stream, OS process never
    exits) is still stopped after the short zombie window."""
    import asyncio
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 2)

    log_path = _write_fake_agy_log(tmp_path, (
        "I0924 15:57:49.363914   13219 http_helpers.go:305] URL: https://daily-"
        "cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse\n"
        "I0924 15:57:51.722904       1 manager.go:807] CLI store manager shutting down\n"
        "I0924 15:57:51.723798       1 conversation_manager.go:844] Stopping conversation stream\n"
        "I0924 15:57:51.723798   13380 server.go:2931] Language server shutting down\n"
    ))
    _stale_log(log_path, gemini_client._AGY_ZOMBIE_QUIET_S + 10)

    proc, event_stream = await gemini_client.run_gemini(
        prompt="test", cwd=str(tmp_path), conv_id=11)
    events = await asyncio.wait_for(_collect_until_result()(event_stream), timeout=30)

    result = next(e for e in events if e.get("type") == "result")
    assert result["is_error"] is True
    assert "tore down its conversation stream" in (result.get("error") or "")
    assert mock_proc.returncode == -9


def test_agy_run_log_prefers_own_launch_over_newer_sibling(tmp_path, monkeypatch):
    """A concurrent sibling run's fresher log must not stand in for this run's."""
    import time
    from exo.providers import gemini_client

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    log_dir = tmp_path / ".gemini" / "antigravity-cli" / "log"
    log_dir.mkdir(parents=True)
    launch_ts = time.time()
    own = log_dir / time.strftime("cli-%Y%m%d_%H%M%S.log", time.localtime(launch_ts))
    sibling = log_dir / time.strftime("cli-%Y%m%d_%H%M%S.log", time.localtime(launch_ts - 20))
    own.write_text("own\n", encoding="utf-8")
    sibling.write_text("sibling\n", encoding="utf-8")
    _stale_log(own, 100)  # sibling now has the newer mtime

    assert gemini_client._agy_run_log(launch_ts) == own


class _ExitingMockProcess:
    """Mock agy process that exits cleanly and writes stream-json to stdout.

    Simulates the August 2026 agy behavior where --output-format stream-json
    writes structured events to stdout and exits with code 0.
    """

    def __init__(self, stdout_data: bytes = b"Hello from stdout\n"):
        import asyncio
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.returncode: int | None = None
        self._stdout_data = stdout_data
        self._fed = False
        self._waiters: list[asyncio.Future] = []

    def _resolve_waiters(self):
        for fut in self._waiters:
            if not fut.done():
                fut.set_result(self.returncode)
        self._waiters.clear()

    async def _feed(self):
        # Feed stdout and EOF immediately; the producer loop polls every 50ms.
        self.stdout.feed_data(self._stdout_data)
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self._fed = True
        self.returncode = 0
        self._resolve_waiters()

    async def wait(self):
        if self.returncode is not None:
            return self.returncode
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._waiters.append(fut)
        return await fut

    def kill(self):
        self.returncode = -9
        self._resolve_waiters()


def test_agy_tool_arguments_use_standard_input_delta_events():
    """Agy commands must survive the adapter boundary into Loom tool blocks."""
    from exo.providers import gemini_client

    events = gemini_client._agy_step_events(
        {
            "event": "step_update",
            "step_update": {
                "status": "running",
                "tool_info": {
                    "id": "cmd-1",
                    "name": "run_command",
                    "arguments": {"CommandLine": "rg -n goose server.py"},
                },
            },
        },
        {},
    )

    assert [event["type"] for event in events] == [
        "tool_start",
        "tool_input_delta",
    ]
    assert events[0]["name"] == "Bash"
    assert json.loads(events[1]["json"]) == {
        "CommandLine": "rg -n goose server.py",
        "command": "rg -n goose server.py"
    }


@pytest.mark.asyncio
async def test_agy_stream_json_completes_when_process_exits(tmp_path, monkeypatch):
    """Regression for stream-json-driven agy.

    run_gemini no longer tails transcript.jsonl; it parses agy's structured
    stdout and yields Loom-native text/result events.
    """
    import asyncio
    import json
    from exo.providers import gemini_client

    expected = ("A" * 4096) + ("B" * 16)
    stdout_data = "\n".join([
        json.dumps({"event": "init", "init": {"conversation_id": "agy-conv-9", "model": "gemini-3.6-flash-high"}}),
        json.dumps({"event": "step_update", "step_update": {"delta": expected[:4096]}}),
        json.dumps({"event": "step_update", "step_update": {"delta": expected[4096:]}}),
        json.dumps({"event": "step_update", "step_update": {"step_index": 1, "status": "running",
            "tool_info": {"name": "run_command", "output": "progress only"}}}),
        json.dumps({"event": "step_update", "step_update": {"step_index": 1, "status": "completed",
            "tool_info": {"name": "run_command", "output": "confirmed outcome"}}}),
        json.dumps({"event": "result", "result": {
            "conversation_id": "agy-conv-9",
            "status": "OK",
            "response": "",
            "duration_seconds": 1.25,
            "num_turns": 1,
            "usage": {"input_tokens": 2, "output_tokens": 3, "thinking_tokens": 4},
        }}),
        "",
    ]).encode("utf-8")
    mock_proc = _ExitingMockProcess(stdout_data=stdout_data)

    async def mock_create_subprocess_exec(*args, **kwargs):
        # Start the feeder so stdout becomes available shortly after launch.
        asyncio.create_task(mock_proc._feed())
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    proc, event_stream = await asyncio.wait_for(
        gemini_client.run_gemini(
            prompt="test",
            cwd=str(tmp_path),
            conv_id=9,
        ),
        timeout=20,
    )

    events = []
    async for evt in event_stream:
        if evt is None:
            break
        events.append(evt)
        if isinstance(evt, dict) and evt.get("type") == "result":
            break

    result = next(e for e in events if isinstance(e, dict) and e.get("type") == "result")
    assert result["is_error"] is False, f"expected success, got error={result.get('error')}"
    assert result["result_text"] == expected
    assert result["session_id"] == "agy-conv-9"
    text_deltas = [e for e in events if isinstance(e, dict) and e.get("type") == "text_delta"]
    assert "".join(e.get("text", "") for e in text_deltas) == expected
    usage = next(e for e in events if isinstance(e, dict) and e.get("type") == "usage")
    assert usage["input_tokens"] == 2
    assert usage["output_tokens"] == 3
    results = [e for e in events if e.get("type") == "tool_result"]
    assert [(e["content"], e["outcome_recorded"]) for e in results] == [
        ("progress only", False), ("confirmed outcome", True)]
