"""Curated model pickers: validation, projection and revisioned persistence.

HTTP cases go through Main's real routes and an isolated SQLite database. The
catalog is Main's own projection; only the Dream sidecar probe is fixed so the
test does not depend on a running sidecar.
"""
import asyncio

import pytest

from exo.core import database as db
from exo.core import model_picker
import server

CATALOG = [
    {"group": "Anthropic", "models": [
        {"value": "sonnet", "label": "Sonnet (latest)"},
        {"value": "claude-sonnet-5-5[1m]", "label": "Sonnet 5.5 (1M)", "effort": "medium"},
    ]},
    {"group": "ChatGPT Codex (codex)", "models": [
        {"value": "codex-gpt-6.1-sol", "label": "GPT 6.1 Sol"},
    ]},
]


def prefs(**kw):
    return model_picker.validate({"schema_version": 1, **kw})


def test_uncurated_projection_keeps_provider_groups_minus_hidden():
    groups = model_picker.project(CATALOG, prefs(hidden=["sonnet", "codex-gpt-6.1-sol"]))
    assert [g["group"] for g in groups] == ["Anthropic"]  # empty group dropped
    assert [m["value"] for m in groups[0]["models"]] == ["claude-sonnet-5-5[1m]"]
    assert groups[0]["models"][0]["effort"] == "medium"


def test_curated_projection_orders_sections_and_keeps_catalog_rows():
    p = prefs(curated=True, sections=[
        {"id": "daily", "title": "Daily", "models": ["codex-gpt-6.1-sol", "claude-sonnet-5-5[1m]"]},
        {"id": "gone", "title": "Retired", "models": ["claude-opus-4-1"]},
    ])
    groups = model_picker.project(CATALOG, p)
    assert [g["group"] for g in groups] == ["Daily"]
    daily = groups[0]["models"]
    assert [m["value"] for m in daily] == ["codex-gpt-6.1-sol", "claude-sonnet-5-5[1m]"]
    # Catalog metadata survives; the harness section is reported, not renamed.
    assert daily[1] == {"value": "claude-sonnet-5-5[1m]", "label": "Sonnet 5.5 (1M)",
                        "effort": "medium", "source_group": "Anthropic"}
    view = model_picker.editor_view(CATALOG, p)
    assert [m["value"] for m in view["unassigned"]] == ["sonnet"]
    assert view["dormant"] == ["claude-opus-4-1"]


def test_default_effort_overrides_catalog_row_without_mutating_it():
    p = prefs(curated=True, sections=[
        {"id": "daily", "title": "Daily", "models": ["codex-gpt-6.1-sol", "claude-sonnet-5-5[1m]"]},
    ], efforts={"codex-gpt-6.1-sol": "high", "claude-sonnet-5-5[1m]": "max"})
    groups = model_picker.project(CATALOG, p)
    daily = groups[0]["models"]
    assert daily[0]["effort"] == "high"
    assert daily[1]["effort"] == "max"
    # The catalog ownership boundary holds: one projection cannot edit another.
    assert "effort" not in CATALOG[1]["models"][0]
    assert CATALOG[0]["models"][1]["effort"] == "medium"


def test_default_effort_applies_to_provider_groups_and_empty_fallback():
    plain = prefs(efforts={"codex-gpt-6.1-sol": "xhigh"})
    groups = model_picker.project(CATALOG, plain)
    assert groups[1]["models"][0]["effort"] == "xhigh"
    # A dormant-only curation falls back to provider groups; the default
    # effort still follows its selector into that fallback.
    fallback = prefs(curated=True, sections=[{"id": "gone", "title": "Gone", "models": ["old"]}],
                     efforts={"codex-gpt-6.1-sol": "low"})
    assert model_picker.project(CATALOG, fallback)[1]["models"][0]["effort"] == "low"


def test_display_label_and_note_override_only_the_projection():
    p = prefs(curated=True, sections=[
        {"id": "bench", "title": "Bench", "models": ["codex-gpt-6.1-sol", "claude-sonnet-5-5[1m]"]},
    ], labels={"codex-gpt-6.1-sol": "  AA 62 · Sol  ", "claude-sonnet-5-5[1m]": "AA 68 · Sonnet"},
       notes={"codex-gpt-6.1-sol": "ties Haiku 5.5"})
    # Whitespace is collapsed, so a pasted name does not break option layout.
    assert p["labels"]["codex-gpt-6.1-sol"] == "AA 62 · Sol"
    sol, sonnet = model_picker.project(CATALOG, p)[0]["models"]
    assert (sol["label"], sol["catalog_label"], sol["note"]) == (
        "AA 62 · Sol", "GPT 6.1 Sol", "ties Haiku 5.5")
    assert (sonnet["label"], sonnet["catalog_label"]) == ("AA 68 · Sonnet", "Sonnet 5.5 (1M)")
    assert "note" not in sonnet
    # Presentation only: the selector and the shared catalog stay untouched.
    assert sol["value"] == "codex-gpt-6.1-sol"
    assert CATALOG[1]["models"][0] == {"value": "codex-gpt-6.1-sol", "label": "GPT 6.1 Sol"}


def test_display_label_applies_to_provider_groups_and_empty_fallback():
    plain = prefs(labels={"sonnet": "AA 71 · Sonnet"}, notes={"sonnet": "daily driver"})
    first = model_picker.project(CATALOG, plain)[0]["models"][0]
    assert (first["label"], first["note"]) == ("AA 71 · Sonnet", "daily driver")
    # A dormant-only curation falls back to provider groups; the label still
    # follows its selector into that fallback.
    fallback = prefs(curated=True, sections=[{"id": "gone", "title": "Gone", "models": ["old"]}],
                     labels={"codex-gpt-6.1-sol": "AA 62 · Sol"})
    assert model_picker.project(CATALOG, fallback)[1]["models"][0]["label"] == "AA 62 · Sol"


def test_a_label_alone_keeps_a_dormant_reference_forgettable():
    p = prefs(labels={"claude-opus-4-1": "AA 70 · Opus"}, notes={"claude-opus-4-1": "older"})
    # A label never resurrects a selector that discovery no longer offers.
    assert model_picker.project(CATALOG, p) == CATALOG
    assert model_picker.editor_view(CATALOG, p)["dormant"] == ["claude-opus-4-1"]


def test_dormant_reference_returns_when_discovery_does():
    p = prefs(curated=True, sections=[{"id": "a", "title": "A", "models": ["new-model"]}])
    # Never an empty picker: until it returns, provider groups are shown.
    assert model_picker.project(CATALOG, p) == CATALOG
    rediscovered = CATALOG + [{"group": "Later", "models": [{"value": "new-model", "label": "New"}]}]
    assert [m["value"] for m in model_picker.project(rediscovered, p)[0]["models"]] == ["new-model"]


def test_sections_survive_turning_curation_off():
    p = prefs(curated=False, sections=[{"id": "a", "title": "A", "models": ["sonnet"]}])
    assert p["sections"][0]["models"] == ["sonnet"]
    assert [g["group"] for g in model_picker.project(CATALOG, p)] == ["Anthropic", "ChatGPT Codex (codex)"]


@pytest.mark.parametrize("bad", [
    [],
    {"schema_version": 2},
    {"curated": "yes"},
    {"order": "score"},
    {"benchmark_providers": "false"},
    {"sections": [{"id": "a", "title": "A", "models": ["x"]}, {"id": "a", "title": "B", "models": []}]},
    {"sections": [{"id": "a", "title": "A", "models": ["x"]}, {"id": "b", "title": "B", "models": ["x"]}]},
    {"sections": [{"id": "bad id", "title": "A", "models": []}]},
    {"sections": [{"id": "a", "title": "  ", "models": []}]},
    {"sections": [{"id": "a", "title": "A", "models": [""]}]},
    {"hidden": [3]},
    {"efforts": []},
    {"efforts": {"sonnet": "turbo"}},
    {"efforts": {3: "high"}},
    {"labels": []},
    {"labels": {"sonnet": ""}},
    {"labels": {"sonnet": "   "}},
    {"labels": {"sonnet": 7}},
    {"labels": {3: "Name"}},
    {"labels": {"sonnet": "x" * 81}},
    {"notes": "note"},
    {"notes": {"sonnet": "x" * 201}},
    {"sections": [{"id": f"s{i}", "title": "T", "models": []} for i in range(41)]},
])
def test_validation_rejects_malformed_preferences(bad):
    with pytest.raises(ValueError):
        model_picker.validate(bad)


@pytest.fixture
def fixed_dream(monkeypatch):
    async def dream():
        return True
    monkeypatch.setattr(server, "_dream_available_cached", dream)


async def test_save_and_reload_through_http(tmp_database, client, fixed_dream):
    first = (await client.get("/api/model-picker")).json()
    assert first["revision"] == 0 and first["preferences"]["curated"] is False
    assert first["groups"] == first["catalog"] == server._visible_cc_models(dream_available=True)
    some = first["catalog"][0]["models"][0]["value"]
    saved = await client.put("/api/model-picker", json={"revision": 0, "preferences": {
        "curated": True, "sections": [{"id": "mine", "title": "Mine", "models": [some]}]}})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["revision"] == 1
    assert body["groups"] == [{"group": "Mine", "section_id": "mine", "models": [
        {**first["catalog"][0]["models"][0], "source_group": first["catalog"][0]["group"]}]}]
    # The canonical catalog and launch routes are untouched by curation.
    assert (await client.get("/api/cc-models")).json() == first["catalog"]
    assert (await client.get("/api/model-picker")).json()["revision"] == 1


async def test_order_preferences_persist_with_curation(tmp_database, client, fixed_dream):
    first = (await client.get('/api/model-picker')).json()
    preferences = {**first['preferences'], 'order': 'benchmark', 'benchmark_providers': False}
    saved = await client.put('/api/model-picker', json={'revision': first['revision'], 'preferences': preferences})
    assert saved.status_code == 200
    loaded = (await client.get('/api/model-picker')).json()['preferences']
    assert loaded['order'] == 'benchmark'
    assert loaded['benchmark_providers'] is False


async def test_display_labels_round_trip_through_http(tmp_database, client, fixed_dream):
    first = (await client.get("/api/model-picker")).json()
    value = first["catalog"][0]["models"][0]["value"]
    catalog_label = next(m["label"] for g in first["catalog"] for m in g["models"]
                         if m["value"] == value)
    saved = await client.put("/api/model-picker", json={"revision": 0, "preferences": {
        "curated": True, "sections": [{"id": "bench", "title": "Bench", "models": [value]}],
        "labels": {value: "AA 62 · Best"}, "notes": {value: "ties Sonnet"}}})
    assert saved.status_code == 200, saved.text
    view = (await client.get("/api/model-picker")).json()
    row = view["groups"][0]["models"][0]
    assert (row["label"], row["catalog_label"], row["note"]) == (
        "AA 62 · Best", catalog_label, "ties Sonnet")
    # The catalog and every launch route keep the original name.
    assert (await client.get("/api/cc-models")).json() == first["catalog"]


async def test_concurrent_editors_conflict_instead_of_overwriting(tmp_database, client, fixed_dream):
    a = {"curated": False, "hidden": ["sonnet"]}
    b = {"curated": False, "hidden": ["opus"]}
    results = await asyncio.gather(
        client.put("/api/model-picker", json={"revision": 0, "preferences": a}),
        client.put("/api/model-picker", json={"revision": 0, "preferences": b}),
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409]
    winner = next(r for r in results if r.status_code == 200).json()
    loser = next(r for r in results if r.status_code == 409).json()
    # The losing editor sees exactly what won, at the current revision.
    assert loser["revision"] == winner["revision"] == 1
    assert loser["preferences"] == winner["preferences"]
    stale = await client.put("/api/model-picker", json={"revision": 0, "preferences": a})
    assert stale.status_code == 409


async def test_invalid_input_is_rejected_without_writing(tmp_database, client, fixed_dream):
    for body in ({"preferences": {}}, {"revision": True, "preferences": {}},
                 {"revision": 0, "preferences": {"hidden": "sonnet"}}):
        assert (await client.put("/api/model-picker", json=body)).status_code == 400
    assert (await client.get("/api/model-picker")).json()["revision"] == 0


async def test_unreadable_row_shows_defaults_but_still_guards_revision(tmp_database, client, fixed_dream):
    connection = await db.get_db()
    await connection.execute("INSERT INTO model_picker_preferences VALUES (1, 4, 'not json', 0)")
    await connection.commit()
    view = (await client.get("/api/model-picker")).json()
    assert view["revision"] == 4 and view["groups"] == view["catalog"]
    assert (await client.put("/api/model-picker", json={"revision": 0, "preferences": {}})).status_code == 409
    assert (await client.put("/api/model-picker", json={"revision": 4, "preferences": {}})).status_code == 200


def test_section_id_rejects_trailing_newline():
    with pytest.raises(ValueError):
        model_picker.validate({"sections": [{"id": "abc\n", "title": "A", "models": []}]})


def test_curation_that_loses_every_model_falls_back_to_provider_groups():
    p = prefs(curated=True, sections=[{"id": "a", "title": "A", "models": ["retired-model"]}])
    assert model_picker.empty_projection(CATALOG, p)
    assert [g["group"] for g in model_picker.project(CATALOG, p)] == [g["group"] for g in CATALOG]
    everything = prefs(hidden=[m["value"] for g in CATALOG for m in g["models"]])
    assert model_picker.project(CATALOG, everything) == CATALOG
    assert model_picker.project([], p) == []


async def test_saving_an_empty_picker_is_rejected(tmp_database, client, fixed_dream):
    catalog = (await client.get("/api/model-picker")).json()["catalog"]
    every = [m["value"] for g in catalog for m in g["models"]]
    response = await client.put("/api/model-picker", json={"revision": 0, "preferences": {"hidden": every}})
    assert response.status_code == 400 and "empty" in response.json()["detail"]
    curated_nothing = await client.put("/api/model-picker", json={"revision": 0, "preferences": {"curated": True}})
    assert curated_nothing.status_code == 400
    assert (await client.get("/api/model-picker")).json()["revision"] == 0
