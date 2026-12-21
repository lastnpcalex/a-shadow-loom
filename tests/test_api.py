"""Tests for REST API endpoints."""

from tests.frontend_source import read_frontend_source

import json
from pathlib import Path

import pytest

from exo.core import database as db


@pytest.mark.parametrize("resource,content_field", [
    ("characters", "personality"), ("personas", "content"), ("lore", "content"),
])
async def test_resource_crud_persists_markdown_in_existing_locations(
    client, monkeypatch, tmp_path, resource, content_field,
):
    from exo.core.config import config

    monkeypatch.chdir(tmp_path)
    characters = tmp_path / "configured-characters"
    monkeypatch.setattr(config, "characters_dir", str(characters))
    directory = characters if resource == "characters" else tmp_path / resource
    url = f"/api/{resource}"
    assert (await client.get(url)).json() == []
    assert (await client.post(url, json={"name": "  "})).status_code == 400
    assert (await client.put(url + "/missing", json={})).status_code == 400
    assert (await client.delete(url + "/missing")).status_code == 404

    created = await client.post(url, json={"name": "Route Fixture", content_field: "Original text"})
    assert created.status_code == 200
    item = created.json()
    assert item[content_field] == "Original text"
    saved = directory / f"{item['id']}.md"
    assert "Original text" in saved.read_text(encoding="utf-8")
    # URL identity wins over a contradictory id in the request body.
    updated = await client.put(url + f"/{item['id']}", json={
        "id": "wrong-id", "name": "Updated Fixture", content_field: "Revised text",
    })
    assert updated.status_code == 200
    assert updated.json()["id"] == item["id"]
    assert "Revised text" in saved.read_text(encoding="utf-8")
    assert not (directory / "wrong-id.md").exists()
    listed = (await client.get(url)).json()
    assert [(row["id"], row[content_field]) for row in listed] == [(item["id"], "Revised text")]
    assert (await client.delete(url + f"/{item['id']}")).json() == {"ok": True}
    assert not saved.exists()
    assert (await client.get(url)).json() == []


async def test_character_duplicate_copies_persisted_state_independently(client, monkeypatch, tmp_path):
    from exo.core.config import config

    monkeypatch.setattr(config, "characters_dir", str(tmp_path / "characters"))
    created = await client.post("/api/characters", json={"name": "State Fixture", "personality": "Curious"})
    assert created.status_code == 200
    original = created.json()
    url = f"/api/characters/{original['id']}"
    assert (await client.post("/api/characters/missing/duplicate")).status_code == 404
    state = await client.post(url + "/state", json={
        "schema_id": "lore", "label": "Memory", "data": {"content": "Remember this"}, "is_readonly": True,
    })
    assert state.status_code == 200
    card = state.json()
    updated = await client.put(f"/api/character-state/{card['id']}", json={"data": {"detail": "Added"}})
    assert updated.status_code == 200
    expected = {"content": "Remember this", "detail": "Added"}
    assert json.loads(updated.json()["data"]) == expected
    duplicate = await client.post(url + "/duplicate")
    assert duplicate.status_code == 200
    copy = duplicate.json()
    assert copy["id"] != original["id"]
    assert copy["personality"] == original["personality"]
    assert Path(copy["filepath"]).is_file()
    copied_cards = (await client.get(f"/api/characters/{copy['id']}/state")).json()
    assert len(copied_cards) == 1
    copied_card = copied_cards[0]
    assert copied_card["id"] != card["id"]
    assert copied_card["character_id"] == copy["id"]
    assert copied_card["is_readonly"] == 1
    assert json.loads(copied_card["data"]) == expected
    assert (await client.delete(f"/api/character-state/{card['id']}")).json() == {"ok": True}
    assert (await client.get(url + "/state")).json() == []
    assert (await db.get_character_state_cards(copy["id"]))[0]["id"] == copied_card["id"]


async def test_character_routes_follow_live_directory_setting(client, monkeypatch, tmp_path):
    from exo.core.config import config

    first, second = tmp_path / "first", tmp_path / "second"
    monkeypatch.setattr(config, "characters_dir", str(first))
    assert (await client.post("/api/characters", json={"name": "First"})).status_code == 200
    monkeypatch.setattr(config, "characters_dir", str(second))
    assert (await client.get("/api/characters")).json() == []
    assert (await client.post("/api/characters", json={"name": "Second"})).status_code == 200
    assert (first / "first.md").is_file() and (second / "second.md").is_file()


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/characters"), ("POST", "/api/characters"),
    ("PUT", "/api/characters/seed"), ("DELETE", "/api/characters/seed"),
    ("GET", "/api/characters/seed/state"), ("POST", "/api/characters/seed/state"),
    ("PUT", "/api/character-state/{card_id}"), ("DELETE", "/api/character-state/{card_id}"),
    ("POST", "/api/characters/seed/duplicate"),
    ("GET", "/api/personas"), ("POST", "/api/personas"),
    ("PUT", "/api/personas/seed"), ("DELETE", "/api/personas/seed"),
    ("GET", "/api/lore"), ("POST", "/api/lore"),
    ("PUT", "/api/lore/seed"), ("DELETE", "/api/lore/seed"),
])
async def test_resource_routes_remain_behind_main_auth(monkeypatch, tmp_path, method, path):
    import httpx
    import server
    from exo.core.config import config
    from exo.web import loom_auth
    from exo.workspace import character_loader

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "characters_dir", str(tmp_path / "characters"))
    character_loader.save_character(config.characters_dir, {"name": "Seed", "personality": "Original"})
    character_loader.save_persona("personas", {"name": "Seed", "content": "Original"})
    character_loader.save_lore("lore", {"name": "Seed", "content": "Original"})
    card = await db.create_character_state_card("seed", "lore", "Memory", {"content": "Original"})
    before_files = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.glob("*/*.md")}
    before_cards = await db.get_character_state_cards("seed")
    monkeypatch.setattr(loom_auth, "PAIRING_ENABLED", True)
    monkeypatch.setenv("LOOM_AUTH", "on")
    monkeypatch.setenv("LOOM_NETWORK_GATE", "on")
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "auth"))
    # Real Main middleware must refuse every moved route before files or cards change.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app, client=("100.101.102.103", 1234)),
        base_url="https://main",
    ) as remote:
        response = await remote.request(method, path.format(card_id=card["id"]), json={
            "name": "Must not save", "content": "Changed", "personality": "Changed",
            "schema_id": "lore", "label": "New memory", "data": {"content": "Changed"},
        })
        assert response.status_code == 401
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.glob("*/*.md")} == before_files
    assert await db.get_character_state_cards("seed") == before_cards


def _mock_weave_writer(monkeypatch, writer):
    """Replace the RP transport, retaining real prompt assembly and persistence."""
    from exo.roleplay import weave_runtime
    async def events(run):
        async for event in writer(run.messages, model=run.raw_model, max_tokens=run.settings["max_tokens"]):
            yield event
    monkeypatch.setattr(weave_runtime.WeaveRun, "events", events)


class _FakeAnthropicResponse:
    def __init__(self, status_code, data=None, text=""):
        self.status_code = status_code
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


class _FakeAnthropicClient:
    response = _FakeAnthropicResponse(200)
    last_request = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def get(self, url, params=None, headers=None):
        type(self).last_request = {
            "url": url,
            "params": params,
            "headers": headers,
        }
        return type(self).response


async def test_health_endpoint(client, mock_llama):
    """GET /api/health returns status info."""
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "models" in data


async def test_extension_host_portal_removed_but_agent_api_discoverable(client):
    """Owner-specific portals must not install a parallel executor in Main."""
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/conversations/{conv_id}/agent-runs" in paths
    assert "/api/agent-runs/{run_id}/cancel" in paths
    assert not any(path.startswith(("/extensions/", "/api/extensions/", "/api/extension-tasks"))
                   for path in paths)
    assert (await client.get("/docs")).status_code == 200
    for path in ("/extensions/fixture/setup", "/api/extension-tasks/capabilities",
                 "/static/extensions/setup.html", "/static/extensions/setup.js"):
        assert (await client.get(path)).status_code == 404


async def test_ui_entrypoint_and_executable_assets_are_revalidated(client):
    index_resp = await client.get("/")
    chat_resp = await client.get("/static/chat.js")

    assert index_resp.status_code == 200
    assert chat_resp.status_code == 200
    assert "no-cache" in index_resp.headers.get("cache-control", "")
    assert "no-cache" in chat_resp.headers.get("cache-control", "")


async def test_agent_run_api_preserves_parent_branch_and_requires_explicit_resume(
    client, tmp_path
):
    import server

    class FakeSupervisor:
        def wake(self):
            return None

        async def spawn(self, conversation_id, task, **kwargs):
            return await db.create_agent_run(
                "api-child-run",
                conversation_id,
                task,
                parent_run_id=kwargs.get("parent_run_id"),
                parent_message_id=kwargs.get("parent_message_id"),
                requested_harness=kwargs.get("harness"),
                requested_model=kwargs.get("model"),
                model_profile=kwargs.get("profile"),
                project_dir=kwargs.get("project_dir"),
                path_scope=kwargs.get("path_scope"),
                client_instance_id=kwargs.get("client_instance_id"),
            )

        async def resume(self, run_id):
            return await db.request_agent_resume(run_id)

    conv = await db.create_conversation(
        "Agent API", mode="codex", project_dir=str(tmp_path)
    )
    user = await db.add_message(conv["id"], "user", "parent prompt")
    draft = await db.add_message(
        conv["id"], "assistant", "parent working", parent_id=user["id"],
        loom_thread_id=user.get("loom_thread_id"),
    )
    generation_key = (conv["id"], user["id"], 77)
    server._generation_snapshots[generation_key] = {
        "parent_id": user["id"],
        "draft_msg_id": draft["id"],
    }
    original_supervisor = server._agent_supervisor
    server._agent_supervisor = FakeSupervisor()
    try:
        created = await client.post(
            f"/api/conversations/{conv['id']}/agent-runs",
            json={
                "task": "inspect child",
                "parent_run_id": "gen:77",
                "project_dir": str(tmp_path),
            },
        )
        assert created.status_code == 200
        run = created.json()
        assert run["parent_run_id"] == "gen:77"
        assert run["parent_message_id"] == draft["id"]
        assert run["loom_thread_id"] == draft["loom_thread_id"]

        await db.update_agent_run(run["run_id"], status="paused")
        resumed = await client.post(f"/api/agent-runs/{run['run_id']}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "queued"

        not_paused = await client.post(f"/api/agent-runs/{run['run_id']}/resume")
        assert not_paused.status_code == 409
    finally:
        server._agent_supervisor = original_supervisor
        server._generation_snapshots.pop(generation_key, None)


async def test_local_models_endpoint(client, mock_llama):
    """GET /api/local/models returns the backend-aware model cache.

    (Replaced /api/local/models when model listing became cache-based.)"""
    resp = await client.get("/api/local/models")
    assert resp.status_code == 200
    data = resp.json()
    assert "models" in data


async def test_create_weave_conversation(client, mock_llama):
    """POST /api/conversations with weave mode."""
    resp = await client.post("/api/conversations", json={
        "title": "Weave Test",
        "mode": "weave",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["title"] == "Weave Test"
    assert data["mode"] == "weave"


async def test_branch_pin_api_is_scoped_to_one_conversation(client):
    conv = await db.create_conversation("Branch Pin API")
    other = await db.create_conversation("Other Branch Pin API")
    message = await db.add_message(conv["id"], "user", "Start here")

    created = await client.post(
        f"/api/conversations/{conv['id']}/branch-pins",
        json={"message_id": message["id"], "label": "  Lab updates  "},
    )
    assert created.status_code == 200
    pin = created.json()
    assert pin["label"] == "Lab updates"

    listed = await client.get(f"/api/conversations/{conv['id']}/branch-pins")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [pin["id"]]
    assert (await client.get(f"/api/conversations/{other['id']}/branch-pins")).json() == []

    wrong_conversation = await client.post(
        f"/api/conversations/{other['id']}/branch-pins",
        json={"message_id": message["id"], "label": "Wrong Loom"},
    )
    assert wrong_conversation.status_code == 404

    empty_label = await client.put(
        f"/api/branch-pins/{pin['id']}", json={"label": "   "}
    )
    assert empty_label.status_code == 400

    updated = await client.put(
        f"/api/branch-pins/{pin['id']}", json={"label": "Playwright lab portal"}
    )
    assert updated.status_code == 200
    assert updated.json()["label"] == "Playwright lab portal"

    deleted = await client.delete(f"/api/branch-pins/{pin['id']}")
    assert deleted.status_code == 200
    assert (await client.delete(f"/api/branch-pins/{pin['id']}")).status_code == 404


async def test_create_system_only_weave_conversation(client, mock_llama):
    """POST /api/conversations can create a minimal system-message-only Weave space."""
    resp = await client.post("/api/conversations", json={
        "title": "Minimal Weave Test",
        "mode": "weave",
        "character_id": "should-be-ignored",
        "persona_id": "also-ignored",
        "lore_ids": ["ignored"],
        "first_turn": "character",
        "system_only": True,
        "system_prompt": "Use only branch history and this instruction.",
        "local_model": "diffusiongemma-26b-a4b-it-nvfp4",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "weave"
    assert data["character_id"] is None
    assert data["persona_id"] is None
    assert data["lore_ids"] == "[]"
    assert data["system_only"] == 1
    assert data["minimal_ooda_enabled"] == 1
    assert data["system_prompt"] == "Use only branch history and this instruction."
    assert data["ooda_enabled"] == 0
    assert data["local_model"] == "diffusiongemma-26b-a4b-it-nvfp4"


@pytest.mark.parametrize("enabled", [False, True])
async def test_minimal_weave_ooda_preference_survives_creation(client, enabled):
    response = await client.post("/api/conversations", json={
        "title": "Minimal preference", "mode": "weave", "system_only": True,
        "system_prompt": "Use only this instruction.", "minimal_ooda_enabled": enabled,
    })
    assert response.status_code == 200
    conv = response.json()
    assert conv["minimal_ooda_enabled"] == int(enabled)
    assert (await client.get(f"/api/conversations/{conv['id']}")).json()["minimal_ooda_enabled"] == int(enabled)


async def test_minimal_weave_ooda_settings_control_next_prompt(client, monkeypatch):
    import server

    created = await client.post("/api/conversations", json={
        "title": "Minimal settings", "mode": "weave", "system_only": True,
        "system_prompt": "ONLY THIS", "local_model": "fixture.gguf",
    })
    assert created.status_code == 200
    conv_id = created.json()["id"]
    user = await db.add_message(conv_id, "user", "Continue.")
    prompts = []

    async def writer(messages, **kwargs):
        prompts.append(messages[0]["content"])
        yield "A response."

    _mock_weave_writer(monkeypatch, writer)
    for enabled in (False, True, False):
        saved = await client.put(f"/api/conversations/{conv_id}", json={"minimal_ooda_enabled": enabled})
        assert saved.status_code == 200
        assert saved.json()["minimal_ooda_enabled"] == int(enabled)
        conv = (await client.get(f"/api/conversations/{conv_id}")).json()
        assert conv["minimal_ooda_enabled"] == int(enabled)
        await server._handle_weave_generation(None, conv_id, conv, {
            "action": "generate", "parent_id": user["id"],
        })
        assert len(prompts) > 0
        if enabled:
            assert "OODA" in prompts[-1]
            assert "roleplay" not in prompts[-1]
            assert "100-180" not in prompts[-1]
            assert "human-controlled" not in prompts[-1]
        else:
            assert prompts[-1] == "ONLY THIS"


def test_minimal_weave_helpers_do_not_reintroduce_defaults():
    import server

    assert server._truthy_setting("1") is True
    assert server._truthy_setting("true") is True
    assert server._truthy_setting("0") is False
    assert server._truthy_setting("false") is False
    minimal_prompt = server._minimal_weave_system_prompt({"system_prompt": ""})
    assert "OODA" in minimal_prompt
    assert "<ooda>" not in minimal_prompt
    assert "read_state" not in minimal_prompt
    plain_prompt = server._minimal_weave_system_prompt({
        "system_prompt": "ONLY THIS",
        "minimal_ooda_enabled": 0,
    })
    assert plain_prompt == "ONLY THIS"


@pytest.mark.parametrize("ooda", [False, True])
async def test_minimal_generation_sends_system_contract_and_effective_thinking(client, monkeypatch, ooda):
    import httpx
    import server
    from exo.providers import llama_client
    from tests.test_weave_runtime import transport, stream_event

    instruction = "You are a factual tutor. Reply as JSON, with no fictional framing."
    created = await client.post("/api/conversations", json={
        "title": "Plain contract", "mode": "weave", "system_only": True,
        "minimal_ooda_enabled": ooda, "system_prompt": instruction, "local_model": "fixture.gguf",
    })
    assert created.status_code == 200
    conv = created.json()
    user = await db.add_message(conv["id"], "user", "Explain evaporation.")
    calls = []
    async with httpx.AsyncClient(transport=transport(
        lambda p: stream_event({"content": '{"answer":"synthetic"}'}, "stop"), calls,
    )) as upstream:
        monkeypatch.setattr(llama_client, "_client", lambda: upstream)
        await server._handle_weave_generation(None, conv["id"], conv, {
            "action": "generate", "parent_id": user["id"],
        })
    payloads = [p for path, p in calls if path.endswith("completions")]
    assert len(payloads) == 1
    payload = payloads[0]
    prompt = payload["messages"][0]["content"]
    assert prompt.startswith(instruction)
    assert ("OODA" in prompt) is ooda
    if not ooda:
        assert prompt == instruction
    assert "100-180" not in prompt and "human-controlled" not in prompt
    assert payload["messages"][1:] == [{"role": "user", "content": "Explain evaporation."}]
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    children = await db.get_children(user["id"])
    saved = next(m for m in children if m["role"] == "assistant")
    assert saved["content"] == '{"answer":"synthetic"}'
    assert json.loads(saved["generation_metadata"])["effective_settings"]["thinking"] == "off"


async def test_cc_models_hide_deprecated_umans_by_default(client, monkeypatch):
    import server

    monkeypatch.setattr(server.config, "enable_umans_models", False)
    resp = await client.get("/api/cc-models")
    assert resp.status_code == 200
    groups = resp.json()
    assert all("umans" not in group["group"].lower() for group in groups)


@pytest.mark.usefixtures('shipped_model_registry')
async def test_cc_models_includes_new_openrouter_models(client):
    import server

    resp = await client.get("/api/cc-models")
    assert resp.status_code == 200
    groups = {g["group"]: g["models"] for g in resp.json()}
    openrouter = {m["value"] for m in groups.get("OpenRouter", [])}
    assert "openrouter:z-ai/glm-5.3-flash" in openrouter
    assert "openrouter:openai/gpt-5.6-luna" in openrouter
    assert "openrouter:deepseek/deepseek-v4-flash-0731" in openrouter


def test_codex_model_cache_surfaces_only_visible_supported_models(tmp_path, monkeypatch):
    import server

    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "models_cache.json").write_text(
        json.dumps({
            "models": [
                {"slug": "gpt-6-astra", "display_name": "GPT-6-Astra", "visibility": "list", "supported_in_api": True},
                {"slug": "gpt-reserve", "display_name": "GPT-Reserve", "visibility": "hide", "supported_in_api": True},
                {"slug": "gpt-old", "display_name": "GPT-Old", "visibility": "list", "supported_in_api": False},
            ]
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    assert server.model_discovery.load_local_codex_models() == [
        {"value": "codex-gpt-6-astra", "label": "Codex (GPT-6-Astra)"}
    ]


def test_cc_model_picker_revalidates_registry_across_host_reloads():
    """A long-lived tab must not retain a pre-reload provider registry forever."""
    source = read_frontend_source(Path('static/app.js'))
    start = source.index("async function populateCCModelDropdowns")
    end = source.index("function setupEventListeners", start)
    picker = source[start:end]

    assert "picker = await API.get('/api/model-picker')" in picker
    assert "_ccModelsCache = picker.catalog" in picker
    assert "populateSeq !== _ccDropdownPopulateSeq" in picker
    assert "if (!_ccModelsCache) {" not in picker


async def test_create_umans_conversation_blocked_when_disabled(client, monkeypatch):
    import server

    monkeypatch.setattr(server.config, "enable_umans_models", False)
    resp = await client.post("/api/conversations", json={
        "title": "Deprecated Umans",
        "mode": "claude",
        "cc_model": "umans-coder",
    })
    assert resp.status_code == 400
    assert "deprecated" in resp.json()["detail"].lower()


async def test_config_get_reloads_disk_before_returning(client, tmp_path, monkeypatch):
    import server

    exe = tmp_path / "llama-server.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(server.config, "llama_server_exe", "llama-server")
    monkeypatch.setattr(server.config, "save", lambda: None)

    def fake_load():
        server.config.llama_server_exe = str(exe)

    monkeypatch.setattr(server.config, "load", fake_load)

    resp = await client.get("/api/config")

    assert resp.status_code == 200
    assert resp.json()["llama_server_exe"] == str(exe)


async def test_config_update_preserves_valid_llama_path_from_stale_ui(client, tmp_path, monkeypatch):
    import server

    exe = tmp_path / "llama-server.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(server.config, "llama_server_exe", str(exe))
    monkeypatch.setattr(server.config, "llama_models_dir", str(tmp_path / "models"))
    monkeypatch.setattr(server.config, "load", lambda: None)
    monkeypatch.setattr(server.config, "save", lambda: None)

    resp = await client.put("/api/config", json={"llama_server_exe": "llama-server"})

    assert resp.status_code == 200
    assert resp.json()["llama_server_exe"] == str(exe)


async def test_openrouter_secret_endpoint_writes_dotenv_without_echoing_key(client, tmp_path, monkeypatch):
    import server

    env_path = tmp_path / ".env"
    env_path.write_text("OTHER_SETTING=kept\nOPENROUTER_API_KEY=old-value\n", encoding="utf-8")
    monkeypatch.setattr(server.openrouter_client, "_dotenv_path", lambda: env_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MEDIA_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MANAGEMENT_KEY", raising=False)

    api_key = "sk-or-v1-test-inference-abcdef1234"
    media_api_key = "sk-or-v1-test-media-5566778899"
    management_key = "sk-or-v1-test-management-fedcba9876"
    resp = await client.post("/api/openrouter/secrets", json={
        "api_key": api_key,
        "media_api_key": media_api_key,
        "management_key": management_key,
    })

    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert api_key not in str(data)
    assert media_api_key not in str(data)
    assert management_key not in str(data)
    assert data["status"]["api_key"]["preview"] == "sk-or-v...1234"
    assert data["status"]["api_key"]["source"] == ".env"
    assert data["status"]["media_api_key"]["preview"] == "sk-or-v...8899"
    assert data["status"]["media_api_key"]["source"] == ".env"

    saved = env_path.read_text(encoding="utf-8")
    assert "OTHER_SETTING=kept" in saved
    assert f"OPENROUTER_API_KEY={api_key}" in saved
    assert f"OPENROUTER_MEDIA_API_KEY={media_api_key}" in saved
    assert f"OPENROUTER_MANAGEMENT_KEY={management_key}" in saved
    assert saved.count("OPENROUTER_API_KEY=") == 1
    assert saved.count("OPENROUTER_MEDIA_API_KEY=") == 1


async def test_openrouter_secret_endpoint_preserves_omitted_keys(client, tmp_path, monkeypatch):
    import server

    env_path = tmp_path / ".env"
    env_path.write_text(
        "OPENROUTER_API_KEY=old-inference\nOPENROUTER_MEDIA_API_KEY=old-media\nOPENROUTER_MANAGEMENT_KEY=old-management\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server.openrouter_client, "_dotenv_path", lambda: env_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MEDIA_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MANAGEMENT_KEY", raising=False)

    resp = await client.post("/api/openrouter/secrets", json={
        "management_key": "new-management",
    })

    assert resp.status_code == 200
    saved = env_path.read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY=old-inference" in saved
    assert "OPENROUTER_MEDIA_API_KEY=old-media" in saved
    assert "OPENROUTER_MANAGEMENT_KEY=new-management" in saved


async def test_openrouter_secret_endpoint_clears_explicit_empty_key(client, tmp_path, monkeypatch):
    import server

    env_path = tmp_path / ".env"
    env_path.write_text(
        "OPENROUTER_API_KEY=old-inference\nOPENROUTER_MEDIA_API_KEY=old-media\nOPENROUTER_MANAGEMENT_KEY=old-management\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server.openrouter_client, "_dotenv_path", lambda: env_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MEDIA_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MANAGEMENT_KEY", raising=False)

    resp = await client.post("/api/openrouter/secrets", json={
        "api_key": "",
        "media_api_key": "",
    })

    assert resp.status_code == 200
    saved = env_path.read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY=" not in saved
    assert "OPENROUTER_MEDIA_API_KEY=" not in saved
    assert "OPENROUTER_MANAGEMENT_KEY=old-management" in saved


async def test_system_only_weave_generation_uses_only_system_prompt(monkeypatch):
    """Minimal Weave sends the stored system prompt plus prompt-only OODA."""
    import server

    conv = await db.create_conversation(
        "Dirty Minimal Weave",
        character_id="leaky-character",
        mode="weave",
    )
    await db.update_conversation_fields(
        conv["id"],
        persona_id="leaky-persona",
        lore_ids=json.dumps(["leaky-lore"]),
        custom_scene="LEAKY SCENE",
        system_only=1,
        minimal_ooda_enabled=1,
        system_prompt="ONLY THIS SYSTEM MESSAGE",
        ooda_enabled=1,
        local_model="Qwen3.6-27B-NVFP4.gguf",
    )
    user_msg = await db.add_message(conv["id"], "user", "Start here.")
    conv = await db.get_conversation(conv["id"])

    loader_calls = []

    def record_loader(name):
        def _loader(*args, **kwargs):
            loader_calls.append(name)
            return {
                "name": name,
                "personality": f"LEAKY {name} PERSONALITY",
                "scenario": f"LEAKY {name} SCENARIO",
                "content": f"LEAKY {name} CONTENT",
                "example_messages": [
                    {"role": "assistant", "content": f"LEAKY {name} EXAMPLE"},
                ],
            }
        return _loader

    captured = {}

    async def fake_stream_chat(messages, model=None, **kwargs):
        captured["messages"] = messages
        captured["model"] = model
        captured["max_tokens"] = kwargs.get("max_tokens")
        yield "ok"

    async def fake_update_rolling_summary(conv_id):
        return None

    monkeypatch.setattr(server, "load_character", record_loader("character"))
    monkeypatch.setattr(server, "load_persona", record_loader("persona"))
    monkeypatch.setattr(server, "load_lore_entry", record_loader("lore"))
    monkeypatch.setattr(server, "stream_chat", fake_stream_chat)
    _mock_weave_writer(monkeypatch, fake_stream_chat)
    monkeypatch.setattr('exo.context.context_manager.update_rolling_summary', fake_update_rolling_summary)

    await server._handle_weave_generation(
        None,
        conv["id"],
        conv,
        {"action": "generate", "parent_id": user_msg["id"]},
    )

    assert loader_calls == []
    assert captured["model"] == "Qwen3.6-27B-NVFP4.gguf"
    assert captured["max_tokens"]
    assert captured["messages"][0]["role"] == "system"
    assert captured["messages"][0]["content"].startswith("ONLY THIS SYSTEM MESSAGE\n\n")
    assert "OODA" in captured["messages"][0]["content"]
    assert "<ooda>" not in captured["messages"][0]["content"]
    assert "read_state" not in captured["messages"][0]["content"]
    assert captured["messages"][1:] == [
        {"role": "user", "content": "Start here."},
    ]
    prompt_text = "\n".join(m["content"] for m in captured["messages"])
    assert "collaborative fiction writer" not in prompt_text
    assert "LEAKY" not in prompt_text
    assert "My character" not in prompt_text
    assert "Background" not in prompt_text


async def test_weave_generation_persists_streamed_usage(monkeypatch):
    import server

    conv = await db.create_conversation(
        "Weave Usage",
        mode="weave",
    )
    await db.update_conversation_fields(
        conv["id"],
        system_only=1,
        system_prompt="ONLY THIS SYSTEM MESSAGE",
        local_model="diffusion-gemma-test",
    )
    user_msg = await db.add_message(conv["id"], "user", "Start here.")
    conv = await db.get_conversation(conv["id"])

    async def fake_stream_chat(messages, model=None, **kwargs):
        yield "ok"
        yield {"type": "usage", "input_tokens": 123, "output_tokens": 45}

    async def fake_update_rolling_summary(conv_id):
        return None

    monkeypatch.setattr(server, "stream_chat", fake_stream_chat)
    _mock_weave_writer(monkeypatch, fake_stream_chat)
    monkeypatch.setattr('exo.context.context_manager.update_rolling_summary', fake_update_rolling_summary)

    await server._handle_weave_generation(
        None,
        conv["id"],
        conv,
        {"action": "generate", "parent_id": user_msg["id"]},
    )

    children = await db.get_children(user_msg["id"])
    assistant = next(m for m in children if m["role"] == "assistant")
    assert assistant["content"] == "ok"
    assert assistant["turn_input_tokens"] == 123
    assert assistant["turn_output_tokens"] == 45


async def test_weave_generation_persists_thinking_blocks(monkeypatch):
    import server

    conv = await db.create_conversation(
        "Weave Thinking",
        mode="weave",
    )
    await db.update_conversation_fields(
        conv["id"],
        system_only=1,
        system_prompt="ONLY THIS SYSTEM MESSAGE",
        local_model="Qwen3.6-27B-NVFP4.gguf",
    )
    user_msg = await db.add_message(conv["id"], "user", "Start here.")
    conv = await db.get_conversation(conv["id"])

    async def fake_stream_chat(messages, model=None, **kwargs):
        yield {"type": "thinking_delta", "text": "hidden "}
        yield {"type": "thinking_delta", "text": "reasoning"}
        yield "visible answer"

    async def fake_update_rolling_summary(conv_id):
        return None

    monkeypatch.setattr(server, "stream_chat", fake_stream_chat)
    _mock_weave_writer(monkeypatch, fake_stream_chat)
    monkeypatch.setattr('exo.context.context_manager.update_rolling_summary', fake_update_rolling_summary)

    await server._handle_weave_generation(
        None,
        conv["id"],
        conv,
        {"action": "generate", "parent_id": user_msg["id"]},
    )

    children = await db.get_children(user_msg["id"])
    assistant = next(m for m in children if m["role"] == "assistant")
    assert assistant["content"] == "visible answer"
    assert json.loads(assistant["content_blocks"]) == [
        {"type": "thinking", "text": "hidden reasoning"},
        {"type": "text", "text": "visible answer"},
    ]


async def test_system_only_weave_generation_can_disable_minimal_ooda(monkeypatch):
    """Minimal Weave can send only the stored system prompt with no private OODA add-in."""
    import server

    conv = await db.create_conversation(
        "Plain Minimal Weave",
        character_id="leaky-character",
        mode="weave",
    )
    await db.update_conversation_fields(
        conv["id"],
        system_only=1,
        minimal_ooda_enabled=0,
        system_prompt="ONLY THIS SYSTEM MESSAGE",
        local_model="Qwen3.6-27B-NVFP4.gguf",
    )
    user_msg = await db.add_message(conv["id"], "user", "Start here.")
    conv = await db.get_conversation(conv["id"])

    captured = {}

    async def fake_stream_chat(messages, model=None, **kwargs):
        captured["messages"] = messages
        captured["model"] = model
        yield "ok"

    async def fake_update_rolling_summary(conv_id):
        return None

    monkeypatch.setattr(server, "stream_chat", fake_stream_chat)
    _mock_weave_writer(monkeypatch, fake_stream_chat)
    monkeypatch.setattr('exo.context.context_manager.update_rolling_summary', fake_update_rolling_summary)

    await server._handle_weave_generation(
        None,
        conv["id"],
        conv,
        {"action": "generate", "parent_id": user_msg["id"]},
    )

    assert captured["messages"][0] == {
        "role": "system",
        "content": "ONLY THIS SYSTEM MESSAGE",
    }
    assert "OODA" not in "\n".join(m["content"] for m in captured["messages"])


async def test_create_local_conversation(client, mock_llama):
    """POST /api/conversations with mode=local and local_model set."""
    resp = await client.post("/api/conversations", json={
        "title": "Local Test",
        "mode": "local",
        "local_model": "qwen3:4b",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "local"
    assert data["local_model"] == "qwen3:4b"


async def test_create_claude_conversation(client, mock_llama):
    """POST /api/conversations with mode=claude."""
    resp = await client.post("/api/conversations", json={
        "title": "Claude Test",
        "mode": "claude",
        "cc_model": "opus",
        "cc_effort": "high",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "claude"
    assert data["cc_model"] == "opus"


async def test_update_conversation_openrouter_model_sets_openrouter_mode(client, mock_llama):
    conv = await db.create_conversation("OpenRouter Mode", mode="claude")

    resp = await client.put(
        f"/api/conversations/{conv['id']}",
        json={"cc_model": "openrouter:deepseek/deepseek-v4-flash-0731"},
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "openrouter"
    assert data["cc_model"] == "openrouter:deepseek/deepseek-v4-flash-0731"


async def test_get_conversation_repairs_stale_openrouter_mode(client, mock_llama):
    conv = await db.create_conversation("Stale OpenRouter Mode", mode="codex")
    await db.update_conversation_fields(
        conv["id"],
        cc_model="openrouter:deepseek/deepseek-v4-flash-0731",
    )
    parent = await db.add_message(conv["id"], "user", "dispatch")

    resp = await client.get(f"/api/conversations/{conv['id']}")

    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "openrouter"

    updated = await db.get_conversation(conv["id"])
    assert updated["mode"] == "openrouter"


async def test_codex_goal_endpoint_requires_codex(client, mock_llama):
    conv = await db.create_conversation("Not Codex", mode="weave")

    resp = await client.post(
        f"/api/conversations/{conv['id']}/codex-goal",
        json={"action": "set", "objective": "Finish the migration"},
    )

    assert resp.status_code == 400
    assert "/goal is only available for Codex" in resp.json()["detail"]


async def test_codex_goal_endpoint_rejects_openrouter(client, mock_llama):
    conv = await db.create_conversation("OpenRouter Goal", mode="openrouter")
    await db.update_conversation_fields(
        conv["id"],
        cc_model="openrouter:deepseek/deepseek-v4-flash-0731",
    )

    resp = await client.post(
        f"/api/conversations/{conv['id']}/codex-goal",
        json={"action": "set", "objective": "This should not start Codex"},
    )

    assert resp.status_code == 400
    assert "/goal is only available for Codex" in resp.json()["detail"]


async def test_codex_goal_endpoint_rejects_stale_openrouter_mode(client, mock_llama):
    conv = await db.create_conversation("Stale OpenRouter Goal", mode="codex")
    await db.update_conversation_fields(
        conv["id"],
        cc_model="openrouter:deepseek/deepseek-v4-flash-0731",
    )

    resp = await client.post(
        f"/api/conversations/{conv['id']}/codex-goal",
        json={"action": "set", "objective": "This should not start Codex"},
    )

    assert resp.status_code == 400
    assert "/goal is only available for Codex" in resp.json()["detail"]


async def test_openrouter_generation_dispatches_to_claude_handler(monkeypatch):
    import server

    conv = await db.create_conversation("OpenRouter Dispatch", mode="openrouter")
    await db.update_conversation_fields(
        conv["id"],
        cc_model="openrouter:deepseek/deepseek-v4-flash-0731",
    )
    parent = await db.add_message(conv["id"], "user", "route this exact message")
    calls = []

    async def fake_claude_generation(websocket, conv_id, loaded_conv, data):
        calls.append(("claude", conv_id, loaded_conv["mode"], loaded_conv["cc_model"]))

    async def fake_weave_generation(*args, **kwargs):
        raise AssertionError("OpenRouter generation must not route through Weave")

    monkeypatch.setattr(server, "_handle_claude_generation", fake_claude_generation)
    monkeypatch.setattr(server, "_handle_weave_generation", fake_weave_generation)

    await server._handle_generation(
        None,
        conv["id"],
        {
            "action": "generate",
            "parent_id": parent["id"],
            "loom_thread_id": parent["loom_thread_id"],
            "cc_model": "openrouter:deepseek/deepseek-v4-flash-0731",
        },
    )

    assert calls == [
        (
            "claude",
            conv["id"],
            "openrouter",
            "openrouter:deepseek/deepseek-v4-flash-0731",
        )
    ]


async def test_codex_goal_endpoint_get_without_session_uses_loom_state(client, mock_llama, monkeypatch):
    import server

    async def fail_manage_goal(*args, **kwargs):
        raise AssertionError("manage_codex_goal should not be called")

    monkeypatch.setattr(server.codex_client, "manage_codex_goal", fail_manage_goal)
    conv = await db.create_conversation("Codex Goal Get", mode="codex", project_dir=".")
    await db.update_conversation_fields(
        conv["id"],
        cc_model="codex-gpt-5.5",
        codex_goal_objective="Keep tests green",
        codex_goal_status="active",
    )

    resp = await client.post(f"/api/conversations/{conv['id']}/codex-goal", json={"action": "get"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "loom"
    assert data["goal"]["objective"] == "Keep tests green"


@pytest.mark.parametrize("operator_mode", [False, True])
async def test_codex_goal_endpoint_sets_goal_and_persists(client, mock_llama, tmp_path, monkeypatch, operator_mode):
    import server

    calls = []

    async def fake_manage_goal(action, cwd, **kwargs):
        calls.append({"action": action, "cwd": cwd, **kwargs})
        return {
            "action": action,
            "thread_id": "thr_goal",
            "goal": {
                "threadId": "thr_goal",
                "objective": kwargs["objective"],
                "status": kwargs["status"],
                "tokenBudget": kwargs["token_budget"],
                "tokensUsed": 5,
                "timeUsedSeconds": 2,
            },
        }

    monkeypatch.setattr(server.codex_client, "manage_codex_goal", fake_manage_goal)
    conv = await db.create_conversation("Codex Goal Set", mode="codex", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], cc_model="codex-gpt-5.5", nrol_operator=int(operator_mode))
    if operator_mode:
        from exo.extensions.managed_extensions import ExtensionRegistry
        from tests.test_operator_parity import _write_extension
        monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "state"))
        ExtensionRegistry().register(_write_extension(
            tmp_path / "profiles", "codex-only", "codex-mcp", ["operator"], providers=["codex"]))

    resp = await client.post(
        f"/api/conversations/{conv['id']}/codex-goal",
        json={
            "action": "set",
            "objective": "Finish the migration",
            "token_budget": 40000,
        },
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["thread_id"] == "thr_goal"
    assert data["goal"]["objective"] == "Finish the migration"
    assert data["goal"]["tokenBudget"] == 40000
    assert calls[0]["action"] == "set"
    assert calls[0]["resume_session_id"] is None
    assert calls[0]["nrol_operator"] is operator_mode

    updated = await db.get_conversation(conv["id"])
    assert updated["claude_session_id"] == "thr_goal"
    assert updated["codex_goal_objective"] == "Finish the migration"
    assert updated["codex_goal_status"] == "active"
    assert updated["codex_goal_token_budget"] == 40000
    assert updated["codex_goal_tokens_used"] == 5


async def test_create_nrol_operator_conversation(client, mock_llama, monkeypatch, tmp_path):
    """POST /api/conversations with nrol_operator launches a locked CC profile.

    Mode is forced to claude, the flag persists, and project_dir defaults to
    the neutral operator workspace (never the Loom or engine repo)."""
    from exo.extensions.managed_extensions import ExtensionRegistry
    from tests.test_operator_parity import _write_extension
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'state'))
    ExtensionRegistry().register(_write_extension(
        tmp_path / 'extensions', 'fixture', 'fixture-mcp', ['operator'], providers=['claude']))
    resp = await client.post("/api/conversations", json={
        "title": "NROL Operator Test",
        "mode": "claude",
        "nrol_operator": True,
        "cc_model": "opus",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "claude"
    assert data["nrol_operator"] == 1
    assert Path(data['project_dir']).resolve() == (tmp_path / 'state' / 'operator-workspace').resolve()
    assert not list(Path(data['project_dir']).iterdir())


async def test_get_conversation(client, mock_llama):
    """GET /api/conversations/{id} returns the conversation."""
    create_resp = await client.post("/api/conversations", json={"title": "Get Test"})
    conv_id = create_resp.json()["id"]

    resp = await client.get(f"/api/conversations/{conv_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == conv_id
    assert resp.json()["title"] == "Get Test"


async def test_list_conversations(client, mock_llama):
    """GET /api/conversations returns a list."""
    await client.post("/api/conversations", json={"title": "List A"})
    await client.post("/api/conversations", json={"title": "List B"})

    resp = await client.get("/api/conversations")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    titles = [c["title"] for c in data]
    assert "List A" in titles
    assert "List B" in titles


async def test_delete_conversation(client, mock_llama):
    """DELETE /api/conversations/{id} removes the conversation."""
    create_resp = await client.post("/api/conversations", json={"title": "Delete Me"})
    conv_id = create_resp.json()["id"]

    resp = await client.delete(f"/api/conversations/{conv_id}")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    get_resp = await client.get(f"/api/conversations/{conv_id}")
    assert get_resp.status_code == 404


async def test_refresh_cc_models_requires_claude_code_token(client, monkeypatch):
    import server

    monkeypatch.setattr(server.model_discovery, "read_oauth_token", lambda: None)
    monkeypatch.setattr(server.httpx, "AsyncClient", _FakeAnthropicClient)
    _FakeAnthropicClient.last_request = None

    resp = await client.post("/api/cc-models/refresh?provider=anthropic")

    assert resp.status_code == 401
    assert "No Claude Code login found" in resp.json()["detail"]
    assert "Run `claude` once" in resp.json()["detail"]
    assert _FakeAnthropicClient.last_request is None


async def test_refresh_cc_models_reports_rejected_claude_code_token(client, monkeypatch):
    import server

    monkeypatch.setattr(server.model_discovery, "read_oauth_token", lambda: "expired-token")
    monkeypatch.setattr(server.httpx, "AsyncClient", _FakeAnthropicClient)
    _FakeAnthropicClient.response = _FakeAnthropicResponse(401, text="unauthorized")
    _FakeAnthropicClient.last_request = None

    resp = await client.post("/api/cc-models/refresh?provider=anthropic")

    assert resp.status_code == 401
    assert "Anthropic rejected the login token" in resp.json()["detail"]
    assert "Run `claude`" in resp.json()["detail"]
    assert _FakeAnthropicClient.last_request["headers"]["Authorization"] == "Bearer expired-token"
    assert _FakeAnthropicClient.last_request["headers"]["anthropic-beta"] == "oauth-2025-04-20"


async def test_refresh_cc_models_all_succeeds_without_claude_token(client, monkeypatch):
    import server
    from exo.providers import gemini_client
    from exo.providers import codex_client

    monkeypatch.setattr(server.model_discovery, "read_oauth_token", lambda: None)
    monkeypatch.setattr(server.httpx, "AsyncClient", _FakeAnthropicClient)
    _FakeAnthropicClient.last_request = None

    monkeypatch.setattr(
        gemini_client,
        "discover_agy_models",
        lambda: [{"value": "gemini:gemini-2.5-pro", "label": "Gemini 2.5 Pro"}],
    )
    async def fake_discover_codex(force=False):
        return [{"value": "codex:gpt-5", "label": "Codex (GPT-5)"}]
    monkeypatch.setattr(codex_client, "discover_codex_models", fake_discover_codex)
    monkeypatch.setattr(server._model_catalog, "groups", [
        {"group": "Anthropic — Auto", "models": []},
        {"group": "Antigravity", "models": []},
        {"group": "ChatGPT Codex", "models": []},
    ])

    resp = await client.post("/api/cc-models/refresh")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert "gemini" in data["refreshed"]
    assert "codex" in data["refreshed"]
    assert "anthropic" in data["skipped"]
    assert "credentials.json" in data["skipped"]["anthropic"] or "login found" in data["skipped"]["anthropic"].lower()


async def test_refresh_cc_models_all_isolates_provider_failures(client, monkeypatch):
    import server
    from exo.providers import gemini_client
    from exo.providers import codex_client

    monkeypatch.setattr(server.model_discovery, "read_oauth_token", lambda: "valid-token")
    monkeypatch.setattr(server.httpx, "AsyncClient", _FakeAnthropicClient)
    _FakeAnthropicClient.response = _FakeAnthropicResponse(200, {
        "data": [{"id": "claude-sonnet-4-5-20260101", "display_name": "Claude Sonnet 4.5"}]
    })

    def blow_up():
        raise RuntimeError("Antigravity CLI crashed")
    monkeypatch.setattr(gemini_client, "discover_agy_models", blow_up)
    monkeypatch.setattr(server.model_discovery, "load_local_gemini_models", lambda: [])

    async def fake_discover_codex(force=False):
        return [{"value": "codex:gpt-5", "label": "Codex (GPT-5)"}]
    monkeypatch.setattr(codex_client, "discover_codex_models", fake_discover_codex)

    resp = await client.post("/api/cc-models/refresh?provider=all")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert "anthropic" in data["refreshed"]
    assert "codex" in data["refreshed"]
    assert "gemini" in data["skipped"]
    assert "Antigravity CLI crashed" in data["skipped"]["gemini"]


async def test_refresh_cc_models_accepts_valid_claude_code_token(client, monkeypatch):
    import server
    from unittest.mock import AsyncMock

    monkeypatch.setattr(server.model_discovery, "read_oauth_token", lambda: "valid-token")
    monkeypatch.setattr(server.httpx, "AsyncClient", _FakeAnthropicClient)
    monkeypatch.setattr(server.model_discovery, "load_local_codex_models", lambda: [])
    monkeypatch.setattr(server.model_discovery, "load_local_gemini_models", lambda: [])
    # This test exercises Anthropic auth/model projection only. The default
    # all-provider refresh would also launch installed Codex/AGY discovery.
    monkeypatch.setattr(server.codex_client, 'discover_codex_models',
                        AsyncMock(return_value=[]))
    monkeypatch.setattr(server.gemini_client, 'discover_agy_models', lambda: [])
    monkeypatch.setattr(server._model_catalog, "groups", [
        {"group": "Anthropic", "models": []},
        {"group": "Other", "models": [{"value": "other", "label": "Other"}]},
    ])
    _FakeAnthropicClient.response = _FakeAnthropicResponse(200, {
        "data": [
            {"id": "claude-opus-4-7-20260101", "display_name": "Claude Opus 4.7"},
            {"id": "claude-sonnet-4-5-20260101", "display_name": "Claude Sonnet 4.5"},
            {"id": "claude-haiku-4-5-20260101", "display_name": "Claude Haiku 4.5"},
        ]
    })
    _FakeAnthropicClient.last_request = None

    resp = await client.post("/api/cc-models/refresh?provider=anthropic")

    assert resp.status_code == 200
    data = resp.json()
    assert data["families"] == ["haiku", "opus", "sonnet"]
    groups = {group["group"]: group["models"] for group in data["models"]}
    auto_models = next(models for name, models in groups.items() if "Auto" in name)
    pinned_models = next(models for name, models in groups.items() if "Pinned" in name)
    assert [model["value"] for model in auto_models] == [
        "opus",
        "opus[1m]",
        "sonnet",
        "sonnet[1m]",
        "haiku",
    ]
    pinned_values = [model["value"] for model in pinned_models]
    assert "claude-opus-4-7-20260101[1m]" in pinned_values
    assert "claude-sonnet-4-5-20260101[1m]" in pinned_values
    assert "claude-haiku-4-5-20260101[1m]" not in pinned_values


def test_load_local_gemini_models_and_mapping(tmp_path, monkeypatch):
    import server
    from exo.providers import gemini_client

    # Write a dummy models_cache.json
    gemini_dir = tmp_path / ".gemini"
    gemini_dir.mkdir()
    cache_file = gemini_dir / "models_cache.json"
    cache_file.write_text(
        '{"models": [{"slug": "gemini-3.5-flash-custom", "display_name": "Gemini 3.5 Flash Custom"}]}',
        encoding="utf-8"
    )

    # Isolate both the current external cache and the legacy read-only fallback.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "state"))

    models = server.model_discovery.load_local_gemini_models()
    assert len(models) == 1
    assert models[0]["value"] == "gemini:gemini-3.5-flash-custom"
    assert models[0]["label"] == "Gemini 3.5 Flash Custom"

    # Discovered selectors are exact launch identities and must not be rewritten
    # by a stale conversation effort setting.
    mapped = gemini_client._loom_model_to_agy("gemini:gemini-3.5-flash-custom", "high")
    assert mapped == "gemini-3.5-flash-custom"

    mapped_raw = gemini_client._loom_model_to_agy("gemini:some-other-slug", "medium")
    assert mapped_raw == "some-other-slug"  # falls back to slug itself after stripping

    mapped_mixed = gemini_client._loom_model_to_agy("Gemini:some-other-slug", "medium")
    assert mapped_mixed == "some-other-slug"  # case-insensitive check works


def test_antigravity_exact_selector_controls_effort():
    from exo.providers import gemini_client

    selector = "gemini:gemini-3.7-flash-low"
    assert gemini_client._loom_model_to_agy(selector, "high") == "gemini-3.7-flash-low"
    assert gemini_client._agy_effort_for_model(selector, "high") == "low"

    hydrogen_xhigh = "gemini:gemini-4-hydrogen-xhigh"
    assert gemini_client._loom_model_to_agy(hydrogen_xhigh, "high") == "gemini-4-hydrogen-xhigh"
    assert gemini_client._agy_effort_for_model(hydrogen_xhigh, "high") == "xhigh"
    assert gemini_client._agy_effort_for_model("gemini:some-other-slug", "xhigh") == "xhigh"

    legacy = "Gemini 3.6 Pro (High)"
    assert gemini_client._loom_model_to_agy(legacy, "low") == "gemini-3.6-pro-high"
    assert gemini_client._agy_effort_for_model(legacy, "low") == "high"

    legacy_hydrogen = "Gemini 4 Hydrogen (XHigh)"
    assert gemini_client._loom_model_to_agy(legacy_hydrogen, "high") == "gemini-4-hydrogen-xhigh"
    assert gemini_client._agy_effort_for_model(legacy_hydrogen, "high") == "xhigh"


def test_character_loader_containment_allows_valid_ids_and_rejects_traversal(tmp_path):
    from exo.workspace import character_loader

    sentinel = tmp_path / "escape.md"
    sentinel.write_text("---\nname: Outside\n---\nTOP SECRET\n", encoding="utf-8")

    bad_ids = [
        "../escape",
        "..\\escape",
        "..",
        ".",
        ".hidden",
        "foo/bar",
        "foo\\bar",
        "foo\x00bar",
        "C:escape",
        "C:\\escape",
        "   ",
        "CON",
    ]
    resources = [
        (
            tmp_path / "characters",
            character_loader.save_character,
            character_loader.load_character,
            character_loader.delete_character,
            "personality",
        ),
        (
            tmp_path / "personas",
            character_loader.save_persona,
            character_loader.load_persona,
            character_loader.delete_persona,
            "content",
        ),
        (
            tmp_path / "lore",
            character_loader.save_lore,
            character_loader.load_lore_entry,
            character_loader.delete_lore,
            "content",
        ),
    ]

    for base_dir, save_fn, load_fn, delete_fn, field in resources:
        for valid_id in ("foo", "foo-bar", "foo_1"):
            saved = save_fn(str(base_dir), {"id": valid_id, "name": f"Valid {valid_id}", field: "Safe"})
            assert saved is not None
            assert saved["id"] == valid_id
            reloaded = load_fn(saved["filepath"], base_dir=base_dir)
            assert reloaded is not None and reloaded["id"] == valid_id
            assert delete_fn(str(base_dir), valid_id) is True
            assert delete_fn(str(base_dir), valid_id) is False

        for bad_id in bad_ids:
            with pytest.raises(ValueError):
                character_loader.resolve_resource_path(base_dir, bad_id)
            with pytest.raises(ValueError):
                save_fn(str(base_dir), {"id": bad_id, "name": "Bad", field: "Overwritten"})
            with pytest.raises(ValueError):
                delete_fn(str(base_dir), bad_id)

        with pytest.raises(ValueError):
            load_fn(str(base_dir / ".." / "escape.md"))
        with pytest.raises(ValueError):
            load_fn(str(sentinel), base_dir=base_dir)
        with pytest.raises(ValueError):
            load_fn(str(base_dir / "foo\x00bar.md"))

    assert sentinel.read_text(encoding="utf-8") == "---\nname: Outside\n---\nTOP SECRET\n"


@pytest.mark.parametrize("resource,content_field", [
    ("characters", "personality"), ("personas", "content"), ("lore", "content"),
])
async def test_resource_and_transfer_routes_reject_path_traversal(
    client, monkeypatch, tmp_path, resource, content_field,
):
    from fastapi import HTTPException
    import server
    from exo.core.config import config

    monkeypatch.chdir(tmp_path)
    characters = tmp_path / "characters"
    monkeypatch.setattr(config, "characters_dir", str(characters))
    sentinel = tmp_path / "secret.md"
    sentinel.write_text("---\nname: Secret\n---\nDO NOT LEAK\n", encoding="utf-8")

    # Valid IDs keep working across CRUD, export, and import.
    for valid_id in ("foo", "foo-bar", "foo_1"):
        created = await client.post(
            f"/api/{resource}",
            json={"id": valid_id, "name": f"Name {valid_id}", content_field: "Hello"},
        )
        assert created.status_code == 200
        assert created.json()["id"] == valid_id
        exported = await client.get(f"/api/{resource}/{valid_id}/export")
        assert exported.status_code == 200
        assert "Hello" in exported.text

    imported = await client.post(
        f"/api/{resource}/import",
        files={"file": ("imported_1.md", b"---\nname: Imported\n---\nBody\n", "text/markdown")},
    )
    assert imported.status_code == 200
    assert imported.json()["id"] == "imported_1"

    # Malicious IDs via JSON body on create.
    for bad_id in ("../secret", "..\\secret", "..", ".hidden", "a/b", "a\\b", "C:secret", "foo\x00bar"):
        resp = await client.post(
            f"/api/{resource}",
            json={"id": bad_id, "name": "Bad", content_field: "Overwrite"},
        )
        assert resp.status_code == 400

    # Malicious IDs via HTTP path segments that reach the route handler must return 400.
    for encoded_bad in ("..%5Csecret", "a%5Cb", "C:secret", ".hidden", "foo..bar"):
        assert (await client.put(
            f"/api/{resource}/{encoded_bad}",
            json={"name": "Bad", content_field: "Overwrite"},
        )).status_code == 400
        assert (await client.delete(f"/api/{resource}/{encoded_bad}")).status_code == 400
        export_resp = await client.get(f"/api/{resource}/{encoded_bad}/export")
        assert export_resp.status_code == 400
        assert "DO NOT LEAK" not in export_resp.text

    # Encoded slash traversal is blocked by ASGI routing (404) or handler validation (400).
    assert (await client.put(
        f"/api/{resource}/..%2Fsecret",
        json={"name": "Bad", content_field: "Overwrite"},
    )).status_code in (400, 404)
    assert (await client.delete(f"/api/{resource}/..%2Fsecret")).status_code in (400, 404)
    slash_export = await client.get(f"/api/{resource}/..%2Fsecret/export")
    assert slash_export.status_code in (400, 404)
    assert "DO NOT LEAK" not in slash_export.text

    # Direct calls verify unencoded traversal / null-byte payloads too.
    export_fn = {
        "characters": server.api_export_character,
        "personas": server.api_export_persona,
        "lore": server.api_export_lore,
    }[resource]
    for raw_bad in ("../secret", "..\\secret", "..", "C:secret", "foo\x00bar", ".env"):
        with pytest.raises(HTTPException) as exc_info:
            await export_fn(raw_bad)
        assert exc_info.value.status_code == 400

    # Malicious filenames on import.
    for bad_filename in ("../secret.md", "..\\secret.md", ".env", "C:secret.md"):
        resp = await client.post(
            f"/api/{resource}/import",
            files={"file": (bad_filename, b"---\nname: Bad\n---\nPwned\n", "text/markdown")},
        )
        assert resp.status_code == 400

    if resource == "characters":
        for encoded_bad in ("..%5Csecret", "C:secret", ".hidden", "foo..bar"):
            assert (await client.post(f"/api/characters/{encoded_bad}/duplicate")).status_code == 400
            assert (await client.get(f"/api/characters/{encoded_bad}/state")).status_code == 400
        assert (await client.post("/api/characters/..%2Fsecret/duplicate")).status_code in (400, 404)
        assert (await client.get("/api/characters/..%2Fsecret/state")).status_code in (400, 404)

    assert sentinel.read_text(encoding="utf-8") == "---\nname: Secret\n---\nDO NOT LEAK\n"


async def test_user_skill_routes_enforce_single_segment_containment(client, tmp_path):
    from fastapi import HTTPException
    import server

    project = tmp_path / "proj"
    keep_dir = project / "keep_me"
    keep_dir.mkdir(parents=True)
    keep_file = keep_dir / "important.txt"
    keep_file.write_text("do not delete", encoding="utf-8")
    claude_settings = project / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True, exist_ok=True)
    claude_settings.write_text('{"ok": true}', encoding="utf-8")

    conv = await db.create_conversation("Skills fixture", mode="claude", project_dir=str(project))

    # Valid skill creation and deletion.
    created = await client.post("/api/skills/create", json={
        "conv_id": conv["id"],
        "name": "My Skill_1",
        "description": "Test skill",
        "prompt_template": "Run checks.",
    })
    assert created.status_code == 200
    assert created.json()["skill"]["name"] == "my-skill_1"
    skill_md = project / ".claude" / "skills" / "my-skill_1" / "SKILL.md"
    assert skill_md.is_file()

    deleted = await client.delete(f"/api/skills/user/my-skill_1", params={"conv_id": conv["id"]})
    assert deleted.status_code == 200
    assert not skill_md.exists()
    assert (await client.delete("/api/skills/user/my-skill_1", params={"conv_id": conv["id"]})).status_code == 404

    # Invalid/traversal skill names rejected before mkdir/write_text.
    bad_names = [
        "",
        "   ",
        ".",
        "..",
        ".hidden",
        ".env",
        "../escaped",
        "..\\escaped",
        "a/b",
        "a\\b",
        "C:evil",
        "bad\x00name",
        "CON",
    ]
    for bad_name in bad_names:
        resp = await client.post("/api/skills/create", json={
            "conv_id": conv["id"],
            "name": bad_name,
            "description": "bad",
            "prompt_template": "should not write",
        })
        assert resp.status_code == 400
    assert not (project / ".claude" / "escaped").exists()
    assert not (project / "escaped").exists()

    # Invalid/traversal skill names rejected before rmtree (HTTP + direct).
    for encoded_bad in ("..%5C..%5Ckeep_me", ".hidden", "C:evil", "foo..bar"):
        resp = await client.delete(f"/api/skills/user/{encoded_bad}", params={"conv_id": conv["id"]})
        assert resp.status_code == 400
    assert (await client.delete(
        "/api/skills/user/..%2F..%2Fkeep_me", params={"conv_id": conv["id"]}
    )).status_code in (400, 404)
    for raw_bad in ("..", ".", "../..", "..\\..\\keep_me", ".git", "a/b", "a\\b", "C:evil", "bad\x00name"):
        with pytest.raises(HTTPException) as exc_info:
            await server.delete_user_skill(raw_bad, conv_id=conv["id"])
        assert exc_info.value.status_code == 400

    assert keep_file.read_text(encoding="utf-8") == "do not delete"
    assert claude_settings.read_text(encoding="utf-8") == '{"ok": true}'
