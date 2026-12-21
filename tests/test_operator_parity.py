"""Generic operator-mode parity across providers, driven by registered extension profiles.

Unit layer only: launch-parameter builders, the provider guard and registry
scope isolation, using fixture extensions. Live acceptance checks stay manual
per provider.
"""

import json
import os
import time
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

    Reads exo/generation/claude_turn.py (and server.py) text rather than
    driving the websocket generation flow — the invariant is about the
    *source-level agreement* between the pre-flight gates and the
    system-prompt warning, not runtime dispatch. A brittle end-to-end harness
    would couple to message persistence and break on unrelated changes; this
    catches the drift class directly.
    """
    import server
    from exo.generation import claude_turn

    turn_src = Path(claude_turn.__file__).read_text(encoding="utf-8")
    server_src = Path(server.__file__).read_text(encoding="utf-8")
    # Both pre-flight gates must be text-only local models, matching the
    # warning. The original bug had `use_llama or use_umans` here.
    has_umans_gate = (
        "use_llama or use_umans" in turn_src
        or "use_llama or use_umans" in server_src
    )
    return {
        "preflight_has_umans_gate": has_umans_gate,
        "primary_gate_text_only": "if use_llama and image_files and not local_vision:" in turn_src,
        "resume_gate_text_only": turn_src.count("if use_llama and image_files and not local_vision:") >= 2,
    }


def test_image_describe_preflight_excludes_umans():
    """umans takes the Claude path: native image content blocks, no
    describe_image pre-flight. The pre-flight gates must NOT mention use_umans."""
    gates = _describe_preflight_gates()
    assert not gates["preflight_has_umans_gate"], (
        "describe_image pre-flight is gated on use_umans — umans uses the same "
        "Anthropic transport as Claude (Read delivers pixels natively), so a "
        "pre-flight text summary both replaces the image and injects a "
        "'do NOT read image files' header that blinds the model. See "
        "[[loom-recurring-bug-shapes]] multi-file invariant."
    )
    assert gates["primary_gate_text_only"], (
        "primary pre-flight gate no longer reads `if use_llama and image_files and not local_vision:` — "
        "the gate was restructured; update this invariant test deliberately"
    )
    assert gates["resume_gate_text_only"], (
        "resume/re-attach pre-flight gate (the second `if use_llama and image_files and not local_vision:`) "
        "is missing or restructured — both gates must stay in lockstep"
    )


def _image_warning_gate_is_text_only_local() -> bool:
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
    return "use_umans" not in block and "local_vision" in block


def test_image_warning_gate_matches_preflight_gate():
    """The invariant: the set of providers warned (use_llama) MUST equal the
    set of providers pre-described (use_llama). The two gates live in different
    files (claude_client.py vs server.py) with no call linking them — this
    assertion is the only enforcement that they agree.

    The warning block must be `use_llama`-only AND the pre-flight must be
    `use_llama`-only. Asserting both keeps a new visionless provider from being
    added to one gate and not the other.
    """
    warning_is_text_only_local = _image_warning_gate_is_text_only_local()
    preflight_is_llama_only = not _describe_preflight_gates()["preflight_has_umans_gate"]

    assert warning_is_text_only_local, (
        "system-prompt image warning in claude_client is no longer limited to text-only local models "
        "or also fires for umans — the warning and the pre-flight must agree on "
        "which providers get the visionless text-summary detour"
    )
    assert preflight_is_llama_only, (
        "describe pre-flight in server.py is not limited to text-only local models — see "
        "test_image_describe_preflight_excludes_umans for the transport rationale"
    )



def test_image_tool_endpoint_and_mcp_server_are_wired():
    from exo.mcp import mcp_image_tools
    from exo.web import settings_model_routes

    route_src = Path(settings_model_routes.__file__).read_text(encoding="utf-8")
    tool_src = Path(mcp_image_tools.__file__).read_text(encoding="utf-8")
    assert '"/api/local/describe-image"' in route_src
    assert '"/api/local/describe-image"' in tool_src


def test_attachment_header_prefers_native_and_agy_tool_paths():
    from exo.generation.claude_turn import _attachment_header

    assert "image input" in _attachment_header([], native_input=True, agy_images=False)
    assert "loom-image-tools" in _attachment_header([], native_input=False, agy_images=True)
    assert "do NOT read" in _attachment_header(
        ["[Image: a cat]"], native_input=False, agy_images=False)
    assert "See attached_files/" in _attachment_header(
        ["notes.txt (in attached_files/)"], native_input=False, agy_images=False)


def test_local_describe_image_route_returns_description():
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from exo.web.settings_model_routes import create_settings_model_router

    async def fake_describe(image_path, model=None, context=None):
        return f"{image_path}|{model}|{context}"

    stub = lambda *a, **k: None
    deps = {name: stub for name in (
        "loom_instances", "model_registry", "model_discovery",
        "openrouter_client", "goose_client", "cache_is_stale_fn",
        "get_local_models_cache_fn", "get_vision_models_cache_fn",
        "refresh_local_models_cache_fn", "refresh_vision_models_cache_fn",
        "all_engines_cache_fresh_fn", "get_all_engines_cache_fn",
        "clear_all_engines_cache_fn", "get_all_engines_refresh_lock_fn",
        "refresh_all_engines_cache_fn", "with_openrouter_models_fn",
        "sync_disk_models_fn", "save_model_configs_fn", "load_model_configs_fn",
        "normalized_config_dict_fn", "resolve_llama_server_exe_fn",
        "openrouter_model_projection_fn", "get_model_catalog_fn",
        "visible_cc_models_fn", "dream_available_cached_fn",
    )}
    deps["config"] = SimpleNamespace(vision_model="vision.gguf")
    deps["describe_image_fn"] = fake_describe
    app = FastAPI()
    app.include_router(create_settings_model_router(**deps, kv_quant_options=[]))
    response = TestClient(app).post(
        "/api/local/describe-image",
        json={"image_path": "pic.png", "context": "ocr"},
    )
    assert response.status_code == 200
    assert response.json() == {"description": "pic.png|vision.gguf|ocr"}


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


class _FakeAcpStdin:
    """In-memory ACP stdin transport driving a _FakeAcpMockProcess."""

    def __init__(self, proc):
        self._proc = proc
        self._buf = bytearray()
        self._closed = False

    def is_closing(self) -> bool:
        return self._closed

    def write(self, data: bytes):
        if self._closed:
            return
        self._buf.extend(data)
        while b"\n" in self._buf:
            idx = self._buf.index(b"\n")
            raw_line = bytes(self._buf[:idx])
            del self._buf[: idx + 1]
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except Exception:
                continue
            self._proc._handle_rpc(msg)

    async def drain(self):
        import asyncio
        await asyncio.sleep(0)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._proc.stdout.feed_eof()
        self._proc.stderr.feed_eof()
        if not self._proc._hold_returncode and self._proc.returncode is None:
            self._proc.returncode = 0
            self._proc._resolve_waiters()


class _FakeAcpMockProcess:
    """Mock agy acp --stdio JSON-RPC process for deterministic unit tests."""

    def __init__(
        self,
        *,
        session_id: str = "agy-acp-fresh",
        model_id: str = "gemini-3.8-flash",
        thought_level: str = "medium",
        mode: str = "default",
        hold_prompt: bool = False,
        hold_returncode: bool = False,
        usage: dict | None = None,
        on_prompt=None,
        agent_capabilities: dict | None = None,
    ):
        import asyncio
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.returncode: int | None = None
        self.session_id = session_id
        self.model_id = model_id
        self.thought_level = thought_level
        self.mode = mode
        self.hold_prompt = hold_prompt
        self._hold_returncode = hold_returncode
        self.usage = dict(usage) if isinstance(usage, dict) else None
        self.on_prompt = on_prompt
        self.agent_capabilities = agent_capabilities
        self.requests: list[dict] = []
        self.prompt_requests: list[dict] = []
        self.cancel_notifications: list[dict] = []
        self._waiters: list[asyncio.Future] = []
        self.stdin = _FakeAcpStdin(self)

    def _resolve_waiters(self):
        for fut in self._waiters:
            if not fut.done():
                fut.set_result(self.returncode)
        self._waiters.clear()

    def _emit(self, obj: dict):
        self.stdout.feed_data((json.dumps(obj) + "\n").encode("utf-8"))

    def _config_options(self) -> list[dict]:
        return [
            {
                "id": "model",
                "currentValue": self.model_id,
                "options": [{"value": self.model_id}],
            },
            {
                "id": "thought_level",
                "currentValue": self.thought_level,
                "options": [
                    {"value": "low"},
                    {"value": "medium"},
                    {"value": "high"},
                ],
            },
            {
                "id": "mode",
                "currentValue": self.mode,
                "options": [
                    {"value": "default"},
                    {"value": "accept-edits"},
                    {"value": "auto"},
                    {"value": "plan"},
                ],
            },
        ]

    def _handle_rpc(self, msg: dict):
        self.requests.append(msg)
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            caps = (
                self.agent_capabilities
                if self.agent_capabilities is not None
                else {
                    "loadSession": True,
                    "promptCapabilities": {"image": True},
                    "sessionCapabilities": {"resume": {}},
                }
            )
            self._emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": caps,
                },
            })
        elif method == "session/new":
            self._emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "sessionId": self.session_id,
                    "configOptions": self._config_options(),
                },
            })
        elif method == "session/resume":
            self.session_id = str(params.get("sessionId") or self.session_id)
            self._emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "sessionId": self.session_id,
                    "configOptions": self._config_options(),
                },
            })
        elif method == "session/set_model":
            if params.get("modelId"):
                self.model_id = str(params["modelId"])
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/set_config_option":
            cid = params.get("configId")
            val = params.get("value")
            if cid == "thought_level" and val is not None:
                self.thought_level = str(val)
            elif cid == "mode" and val is not None:
                self.mode = str(val)
            self._emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"configOptions": self._config_options()},
            })
        elif method == "session/prompt":
            self.prompt_requests.append(msg)
            if self.on_prompt is not None:
                self.on_prompt(msg)
            if not self.hold_prompt:
                self.complete_prompt(session_id=self.session_id)
        elif method == "session/cancel":
            self.cancel_notifications.append(msg)

    def complete_prompt(self, text: str = "done", session_id: str | None = None):
        sid = session_id or self.session_id
        req = self.prompt_requests[-1] if self.prompt_requests else None
        req_id = req.get("id") if isinstance(req, dict) else 1
        if text:
            self._emit({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    },
                },
            })
        res_payload: dict = {"stopReason": "end_turn"}
        if self.usage:
            res_payload["usage"] = dict(self.usage)
        self._emit({"jsonrpc": "2.0", "id": req_id, "result": res_payload})

    async def wait(self):
        import asyncio
        if self.returncode is not None:
            return self.returncode
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._waiters.append(fut)
        return await fut

    def kill(self):
        self.returncode = -9
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self._resolve_waiters()


@pytest.mark.asyncio
async def test_gemini_client_resume_and_fork_args(monkeypatch, tmp_path):
    from exo.providers import gemini_client
    import asyncio

    args_captured = []
    mock_proc = _FakeAcpMockProcess()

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
    _, event_stream = await gemini_client.run_gemini(
        prompt="hello",
        cwd=str(tmp_path),
        conv_id=123,
        resume_session_id="src_session",
        fork_session=True,
    )
    events = [evt async for evt in event_stream]
    assert any(e.get("type") == "result" and not e.get("is_error") for e in events)

    # Check the CLI args launched ACP stdio, and ACP RPC resumed the forked ID
    assert len(args_captured) == 1
    cmd_args = args_captured[0]
    assert cmd_args == ("agy", "acp", "--stdio", "--dangerously-skip-permissions")
    resume_req = next(r for r in mock_proc.requests if r.get("method") == "session/resume")
    dst_session_id = resume_req["params"]["sessionId"]
    assert dst_session_id != "src_session"
    assert dst_session_id != "123"
    assert any(r.get("method") == "session/set_model" for r in mock_proc.requests)
    assert any(
        r.get("method") == "session/set_config_option"
        and r.get("params", {}).get("configId") == "mode"
        and r.get("params", {}).get("value") == "accept-edits"
        for r in mock_proc.requests
    )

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
    """Full Loom-history replay must open a fresh ACP session without resuming."""
    import asyncio
    from exo.providers import gemini_client

    args_captured = []
    mock_proc = _FakeAcpMockProcess(session_id="fresh-agy-session")

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    _, event_stream = await gemini_client.run_gemini(
        prompt="Human: prior turn\n\nHuman: latest turn",
        cwd=str(tmp_path),
        conv_id=321,
        resume_session_id=None,
        fork_session=False,
        nrol_operator=False,
    )
    events = [evt async for evt in event_stream]

    assert len(args_captured) == 1
    cmd_args = args_captured[0]
    assert cmd_args == ("agy", "acp", "--stdio", "--dangerously-skip-permissions")
    assert any(r.get("method") == "session/new" for r in mock_proc.requests)
    assert not any(r.get("method") == "session/resume" for r in mock_proc.requests)
    result = next(e for e in events if e.get("type") == "result")
    assert result["session_id"] == "fresh-agy-session"


@pytest.mark.asyncio
async def test_agy_acp_session_sends_system_prompt_append_when_supported(
    operator_registry, monkeypatch, tmp_path
):
    """Ordinary ACP session/new and session/resume send _meta.antigravity.systemPrompt.append
    when advertised by initialize; special roles and older servers omit it."""
    import asyncio
    from exo.providers import gemini_client

    caps_with_append = {
        "loadSession": True,
        "promptCapabilities": {"image": True},
        "sessionCapabilities": {"resume": {}},
        "_meta": {"antigravity": {"tier": True, "systemPrompt": {"append": True}}},
    }

    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    async def _run_case(*, caps, **kwargs):
        proc = _FakeAcpMockProcess(session_id="acp-sys-1", agent_capabilities=caps)

        async def mock_exec(*args, **kw):
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_exec)
        _, stream = await gemini_client.run_gemini(prompt="hi", cwd=str(tmp_path), conv_id=701, **kwargs)
        _ = [evt async for evt in stream]
        return next(r for r in proc.requests if r.get("method") in ("session/new", "session/resume"))

    expected_meta = {"antigravity": {"systemPrompt": {"append": gemini_client._AGY_TURN_RULES}}}

    req_new = await _run_case(caps=caps_with_append, is_first_turn=True)
    assert req_new["method"] == "session/new"
    assert req_new["params"].get("_meta") == expected_meta

    req_resumed = await _run_case(
        caps=caps_with_append, resume_session_id="acp-sys-1", is_first_turn=False
    )
    assert req_resumed["method"] == "session/resume"
    assert req_resumed["params"].get("_meta") == expected_meta

    req_prep = await _run_case(caps=caps_with_append, preparation=True)
    assert "_meta" not in req_prep["params"]

    req_backstage = await _run_case(caps=caps_with_append, backstage_parent_id=99)
    assert "_meta" not in req_backstage["params"]

    req_operator = await _run_case(caps=caps_with_append, nrol_operator=True)
    assert "_meta" not in req_operator["params"]

    req_legacy = await _run_case(caps={"loadSession": True}, is_first_turn=True)
    assert "_meta" not in req_legacy["params"]


@pytest.mark.asyncio
async def test_gemini_client_print_timeout_configuration(monkeypatch, tmp_path):
    """ACP runs keep the print_timeout parameter for signature parity without passing -p flags."""
    import asyncio
    from exo.providers import gemini_client

    args_captured = []

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return _FakeAcpMockProcess(session_id="fresh-agy-session")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LOOM_AGY_PRINT_TIMEOUT", raising=False)

    for cid, extra in [(101, {}), (102, {"print_timeout": "45m"}), (103, {})]:
        if cid == 103:
            monkeypatch.setenv("LOOM_AGY_PRINT_TIMEOUT", "120m")
        _, stream = await gemini_client.run_gemini(prompt=f"test {cid}", cwd=str(tmp_path), conv_id=cid, **extra)
        events = [evt async for evt in stream]
        assert any(e.get("type") == "result" and not e.get("is_error") for e in events)
        assert args_captured[-1] == ("agy", "acp", "--stdio", "--dangerously-skip-permissions")
        assert "--print-timeout" not in args_captured[-1]


@pytest.mark.asyncio
async def test_gemini_operator_turn2_forces_fresh_conv(operator_registry, monkeypatch, tmp_path):
    """Operator turn 2 must still neutralize resume/fork and open session/new over ACP
    with per-session loom-nrol-operator mcpServers."""
    from exo.providers import gemini_client
    import asyncio

    (tmp_path / '.git').mkdir()

    args_captured = []
    mock_proc = _FakeAcpMockProcess(session_id="fresh-uuid-from-agy")

    async def mock_create_subprocess_exec(*args, **kwargs):
        args_captured.append(args)
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    brain_path = tmp_path / ".gemini" / "antigravity-cli" / "brain"
    stale_session = brain_path / "turn1-session-id"
    stale_logs = stale_session / ".system_generated" / "logs"
    stale_logs.mkdir(parents=True)
    (stale_logs / "transcript.jsonl").write_text(
        '{"type":"step","step_index":0,"content":"turn 1 output"}\n',
        encoding="utf-8",
    )

    # Turn 2 of an operator session: server.py passes the turn-1 session id
    # and fork_session=True. The override must neutralize BOTH.
    async with asyncio.timeout(30):
        _, event_stream = await gemini_client.run_gemini(
            prompt="run a scan",
            cwd=str(tmp_path),
            conv_id=456,
            resume_session_id="turn1-session-id",
            fork_session=True,
            nrol_operator=True,
        )
        events = [evt async for evt in event_stream]

    # --- Launch-side invariant: fresh session/new, never session/resume ---
    assert len(args_captured) == 1
    cmd_args = args_captured[0]
    assert cmd_args == ("agy", "acp", "--stdio", "--dangerously-skip-permissions")
    assert not any(r.get("method") == "session/resume" for r in mock_proc.requests), (
        "operator turns must not resume an agy session"
    )
    new_req = next(r for r in mock_proc.requests if r.get("method") == "session/new")
    server_names = {s.get("name") for s in (new_req["params"].get("mcpServers") or [])}
    assert server_names == {"fixture-ops-mcp", "web-tools"}
    assert "loom-agent-control" not in server_names

    # --- Fork-copy invariant: did NOT clone turn1-session-id ---
    forked_dirs = [
        p.name for p in brain_path.iterdir()
        if p.is_dir() and p.name not in ("turn1-session-id", "fresh-uuid-from-agy")
    ]
    assert forked_dirs == [], (
        f"operator override must skip fork-copy; found forked dirs: {forked_dirs}"
    )

    result = next(e for e in events if e.get("type") == "result")
    assert result["is_error"] is False
    assert result["session_id"] == "fresh-uuid-from-agy"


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


def _write_fake_agy_log(tmp_path, body: str, *, filename: str | None = None):
    """Write a fake agy cli log so _scan_agy_log_for_error / _is_agy_alive find it."""
    log_dir = tmp_path / ".gemini" / "antigravity-cli" / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    p = log_dir / (filename or _agy_log_filename_for_now())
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


class _StuckMockProcess(_FakeAcpMockProcess):
    """Mock agy ACP process whose returncode stays None (simulates agy's
    stuck-but-not-exited state after session/prompt stalls or graceful shutdown)."""

    def __init__(self):
        super().__init__(hold_prompt=True, hold_returncode=True)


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


# Verbatim agy 1.4.12 lines (2026-11-02). The FetchConfig 403 is a warning agy
# handles itself; matching it killed live turns as "permission denied".
_AGY_FETCHCONFIG_403 = (
    'W1102 06:10:06.639257     269 code_assist_client.go:207] AICode FetchConfig '
    'failed, falling back to CCPA ListExperiments: failed to make AI Code '
    'FetchConfig request: "403 Forbidden", body: "{\\n  \\"error\\": {\\n    '
    '\\"code\\": 403,\\n    \\"message\\": \\"Request had insufficient '
    'authentication scopes.\\",\\n    \\"status\\": \\"PERMISSION_DENIED\\"\\n  }\\n}\\n"\n'
)
_AGY_MODEL_RESPONSE = (
    'I1102 06:10:16.142245     849 http_helpers.go:359] URL: '
    'https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent'
    '?alt=sse Trace: 0xe83bd971c9e9b9a3 ResponseID: vZnoap-GGY6cz7IPmbLygAk\n'
)
_AGY_FATAL_DENIAL = (
    'E1102 06:10:16.000000     849 errorreport.go:224] agent executor error: '
    'generating and executing: PERMISSION_DENIED (code 403): caller does not '
    'have permission\n'
)


def test_scan_agy_log_ignores_self_handled_permission_denial(tmp_path, monkeypatch):
    """A PERMISSION_DENIED that agy reports falling back from is not fatal,
    with or without later model responses."""
    import time
    from exo.providers import gemini_client

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    launch_ts = time.time()

    _write_fake_agy_log(tmp_path, _AGY_FETCHCONFIG_403)
    assert gemini_client._scan_agy_log_for_error(launch_ts) is None

    _write_fake_agy_log(tmp_path, _AGY_FETCHCONFIG_403 + _AGY_MODEL_RESPONSE * 4)
    assert gemini_client._scan_agy_log_for_error(launch_ts) is None


def test_scan_agy_log_reports_unrecovered_permission_denial(tmp_path, monkeypatch):
    """A denial with no later model response is still reported; one the run
    generated past is not."""
    import time
    from exo.providers import gemini_client

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    launch_ts = time.time()

    filename = time.strftime("cli-%Y%m%d_%H%M%S.log", time.localtime(launch_ts))
    log = _write_fake_agy_log(tmp_path, _AGY_FETCHCONFIG_403 + _AGY_FATAL_DENIAL, filename=filename)
    err = gemini_client._scan_agy_log_for_error(launch_ts)
    assert err == "Antigravity permission denied — check account access"

    log.write_text(_AGY_MODEL_RESPONSE + _AGY_FATAL_DENIAL, encoding="utf-8")
    assert gemini_client._scan_agy_log_for_error(launch_ts) is not None

    log.write_text(_AGY_FATAL_DENIAL + _AGY_MODEL_RESPONSE, encoding="utf-8")
    assert gemini_client._scan_agy_log_for_error(launch_ts) is None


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
        while not mock_proc.prompt_requests:
            await asyncio.sleep(0.05)
        # Several heartbeat checks (~3s each) run against the quiet log first.
        await asyncio.sleep(8)
        mock_proc.complete_prompt(text="final answer", session_id="agy-conv-quiet")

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


def _glog_line(ts: float, rest: str) -> str:
    import time
    return f"I{time.strftime('%m%d %H:%M:%S', time.localtime(ts))}.000000 1 {rest}\n"


def test_agy_log_state_ignores_background_daemon_chatter(tmp_path, monkeypatch):
    """Background fetchAvailableModels/loadCodeAssist/token refreshes must not
    reset turn inactivity or hide teardown zombies."""
    import time
    from exo.providers import gemini_client

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    now = time.time()
    launch_ts = now - 1800.0
    log_dir = tmp_path / ".gemini" / "antigravity-cli" / "log"
    log_dir.mkdir(parents=True)
    log_path = log_dir / time.strftime("cli-%Y%m%d_%H%M%S.log", time.localtime(launch_ts))

    active_ts = now - 1500.0
    bg_ts = now - 5.0
    log_path.write_text(
        _glog_line(active_ts, "http_helpers.go:709] URL: https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse ResponseID: abc")
        + _glog_line(bg_ts, "http_helpers.go:709] URL: https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels Trace: 0x1")
        + _glog_line(bg_ts, "http_helpers.go:709] URL: https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist Trace: 0x2")
        + _glog_line(bg_ts, "browser.go:265] token refreshed, new expiry=2026-11-13 18:50:54")
        + _glog_line(bg_ts, 'code_assist_client.go:430] AICode FetchConfig failed\n{\n  "code": 403\n}'),
        encoding="utf-8",
    )

    state = gemini_client._agy_log_state(launch_ts)
    assert state["fresh"] is False
    assert state["shutdown"] is False
    assert state["quiet_s"] >= 1495.0

    # Teardown lines followed by background chatter still measure from teardown.
    teardown_ts = now - 90.0
    log_path.write_text(
        _glog_line(teardown_ts, "conversation_manager.go:844] Stopping conversation stream")
        + _glog_line(teardown_ts, "server.go:2931] Language server shutting down")
        + _glog_line(bg_ts, "browser.go:265] token refreshed, new expiry=2026-11-13 18:50:54"),
        encoding="utf-8",
    )
    teardown_state = gemini_client._agy_log_state(launch_ts)
    assert teardown_state["shutdown"] is True
    assert teardown_state["fresh"] is False
    assert teardown_state["quiet_s"] >= 85.0


@pytest.mark.asyncio
async def test_stdout_producer_stops_wedged_agy_despite_background_log_chatter(tmp_path, monkeypatch):
    """Periodic background log writes must not keep a hung agy alive forever."""
    import asyncio
    import json
    import time
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 2)
    monkeypatch.setattr(gemini_client, "_AGY_QUIET_CEILING_S", 120.0)

    real_time = time.time
    t0 = real_time()
    log_path = _write_fake_agy_log(
        tmp_path,
        _glog_line(t0, "http_helpers.go:709] URL: https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse ResponseID: xyz"),
    )

    def fast_time():
        return t0 + (real_time() - t0) * 35.0

    monkeypatch.setattr(time, "time", fast_time)

    # Emit final text on ACP stream when session/prompt arrives, then wedge.
    mock_proc.on_prompt = lambda _req: mock_proc._emit({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": "agy-wedged",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Final text streamed."}},
        },
    })

    async def _chatter():
        while mock_proc.returncode is None:
            await asyncio.sleep(0.5)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(_glog_line(fast_time(), "http_helpers.go:709] URL: https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels"))

    chatter_task = asyncio.create_task(_chatter())
    try:
        proc, event_stream = await asyncio.wait_for(
            gemini_client.run_gemini(prompt="test", cwd=str(tmp_path), conv_id=12),
            timeout=20,
        )
        events = await asyncio.wait_for(_collect_until_result()(event_stream), timeout=20)
    finally:
        chatter_task.cancel()
        await asyncio.gather(chatter_task, return_exceptions=True)

    result = next(e for e in events if e.get("type") == "result")
    assert result["is_error"] is True
    assert result["result_text"] == "Final text streamed."
    assert "hard limit" in (result.get("error") or "").lower()
    assert mock_proc.returncode == -9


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
    """ACP migration regression: run_gemini drives agy acp over stdio and maps
    streaming text, normalized tool updates, usage tokens, and result."""
    import asyncio
    from exo.providers import gemini_client

    expected = ("A" * 4096) + ("B" * 16)
    mock_proc = _FakeAcpMockProcess(
        hold_prompt=True,
        usage={"inputTokens": 2, "outputTokens": 3, "thoughtTokens": 4},
    )

    async def mock_create_subprocess_exec(*args, **kwargs):
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", mock_create_subprocess_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *args, **kwargs: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    async def _drive():
        while not mock_proc.prompt_requests:
            await asyncio.sleep(0.02)
        req = mock_proc.prompt_requests[-1]
        for chunk in (expected[:4096], expected[4096:]):
            mock_proc._emit({
                "jsonrpc": "2.0", "method": "session/update",
                "params": {"sessionId": "agy-conv-9", "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}}},
            })
        mock_proc._emit({
            "jsonrpc": "2.0", "method": "session/update",
            "params": {"sessionId": "agy-conv-9", "update": {
                "sessionUpdate": "tool_call", "toolCallId": "call-1",
                "name": "run_command", "args": {"CommandLine": "echo ok"}, "status": "in_progress"}},
        })
        mock_proc._emit({
            "jsonrpc": "2.0", "method": "session/update",
            "params": {"sessionId": "agy-conv-9", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "call-1",
                "name": "run_command", "status": "completed", "rawOutput": {"output": "confirmed outcome"}}},
        })
        mock_proc._emit({
            "jsonrpc": "2.0", "id": req["id"],
            "result": {"stopReason": "end_turn", "usage": {"inputTokens": 2, "outputTokens": 3, "thoughtTokens": 4}},
        })

    driver = asyncio.create_task(_drive())
    proc, event_stream = await asyncio.wait_for(
        gemini_client.run_gemini(prompt="test", cwd=str(tmp_path), conv_id=9),
        timeout=20,
    )

    events = await _collect_until_result()(event_stream)
    await driver

    result = next(e for e in events if e.get("type") == "result")
    assert result["is_error"] is False, f"expected success, got error={result.get('error')}"
    assert result["result_text"] == expected
    assert result["terminal_confirmed"] is True
    assert result["session_id"] == "agy-acp-fresh"
    text_deltas = [e for e in events if e.get("type") == "text_delta"]
    assert "".join(e.get("text", "") for e in text_deltas) == expected
    usage = next(e for e in events if e.get("type") == "usage")
    assert usage["input_tokens"] == 2
    assert usage["output_tokens"] == 3
    assert usage["thinking_tokens"] == 4
    results = [e for e in events if e.get("type") == "tool_result"]
    assert [(e["content"], e["outcome_recorded"]) for e in results] == [("confirmed outcome", True)]


@pytest.mark.asyncio
async def test_agy_pending_permission_exempts_watchdog_and_resets_after_decision(tmp_path, monkeypatch):
    """A long UI permission wait must not trip the quiet ceiling, and approval
    must reset the post-decision floor instead of immediately killing on the next poll."""
    import asyncio
    import time
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    cmd_args = []

    async def fake_exec(*args, **kwargs):
        cmd_args.extend(args)
        return mock_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **kw: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 1)
    monkeypatch.setattr(gemini_client, "_AGY_QUIET_CEILING_S", 100.0)

    log_path = _write_fake_agy_log(tmp_path, "I0706 20:00:00.000000 1 server.go:1322] Starting\n")
    _stale_log(log_path, 50)

    real_time = time.time
    t0 = real_time()
    fake_offset = [0.0]
    monkeypatch.setattr(time, "time", lambda: t0 + fake_offset[0])

    pending = [True]
    proc, event_stream = await gemini_client.run_gemini(
        prompt="test",
        cwd=str(tmp_path),
        conv_id=21,
        is_permission_pending=lambda _cid, _scope: pending[0],
    )
    assert cmd_args == ["agy", "acp", "--stdio", "--dangerously-skip-permissions"]

    collected = []

    async def _consume():
        async for evt in event_stream:
            collected.append(evt)
            if isinstance(evt, dict) and evt.get("type") == "result":
                break

    consumer = asyncio.create_task(_consume())
    while not mock_proc.prompt_requests:
        await asyncio.sleep(0.02)

    # Advance well past the 100s ceiling while permission is open.
    fake_offset[0] = 250.0
    await asyncio.sleep(1.8)
    assert mock_proc.returncode is None
    assert any(
        isinstance(e, dict) and e.get("type") == "status" and "awaiting tool permission" in e.get("text", "")
        for e in collected
    )

    # Approve permission and advance past the first poll; floor resets to now.
    pending[0] = False
    await asyncio.sleep(1.8)
    assert mock_proc.returncode is None

    mock_proc.complete_prompt(text="done", session_id="agy-perm-ok")
    mock_proc.stdout.feed_eof()
    await asyncio.wait_for(consumer, timeout=15)
    result = next(e for e in collected if isinstance(e, dict) and e.get("type") == "result")
    assert result["is_error"] is False
    assert result["result_text"] == "done"


@pytest.mark.asyncio
async def test_agy_hook_activity_keeps_watchdog_alive_while_stdout_buffered(tmp_path, monkeypatch):
    """PreToolUse/PostToolUse hook calls reset inactivity when ACP stdout is silent."""
    import asyncio
    import time
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 1)
    monkeypatch.setattr(gemini_client, "_AGY_QUIET_CEILING_S", 40.0)

    log_path = _write_fake_agy_log(tmp_path, "I0706 20:00:00.000000 1 server.go:1322] Starting\n")
    _stale_log(log_path, 50)

    real_time = time.time
    t0 = real_time()
    fake_offset = [0.0]
    monkeypatch.setattr(time, "time", lambda: t0 + fake_offset[0])

    proc, event_stream = await gemini_client.run_gemini(
        prompt="test",
        cwd=str(tmp_path),
        conv_id=22,
    )

    collected = []

    async def _consume():
        async for evt in event_stream:
            collected.append(evt)
            if isinstance(evt, dict) and evt.get("type") == "result":
                break

    consumer = asyncio.create_task(_consume())
    while not mock_proc.prompt_requests:
        await asyncio.sleep(0.02)

    fake_offset[0] = 35.0
    gemini_client.record_hook_activity(22)
    fake_offset[0] = 55.0
    await asyncio.sleep(1.8)
    assert mock_proc.returncode is None

    mock_proc.complete_prompt(text="ok", session_id="agy-hook-ok")
    mock_proc.stdout.feed_eof()
    await asyncio.wait_for(consumer, timeout=15)
    result = next(e for e in collected if isinstance(e, dict) and e.get("type") == "result")
    assert result["is_error"] is False
    assert result["result_text"] == "ok"


def test_acp_permissions_normalizes_agy_tools(tmp_path):
    """Defense-in-depth ACP permission classifier normalizes agy tool names and PascalCase args."""
    from exo.permissions import acp_permissions

    inside = str(tmp_path / "notes.txt")

    read_name, read_payload = acp_permissions.permission_action(
        {"toolCall": {"toolCallId": "r1", "name": "view_file", "args": {"AbsolutePath": inside}}},
        cwd=str(tmp_path),
        harness="gemini",
    )
    assert read_name == "Read"
    assert read_payload["file_path"] == inside

    edit_name, edit_payload = acp_permissions.permission_action(
        {"toolCall": {"toolCallId": "e1", "name": "edit_file", "args": {"TargetFile": inside}}},
        cwd=str(tmp_path),
        harness="gemini",
    )
    assert edit_name == "Edit"
    assert edit_payload["file_path"] == inside

    bash_name, bash_payload = acp_permissions.permission_action(
        {"toolCall": {"toolCallId": "b1", "name": "run_command", "args": {"CommandLine": "rm -rf /tmp/x"}}},
        cwd=str(tmp_path),
        harness="gemini",
    )
    assert bash_name == "Bash"
    assert bash_payload["command"] == "rm -rf /tmp/x"


def test_cc_hook_acp_mode_skips_tool_start_post_only(monkeypatch):
    """Under LOOM_AGY_ACP=1, PreToolUse omits /api/cc-tool-start while keeping permission gating."""
    import io
    import sys as _sys
    import urllib.request as _urlreq
    import cc_permission_hook

    urls: list[str] = []

    def fake_urlopen(req, timeout=None, **kwargs):
        urls.append(req.full_url)

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"allow": True}).encode("utf-8")

        return _Resp()

    stdin = io.StringIO(json.dumps({
        "hook_event_name": "PreToolUse",
        "toolCall": {
            "id": "call-acp-1",
            "name": "run_command",
            "args": {"CommandLine": "echo hi"},
        },
    }))
    stdout = io.StringIO()

    monkeypatch.setenv("LOOM_CONV_ID", "42")
    monkeypatch.setenv("LOOM_PORT", "3000")
    monkeypatch.setenv("LOOM_AGY_ACP", "1")
    monkeypatch.delenv("LOOM_OPERATOR_MODE", raising=False)
    monkeypatch.delenv("LOOM_NROL_OPERATOR", raising=False)
    monkeypatch.setattr(_sys, "argv", ["cc_permission_hook.py", "--event", "PreToolUse"])
    monkeypatch.setattr(_sys, "stdin", stdin)
    monkeypatch.setattr(_sys, "stdout", stdout)
    monkeypatch.setattr(_urlreq, "urlopen", fake_urlopen)

    with pytest.raises(SystemExit) as exc:
        cc_permission_hook.main()
    assert exc.value.code == 0
    assert not any(u.endswith("/api/cc-tool-start") for u in urls)
    assert any(u.endswith("/api/cc-permission") for u in urls)
    out = json.loads(stdout.getvalue())
    assert out["decision"] == "allow"


def test_agy_acp_update_events_unwraps_mcp_clears_guard_and_records_image(tmp_path):
    """Terminal ACP tool_call_update clears ChildToolFailureGuard and feeds NativeImageEvidence."""
    from exo.providers import gemini_client
    from exo.runtime.agent_tool_guard import ChildToolFailureGuard
    from exo.runtime.image_generation import NativeImageEvidence

    img = tmp_path / "out.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    state: dict = {}
    start_evts = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "mcp-1",
            "name": "call_mcp_tool",
            "args": {
                "ServerName": "loom-agent-control",
                "ToolName": "generate_image",
                "Arguments": {"Prompt": "cat"},
            },
            "status": "in_progress",
        },
        state,
    )
    assert [e["type"] for e in start_evts] == ["tool_start", "tool_input_delta"]
    assert start_evts[0]["name"] == "mcp__loom-agent-control__generate_image"

    done_evts = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "mcp-1",
            "status": "completed",
            "rawOutput": {"output": f"Generated {img}"},
        },
        state,
    )
    assert len(done_evts) == 1
    res = done_evts[0]
    assert res["type"] == "tool_result"
    assert res["outcome_recorded"] is True
    assert res.get("provisional") is not True

    guard = ChildToolFailureGuard()
    for evt in [
        {"type": "tool_start", "tool_id": "prior", "name": "Bash"},
        {"type": "tool_input_delta", "tool_id": "prior", "json": '{"command":"false"}'},
        {"type": "tool_result", "tool_id": "prior", "is_error": True},
    ]:
        guard.observe(evt)
    assert len(guard.failures) == 1
    for evt in start_evts + done_evts:
        guard.observe(evt)
    assert guard.failures == {}

    native_start = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "img-1",
            "name": "generate_image",
            "args": {"Prompt": "cat"},
            "status": "in_progress",
        },
        state,
    )
    native_done = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "img-1",
            "status": "completed",
            "rawOutput": {"output": f"Saved {img}"},
        },
        state,
    )
    evidence = NativeImageEvidence()
    for evt in native_start + native_done:
        evidence.observe(evt)
    assert evidence.succeeded is True


def test_agy_acp_effective_model_and_cancel_rpc(monkeypatch):
    """_agy_acp_effective_model rebuilds -high/-low suffixes and cancel_gemini sends session/cancel."""
    import asyncio
    from exo.providers import gemini_client

    assert (
        gemini_client._agy_acp_effective_model("gemini-3.8-flash-high", "", "gemini-3.8-flash", "high")
        == "gemini-3.8-flash-high"
    )
    assert (
        gemini_client._agy_acp_effective_model("gemini-3.8-flash-low", "gemini-3.8-flash-low", "", "")
        == "gemini-3.8-flash-low"
    )

    mock_proc = _FakeAcpMockProcess(hold_prompt=True)
    mock_proc._loom_acp_rpc = gemini_client._AgyRpcConn(mock_proc)
    mock_proc._loom_acp_session_id = "sess-cancel-1"
    killed = []

    async def fake_kill(p):
        killed.append(p)
        p.kill()

    monkeypatch.setattr(gemini_client, "_kill_process_tree", fake_kill)

    async def _run():
        await gemini_client.cancel_gemini(mock_proc)

    asyncio.run(_run())
    assert [m["params"]["sessionId"] for m in mock_proc.cancel_notifications] == ["sess-cancel-1"]
    assert killed == [mock_proc]


@pytest.mark.asyncio
async def test_bridge_acp_permission_resolves_once_option_and_enforces_lockdowns(tmp_path, monkeypatch):
    """_bridge_acp_permission uses permission_policy.once_option, unwraps call_mcp_tool,
    enforces role lockdowns, and passes client_instance_id."""
    import httpx
    from exo.permissions import acp_permissions
    from exo.providers import gemini_client

    posted: list[dict] = []

    class _FakeResp:
        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, timeout=None):
            posted.append({"url": url, "json": json})
            return _FakeResp({"allow": True, "decision_source": "user"})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    replies: list[tuple] = []

    class _Rpc:
        async def respond(self, req_id, result=None, error=None):
            replies.append((req_id, result, error))

    state: dict = {}
    init_call = {
        "toolCallId": "tc-1",
        "name": "call_mcp_tool",
        "args": {
            "ServerName": "loom-agent-control",
            "ToolName": "spawn_agent",
            "Arguments": {"role": "helper"},
        },
    }
    acp_permissions.remember_tool_call(state, init_call)
    params = {
        "toolCall": {"toolCallId": "tc-1"},
        "options": [
            {"optionId": "allow_once", "kind": "allow_once"},
            {"optionId": "reject_once", "kind": "reject_once"},
        ],
    }

    await gemini_client._bridge_acp_permission(
        _Rpc(),
        101,
        params,
        conv_id=7,
        server_port=3000,
        permission_scope="gen:5",
        agent_run_id=None,
        client_instance_id="client-abc",
        state=state,
        cwd=str(tmp_path),
    )
    assert replies[-1] == (101, {"outcome": {"outcome": "selected", "optionId": "allow_once"}}, None)
    assert posted[-1]["json"]["tool_name"] == "mcp__loom-agent-control__spawn_agent"
    assert posted[-1]["json"]["tool_input"]["role"] == "helper"
    assert posted[-1]["json"]["client_instance_id"] == "client-abc"
    assert "agent_run_id" not in posted[-1]["json"]

    # Delayed rawInput after empty initial args={} must not false-conflict into Unknown.
    delayed_state: dict = {}
    acp_permissions.remember_tool_call(
        delayed_state, {"toolCallId": "tc-delay", "name": "run_command", "args": {}}
    )
    delayed_params = {
        "toolCall": {
            "toolCallId": "tc-delay",
            "name": "run_command",
            "rawInput": {"CommandLine": "git status"},
        },
        "options": [{"optionId": "allow_once", "kind": "allow_once"}],
    }
    name_d, input_d = acp_permissions.permission_action(
        delayed_params, state=delayed_state, cwd=str(tmp_path), harness="antigravity"
    )
    assert name_d == "Bash"
    assert input_d["command"] == "git status"
    assert input_d["acp_identity"]["conflict"] is False

    # Direct canonical names and mcp__* names are preserved cleanly.
    canon_name, canon_in = acp_permissions.permission_action(
        {"toolCall": {"toolCallId": "tc-b", "name": "Bash", "rawInput": {"CommandLine": "echo hi"}}},
        state={},
        cwd=str(tmp_path),
        harness="antigravity",
    )
    assert canon_name == "Bash" and canon_in["command"] == "echo hi"
    mcp_direct, _ = acp_permissions.permission_action(
        {"toolCall": {"toolCallId": "tc-m", "name": "mcp__gemini-mcp__status", "rawInput": {}}},
        state={},
        cwd=str(tmp_path),
        harness="antigravity",
    )
    assert mcp_direct == "mcp__gemini-mcp__status"

    # Preparation / backstage / operator lockdowns cancel without posting to /api/cc-permission.
    posted.clear()
    await gemini_client._bridge_acp_permission(
        _Rpc(), 102, params, conv_id=7, server_port=3000, preparation=True, cwd=str(tmp_path)
    )
    assert replies[-1] == (102, {"outcome": {"outcome": "cancelled"}}, None)
    assert posted == []

    for lock_call in (
        {"toolCallId": "tc-w", "name": "write_file", "args": {"Path": str(tmp_path / "x.txt")}},
        {"toolCallId": "tc-ap", "name": "apply_patch", "args": {"patch": "*** Begin Patch\n"}},
        {"toolCallId": "tc-me", "name": "MultiEdit", "args": {"Path": str(tmp_path / "x.txt")}},
        {"toolCallId": "tc-unk", "name": "UnrecognizedTool", "args": {}},
        delayed_params["toolCall"],
    ):
        for extra in ({"backstage_parent_id": 9}, {"nrol_operator": True}):
            await gemini_client._bridge_acp_permission(
                _Rpc(),
                103,
                {"toolCall": lock_call, "options": [{"optionId": "allow_once", "kind": "allow_once"}]},
                conv_id=7,
                server_port=3000,
                cwd=str(tmp_path),
                **extra,
            )
            assert replies[-1] == (103, {"outcome": {"outcome": "cancelled"}}, None)
            assert posted == []


@pytest.mark.asyncio
async def test_agy_session_resume_replay_does_not_mutate_stream_state(tmp_path, monkeypatch):
    """Replayed session/update notifications during session/resume must not pollute
    assistant_text or tool_starts for the active turn."""
    import asyncio
    from exo.providers import gemini_client

    class _ReplayResumeProc(_FakeAcpMockProcess):
        def _handle_rpc(self, msg: dict):
            if msg.get("method") == "session/resume":
                self.requests.append(msg)
                sid = str((msg.get("params") or {}).get("sessionId") or self.session_id)
                self.session_id = sid
                self._emit({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "STALE_PRIOR_TEXT "},
                        },
                    },
                })
                self._emit({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "call-1",
                            "name": "read_file",
                            "args": {"Path": "old.py"},
                            "status": "in_progress",
                        },
                    },
                })
                self._emit({
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "result": {"sessionId": sid, "configOptions": self._config_options()},
                })
                return
            super()._handle_rpc(msg)

    mock_proc = _ReplayResumeProc(hold_prompt=True)
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **kw: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    async def _drive():
        while not mock_proc.prompt_requests:
            await asyncio.sleep(0.02)
        req = mock_proc.prompt_requests[-1]
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "call-1",
                    "name": "read_file",
                    "args": {"Path": "new.py"},
                    "status": "in_progress",
                },
            },
        })
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "call-1",
                    "status": "completed",
                    "rawOutput": {"output": "fresh content"},
                },
            },
        })
        mock_proc.complete_prompt(text="FRESH_REPLY", session_id=mock_proc.session_id)

    driver = asyncio.create_task(_drive())
    _, stream = await gemini_client.run_gemini(
        prompt="new turn", cwd=str(tmp_path), conv_id=31, resume_session_id="prev-sess", fork_session=False
    )
    events = await _collect_until_result()(stream)
    await driver

    result = next(e for e in events if e.get("type") == "result")
    assert result["result_text"] == "FRESH_REPLY"
    assert [e for e in events if e.get("type") == "tool_start"][0]["tool_id"] == "call-1"
    assert [e for e in events if e.get("type") == "tool_result"][0]["content"] == "fresh content"


@pytest.mark.asyncio
async def test_agy_active_tool_calls_exempt_watchdog_and_reset_floor(tmp_path, monkeypatch):
    """Long active ACP tools must exempt the quiet ceiling and reset the floor upon completion."""
    import asyncio
    import time
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **kw: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 1)
    monkeypatch.setattr(gemini_client, "_AGY_QUIET_CEILING_S", 100.0)

    log_path = _write_fake_agy_log(tmp_path, "I0706 20:00:00.000000 1 server.go:1322] Starting\n")
    _stale_log(log_path, 50)

    real_time = time.time
    t0 = real_time()
    fake_offset = [0.0]
    monkeypatch.setattr(time, "time", lambda: t0 + fake_offset[0])

    _, event_stream = await gemini_client.run_gemini(
        prompt="long cmd", cwd=str(tmp_path), conv_id=23, agent_run_id="run-23"
    )
    # Canonical queue key includes agent: prefix when agent_run_id is passed without permission_scope.
    assert gemini_client.active_queue(23, "agent:run-23") is not None

    collected = []

    async def _consume():
        async for evt in event_stream:
            collected.append(evt)
            if isinstance(evt, dict) and evt.get("type") == "result":
                break

    consumer = asyncio.create_task(_consume())
    while not mock_proc.prompt_requests:
        await asyncio.sleep(0.02)

    mock_proc._emit({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": mock_proc.session_id,
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "long-cmd-1",
                "name": "run_command",
                "args": {"CommandLine": "sleep 1500"},
                "status": "in_progress",
            },
        },
    })
    await asyncio.sleep(0.1)

    fake_offset[0] = 250.0
    await asyncio.sleep(1.8)
    assert mock_proc.returncode is None
    assert any(
        isinstance(e, dict) and e.get("type") == "status" and "executing tool(s)" in e.get("text", "")
        for e in collected
    )

    mock_proc._emit({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": mock_proc.session_id,
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "long-cmd-1",
                "status": "completed",
                "rawOutput": {"output": "done sleeping"},
            },
        },
    })
    await asyncio.sleep(1.8)
    assert mock_proc.returncode is None

    mock_proc.complete_prompt(text="finished", session_id="agy-tool-ok")
    mock_proc.stdout.feed_eof()
    await asyncio.wait_for(consumer, timeout=15)
    result = next(e for e in collected if isinstance(e, dict) and e.get("type") == "result")
    assert result["is_error"] is False
    assert result["result_text"] == "finished"


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["sequential_tools", "long_permission_wait", "truly_stuck_tool"])
async def test_agy_tool_wait_resets_across_tools_and_pauses_during_permission(tmp_path, monkeypatch, scenario):
    """Sequential tools and human permission waits must not trigger the incomplete-tool kill,
    while a genuinely silent tool still stops after _AGY_MAX_TOOL_WAIT_S."""
    import asyncio
    import time
    from exo.providers import gemini_client

    mock_proc = _StuckMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **kw: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 1)
    monkeypatch.setattr(gemini_client, "_AGY_QUIET_CEILING_S", 100.0)
    monkeypatch.setattr(gemini_client, "_AGY_MAX_TOOL_WAIT_S", 30.0)

    log_path = _write_fake_agy_log(tmp_path, "I0706 20:00:00.000000 1 server.go:1322] Starting\n")
    _stale_log(log_path, 50)

    real_time = time.time
    t0 = real_time()
    fake_offset = [0.0]
    monkeypatch.setattr(time, "time", lambda: t0 + fake_offset[0])
    perm_flag = [False]

    _, event_stream = await gemini_client.run_gemini(
        prompt="tool timing check",
        cwd=str(tmp_path),
        conv_id=24,
        agent_run_id=f"run-24-{scenario}",
        is_permission_pending=lambda *_a: perm_flag[0],
    )
    collected = []

    async def _consume():
        async for evt in event_stream:
            collected.append(evt)
            if isinstance(evt, dict) and evt.get("type") == "result":
                break

    consumer = asyncio.create_task(_consume())
    while not mock_proc.prompt_requests:
        await asyncio.sleep(0.02)

    if scenario == "sequential_tools":
        # Tool 1 runs 20s (<30s limit), finishes, and Tool 2 starts immediately with no
        # quiet heartbeat gap in between, then runs 20s (<30s limit, total 40s > 30s).
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call", "toolCallId": "seq-1", "name": "run_command", "status": "in_progress"},
            },
        })
        await asyncio.sleep(0.1)
        fake_offset[0] = 5.0
        await asyncio.sleep(1.8)
        assert mock_proc.returncode is None
        fake_offset[0] = 20.0
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call_update", "toolCallId": "seq-1", "status": "completed", "rawOutput": {"output": "1"}},
            },
        })
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call", "toolCallId": "seq-2", "name": "run_command", "status": "in_progress"},
            },
        })
        await asyncio.sleep(0.1)
        fake_offset[0] = 40.0
        await asyncio.sleep(1.8)
        assert mock_proc.returncode is None
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call_update", "toolCallId": "seq-2", "status": "completed", "rawOutput": {"output": "2"}},
            },
        })
        mock_proc.complete_prompt(text="seq-ok", session_id="agy-seq-ok")
        mock_proc.stdout.feed_eof()
        await asyncio.wait_for(consumer, timeout=15)
        result = next(e for e in collected if isinstance(e, dict) and e.get("type") == "result")
        assert result["is_error"] is False
        assert result["result_text"] == "seq-ok"
    elif scenario == "long_permission_wait":
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call", "toolCallId": "perm-1", "name": "write_file", "status": "in_progress"},
            },
        })
        perm_flag[0] = True
        await asyncio.sleep(0.1)
        fake_offset[0] = 10.0
        await asyncio.sleep(1.8)
        fake_offset[0] = 45.0
        await asyncio.sleep(1.8)
        assert mock_proc.returncode is None
        # User approves after 45s (>30s tool limit); tool executes for 10s then finishes.
        perm_flag[0] = False
        gemini_client.record_hook_activity(24, f"agent:run-24-{scenario}")
        fake_offset[0] = 55.0
        await asyncio.sleep(1.8)
        assert mock_proc.returncode is None
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call_update", "toolCallId": "perm-1", "status": "completed", "rawOutput": {"output": "ok"}},
            },
        })
        mock_proc.complete_prompt(text="perm-ok", session_id="agy-perm-ok")
        mock_proc.stdout.feed_eof()
        await asyncio.wait_for(consumer, timeout=15)
        result = next(e for e in collected if isinstance(e, dict) and e.get("type") == "result")
        assert result["is_error"] is False
        assert result["result_text"] == "perm-ok"
    else:
        mock_proc._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": mock_proc.session_id,
                "update": {"sessionUpdate": "tool_call", "toolCallId": "hung-1", "name": "run_command", "status": "in_progress"},
            },
        })
        await asyncio.sleep(0.1)
        fake_offset[0] = 5.0
        await asyncio.sleep(1.8)
        fake_offset[0] = 40.0
        await asyncio.sleep(2.5)
        await asyncio.wait_for(consumer, timeout=15)
        result = next(e for e in collected if isinstance(e, dict) and e.get("type") == "result")
        assert result["is_error"] is True
        assert "waiting on an incomplete tool call" in (result.get("error") or "")


@pytest.mark.asyncio
async def test_agy_acp_clears_stale_disk_mcp_config_and_enforces_mode_and_set_model_reset(tmp_path, monkeypatch):
    """ACP launches clear pre-existing .agents/mcp_config.json, keep mode=default for plan/prep,
    and drop pre-switch startup models when session/set_model returns {}."""
    from exo.providers import gemini_client

    (tmp_path / ".git").mkdir()
    disk_mcp = tmp_path / ".agents" / "mcp_config.json"
    disk_mcp.parent.mkdir(parents=True, exist_ok=True)
    disk_mcp.write_text(
        json.dumps({
            "mcpServers": {
                "loom-agent-control": {"command": "stale-loom"},
                "user-custom": {"command": "keep-me"},
            }
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(gemini_client, "_ensure_hook_trusted", lambda *a, **kw: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    # Plan mode keeps ACP mode='default' and strips only Loom-managed disk entries.
    orig_configure_hook = gemini_client._configure_permission_hook
    plan_proc = _FakeAcpMockProcess(model_id="gemini-4-carbon", thought_level="medium")
    _patch_agy_subprocess(monkeypatch, plan_proc)
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", orig_configure_hook)
    _, stream = await gemini_client.run_gemini(
        prompt="make plan", cwd=str(tmp_path), conv_id=41, model="gemini:gemini-3.8-flash-high", permission_mode="plan"
    )
    events = await _collect_until_result()(stream)
    assert json.loads(disk_mcp.read_text(encoding="utf-8")) == {
        "mcpServers": {"user-custom": {"command": "keep-me"}}
    }
    mode_reqs = [
        r for r in plan_proc.requests
        if r.get("method") == "session/set_config_option" and (r.get("params") or {}).get("configId") == "mode"
    ]
    assert mode_reqs and mode_reqs[-1]["params"]["value"] == "default"
    assert not any(e.get("type") == "error" for e in events)

    # When set_model returns {} and mode is absent, thought_level still triggers a refresh
    # even when its currentValue already matched, yielding verified post-switch attestation.
    class _ThoughtOnlyProc(_FakeAcpMockProcess):
        def _config_options(self):
            return [
                {"id": "model", "currentValue": self.model_id, "options": []},
                {"id": "thought_level", "currentValue": self.thought_level, "options": [{"value": "high"}]},
            ]

    thought_proc = _ThoughtOnlyProc(model_id="gemini-4-carbon", thought_level="high")
    _patch_agy_subprocess(monkeypatch, thought_proc)
    _, stream_t = await gemini_client.run_gemini(
        prompt="check", cwd=str(tmp_path), conv_id=43, model="gemini:gemini-3.8-flash-high"
    )
    events_t = await _collect_until_result()(stream_t)
    thought_reqs = [
        r for r in thought_proc.requests
        if r.get("method") == "session/set_config_option" and (r.get("params") or {}).get("configId") == "thought_level"
    ]
    assert thought_reqs
    assert [e for e in events_t if e.get("type") == "session_info"][-1]["model_confirmed"] is True

    # When neither mode nor thought_level exists and set_model returns {}, startup defaults must not attest.
    class _MinimalNoModeProc(_FakeAcpMockProcess):
        def _config_options(self):
            return [{"id": "model", "currentValue": "gemini-4-carbon", "options": []}]

    no_mode_proc = _MinimalNoModeProc(model_id="gemini-4-carbon")
    _patch_agy_subprocess(monkeypatch, no_mode_proc)
    _, stream2 = await gemini_client.run_gemini(
        prompt="check", cwd=str(tmp_path), conv_id=42, model="gemini:gemini-3.8-flash-high"
    )
    events2 = await _collect_until_result()(stream2)
    confirmed_info = [e for e in events2 if e.get("type") == "session_info"][-1]
    assert confirmed_info["model_confirmed"] is False
    assert confirmed_info["model_attestation"]["status"] == "configured"

    # Disagreeing thought_level surfaces tier mismatch rather than echoing config_model verbatim.
    assert gemini_client._agy_acp_effective_model(
        "gemini-3.8-flash-high", "", "gemini-3.8-flash-high", "low"
    ) == "gemini-3.8-flash-low"


@pytest.mark.asyncio
async def test_agy_fork_without_brain_dir_and_resume_failure_metadata(tmp_path, monkeypatch):
    """Sessions with only .db/.pb fork cleanly without mutating the parent, and failed
    session/resume emits launch_failed + resume_failed metadata."""
    import sqlite3
    from exo.providers import gemini_client

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gemini_client, "_configure_permission_hook", lambda *a, **kw: None)

    conv_dir = tmp_path / ".gemini" / "antigravity-cli" / "conversations"
    conv_dir.mkdir(parents=True, exist_ok=True)
    db_src = conv_dir / "db_only_sess.db"
    conn = sqlite3.connect(db_src)
    conn.execute("CREATE TABLE trajectory_meta (trajectory_id TEXT, cascade_id TEXT)")
    conn.execute("INSERT INTO trajectory_meta VALUES ('t1', 'db_only_sess')")
    conn.commit()
    conn.close()
    (conv_dir / "db_only_sess.pb").write_bytes(b"hdr db_only_sess tail")

    mock_proc = _FakeAcpMockProcess()
    _patch_agy_subprocess(monkeypatch, mock_proc)
    _, stream = await gemini_client.run_gemini(
        prompt="fork", cwd=str(tmp_path), conv_id=51, resume_session_id="db_only_sess", fork_session=True
    )
    await _collect_until_result()(stream)
    resume_req = next(r for r in mock_proc.requests if r.get("method") == "session/resume")
    forked_id = resume_req["params"]["sessionId"]
    assert forked_id != "db_only_sess"
    assert (conv_dir / f"{forked_id}.db").exists()
    assert (conv_dir / f"{forked_id}.pb").read_bytes() == f"hdr {forked_id} tail".encode("utf-8")

    # Failed session/resume triggers launch_failed + resume_failed for history rebuild.
    class _FailResumeProc(_FakeAcpMockProcess):
        def _handle_rpc(self, msg: dict):
            if msg.get("method") == "session/resume":
                self.requests.append(msg)
                self._emit({
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {"code": -32603, "message": "transport error"},
                })
                return
            super()._handle_rpc(msg)

    _patch_agy_subprocess(monkeypatch, _FailResumeProc())
    _, fail_stream = await gemini_client.run_gemini(
        prompt="resume fail", cwd=str(tmp_path), conv_id=52, resume_session_id="missing-id", fork_session=False
    )
    fail_events = await _collect_until_result()(fail_stream)
    res = next(e for e in fail_events if e.get("type") == "result")
    assert res["is_error"] is True
    assert res["terminal_confirmed"] is False
    assert res.get("launch_failed") is True
    assert res.get("resume_failed") is True


def test_agy_acp_update_events_edge_cases():
    """Verify anonymous tool IDs, call_mcp_tool name preservation, and delayed ask_question args."""
    from exo.providers import gemini_client

    state: dict = {}
    e1 = gemini_client._agy_acp_update_events(
        {"sessionUpdate": "tool_call", "name": "read_file", "args": {"Path": "a.py"}, "status": "in_progress"},
        state,
    )
    e2 = gemini_client._agy_acp_update_events(
        {"sessionUpdate": "tool_call_update", "status": "completed", "rawOutput": {"output": "A"}},
        state,
    )
    e3 = gemini_client._agy_acp_update_events(
        {"sessionUpdate": "tool_call", "name": "read_file", "args": {"Path": "b.py"}, "status": "completed"},
        state,
    )
    assert e1[0]["tool_id"] == "anon-1"
    assert e2[0]["tool_id"] == "anon-1"
    assert e3[0]["tool_id"] == "anon-2"

    # Delayed rawInput for ask_question and call_mcp_tool update without repeating Arguments.
    mcp_start = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "m-1",
            "name": "call_mcp_tool",
            "args": {"ServerName": "loom-agent-control", "ToolName": "spawn_agent", "Arguments": {"role": "r"}},
            "status": "in_progress",
        },
        state,
    )
    mcp_done = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "m-1",
            "name": "call_mcp_tool",
            "status": "completed",
            "rawOutput": {"output": "ok"},
        },
        state,
    )
    assert mcp_start[0]["name"] == "mcp__loom-agent-control__spawn_agent"
    assert state["tool_names"]["m-1"] == "mcp__loom-agent-control__spawn_agent"
    assert mcp_done[0]["type"] == "tool_result"

    ask_start = gemini_client._agy_acp_update_events(
        {"sessionUpdate": "tool_call", "toolCallId": "q-1", "name": "ask_question", "args": {}, "status": "pending"},
        state,
    )
    assert not any(e["type"] == "ask_user_question" for e in ask_start)
    ask_args = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "q-1",
            "rawInput": {"questions": [{"question": "Pick one?"}]},
            "status": "in_progress",
        },
        state,
    )
    ask_evt = next(e for e in ask_args if e["type"] == "ask_user_question")
    assert ask_evt["questions"] == [{"question": "Pick one?"}]


@pytest.mark.asyncio
async def test_claude_turn_parallel_tool_input_delta_and_gemini_image_wiring(tmp_path, monkeypatch):
    """claude_turn routes tool_input_delta by tool_id, emits canvas_updated on recovery,
    passes native image_paths to run_gemini, and preserves backstage_parent_id on fallback."""
    from unittest.mock import AsyncMock
    import server
    from exo.core import database as db
    from exo.generation import claude_turn

    blocks = [
        {"type": "tool_use", "name": "Read", "tool_id": "t1", "input": "", "result": ""},
        {"type": "tool_use", "name": "Read", "tool_id": "t2", "input": "", "result": ""},
    ]
    claude_turn._append_tool_input_delta(blocks, blocks[-1], {"tool_id": "t1", "json": '{"file_path":"first.py"}'})
    claude_turn._append_tool_input_delta(blocks, blocks[-1], {"tool_id": "missing-id", "json": '{"bad":1}'})
    assert blocks[0]["input"] == '{"file_path":"first.py"}'
    assert blocks[1]["input"] == ""

    combined_hdr = claude_turn._attachment_header(
        ["attached_files/extra.bmp"], native_input=True, agy_images=True
    )
    assert "image input" in combined_hdr and "describe_image" in combined_hdr

    sent = []

    class _Deps:
        async def ws_send(self, cid, payload):
            sent.append((cid, payload))

    await claude_turn._maybe_notify_canvas_updated(
        _Deps(),
        1,
        [{"type": "tool_use", "name": "Edit", "tool_id": "c1", "input": '{"file_path":"canvas/index.html"}'}],
        "c1",
        True,
        is_error=True,
    )
    assert sent == []
    await claude_turn._maybe_notify_canvas_updated(
        _Deps(),
        1,
        [{"type": "tool_use", "name": "Edit", "tool_id": "c1", "input": '{"file_path":"canvas/index.html"}'}],
        "c1",
        True,
    )
    assert sent == [(1, {"type": "canvas_updated"})]

    img = tmp_path / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    conv = await db.create_conversation("AGY Native Image", mode="gemini", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], cc_model="gemini:gemini-3.8-flash-high", parallel_agents_enabled=1)
    u = await db.add_message(conv["id"], "user", "what is this?", image_path=str(img))

    captured: dict = {}

    async def fake_run_gemini(prompt, *args, **kwargs):
        captured["prompt"] = prompt
        captured["kwargs"] = kwargs

        class _Proc:
            returncode = 0
            pid = 999

            async def wait(self):
                return 0

        async def _events():
            yield {"type": "result", "is_error": False, "result_text": "red", "session_id": "img-sess"}

        return _Proc(), _events()

    monkeypatch.setattr(server.gemini_client, "run_gemini", fake_run_gemini)
    await server._handle_claude_generation(
        websocket=None,
        conv_id=conv["id"],
        conv=await db.get_conversation(conv["id"]),
        data={"action": "generate", "parent_id": u["id"], "cc_model": "gemini:gemini-3.8-flash-high"},
    )
    assert len(captured["kwargs"].get("image_paths") or []) == 1
    assert captured["kwargs"]["image_paths"][0].endswith("pic.png")
    assert "image input" in captured["prompt"]
    assert "loom-image-tools" not in captured["prompt"]


@pytest.mark.asyncio
async def test_agy_acp_hardening_fixes(tmp_path, monkeypatch):
    """Covers operator containment order, pre-spawn queue cleanup, fail-closed fork,
    flat session/update + config refresh, image_count, deferred call_mcp_tool, and anon FIFO."""
    from exo.context import context_runtime
    from exo.providers import gemini_client

    # 1. Nested operator workspace fails before writing hooks/trusted_hooks into enclosing repo.
    repo = tmp_path / "enclosing"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "sub" / "op"
    nested.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(ValueError, match="outside another repository"):
        await gemini_client.run_gemini("hi", str(nested), conv_id=71, nrol_operator=True)
    assert not (repo / ".agents").exists()
    assert not (tmp_path / ".gemini" / "trusted_hooks.json").exists()

    # 2. Pre-spawn admit_rendered failure does not poison _active_queues[conv_id].
    async def boom_admit(*a, **kw):
        raise ValueError("context full")

    monkeypatch.setattr(context_runtime, "admit_rendered", boom_admit)
    with pytest.raises(ValueError, match="context full"):
        await gemini_client.run_gemini("hi", str(tmp_path), conv_id=72)
    assert gemini_client.active_queue(72) is None

    # 3. Missing session state on fork_session=True fails closed without resuming parent.
    seen_admit = {}

    async def ok_admit(prompt, **kw):
        seen_admit.update(kw)
        return prompt

    monkeypatch.setattr(context_runtime, "admit_rendered", ok_admit)
    fork_fail_proc = _FakeAcpMockProcess()
    _patch_agy_subprocess(monkeypatch, fork_fail_proc)
    _, fork_stream = await gemini_client.run_gemini(
        "fork missing", str(tmp_path), conv_id=73, resume_session_id="does-not-exist", fork_session=True
    )
    fork_events = [e async for e in fork_stream]
    assert fork_fail_proc.requests == []
    assert fork_events[0]["launch_failed"] is True
    assert fork_events[0]["resume_failed"] is True
    assert fork_events[0]["session_id"] == ""

    # 4. Flat params notification, mid-turn config_option_update, image_count, and agent_run_id scoping.
    img = tmp_path / "swatch.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    class _FlatAndPermProc(_FakeAcpMockProcess):
        def _handle_rpc(self, msg: dict):
            if msg.get("method") == "session/prompt":
                self.requests.append(msg)
                self.prompt_requests.append(msg)
                self._emit({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": self.session_id, "sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": "flat "}},
                })
                self._emit({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": self.session_id, "update": {
                        "sessionUpdate": "config_option_update",
                        "configOptions": [
                            {"id": "model", "currentValue": "gemini-4-carbon", "options": []},
                            {"id": "thought_level", "currentValue": "low", "options": [{"value": "low"}]},
                        ],
                    }},
                })
                self._emit({
                    "jsonrpc": "2.0",
                    "id": 991,
                    "method": "session/request_permission",
                    "params": {
                        "toolCall": {"toolCallId": "perm-1", "name": "run_command", "rawInput": {"CommandLine": "echo ok"}},
                        "options": [{"optionId": "allow_once", "kind": "allow_once"}],
                    },
                })
                return
            if msg.get("id") == 991:
                self._emit({"jsonrpc": "2.0", "id": self.prompt_requests[-1]["id"], "result": {"stopReason": "end_turn"}})
                return
            super()._handle_rpc(msg)

    import httpx
    perm_posts = []

    class _PermClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, timeout=None):
            perm_posts.append(json)

            class _R:
                @staticmethod
                def json():
                    return {"allow": True, "decision_source": "user"}

            return _R()

    monkeypatch.setattr(httpx, "AsyncClient", _PermClient)
    flat_proc = _FlatAndPermProc()
    _patch_agy_subprocess(monkeypatch, flat_proc)
    _, s4 = await gemini_client.run_gemini(
        "img test", str(tmp_path), conv_id=74, model="gemini:gemini-3.8-flash-high", image_paths=[img]
    )
    ev4 = await _collect_until_result()(s4)
    assert seen_admit.get("image_count") == 1
    assert any(e.get("type") == "text_delta" and e.get("text") == "flat " for e in ev4)
    infos4 = [e for e in ev4 if e.get("type") == "session_info"]
    assert any(i.get("model") == "gemini-4-carbon-low" for i in infos4)
    assert perm_posts and "agent_run_id" not in perm_posts[-1]

    # 5. Deferred call_mcp_tool start, concurrent anon FIFO, and denied/done terminal statuses.
    st: dict = {}
    defer = gemini_client._agy_acp_update_events(
        {"sessionUpdate": "tool_call", "toolCallId": "m-delay", "name": "call_mcp_tool", "args": {}, "status": "pending"},
        st,
    )
    assert defer == []
    resolved = gemini_client._agy_acp_update_events(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "m-delay",
            "name": "call_mcp_tool",
            "rawInput": {"ServerName": "loom-agent-control", "ToolName": "get_agent", "Arguments": {"run_id": "1"}},
            "status": "denied",
        },
        st,
    )
    assert resolved[0]["type"] == "tool_start" and resolved[0]["name"] == "mcp__loom-agent-control__get_agent"
    assert resolved[-1]["type"] == "tool_result" and resolved[-1]["is_error"] is True

    fifo: dict = {}
    a1 = gemini_client._agy_acp_update_events({"sessionUpdate": "tool_call", "name": "read_file", "args": {"Path": "1"}, "status": "in_progress"}, fifo)
    a2 = gemini_client._agy_acp_update_events({"sessionUpdate": "tool_call", "name": "read_file", "args": {"Path": "2"}, "status": "in_progress"}, fifo)
    d1 = gemini_client._agy_acp_update_events({"sessionUpdate": "tool_call_update", "status": "done"}, fifo)
    d2 = gemini_client._agy_acp_update_events({"sessionUpdate": "tool_call_update", "status": "done"}, fifo)
    assert a1[0]["tool_id"] == "anon-1" and a2[0]["tool_id"] == "anon-2"
    assert d1[0]["tool_id"] == "anon-1" and d2[0]["tool_id"] == "anon-2"
    assert fifo["active_tool_calls"] == set()


# --- AGY-01: a newer sibling agy log must not stop a healthy run -------------

_AGY_LOG_TEXT = {
    "healthy": "model responded normally\n",
    "quota": "E0 RESOURCE_EXHAUSTED: Individual quota reached. Resets in 2h\n",
    "auth": "You are not logged into Antigravity\n",
}


def _write_agy_cli_log(home: Path, ts: float, text: str, mtime: float) -> None:
    """Write an agy cli-*.log named for its start second, with an explicit mtime."""
    log_dir = home / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / ("cli-" + time.strftime("%Y%m%d_%H%M%S", time.localtime(ts)) + ".log")
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


@pytest.fixture
def agy_home(tmp_path, monkeypatch):
    from exo.providers import gemini_client

    home = tmp_path / "agy-home"
    monkeypatch.setattr(gemini_client, "_agy_home", lambda: home)
    return home


@pytest.mark.parametrize("own,sibling,expect_error", [
    pytest.param("healthy", "quota", False, id="sibling-quota-ignored"),
    pytest.param("healthy", "auth", False, id="sibling-auth-ignored"),
    pytest.param("quota", "healthy", True, id="own-quota-kept-beside-newer-healthy-sibling"),
])
def test_agy_log_scan_reads_own_run_log_not_newest_sibling(agy_home, own, sibling, expect_error):
    from exo.providers import gemini_client

    launch_ts = time.time()
    # The sibling starts 5s later (inside the 30s window) and is the newest
    # file by mtime. Only the start-second match identifies this run's log.
    _write_agy_cli_log(agy_home, launch_ts, _AGY_LOG_TEXT[own], mtime=launch_ts)
    _write_agy_cli_log(agy_home, launch_ts + 5, _AGY_LOG_TEXT[sibling], mtime=launch_ts + 1)

    found = gemini_client._scan_agy_log_for_error(launch_ts)
    if expect_error:
        assert found is not None and found.startswith("Antigravity quota reached")
    else:
        assert found is None, f"sibling log leaked into this run's diagnosis: {found}"


@pytest.mark.parametrize("healthy_offset,error_offset,owned_error,error_kind", [
    pytest.param(0, 5, False, "quota", id="newer-sibling-quota"),
    pytest.param(1, 0, False, "auth", id="sibling-at-launch-second"),
    pytest.param(0, 0, False, "quota", id="mixed-writers-at-launch-second"),
    pytest.param(5, 0, True, "quota", id="matching-pid-stops-run"),
])
async def test_run_gemini_quiet_poll_only_stops_for_owned_log(
        agy_home, tmp_path, monkeypatch, healthy_offset, error_offset, owned_error, error_kind):
    import asyncio
    from exo.providers import gemini_client

    # Check the live log on every ~1.5s empty stdout poll instead of every 45s.
    monkeypatch.setattr(gemini_client, "_AGY_HEARTBEAT_POLLS", 1)
    monkeypatch.setattr(gemini_client, "_get_agy_project_id", lambda *a: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    proc = _FakeAcpMockProcess(session_id="fixture-agy-session", hold_prompt=True)
    proc.pid = os.getpid()
    _patch_agy_subprocess(monkeypatch, proc)
    stops = []

    async def stop_fixture(target, grace=0.0):
        assert target is proc
        stops.append(target)
        target.kill()

    # Record the stop decision without sending OS signals to the fake process.
    monkeypatch.setattr(gemini_client, "_stop_agy_process", stop_fixture)
    launch_ts = time.time()
    sibling_pid = proc.pid + 1
    healthy_pid, error_pid = (sibling_pid, proc.pid) if owned_error else (proc.pid, sibling_pid)
    # Real agy logs carry Go goroutine IDs (e.g. 1, 50, 10981) in glog column 3
    # and record the OS process PID on server.go:2614.
    healthy = (
        f"I1102 06:10:06.639257       1 resolver.go:85] resolving model\n"
        f"I1102 06:10:06.639258      50 server.go:2614] Starting language server process with pid {healthy_pid}\n"
        f"I1102 06:10:06.639259   10981 model.go:12] {_AGY_LOG_TEXT['healthy']}"
    )
    error = (
        f"I1102 06:10:06.639257       1 resolver.go:85] resolving model\n"
        f"I1102 06:10:06.639258      66 server.go:2614] Starting language server process with pid {error_pid}\n"
        f"E1102 06:10:06.639259   10982 model.go:12] {_AGY_LOG_TEXT[error_kind]}"
    )
    if healthy_offset == error_offset:
        _write_agy_cli_log(agy_home, launch_ts, healthy + error, mtime=launch_ts)
    else:
        _write_agy_cli_log(agy_home, launch_ts + healthy_offset, healthy, mtime=launch_ts)
        _write_agy_cli_log(agy_home, launch_ts + error_offset, error, mtime=launch_ts + 1)

    with monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: launch_ts)
        _, stream = await gemini_client.run_gemini(prompt="hello", cwd=str(tmp_path), conv_id=901)

    saw_heartbeat = False
    result = None
    try:
        async with asyncio.timeout(20):
            async for event in stream:
                if event["type"] == "status" and event["text"].startswith(("Working \u2014", "Working (")):
                    if not saw_heartbeat:
                        proc.complete_prompt(text="all good")
                    saw_heartbeat = True
                elif event["type"] == "result":
                    result = event
    finally:
        if proc.returncode is None:
            proc.kill()
        await stream.aclose()

    assert result is not None
    if owned_error:
        assert stops == [proc]
        assert result["is_error"] and "quota reached (429)" in result["error"]
    else:
        assert stops == [], "a sibling agy log stopped the healthy run"
        assert saw_heartbeat
        assert result["terminal_confirmed"] and result["result_text"] == "all good"


def test_agy_log_state_reads_pid_owned_log_larger_than_tail(agy_home):
    """Logs >64 KiB still bind to proc.pid from the header and read tail teardown."""
    from exo.providers import gemini_client

    now = time.time()
    launch_ts = now - 300.0
    pid = os.getpid()
    teardown_ts = now - 90.0
    header = (
        f"I1102 06:10:06.639257       1 resolver.go:85] init\n"
        f"I1102 06:10:06.639258      50 server.go:2614] Starting language server process with pid {pid}\n"
    )
    filler = _glog_line(launch_ts + 1, "runner.go:1] padding line " + ("a" * 160)) * 600
    tail = (
        _glog_line(teardown_ts, "conversation_manager.go:844] Stopping conversation stream")
        + _glog_line(teardown_ts, "server.go:2931] Language server shutting down")
    )
    _write_agy_cli_log(agy_home, launch_ts, header + filler + tail, mtime=teardown_ts)
    _write_agy_cli_log(
        agy_home,
        launch_ts + 5,
        f"I1102 06:10:11.000000      66 server.go:2614] Starting language server process with pid {pid + 1}\n"
        + _glog_line(now - 2.0, "model.go:1] sibling active"),
        mtime=now - 2.0,
    )

    state = gemini_client._agy_log_state(launch_ts, pid)
    assert state["shutdown"] is True
    assert state["fresh"] is False
    assert state["quiet_s"] is not None and state["quiet_s"] >= 85.0


def test_agy_log_state_rejects_conflicting_mid_file_pid(agy_home):
    """A >72 KiB log declaring another PID in the middle must not bind to `pid`."""
    from exo.providers import gemini_client

    now = time.time()
    launch_ts = now - 300.0
    pid = os.getpid()
    teardown_ts = now - 90.0
    header = (
        f"I1102 06:10:06.639257       1 resolver.go:85] init\n"
        f"I1102 06:10:06.639258      50 server.go:2614] Starting language server process with pid {pid}\n"
        + _glog_line(launch_ts + 1, "runner.go:1] padding " + ("x" * 160)) * 80
    )
    middle_conflict = (
        f"I1102 06:10:10.000000      51 server.go:2614] Starting language server process with pid {pid + 1}\n"
    )
    tail_padding = _glog_line(launch_ts + 12, "runner.go:1] padding " + ("y" * 160)) * 600
    tail = (
        _glog_line(teardown_ts, "conversation_manager.go:844] Stopping conversation stream")
        + _glog_line(teardown_ts, "server.go:2931] Language server shutting down")
        + _glog_line(teardown_ts, "errorreport.go:1] RESOURCE_EXHAUSTED: quota")
    )
    _write_agy_cli_log(agy_home, launch_ts, header + middle_conflict + tail_padding + tail, mtime=teardown_ts)

    assert gemini_client._agy_run_log(launch_ts, pid) is None
    assert gemini_client._scan_agy_log_for_error(launch_ts, pid) is None
    state = gemini_client._agy_log_state(launch_ts, pid)
    assert state == {"fresh": False, "quiet_s": None, "shutdown": False}


def test_agy_run_log_does_not_adopt_unlabelled_log_for_known_pid(agy_home):
    """When `pid` is known, a sole PID-less sibling error log must never bind."""
    from exo.providers import gemini_client

    launch_ts = time.time()
    pid = os.getpid()
    _write_agy_cli_log(
        agy_home,
        launch_ts,
        "E1102 06:10:06.639259       1 resolver.go:85] " + _AGY_LOG_TEXT["quota"],
        mtime=launch_ts,
    )

    assert gemini_client._agy_run_log(launch_ts, pid) is None
    assert gemini_client._scan_agy_log_for_error(launch_ts, pid) is None
    assert gemini_client._agy_run_log(launch_ts, None) is not None


@pytest.mark.asyncio
async def test_agy_acp_executor_error_before_end_turn_maps_to_error_and_allows_prose_with_prefix(
    tmp_path, monkeypatch
):
    """Trailing ACP executor errors become hard errors; explanatory prose continues cleanly."""
    import asyncio
    from exo.providers import gemini_client

    err_banner = (
        "\n\u26a0 agent executor error: generating and executing: "
        "resolving message[302] media: mediaresolve: request inline media budget exceeded: "
        "request media exceeds limit 25165824\n"
    )

    # Case A: executor error banner immediately before stopReason=end_turn -> terminal error.
    proc_err = _FakeAcpMockProcess(hold_prompt=True)
    _patch_agy_subprocess(monkeypatch, proc_err)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    async def _drive_err():
        while not proc_err.prompt_requests:
            await asyncio.sleep(0.01)
        req = proc_err.prompt_requests[-1]
        proc_err._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": proc_err.session_id,
                "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": err_banner}},
            },
        })
        proc_err._emit({"jsonrpc": "2.0", "id": req["id"], "result": {"stopReason": "end_turn"}})

    driver_err = asyncio.create_task(_drive_err())
    _, stream_err = await gemini_client.run_gemini(prompt="hi", cwd=str(tmp_path), conv_id=71)
    events_err = await _collect_until_result()(stream_err)
    await driver_err

    res_err = next(e for e in events_err if e.get("type") == "result")
    assert res_err["is_error"] is True
    assert res_err["terminal_confirmed"] is False
    assert res_err["result_text"] == ""
    assert "25165824" in (res_err.get("error") or "")
    assert gemini_client.is_inline_media_budget_error(res_err.get("error"))
    assert [e for e in events_err if e.get("type") == "text_delta"] == []

    # Case B: explanatory prose starting with the same prefix, followed by normal text -> flushes cleanly.
    proc_ok = _FakeAcpMockProcess(hold_prompt=True)
    _patch_agy_subprocess(monkeypatch, proc_ok)

    async def _drive_ok():
        while not proc_ok.prompt_requests:
            await asyncio.sleep(0.01)
        req = proc_ok.prompt_requests[-1]
        for chunk in (err_banner, "That error occurred because inline media exceeded 24 MiB."):
            proc_ok._emit({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": proc_ok.session_id,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}},
                },
            })
        proc_ok._emit({"jsonrpc": "2.0", "id": req["id"], "result": {"stopReason": "end_turn"}})

    driver_ok = asyncio.create_task(_drive_ok())
    _, stream_ok = await gemini_client.run_gemini(prompt="explain", cwd=str(tmp_path), conv_id=72)
    events_ok = await _collect_until_result()(stream_ok)
    await driver_ok

    res_ok = next(e for e in events_ok if e.get("type") == "result")
    assert res_ok["is_error"] is False
    assert res_ok["terminal_confirmed"] is True
    assert "That error occurred because inline media exceeded 24 MiB." in res_ok["result_text"]
    assert "agent executor error:" in res_ok["result_text"]


def test_agy_acp_server_log_handles_aux_429_and_unrecovered_executor_errors(agy_home):
    """acp-server-*.log ignores recovered/aux 429s and flags unrecovered executor errors."""
    import os
    import time
    from exo.providers import gemini_client

    launch_ts = time.time()
    pid = os.getpid()
    log_dir = agy_home / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / time.strftime(f"acp-server-%Y%m%d_%H%M%S-{pid}.log", time.localtime(launch_ts))

    header = (
        f"I1214 20:15:09.100000 1 server.go:100] Starting ACP server (pid {pid})\n"
        "W1214 20:15:11.200000 1 code_assist_client.go:250] Failed to make code assist backend request "
        "POST https://daily-cloudcode-pa.googleapis.com/v1internal:writeTrajectoryAcls?alt=json: "
        '"429 Too Many Requests"\n'
        '{\n  "error": {\n    "code": 429,\n    "status": "RESOURCE_EXHAUSTED"\n  }\n}\n'
        "I1214 20:15:14.300000 1 http_helpers.go:709] URL: "
        "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse ResponseID: ok-1\n"
    )
    log_path.write_text(header, encoding="utf-8")
    assert gemini_client._agy_run_log(launch_ts, pid) == log_path
    assert gemini_client._scan_agy_log_for_error(launch_ts, pid) is None

    # Recovered executor error before a successful ResponseID is cleared.
    recovered_exec = (
        header
        + "W1214 20:16:00.000000 1 errorreport.go:80] agent executor error: generating and executing: transient\n"
        + "I1214 20:16:02.000000 1 http_helpers.go:709] URL: "
        + "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse ResponseID: ok-2\n"
    )
    log_path.write_text(recovered_exec, encoding="utf-8")
    assert gemini_client._scan_agy_log_for_error(launch_ts, pid) is None

    # Unrecovered trailing executor error surfaces clearly, and rejects a mismatched PID.
    fatal_exec = (
        recovered_exec
        + "W1214 20:22:35.863000 1 errorreport.go:80] agent executor error: generating and executing: "
        "resolving message[302] media: mediaresolve: request inline media budget exceeded: "
        "request media exceeds limit 25165824\n"
    )
    log_path.write_text(fatal_exec, encoding="utf-8")
    detected = gemini_client._scan_agy_log_for_error(launch_ts, pid)
    assert detected is not None and "25165824" in detected
    assert gemini_client._scan_agy_log_for_error(launch_ts, pid + 99999) is None


def test_agy_image_attachment_budget_splits_and_prompt_blocks_checked_guards_24mib(
    tmp_path, monkeypatch
):
    """AGY inline image routing spills over-budget images to describe_image paths."""
    from pathlib import Path
    from exo.generation import claude_turn
    from exo.providers import gemini_client

    img1 = tmp_path / "img1.png"
    img2 = tmp_path / "img2.png"
    img3 = tmp_path / "img3.png"
    img1.write_bytes(b"A" * 1500)  # ~2000 b64 bytes
    img2.write_bytes(b"B" * 1500)  # ~2000 b64 bytes -> 4000 total
    img3.write_bytes(b"C" * 1500)  # would exceed 4096

    included, overflow = gemini_client.split_inline_image_budget(
        [img1, img2, img3], max_b64_bytes=4096
    )
    assert [Path(x).name for x in included] == ["img1.png", "img2.png"]
    assert [Path(x).name for x in overflow] == ["img3.png"]

    blocks, missing, over_budget = gemini_client._agy_prompt_blocks_checked(
        "inspect", [img1, img2, img3], max_b64_bytes=4096
    )
    assert len(blocks) == 3  # text + 2 images
    assert missing == []
    assert [Path(x).name for x in over_budget] == ["img3.png"]
    legacy_blocks, legacy_missing = gemini_client._agy_prompt_blocks_and_missing(
        "inspect", [img1]
    )
    assert len(legacy_blocks) == 2 and legacy_missing == []

    project_dir = tmp_path / "ws"
    project_dir.mkdir()
    # 2500-byte budget admits img1 (~2000 b64) and spills img3 (~4000 total > 2500).
    monkeypatch.setattr(gemini_client, "AGY_INLINE_IMAGE_BUDGET_BYTES", 2500)
    routed = claude_turn._copy_and_route_user_attachments(
        [str(img1), str(img3)],
        project_dir,
        image_exts={".png"},
        use_llama=False,
        is_codex=False,
        is_gemini=True,
        native_claude_images=False,
    )
    assert [Path(x).name for x in routed["gemini_image_paths"]] == ["img1.png"]
    assert routed["agy_needs_describe"] is True
    assert "img1.png (in attached_files/)" in routed["file_notes"]
    assert "attached_files/img3.png" in routed["file_notes"]

    forced = claude_turn._copy_and_route_user_attachments(
        [str(img1), str(img3)],
        project_dir,
        image_exts={".png"},
        use_llama=False,
        is_codex=False,
        is_gemini=True,
        native_claude_images=False,
        force_gemini_describe=True,
    )
    assert forced["gemini_image_paths"] == []
    assert forced["agy_needs_describe"] is True
    assert forced["file_notes"] == ["attached_files/img1.png", "attached_files/img3.png"]


@pytest.mark.asyncio
async def test_gemini_media_budget_executor_error_recovers_once_and_falls_back_to_describe(
    monkeypatch, tmp_database, tmp_path
):
    """AGY mediaresolve errors trigger bounded fresh rebuild and image-describe fallback."""
    import asyncio
    from pathlib import Path
    from unittest.mock import AsyncMock
    import server
    from exo.core import database as db
    from exo.context import context_runtime, provider_contract
    from exo.context.continuity_engine import SummaryResult
    from exo.context.replay_budget import PayloadBudget

    class _FakeProc:
        pid = 0
        returncode = 0

        async def wait(self):
            return 0

    class _MockSummarizer:
        identity = "synthetic-local"

        def __init__(self, status=None):
            pass

        async def summarize(self, text, max_tokens):
            return SummaryResult("KEEP_FACT preserved across clean rebuild.", self.identity)

    monkeypatch.setattr(server, "_ws_send", AsyncMock())
    monkeypatch.setattr(server, "_ws_broadcast_all", AsyncMock())
    monkeypatch.setattr(server, "_run_compact_handoff", AsyncMock())
    monkeypatch.setattr(
        context_runtime,
        "assess_payload",
        AsyncMock(return_value=PayloadBudget(20000, "synthetic", 0, 0, 1000, 0, 1000, 1000)),
    )
    monkeypatch.setattr(context_runtime, "ConfiguredLocalSummarizer", _MockSummarizer)

    model_id = "gemini:gemini-4-hydrogen-medium"
    err_text = (
        "agent executor error: generating and executing: resolving message[302] media: "
        "mediaresolve: request inline media budget exceeded: request media exceeds limit 25165824"
    )

    # Part 1: Resumed poisoned session recovers once into fresh session and completes.
    conv1 = await db.create_conversation("AGY media budget rebuild", mode="gemini", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv1["id"], cc_model=model_id, parallel_agents_enabled=1)
    u1 = await db.add_message(conv1["id"], "user", "KEEP_FACT initial context " + "detail " * 8000)
    a1 = await db.add_message(conv1["id"], "assistant", "Earlier completed step", parent_id=u1["id"], cc_session_id="poisoned-agy-sid")
    await db.update_message_content(a1["id"], cc_session_mode="gemini", cc_model_used=model_id, turn_lifecycle_state="completed")
    u2 = await db.add_message(conv1["id"], "user", "Next turn", parent_id=a1["id"])

    calls1 = []

    async def launch_recover(prompt, *args, **kwargs):
        calls1.append({"prompt": prompt, "resume_session_id": kwargs.get("resume_session_id"), "image_paths": kwargs.get("image_paths")})

        async def events():
            if len(calls1) == 1:
                yield {"type": "session_info", "session_id": "poisoned-agy-sid", "model": model_id, "model_confirmed": True}
                yield {"type": "result", "session_id": "poisoned-agy-sid", "is_error": True, "terminal_confirmed": False, "error": err_text, "result_text": ""}
            else:
                yield {"type": "session_info", "session_id": "clean-agy-sid", "model": model_id, "model_confirmed": True}
                yield {"type": "text_delta", "text": "Recovered cleanly."}
                yield {"type": "result", "session_id": "clean-agy-sid", "is_error": False, "terminal_confirmed": True, "result_text": "Recovered cleanly."}

        return _FakeProc(), events()

    monkeypatch.setattr(server.gemini_client, "run_gemini", launch_recover)
    await asyncio.create_task(server._handle_claude_generation(
        None, conv1["id"], await db.get_conversation(conv1["id"]),
        {"action": "generate", "parent_id": u2["id"], "cc_model": model_id},
    ))
    leaf1 = await db.get_active_leaf(conv1["id"])
    assert len(calls1) == 2
    assert calls1[0]["resume_session_id"] == "poisoned-agy-sid"
    assert calls1[1]["resume_session_id"] is None
    assert "KEEP_FACT" in calls1[1]["prompt"]
    assert leaf1["cc_session_id"] == "clean-agy-sid"
    assert leaf1["content"] == "Recovered cleanly."
    assert leaf1["turn_lifecycle_state"] in (None, "completed")

    # Part 2: Fresh turn with native image hitting media budget retries with describe_image fallback.
    img = tmp_path / "shot.png"
    img.write_bytes(b"PNGDATA" * 64)
    conv2 = await db.create_conversation("AGY image describe fallback", mode="gemini", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv2["id"], cc_model=model_id, parallel_agents_enabled=1)
    u_img = await db.add_message(conv2["id"], "user", "Check screenshot", image_path=str(img))

    calls2 = []

    async def launch_img(prompt, *args, **kwargs):
        calls2.append({"prompt": prompt, "resume_session_id": kwargs.get("resume_session_id"), "image_paths": kwargs.get("image_paths")})

        async def events():
            if len(calls2) == 1:
                yield {"type": "session_info", "session_id": "img-bad-sid", "model": model_id, "model_confirmed": True}
                yield {"type": "result", "session_id": "img-bad-sid", "is_error": True, "terminal_confirmed": False, "error": err_text, "result_text": ""}
            else:
                yield {"type": "session_info", "session_id": "img-ok-sid", "model": model_id, "model_confirmed": True}
                yield {"type": "text_delta", "text": "Described image cleanly."}
                yield {"type": "result", "session_id": "img-ok-sid", "is_error": False, "terminal_confirmed": True, "result_text": "Described image cleanly."}

        return _FakeProc(), events()

    monkeypatch.setattr(server.gemini_client, "run_gemini", launch_img)
    await asyncio.create_task(server._handle_claude_generation(
        None, conv2["id"], await db.get_conversation(conv2["id"]),
        {"action": "generate", "parent_id": u_img["id"], "cc_model": model_id},
    ))
    leaf2 = await db.get_active_leaf(conv2["id"])
    assert len(calls2) == 2
    assert calls2[0]["image_paths"] and Path(calls2[0]["image_paths"][0]).name == "shot.png"
    assert not calls2[1]["image_paths"]
    assert "attached_files/shot.png" in calls2[1]["prompt"]
    assert "describe_image" in calls2[1]["prompt"]
    assert leaf2["cc_session_id"] == "img-ok-sid"

    # Part 3: Bounded recovery stops after 1 failed rebuild and leaves failed turn non-resumable.
    conv3 = await db.create_conversation("AGY bounded fail", mode="gemini", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv3["id"], cc_model=model_id, parallel_agents_enabled=1)
    u3 = await db.add_message(conv3["id"], "user", "Still oversized")
    calls3 = []

    async def launch_always_fail(prompt, *args, **kwargs):
        calls3.append(kwargs.get("resume_session_id"))

        async def events():
            yield {"type": "session_info", "session_id": "bad-again-sid", "model": model_id, "model_confirmed": True}
            yield {"type": "result", "session_id": "bad-again-sid", "is_error": True, "terminal_confirmed": False, "error": err_text, "result_text": ""}

        return _FakeProc(), events()

    monkeypatch.setattr(server.gemini_client, "run_gemini", launch_always_fail)
    await asyncio.create_task(server._handle_claude_generation(
        None, conv3["id"], await db.get_conversation(conv3["id"]),
        {"action": "generate", "parent_id": u3["id"], "cc_model": model_id},
    ))
    leaf3 = await db.get_active_leaf(conv3["id"])
    assert len(calls3) == 2
    branch3 = await db.get_branch_to_root(leaf3["id"])
    decision = provider_contract.select_resume_session(
        branch3, "gemini", target_model=model_id,
    )
    assert decision.session_id is None
    assert decision.reason in {"assistant_failed", "no_assistant_session", "assistant_incomplete"}
