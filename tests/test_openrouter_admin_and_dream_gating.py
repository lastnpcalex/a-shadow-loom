"""Admin-managed OpenRouter model overrides + Dream picker gating."""

import json

import pytest


# ── model_registry overrides ────────────────────────────────────────────


def _write_overrides(tmp_path, monkeypatch, models):
    from exo.core import model_registry

    path = tmp_path / "model_overrides.json"
    if models is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps({"version": 1, "models": models}), encoding="utf-8")
    monkeypatch.setattr(model_registry, "_overrides_path", lambda: path)
    return model_registry


def test_overrides_add_and_hot_reload(tmp_path, monkeypatch):
    mod = _write_overrides(tmp_path, monkeypatch, [
        {
            "backend": "openrouter", "id": "vendor/test-model",
            "label": "Test Model", "context_length": 131072,
            "routes": ["openrouter", "goose", "weave"], "capabilities": {"tools": True},
        }
    ])
    registry = mod.reload_registry()
    entries = {e["value"]: e for e in registry.entries("openrouter")}
    assert "openrouter:vendor/test-model" in entries
    weave = {e["value"] for e in registry.entries("weave")}
    assert "openrouter:vendor/test-model" in weave
    goose = {e["value"] for e in registry.entries("goose")}
    assert "goose:openrouter:vendor/test-model" in goose
    assert mod.openrouter_models()[0]["name"].startswith("openrouter:")


def test_overrides_replace_same_id_catalog_entry(tmp_path, monkeypatch):
    mod = _write_overrides(tmp_path, monkeypatch, [
        {
            "backend": "openrouter", "id": "z-ai/glm-5.3-flash",
            "label": "GLM 5.3 Flash (edited)", "context_length": 262144,
            "routes": ["openrouter", "goose", "weave"], "capabilities": {"tools": True},
        }
    ])
    registry = mod.reload_registry()
    entry = {e["value"]: e for e in registry.entries("openrouter")}["openrouter:z-ai/glm-5.3-flash"]
    assert entry["label"] == "OpenRouter GLM 5.3 Flash (edited)"
    model = registry.model("openrouter:z-ai/glm-5.3-flash")
    assert model["context_length"] == 262144


def test_overrides_reject_non_openrouter_backend(tmp_path, monkeypatch):
    mod = _write_overrides(tmp_path, monkeypatch, [])
    with pytest.raises(ValueError):
        mod.validate_openrouter_overrides([
            {"backend": "anthropic", "id": "claude-test", "label": "X",
             "context_length": 1000, "routes": ["anthropic"]},
        ])


def test_overrides_reject_invalid_entries(tmp_path, monkeypatch):
    mod = _write_overrides(tmp_path, monkeypatch, [])
    with pytest.raises(ValueError):
        mod.validate_openrouter_overrides([
            {"backend": "openrouter", "id": "vendor/dup", "label": "dup",
             "context_length": 10, "routes": ["openrouter"]},
            {"backend": "openrouter", "id": "vendor/dup", "label": "dup2",
             "context_length": 10, "routes": ["openrouter"]},
        ])
    with pytest.raises(ValueError):
        mod.validate_openrouter_overrides([
            {"backend": "openrouter", "id": "vendor/x", "label": "X",
             "context_length": 10, "routes": ["anthropic"]},
        ])


def test_save_writes_file_and_reloads(tmp_path, monkeypatch):
    mod = _write_overrides(tmp_path, monkeypatch, None)
    cleaned = mod.save_openrouter_overrides([
        {"backend": "openrouter", "id": "vendor/saved-model", "label": "Saved",
         "context_length": 65536, "routes": ["openrouter", "weave"]},
    ])
    assert cleaned[0]["id"] == "vendor/saved-model"
    saved = json.loads((tmp_path / "model_overrides.json").read_text(encoding="utf-8"))
    assert saved["models"][0]["id"] == "vendor/saved-model"
    assert any(e["value"] == "openrouter:vendor/saved-model" for e in mod.REGISTRY.entries("openrouter"))


@pytest.fixture
def overrides_file(tmp_path, monkeypatch):
    """Point the override file at tmp_path; rebuild the global registry from it afterwards."""
    from exo.core import model_registry

    path = tmp_path / "model_overrides.json"
    monkeypatch.setattr(model_registry, "_overrides_path", lambda: path)
    yield path
    monkeypatch.undo()
    model_registry.reload_registry()


@pytest.fixture
def picker_snapshot(monkeypatch):
    """A successful save rebuilds the CC picker snapshot; give the test its own copy."""
    import copy

    import server

    monkeypatch.setattr(server._model_catalog, "groups", copy.deepcopy(server._model_catalog.groups))
    monkeypatch.setattr(server, "_ALL_ENGINES_CACHE", None)


def _openrouter_ids(registry):
    return {e["value"] for e in registry.entries("openrouter")}


def test_removed_shipped_model_stays_removed_across_reload(overrides_file):
    from exo.core import model_registry as mod

    assert "openrouter:z-ai/glm-5.2" in _openrouter_ids(mod.reload_registry())
    mod.save_openrouter_overrides([], hidden=["z-ai/glm-5.2"])
    assert json.loads(overrides_file.read_text(encoding="utf-8"))["hidden"] == ["z-ai/glm-5.2"]
    assert "openrouter:z-ai/glm-5.2" not in _openrouter_ids(mod.reload_registry())
    assert "z-ai/glm-5.2" not in {m["id"] for m in mod.openrouter_catalog_models()}
    assert [m["id"] for m in mod.openrouter_hidden_models()] == ["z-ai/glm-5.2"]


def test_restoring_a_removed_shipped_model_brings_it_back(overrides_file):
    from exo.core import model_registry as mod

    mod.save_openrouter_overrides([], hidden=["z-ai/glm-5.2"])
    mod.save_openrouter_overrides([], hidden=[])
    assert "openrouter:z-ai/glm-5.2" in _openrouter_ids(mod.reload_registry())
    assert mod.openrouter_hidden_models() == []


def test_removals_must_name_shipped_models_and_never_a_saved_model(overrides_file):
    from exo.core import model_registry as mod

    with pytest.raises(ValueError):
        mod.save_openrouter_overrides([], hidden=["vendor/never-shipped"])
    assert not overrides_file.exists()
    saved = [{"backend": "openrouter", "id": "z-ai/glm-5.2", "label": "GLM 5.2",
              "context_length": 1000000, "routes": ["openrouter", "weave"]}]
    mod.save_openrouter_overrides(saved, hidden=["z-ai/glm-5.2"])
    assert json.loads(overrides_file.read_text(encoding="utf-8"))["hidden"] == []
    assert "openrouter:z-ai/glm-5.2" in _openrouter_ids(mod.reload_registry())


# ── models editor endpoint ──────────────────────────────────────────────


async def test_models_endpoint_lists_openrouter(client, monkeypatch, tmp_path):
    from exo.core import model_registry

    path = tmp_path / "model_overrides.json"
    path.write_text(json.dumps({"version": 1, "models": []}), encoding="utf-8")
    monkeypatch.setattr(model_registry, "_overrides_path", lambda: path)
    resp = await client.get("/api/models/openrouter")
    assert resp.status_code == 200
    data = resp.json()
    ids = {m["id"] for m in data["models"]}
    assert "z-ai/glm-5.3-flash" in ids
    assert data["overrides_active"] is False


async def test_models_endpoint_keeps_removed_shipped_models_removed(client, overrides_file, picker_snapshot):
    resp = await client.post("/api/models/openrouter", json={"models": [], "hidden": ["z-ai/glm-5.2"]})
    assert resp.status_code == 200
    assert "z-ai/glm-5.2" not in {m["id"] for m in resp.json()["models"]}
    assert [(m["id"], m["shipped"]) for m in resp.json()["hidden"]] == [("z-ai/glm-5.2", True)]
    listed = (await client.get("/api/models/openrouter")).json()
    assert "z-ai/glm-5.2" not in {m["id"] for m in listed["models"]}
    assert [m["id"] for m in listed["hidden"]] == ["z-ai/glm-5.2"]
    restored = (await client.post("/api/models/openrouter", json={"models": [], "hidden": []})).json()
    by_id = {m["id"]: m for m in restored["models"]}
    assert by_id["z-ai/glm-5.2"]["shipped"] is True and by_id["z-ai/glm-5.2"]["overridden"] is False
    assert restored["hidden"] == []


async def test_models_endpoint_rejects_a_body_without_a_models_list(client, overrides_file):
    resp = await client.post("/api/models/openrouter", json={"hidden": ["z-ai/glm-5.2"]})
    assert resp.status_code == 400
    assert not overrides_file.exists()


async def test_models_endpoint_validates_before_reload(client, monkeypatch, tmp_path):
    from exo.core import model_registry

    path = tmp_path / "model_overrides.json"
    path.write_text(json.dumps({"version": 1, "models": []}), encoding="utf-8")
    monkeypatch.setattr(model_registry, "_overrides_path", lambda: path)
    resp = await client.post("/api/models/openrouter", json={"models": [
        {"backend": "anthropic", "id": "nope", "label": "nope",
         "context_length": 10, "routes": ["anthropic"]},
    ]})
    assert resp.status_code == 400
    # overrides file untouched
    assert json.loads(path.read_text(encoding="utf-8"))["models"] == []


# ── Dream availability gating ───────────────────────────────────────────


async def test_cc_models_hides_dream_when_down(client, monkeypatch):
    import server

    monkeypatch.setattr(server._dream_picker_probe, "state", {"ok": False, "checked_at": server.time.time()})
    resp = await client.get("/api/cc-models")
    assert resp.status_code == 200
    groups = resp.json()
    names = [g["group"] for g in groups]
    assert "Dream via Claude Code" not in names
    for group in groups:
        for m in group["models"]:
            assert not str(m.get("value", "")).lower().startswith(("goose:dream:", "goose:auto:dream:", "dream:"))


async def test_all_models_omits_dream_when_down(client, monkeypatch):
    from exo.providers import dream_client
    import server

    async def _down(host=None, timeout=2.0):
        return None

    monkeypatch.setattr(dream_client, "health", _down)
    server._ALL_ENGINES_CACHE = None
    resp = await client.get("/api/local/all-models")
    assert resp.status_code == 200
    models = resp.json()["models"]
    assert not [m for m in models if m.get("backend") == "dream"]
    # OpenRouter registry selectors are served for the Weave dropdown.
    assert any(m.get("backend") == "openrouter" for m in models)


# ── Admin relay to Main ─────────────────────────────────────────────────


@pytest.fixture
def main_recorder(monkeypatch):
    """Stand in for Main behind the Admin relay; record each request it receives."""
    import httpx

    from exo.web import loom_auth
    import admin_server as admin

    received = []
    main_down = {"value": False}

    def main(request):
        if main_down["value"]:
            raise httpx.ConnectError("refused", request=request)
        received.append({"path": request.url.path, "relay": request.headers.get(loom_auth.RELAY_HEADER),
                         "body": json.loads(request.content or b"null")})
        if request.url.path == "/api/models/openrouter":
            return httpx.Response(200, json={"ok": True, "models": [], "overrides_active": True})
        return httpx.Response(200, json={"ok": True, "status": {"api_key": {"configured": True}}})

    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(main))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(loom_auth, "relay_headers", lambda: {loom_auth.RELAY_HEADER: "fixture-relay"})
    monkeypatch.setattr(admin, "INSTANCES", {"main": {"port": 61011}})
    return received, main_down


@pytest.mark.parametrize(("route", "body"), [
    ("/api/models/openrouter", {"models": [
        {"backend": "openrouter", "id": "vendor/relay-model", "label": "Relay Model",
         "context_length": 65536, "routes": ["openrouter", "weave"], "capabilities": {"tools": True}},
    ]}),
    ("/api/openrouter/secrets", {"api_key": "PRIVATE_FIXTURE"}),
    ("/api/openrouter/secrets", {"media_api_key": "PRIVATE_FIXTURE"}),
])
async def test_admin_post_relays_json_body_to_main(main_recorder, route, body):
    import httpx

    import admin_server as admin

    received, _ = main_recorder
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin") as client:
        resp = await client.post(route, json=body)
    assert resp.status_code == 200
    assert "PRIVATE_FIXTURE" not in resp.text
    assert received == [{"path": route, "relay": "fixture-relay", "body": body}]


async def test_admin_post_forwards_removals_to_main(main_recorder):
    import httpx

    import admin_server as admin

    received, _ = main_recorder
    body = {"models": [], "hidden": ["z-ai/glm-5.2"]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin") as client:
        resp = await client.post("/api/models/openrouter", json=body)
    assert resp.status_code == 200
    assert received == [{"path": "/api/models/openrouter", "relay": "fixture-relay", "body": body}]


async def test_admin_post_reports_unreachable_only_when_main_is_down(main_recorder):
    import httpx

    import admin_server as admin

    received, main_down = main_recorder
    main_down["value"] = True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin") as client:
        resp = await client.post("/api/models/openrouter", json={"models": []})
    assert resp.status_code == 503
    assert resp.json() == {"error": "Main EXO is unreachable."}
    assert received == []


async def test_admin_post_relays_clear_media_key_and_rejects_blank_input(main_recorder):
    import httpx

    import admin_server as admin

    received, _ = main_recorder
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin") as client:
        blank = await client.post("/api/openrouter/secrets", json={"media_api_key": ""})
        assert blank.status_code == 400
        assert received == []
        cleared = await client.post("/api/openrouter/secrets", json={"clear_media_api_key": True})
    assert cleared.status_code == 200
    assert received == [{"path": "/api/openrouter/secrets", "relay": "fixture-relay", "body": {"media_api_key": ""}}]