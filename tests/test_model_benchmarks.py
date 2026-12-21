"""Benchmark proxy: parsing, degradation and endpoint shape. No live extension."""
import asyncio
import json

import pytest

from exo.web import model_benchmarks as mb


@pytest.fixture(autouse=True)
def isolated_benchmark_cache(monkeypatch, tmp_path):
    """Never read or write the owner's real state directory."""
    monkeypatch.setattr(mb, "state_path", lambda *parts: tmp_path.joinpath(*parts))
    mb.reset_cache()
    yield
    mb.reset_cache()


@pytest.mark.parametrize('url,expected', [
    ('http://127.0.0.1:8775/', 'http://127.0.0.1:8775'),
    ('http://localhost:8127/dashboard/', 'http://localhost:8127'),
    ('https://localhost:8127/health?probe=1', 'https://localhost:8127'),
])
def test_registered_extension_url_keeps_valid_origin(monkeypatch, tmp_path, url, expected):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'dashboard': {'url': url}}))
    (tmp_path / 'registry.json').write_text(json.dumps({'extensions': {mb.EXTENSION_ID: str(manifest)}}))
    monkeypatch.setattr(mb, 'state_path', lambda *_: tmp_path)
    assert mb._extension_base_url() == expected


def test_split_row_names_the_measured_effort_and_variant():
    assert mb._split_row({"id": "gpt-6.1-sol-max", "aa": 55}) == {
        "id": "gpt-6.1-sol-max", "name": "gpt-6.1-sol-max", "aa": 55, "cost": None,
        "status": "dominated", "base": "gpt-6.1-sol", "effort": "max",
        "variant": "standard",
    }
    fallback = mb._split_row({"id": "claude-opus-5.5-xhigh-fb", "name": "Claude", "aa": 57,
                              "cost": 5.68, "status": "frontier"})
    assert (fallback["base"], fallback["effort"], fallback["variant"]) == (
        "claude-opus-5.5", "xhigh", "fallback")
    # A model that carries no effort in its id keeps the whole stem as its base.
    bare = mb._split_row({"id": "gemini-4-argon", "aa": 48})
    assert (bare["base"], bare["effort"]) == ("gemini-4-argon", "")


def test_unreachable_extension_degrades_instead_of_raising(monkeypatch):
    mb.reset_cache()

    def boom():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(mb, "_fetch", boom)
    first = asyncio.run(mb.leaderboard())
    assert first["available"] is False
    assert first["rows"] == []
    assert "connection refused" in first["reason"]


def test_last_good_numbers_survive_a_later_failure(monkeypatch):
    mb.reset_cache()
    monkeypatch.setattr(mb, "_fetch", lambda: {"available": True, "rows": [{"id": "x"}],
                                               "index_version": "v5.0"})
    good = asyncio.run(mb.leaderboard())
    assert good["available"] is True and good["index_version"] == "v5.0"

    # Force the cache stale, then break the extension: serve the old numbers.
    monkeypatch.setattr(mb.time, "monotonic", lambda: 10 ** 9)
    monkeypatch.setattr(mb, "_fetch", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    stale = asyncio.run(mb.leaderboard())
    assert stale["available"] is True
    assert stale["rows"] == [{"id": "x"}]
    assert stale["stale"] is True
    mb.reset_cache()


def test_persisted_numbers_survive_a_process_restart(monkeypatch, tmp_path):
    monkeypatch.setattr(mb, "_fetch", lambda: {"available": True, "rows": [{"id": "x"}],
                                               "index_version": "v5.0"})
    assert asyncio.run(mb.leaderboard())["available"] is True
    assert (tmp_path / "model-benchmarks" / "leaderboard.json").exists()

    # A fresh process (empty memory) with the extension still down.
    mb.reset_cache()
    monkeypatch.setattr(mb, "_fetch", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    stale = asyncio.run(mb.leaderboard())
    assert stale["available"] is True
    assert stale["stale"] is True
    assert stale["rows"] == [{"id": "x"}]


def test_an_empty_answer_does_not_erase_the_persisted_list(monkeypatch):
    monkeypatch.setattr(mb, "_fetch", lambda: {"available": True, "rows": [{"id": "x"}]})
    asyncio.run(mb.leaderboard())

    mb.reset_cache()
    monkeypatch.setattr(mb, "_fetch", lambda: {"available": True, "rows": []})
    stale = asyncio.run(mb.leaderboard())
    assert stale["available"] is True
    assert stale["stale"] is True
    assert stale["rows"] == [{"id": "x"}]


def test_benchmark_route_matches_the_picker_contract(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from exo.web.settings_model_routes import create_settings_model_router

    mb.reset_cache()
    monkeypatch.setattr(mb, "_fetch", lambda: {
        "available": True,
        "index_version": "v5.0",
        "cost_basis": "openrouter_actual",
        "cost_header": "OpenRouter $/M paid (3:1)",
        "rows": [mb._split_row({"id": "gpt-6.1-sol-max", "aa": 55, "cost": 2.86,
                                "status": "frontier"})],
        "reference": [],
    })

    app = FastAPI()
    app.include_router(create_settings_model_router(**{name: (lambda *a, **k: None)
                                                       for name in (
        "config", "loom_instances", "model_registry", "model_discovery",
        "openrouter_client", "goose_client", "cache_is_stale_fn",
        "get_local_models_cache_fn", "get_vision_models_cache_fn",
        "refresh_local_models_cache_fn", "refresh_vision_models_cache_fn",
        "all_engines_cache_fresh_fn", "get_all_engines_cache_fn",
        "clear_all_engines_cache_fn", "get_all_engines_refresh_lock_fn",
        "refresh_all_engines_cache_fn", "with_openrouter_models_fn",
        "sync_disk_models_fn", "save_model_configs_fn", "load_model_configs_fn",
        "normalized_config_dict_fn", "resolve_llama_server_exe_fn",
        "openrouter_model_projection_fn", "get_model_catalog_fn",
        "visible_cc_models_fn", "dream_available_cached_fn", "describe_image_fn")},
        kv_quant_options=[]))

    response = TestClient(app).get("/api/model-benchmarks")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["available"] is True
    row = body["rows"][0]
    assert row["status"] == "frontier" and row["effort"] == "max" and row["base"] == "gpt-6.1-sol"
    mb.reset_cache()


# Frozen copy of the live Pareto extension's AA v5.0 leaderboard (id, aa, cost, status),
# so selector matching is checked against the real schema without the extension.
V5_ROWS = [
    ('claude-fable-5.2-max', 65.0, 11.0725, 'frontier'),
    ('claude-fable-5.2-xhigh', 62.0, 11.0725, 'dominated'),
    ('claude-fable-5.2-high', 62.0, 11.0725, 'dominated'),
    ('gpt-6.2-astra-max', 62.0, 11.2481, 'dominated'),
    ('gpt-6.2-astra-xhigh', 62.0, 11.2481, 'dominated'),
    ('gemini-4-neon-xhigh', 61.0, 3.9455, 'frontier'),
    ('gemini-4-carbon-high', 60.0, 3.0892, 'frontier'),
    ('gemini-4-neon-high', 60.0, 3.9455, 'dominated'),
    ('gpt-6.2-astra-high', 60.0, 11.2481, 'dominated'),
    ('gemini-4-carbon-medium', 58.0, 3.0892, 'dominated'),
    ('claude-opus-5.5-max-fb', 58.0, 5.6838, 'dominated'),
    ('gpt-6.2-sol-max', 57.0, 2.8137, 'dent'),
    ('gpt-6.2-sol-xhigh', 57.0, 2.8137, 'dent'),
    ('claude-opus-5.5-xhigh-fb', 57.0, 5.6838, 'dominated'),
    ('gpt-6.2-astra-medium', 57.0, 11.2481, 'dominated'),
    ('gpt-6-astra-max', 57.0, 14.4346, 'dominated'),
    ('claude-fable-5.2-medium', 56.0, 11.0725, 'dominated'),
    ('gpt-6.1-sol-max', 55.0, 2.864, 'dominated'),
    ('gemini-4-neon-medium', 55.0, 3.9455, 'dominated'),
    ('gemini-4-hydrogen-xhigh', 54.0, 2.032, 'dent'),
    ('claude-sonnet-5.5-max-fb', 54.0, 2.9126, 'dominated'),
    ('gemini-4-carbon-low', 54.0, 3.0892, 'dominated'),
    ('claude-fable-5.2-low', 54.0, 11.0725, 'dominated'),
    ('gpt-6.2-sol-high', 52.0, 2.8137, 'dominated'),
    ('gpt-6.1-sol-xhigh', 52.0, 2.864, 'dominated'),
    ('claude-opus-5.5-high-fb', 52.0, 5.6838, 'dominated'),
    ('gpt-6.1-terra-max', 51.0, 1.343, 'frontier'),
    ('gemini-4-hydrogen-high', 51.0, 2.032, 'dominated'),
    ('gpt-6.1-sol-high', 50.0, 2.864, 'dominated'),
    ('claude-sonnet-5.5-xhigh-fb', 50.0, 2.9126, 'dominated'),
    ('gemini-4-argon-high', 50.0, 2.9538, 'dominated'),
    ('claude-fable-5.1-max-fb', 49.0, 13.4388, 'dominated'),
    ('gpt-6.2-sol-medium', 48.0, 2.8137, 'dominated'),
    ('claude-opus-5.5-medium-fb', 48.0, 5.6838, 'dominated'),
    ('kimi-k3.1-pro', 46.0, 2.7241, 'dominated'),
    ('gpt-6.1-sol-medium', 46.0, 2.864, 'dominated'),
    ('gpt-6.2-astra-low', 46.0, 11.2481, 'dominated'),
    ('gpt-6.1-terra-xhigh', 45.0, 1.343, 'dominated'),
    ('gemini-4-neon-low', 44.0, 3.9455, 'dominated'),
    ('qwen4-max', 43.0, 1.202, 'dent'),
    ('gpt-6.1-terra-high', 42.0, 1.343, 'dominated'),
    ('gemini-4-hydrogen-medium', 41.0, 2.032, 'dominated'),
    ('claude-sonnet-5.5-high-fb', 41.0, 2.9126, 'dominated'),
    ('gpt-6.1-terra-medium', 38.0, 1.343, 'dominated'),
    ('claude-haiku-5.5-max', 36.0, 0.2014, 'frontier'),
    ('gpt-6.2-sol-low', 35.0, 2.8137, 'dominated'),
    ('gpt-6.1-sol-low', 35.0, 2.864, 'dominated'),
    ('claude-opus-5.5-low-fb', 35.0, 5.6838, 'dominated'),
    ('claude-haiku-5.5-xhigh', 34.0, 0.2014, 'dominated'),
    ('grok-4.7-xhigh', 34.0, 2.2539, 'dominated'),
    ('deepseek-v4.1-flash-1017', 32.0, 0.1558, 'frontier'),
    ('glm-5.3-max', 32.0, 0.932, 'dominated'),
    ('gemini-3.8-flash-high', 31.0, 1.2289, 'dominated'),
    ('claude-haiku-5.5-high', 30.0, 0.2014, 'dominated'),
    ('gpt-6.1-terra-nonreasoning', 30.0, 1.343, 'dominated'),
    ('claude-sonnet-5.5-medium-fb', 30.0, 2.9126, 'dominated'),
    ('gpt-6.1-terra-low', 29.0, 1.343, 'dominated'),
    ('glm-5.3-flash', 28.0, 0.1379, 'frontier'),
    ('gpt-6-luna-max', 28.0, 0.148, 'dominated'),
    ('gemini-4-hydrogen-low', 27.0, 2.032, 'dominated'),
    ('claude-sonnet-5.5-low-fb', 25.0, 2.9126, 'dominated'),
    ('qwen3.8-27b', 20.0, 0.5639, 'dominated'),
]


def v5_board() -> dict:
    return {
        "available": True,
        "index_version": "v5.0",
        "rows": [mb._split_row({"id": i, "aa": aa, "cost": cost, "status": status})
                 for i, aa, cost, status in V5_ROWS],
    }


@pytest.mark.parametrize("selector,key", [
    ("opus[1m]", "opus"),
    ("claude-opus-5-5[1m]", "claude-opus-5-5"),
    ("claude-opus-5.5", "claude-opus-5-5"),
    ("codex-gpt-6.1-sol", "gpt-6-1-sol"),
    ("gemini:gemini-4-argon-high", "gemini-4-argon-high"),
    ("gemini:claude-opus-5-5-high", "claude-opus-5-5-high"),
    ("goose:auto:openrouter:moonshotai/kimi-k3.1-pro", "kimi-k3-1-pro"),
    ("goose:openrouter:deepseek/deepseek-v4.1-flash-1017", "deepseek-v4-1-flash-1017"),
    ("openrouter:z-ai/glm-5.3-flash", "glm-5-3-flash"),
    ("goose:llama:Qwen3.8_27B", "qwen3-8-27b"),
    ("--Odd..Name__", "odd-name"),
])
def test_bench_key_matches_the_picker_normalizer(selector, key):
    assert mb.bench_key(selector) == key


@pytest.mark.parametrize("selector,effort,row_id", [
    # Claude: dynamic aliases, dash/dot versions, [1m], fallback-only rows.
    ("opus", None, "claude-opus-5.5-max-fb"),
    ("opus[1m]", None, "claude-opus-5.5-max-fb"),
    ("sonnet", None, "claude-sonnet-5.5-max-fb"),
    ("haiku", None, "claude-haiku-5.5-max"),
    ("claude-opus-5-5", None, "claude-opus-5.5-max-fb"),
    ("claude-sonnet-5-5[1m]", None, "claude-sonnet-5.5-max-fb"),
    ("claude-haiku-5-5", "max", "claude-haiku-5.5-max"),
    ("claude-haiku-5-5", "high", "claude-haiku-5.5-high"),
    ("claude-fable-5-2", "max", "claude-fable-5.2-max"),
    ("claude-fable-5-1", None, "claude-fable-5.1-max-fb"),
    # Codex: `codex-` prefix; no effort picks the best measured row.
    ("codex-gpt-6.2-astra", None, "gpt-6.2-astra-max"),
    ("codex-gpt-6.2-sol", None, "gpt-6.2-sol-max"),
    ("codex-gpt-6.1-sol", "max", "gpt-6.1-sol-max"),
    ("codex-gpt-6.1-terra", "max", "gpt-6.1-terra-max"),
    ("codex-gpt-6.1-terra", "medium", "gpt-6.1-terra-medium"),
    # Antigravity Gemini: the selector's effort suffix is exact.
    ("gemini:gemini-4-neon-xhigh", None, "gemini-4-neon-xhigh"),
    ("gemini:gemini-4-hydrogen-low", None, "gemini-4-hydrogen-low"),
    ("gemini:gemini-4-hydrogen-xhigh", "xhigh", "gemini-4-hydrogen-xhigh"),
    ("gemini:gemini-4-argon-high", None, "gemini-4-argon-high"),
    ("gemini:gemini-4-argon-high", "medium", "gemini-4-argon-high"),  # the route's suffix wins
    ("gemini:gemini-4-carbon-low", None, "gemini-4-carbon-low"),
    # ExoGoo routes measure the proxied model at the named effort.
    ("gemini:claude-opus-5-5-high", None, "claude-opus-5.5-high-fb"),
    ("gemini:claude-sonnet-5-5-max", None, "claude-sonnet-5.5-max-fb"),
    # OpenRouter / Goose: rows without an effort dimension match any requested effort.
    ("goose:openrouter:deepseek/deepseek-v4.1-flash-1017", "max", "deepseek-v4.1-flash-1017"),
    ("openrouter:z-ai/glm-5.3-flash", "xhigh", "glm-5.3-flash"),
    ("goose:auto:openrouter:moonshotai/kimi-k3.1-pro", None, "kimi-k3.1-pro"),
    ("openrouter:z-ai/glm-5.3", None, "glm-5.3-max"),
])
def test_v5_selectors_match_their_real_rows(selector, effort, row_id):
    index = mb.BenchmarkIndex(v5_board()["rows"])
    row = index.match(selector, effort)
    assert row is not None and row["id"] == row_id, (selector, row)
    source = next(r for r in V5_ROWS if r[0] == row_id)
    assert (row["aa"], row["cost"], row["status"]) == source[1:]


@pytest.mark.parametrize("selector,effort", [
    # A measured sibling effort must never lend its score to an unmeasured effort.
    ("gemini:gemini-4-argon-medium", None),
    ("gemini:gemini-4-argon-low", None),
    ("codex-gpt-6.2-astra", "minimal"),
    ("codex-gpt-6.2-sol", "minimal"),
    # Legacy generations absent from the board stay unmeasured (no prefix matching).
    ("claude-opus-4-5", None),
    ("claude-opus-5", None),
    ("codex-gpt-5.6-sol", None),
    ("gemini:gemini-3.8-flash-medium", None),
    ("goose:llama:Qwen3.8-27B.gguf", None),
])
def test_unmeasured_selectors_do_not_borrow_scores(selector, effort):
    assert mb.BenchmarkIndex(v5_board()["rows"]).match(selector, effort) is None


def test_family_alias_resolves_newest_version_numerically():
    rows = [mb._split_row({"id": i, "aa": aa, "cost": 1.0, "status": "dominated"})
            for i, aa in (("claude-opus-5.9-high", 70), ("claude-opus-5.10-high", 50),
                          ("claude-opus-4.12-high", 90), ("claude-opus-5.10-low", 40))]
    index = mb.BenchmarkIndex(rows)
    # 5.10 > 5.9 > 4.12 by (major, minor), regardless of AA or string order.
    assert index.resolve_alias("opus") == "claude-opus-5-10"
    assert index.match("opus[1m]")["id"] == "claude-opus-5.10-high"
    assert index.match("opus", "low")["id"] == "claude-opus-5.10-low"
    assert index.match("sonnet") is None


def test_standard_row_beats_fallback_twin_at_the_same_effort():
    rows = [mb._split_row({"id": "novel-7-high-fb", "aa": 80, "cost": 2.0, "status": "frontier"}),
            mb._split_row({"id": "novel-7-high", "aa": 70, "cost": 2.0, "status": "dominated"})]
    assert mb.BenchmarkIndex(rows).match("novel-7-high")["id"] == "novel-7-high"
    assert mb.BenchmarkIndex(list(reversed(rows))).match("novel-7")["id"] == "novel-7-high"


def test_board_rows_accepts_proxy_and_legacy_shapes_and_status_projection():
    rows = mb.board_rows({
        "rows": [{"id": "alpha-2-high", "base": "alpha-2", "effort": "high", "aa": 60, "status": "curated"}],
        "models": [{"model": "beta-3", "aa": 40, "cost": 0.5, "status": "frontier"}],
    })
    assert [(r["id"], r["base"], r["effort"]) for r in rows] == [
        ("alpha-2-high", "alpha-2", "high"), ("beta-3", "beta-3", "")]
    index = mb.BenchmarkIndex(rows)
    assert index.top_aa == 60.0
    assert mb.pareto_status(index.match("alpha-2-high")) == "dominated"
    assert mb.pareto_status(index.match("openrouter:acme/beta-3")) == "frontier"
    assert mb.pareto_status(None) == "unranked"
    assert not mb.BenchmarkIndex(mb.board_rows({"available": False, "rows": []}))
