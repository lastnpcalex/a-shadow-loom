"""Model discovery ownership: ordering, explicit outcomes and retained lists.

Provider discovery functions are replaced with controlled coroutines; the
catalog owner, refresh orchestration and HTTP routes are the production code.
"""
import asyncio
import json

import pytest

from exo.providers import codex_client, gemini_client
from exo.runtime import model_discovery
import server


@pytest.fixture(autouse=True)
def isolated_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(server, "_model_catalog", catalog())


def catalog():
    return model_discovery.ModelCatalog([
        {"group": "Anthropic — Auto", "models": []},
        {"group": "Antigravity (agy)", "models": [{"value": "gemini:old", "label": "Old"}]},
        {"group": "ChatGPT Codex (codex)", "models": [{"value": "codex-old", "label": "Old"}]},
    ])


def codex_rows(cat):
    return next(g["models"] for g in cat.groups if g["group"].startswith("ChatGPT Codex"))


async def test_older_refresh_cannot_overwrite_a_newer_one(monkeypatch):
    cat = catalog()
    release_first = asyncio.Event()
    calls = []

    async def discover(force=False):
        calls.append(len(calls))
        if len(calls) == 1:
            await release_first.wait()
            return [{"value": "codex-from-slow-older-refresh", "label": "Older"}]
        return [{"value": "codex-from-newer-refresh", "label": "Newer"}]

    monkeypatch.setattr(codex_client, "discover_codex_models", discover)
    first = asyncio.create_task(model_discovery.refresh(cat, "codex"))
    await asyncio.sleep(0)
    second = await model_discovery.refresh(cat, "codex")
    assert second["refreshed"] == ["codex"]
    release_first.set()
    older = await first
    assert older["refreshed"] == [] and "newer refresh" in older["skipped"]["codex"]
    assert [m["value"] for m in codex_rows(cat)] == ["codex-from-newer-refresh"]
    assert cat.outcomes["codex"]["status"] == "complete"


async def test_all_refresh_records_cached_failed_and_skipped_outcomes(monkeypatch):
    cat = catalog()
    monkeypatch.setattr(model_discovery, "read_oauth_token", lambda: None)

    def agy_crash():
        raise RuntimeError("agy crashed")

    async def codex_empty(force=False):
        return []

    monkeypatch.setattr(gemini_client, "discover_agy_models", agy_crash)
    monkeypatch.setattr(model_discovery, "load_local_gemini_models",
                        lambda: [{"value": "gemini:cached", "label": "Cached"}])
    monkeypatch.setattr(codex_client, "discover_codex_models", codex_empty)
    monkeypatch.setattr(model_discovery, "load_local_codex_models", lambda: [])

    result = await model_discovery.refresh(cat, "all")
    assert result["refreshed"] == ["gemini"]
    assert cat.outcomes["gemini"]["status"] == "cached"
    assert next(g for g in cat.groups if g["group"].startswith("Antigravity"))["models"] == [
        {"value": "gemini:cached", "label": "Cached"}]
    # Nothing usable: the previous list is retained, and the outcome says so.
    assert cat.outcomes["codex"]["status"] == "failed"
    assert [m["value"] for m in codex_rows(cat)] == ["codex-old"]
    assert cat.outcomes["anthropic"]["status"] == "skipped"
    assert set(result["skipped"]) == {"anthropic", "codex"}


async def test_single_provider_failure_is_reported_not_substituted(monkeypatch):
    cat = catalog()

    async def boom(force=False):
        raise RuntimeError("app-server unavailable")

    monkeypatch.setattr(codex_client, "discover_codex_models", boom)
    monkeypatch.setattr(model_discovery, "load_local_codex_models",
                        lambda: [{"value": "codex-cached", "label": "Cached"}])
    with pytest.raises(model_discovery.DiscoveryError) as error:
        await model_discovery.refresh(cat, "codex")
    assert error.value.status == 502 and "app-server unavailable" in error.value.detail
    assert [m["value"] for m in codex_rows(cat)] == ["codex-old"]
    assert cat.outcomes["codex"]["status"] == "failed"
    assert model_discovery.runtime_groups(cat)[2]["models"][0]["value"] == "codex-old"


async def test_unknown_provider_is_rejected():
    with pytest.raises(model_discovery.DiscoveryError) as error:
        await model_discovery.refresh(catalog(), "ollama")
    assert error.value.status == 400


async def test_refresh_and_status_routes_report_outcomes(client, monkeypatch):
    monkeypatch.setattr(server._model_catalog, "groups", catalog().groups)
    monkeypatch.setattr(server._model_catalog, "outcomes", {})

    async def boom(force=False):
        raise RuntimeError("app-server unavailable")

    monkeypatch.setattr(codex_client, "discover_codex_models", boom)
    response = await client.post("/api/cc-models/refresh?provider=codex")
    assert response.status_code == 502
    status = (await client.get("/api/cc-models/status")).json()
    assert status["outcomes"]["codex"]["status"] == "failed"

    async def ok(force=False):
        return [{"value": "codex-fresh", "label": "Fresh"}]

    monkeypatch.setattr(codex_client, "discover_codex_models", ok)
    monkeypatch.setattr(model_discovery, "load_local_codex_models",
                        lambda: [{"value": "codex-stale-cache", "label": "Stale"}])
    response = await client.post("/api/cc-models/refresh?provider=codex")
    assert response.status_code == 200
    assert response.json()["outcomes"]["codex"]["status"] == "complete"
    served = {g["group"]: g["models"] for g in response.json()["models"]}
    assert served["ChatGPT Codex (codex)"][0]["value"] == "codex-fresh"


async def test_real_codex_discovery_failure_is_cached_only_in_all_mode(tmp_path, monkeypatch):
    cache = tmp_path / ".codex" / "models_cache.json"
    cache.parent.mkdir()
    cache.write_text(json.dumps({"models": [{"slug": "saved", "display_name": "Saved"}]}))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(codex_client, "_find_codex_exe", lambda: "fixture-codex")

    async def spawn_fails(*args, **kwargs):
        raise FileNotFoundError("fixture: CLI unavailable")

    monkeypatch.setattr(codex_client.asyncio, "create_subprocess_exec", spawn_fails)
    monkeypatch.setattr(model_discovery, "read_oauth_token", lambda: None)
    monkeypatch.setattr(gemini_client, "discover_agy_models", lambda: [])
    monkeypatch.setattr(model_discovery, "load_local_gemini_models", lambda: [])
    cat = catalog()
    result = await model_discovery.refresh(cat)
    assert result["outcomes"]["codex"]["status"] == "cached"
    assert codex_rows(cat)[0]["value"] == "codex-saved"
    with pytest.raises(model_discovery.DiscoveryError) as error:
        await model_discovery.refresh(cat, "codex")
    assert error.value.status == 502
    assert codex_rows(cat)[0]["value"] == "codex-saved"
    assert cat.outcomes["codex"]["status"] == "failed"


async def test_live_refresh_and_rejected_older_cache_write_serve_newest_catalog(client, tmp_path, monkeypatch):
    cat = catalog()
    monkeypatch.setattr(server, "_model_catalog", cat)
    cache = tmp_path / ".codex" / "models_cache.json"
    cache.parent.mkdir()
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def write_cache(slug):
        cache.write_text(json.dumps({"models": [{"slug": slug, "display_name": slug}]}))

    def served_codex(response):
        return next(g["models"] for g in response.json() if g["group"].startswith("ChatGPT Codex"))

    write_cache("stale-disk")
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def discover(force=False):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
            # Provider adapters can also write their cache before returning.
            write_cache("older-result")
            return [{"value": "codex-older-result", "label": "Older"}]
        return [{"value": "codex-newest", "label": "Newest"}]

    monkeypatch.setattr(codex_client, "discover_codex_models", discover)
    older = asyncio.create_task(client.post("/api/cc-models/refresh?provider=codex"))
    try:
        await asyncio.wait_for(started.wait(), 3)
        newer = await client.post("/api/cc-models/refresh?provider=codex")
        assert newer.status_code == 200
        assert served_codex(await client.get("/api/cc-models"))[0]["value"] == "codex-newest"
    finally:
        release.set()
        await older
    assert served_codex(await client.get("/api/cc-models"))[0]["value"] == "codex-newest"
    curated = (await client.get("/api/model-picker")).json()
    assert next(g for g in curated["catalog"] if g["group"].startswith("ChatGPT Codex"))["models"][0]["value"] == "codex-newest"
    # A subsequent ordinary app-server turn still updates the picker locally.
    write_cache("ordinary-turn")
    assert served_codex(await client.get("/api/cc-models"))[0]["value"] == "codex-ordinary-turn"


async def test_newer_failure_cannot_be_overwritten_by_older_success(monkeypatch):
    cat = catalog()
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def discover(force=False):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
            return [{"value": "codex-obsolete", "label": "Obsolete"}]
        raise RuntimeError("newer request failed")

    monkeypatch.setattr(codex_client, "discover_codex_models", discover)
    older = asyncio.create_task(model_discovery.refresh(cat, "codex"))
    try:
        await asyncio.wait_for(started.wait(), 3)
        with pytest.raises(model_discovery.DiscoveryError):
            await model_discovery.refresh(cat, "codex")
        newer_outcome = dict(cat.outcomes["codex"])
    finally:
        release.set()
        await older
    assert codex_rows(cat)[0]["value"] == "codex-old"
    assert cat.outcomes["codex"] == newer_outcome


async def test_unexpected_provider_and_cache_errors_are_explicit_and_isolated(monkeypatch):
    cat = catalog()

    def unreadable_login():
        raise ValueError("malformed login")

    def unreadable_cache():
        raise OSError("cache unavailable")

    async def empty(force=False):
        return []

    monkeypatch.setattr(model_discovery, "read_oauth_token", unreadable_login)
    monkeypatch.setattr(codex_client, "discover_codex_models", empty)
    monkeypatch.setattr(model_discovery, "load_local_codex_models", unreadable_cache)
    monkeypatch.setattr(gemini_client, "discover_agy_models", lambda: [{"value": "gemini:fresh", "label": "Fresh"}])
    result = await model_discovery.refresh(cat)
    assert result["refreshed"] == ["gemini"]
    assert set(result["skipped"]) == {"anthropic", "codex"}
    assert {name: outcome["status"] for name, outcome in result["outcomes"].items()} == {
        "anthropic": "failed", "gemini": "complete", "codex": "failed"}
    assert codex_rows(cat)[0]["value"] == "codex-old"


async def test_malformed_native_rows_do_not_replace_retained_list(monkeypatch):
    cat = catalog()

    async def malformed(force=False):
        return [{"value": None, "label": "Broken"}]

    monkeypatch.setattr(codex_client, "discover_codex_models", malformed)
    with pytest.raises(model_discovery.DiscoveryError) as error:
        await model_discovery.refresh(cat, "codex")
    assert error.value.status == 502
    assert codex_rows(cat)[0]["value"] == "codex-old"


async def test_failed_refresh_retains_last_served_ordinary_cache_update(monkeypatch):
    cat = catalog()
    monkeypatch.setattr(model_discovery, "load_local_codex_models",
                        lambda: [{"value": "codex-ordinary-turn", "label": "Ordinary turn"}])
    assert model_discovery.runtime_groups(cat)[2]["models"][0]["value"] == "codex-ordinary-turn"

    async def unavailable(force=False):
        return []

    monkeypatch.setattr(codex_client, "discover_codex_models", unavailable)
    with pytest.raises(model_discovery.DiscoveryError):
        await model_discovery.refresh(cat, "codex")
    assert model_discovery.runtime_groups(cat)[2]["models"][0]["value"] == "codex-ordinary-turn"


async def test_cancelled_refresh_records_each_requested_outcome(monkeypatch):
    cat = catalog()
    monkeypatch.setattr(model_discovery, "read_oauth_token", lambda: None)
    monkeypatch.setattr(gemini_client, "discover_agy_models", lambda: [])
    monkeypatch.setattr(model_discovery, "load_local_gemini_models", lambda: [])
    started = asyncio.Event()

    async def blocked(force=False):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(codex_client, "discover_codex_models", blocked)
    task = asyncio.create_task(model_discovery.refresh(cat))
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert set(cat.outcomes) == set(model_discovery.PROVIDERS)
    assert cat.outcomes["codex"]["status"] == "skipped"
    assert "cancelled" in cat.outcomes["codex"]["detail"]
    assert codex_rows(cat)[0]["value"] == "codex-old"
    assert cat._codex_refreshing == 0


async def test_malformed_live_response_uses_valid_cache_in_all_mode(monkeypatch):
    cat = catalog()
    monkeypatch.setattr(model_discovery, "read_oauth_token", lambda: None)
    monkeypatch.setattr(gemini_client, "discover_agy_models", lambda: [])
    monkeypatch.setattr(model_discovery, "load_local_gemini_models", lambda: [])
    monkeypatch.setattr(model_discovery, "load_local_codex_models",
                        lambda: [{"value": "codex-saved", "label": "Saved"}])

    async def malformed(force=False):
        return [{"value": None, "label": "Broken"}]

    monkeypatch.setattr(codex_client, "discover_codex_models", malformed)
    result = await model_discovery.refresh(cat)
    assert result["outcomes"]["codex"]["status"] == "cached"
    assert codex_rows(cat)[0]["value"] == "codex-saved"


@pytest.mark.parametrize("value, expected", [
    ("gemini:claude-sonnet-5-5-low", True),
    ("gemini:gpt-oss-120b-medium", True),
    ("gemini:gemini-3.8-flash-high", False),
    ("claude-sonnet-5-5", False),
])
def test_exogoo_selector_is_only_the_proxied_claude_and_gpt_pool(value, expected):
    assert gemini_client.is_exogoo_selector(value) is expected


def test_antigravity_proxied_claude_and_gpt_rows_are_named_exogoo_when_served():
    cat = model_discovery.ModelCatalog([
        {"group": "Antigravity (agy)", "models": [
            {"value": "gemini:gemini-4-argon-high", "label": "Gemini 4 Argon (High)"},
            {"value": "gemini:claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
            {"value": "gemini:gpt-oss-120b-medium", "label": "GPT-OSS 120B (Medium)"},
        ]},
    ])
    served = {m["value"]: m["label"] for m in model_discovery.runtime_groups(cat)[0]["models"]}
    assert served["gemini:claude-opus-5-5-high"] == "ExoGoo · Claude Opus 5.5 (High)"
    assert served["gemini:gpt-oss-120b-medium"] == "ExoGoo · GPT-OSS 120B (Medium)"
    assert served["gemini:gemini-4-argon-high"] == "Gemini 4 Argon (High)"
    # The catalog keeps the provider's own name, and re-serving does not stack the prefix.
    assert cat.groups[0]["models"][1]["label"] == "Claude Opus 5.5 (High)"
    again = {m["value"]: m["label"] for m in model_discovery.runtime_groups(cat)[0]["models"]}
    assert again == served
