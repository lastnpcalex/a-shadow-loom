"""The machine-wide subagent order is validated, persisted and non-destructive."""
import json

import pytest

from exo.core import config as config_module
from exo.core import subagent_order


def test_normalize_strips_dedupes_and_drops_blanks():
    assert subagent_order.normalize([" b ", "a", "b", ""]) == ["b", "a"]
    assert subagent_order.normalize(None) == []


@pytest.mark.parametrize("value", ["a", [1], [f"model-{i}" for i in range(501)]])
def test_normalize_rejects_invalid_shapes(value):
    with pytest.raises(ValueError):
        subagent_order.normalize(value)


def test_normalize_harness_lists_aliases_and_dedupes():
    assert subagent_order.normalize_disabled_harnesses([" CC ", "claude", "agy", ""]) == [
        "claude", "gemini"]
    assert subagent_order.normalize_disfavored_harnesses(["Codex", "codex"]) == ["codex"]
    with pytest.raises(ValueError):
        subagent_order.normalize_disabled_harnesses("claude")
    with pytest.raises(ValueError):
        subagent_order.normalize_disabled_models([3])


def test_write_fields_preserves_other_keys_and_only_writes_provided_fields(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"temperature": 0.7, "subagent_model_order": ["a"]}),
                    encoding="utf-8")
    written = subagent_order.write_fields(tmp_path, {
        "subagent_disabled_models": ["b"],
        "subagent_disfavored_harnesses": [" Codex "],
    })
    assert written == {
        "subagent_disabled_models": ["b"],
        "subagent_disfavored_harnesses": ["codex"],
    }
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["temperature"] == 0.7
    assert saved["subagent_model_order"] == ["a"]
    fields = subagent_order.read_fields(tmp_path)
    assert fields["subagent_disabled_models"] == ["b"]
    assert fields["subagent_disfavored_harnesses"] == ["codex"]
    assert fields["subagent_disabled_harnesses"] == []


def test_config_round_trip_keeps_visibility_preferences(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_module, "config_path", lambda: str(path))
    cfg = config_module.Config()
    cfg.update_from_dict({
        "subagent_disabled_models": ["sonnet"],
        "subagent_disabled_harnesses": ["goose"],
        "subagent_disfavored_harnesses": ["codex"],
    })
    reloaded = config_module.Config()
    reloaded.load()
    assert reloaded.subagent_disabled_models == ["sonnet"]
    assert reloaded.subagent_disabled_harnesses == ["goose"]
    assert reloaded.subagent_disfavored_harnesses == ["codex"]


def test_write_and_read_preserve_every_other_config_key(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"db_path": "keep-me", "temperature": 0.7}), encoding="utf-8")
    assert subagent_order.write(tmp_path, ["b", "a"]) == ["b", "a"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["subagent_model_order"] == ["b", "a"]
    assert saved["db_path"] == "keep-me"
    assert saved["temperature"] == 0.7
    assert subagent_order.read(tmp_path) == ["b", "a"]


def test_missing_file_means_no_preference(tmp_path):
    assert subagent_order.read(tmp_path) == []


def test_write_requires_an_existing_storage_folder(tmp_path):
    with pytest.raises(ValueError):
        subagent_order.write(tmp_path / "missing", ["a"])


def test_config_round_trip_uses_its_own_config_path(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_module, "config_path", lambda: str(path))
    cfg = config_module.Config()
    cfg.update_from_dict({"subagent_model_order": ["b", "a"]})
    assert cfg.subagent_model_order == ["b", "a"]
    reloaded = config_module.Config()
    reloaded.load()
    assert reloaded.subagent_model_order == ["b", "a"]


async def test_admin_order_reaches_main_running_and_stopped_looms(monkeypatch, tmp_path):
    import httpx

    import admin_server as admin

    main_root = tmp_path / "main"
    work_root = tmp_path / "work"
    stopped_root = tmp_path / "stopped"
    for root in (main_root, work_root, stopped_root):
        root.mkdir()
    (stopped_root / "config.json").write_text(
        json.dumps({"temperature": 0.3}), encoding="utf-8")

    monkeypatch.setattr(admin, "INSTANCES", {
        "main": {"port": 61011, "data_root": str(main_root)},
        "loom-work": {"label": "Work Loom", "port": 61012, "data_root": str(work_root)},
        "loom-old": {"label": "Retired Loom", "port": 61013, "data_root": str(stopped_root)},
    })
    seen = []

    async def put(port, path, payload):
        assert path == "/api/config"
        seen.append((port, payload))
        if port == 61013:
            raise ConnectionError("not running")
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(admin, "_put_instance", put)
    response = await admin.api_put_subagent_order({"order": ["b", "a"]})
    body = json.loads(response.body)
    assert response.status_code == 200 and body["order"] == ["b", "a"]
    by_name = {item["name"]: item for item in body["instances"]}
    assert (by_name["loom-work"]["status"], by_name["loom-work"]["via"]) == (
        "applied", "instance")
    assert (by_name["loom-old"]["status"], by_name["loom-old"]["via"]) == (
        "applied", "config-file")
    assert json.loads((stopped_root / "config.json").read_text()) == {
        "temperature": 0.3, "subagent_model_order": ["b", "a"]}
    assert {port for port, _ in seen} == {61011, 61012, 61013}


async def test_admin_models_route_returns_the_saved_order(monkeypatch):
    import httpx

    import admin_server as admin

    models = {"harnesses": {"claude": ["b", "a"]},
              "recommended": {"claude": "b"}, "guidance": "ordered"}
    monkeypatch.setattr(admin, "INSTANCES", {"main": {"port": 61011}})

    async def get(port, path, **kwargs):
        if path == "/api/agent-models":
            return httpx.Response(200, json=models)
        if path == "/api/config":
            return httpx.Response(200, json={"subagent_model_order": ["b", "a"]})
        raise AssertionError(path)

    monkeypatch.setattr(admin, "_get_instance", get)
    body = json.loads((await admin.api_subagent_models()).body)
    assert body["harnesses"] == {"claude": ["b", "a"]}
    assert body["order"] == ["b", "a"]
    assert body["disabled_models"] == []
    assert body["disabled_harnesses"] == []
    assert body["disfavored_harnesses"] == []


async def test_admin_preferences_route_reaches_instances_and_stopped_files(monkeypatch, tmp_path):
    import httpx

    import admin_server as admin

    main_root = tmp_path / "main"
    stopped_root = tmp_path / "stopped"
    main_root.mkdir()
    stopped_root.mkdir()
    (stopped_root / "config.json").write_text(
        json.dumps({"temperature": 0.3}), encoding="utf-8")
    monkeypatch.setattr(admin, "INSTANCES", {
        "main": {"port": 61011, "data_root": str(main_root)},
        "loom-old": {"label": "Retired Loom", "port": 61012, "data_root": str(stopped_root)},
    })
    seen = []

    async def put(port, path, payload):
        assert path == "/api/config"
        seen.append((port, payload))
        if port == 61012:
            raise ConnectionError("not running")
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(admin, "_put_instance", put)
    response = await admin.api_put_subagent_order({
        "order": ["b", "a"],
        "disabled_models": ["a"],
        "disabled_harnesses": ["claude"],
        "disfavored_harnesses": ["codex"],
    })
    body = json.loads(response.body)
    assert response.status_code == 200
    assert body["order"] == ["b", "a"]
    assert body["disabled_models"] == ["a"]
    assert body["disabled_harnesses"] == ["claude"]
    assert body["disfavored_harnesses"] == ["codex"]
    expected = {
        "subagent_model_order": ["b", "a"],
        "subagent_disabled_models": ["a"],
        "subagent_disabled_harnesses": ["claude"],
        "subagent_disfavored_harnesses": ["codex"],
    }
    assert dict(seen) == {61011: expected, 61012: expected}
    saved = json.loads((stopped_root / "config.json").read_text(encoding="utf-8"))
    assert saved == {"temperature": 0.3, **expected}


async def test_admin_models_route_requests_full_catalog_when_preferences_hide_entries(monkeypatch):
    import httpx

    import admin_server as admin

    paths = []

    async def get(port, path, **kwargs):
        paths.append(path)
        if path == "/api/agent-models":
            return httpx.Response(200, json={"harnesses": {"claude": ["b"]}})
        if path == "/api/agent-models?include_disabled=1":
            return httpx.Response(200, json={"harnesses": {"claude": ["b", "a"]}})
        if path == "/api/config":
            return httpx.Response(200, json={
                "subagent_model_order": ["b", "a"],
                "subagent_disabled_models": ["a"],
                "subagent_disabled_harnesses": ["codex"],
                "subagent_disfavored_harnesses": ["gemini"],
            })
        raise AssertionError(path)

    monkeypatch.setattr(admin, "INSTANCES", {"main": {"port": 61011}})
    monkeypatch.setattr(admin, "_get_instance", get)
    body = json.loads((await admin.api_subagent_models()).body)
    assert body["harnesses"] == {"claude": ["b", "a"]}
    assert body["disabled_models"] == ["a"]
    assert body["disabled_harnesses"] == ["codex"]
    assert body["disfavored_harnesses"] == ["gemini"]
    assert "/api/agent-models?include_disabled=1" in paths


async def test_admin_preferences_route_rejects_invalid_harness_list(monkeypatch):
    import admin_server as admin

    monkeypatch.setattr(admin, "INSTANCES", {"main": {"port": 61011}})
    response = await admin.api_put_subagent_order({
        "order": [],
        "disabled_harnesses": "claude",
    })
    assert response.status_code == 400
