import pytest

from exo.core.media_contract import normalize_pin_name, request_digest, resolve_selection


def test_workspace_pin_shadows_global_and_is_snapshotted():
    workspace = {"anime": {"backend": "codex", "model": "native", "revision": 2,
                           "defaults": {"size": "large"}}}
    global_pins = {"anime": {"backend": "openrouter", "model": "vendor/model", "revision": 1}}
    selected = resolve_selection({"pin": " Anime "}, workspace, global_pins)
    workspace["anime"]["defaults"]["size"] = "small"
    assert selected["pin_scope"] == "workspace"
    assert selected["pin_revision"] == 2
    assert selected["defaults"] == {"size": "large"}
    assert resolve_selection({"pin": "anime"}, {}, global_pins)["backend"] == "openrouter"


@pytest.mark.parametrize("selector", [
    {}, {"pin": "x", "backend": "codex", "model": "m"},
    {"backend": "other", "model": "m"}, {"backend": "codex", "model": " m "},
])
def test_invalid_selectors_are_rejected(selector):
    with pytest.raises(ValueError):
        resolve_selection(selector, {}, {})


def test_digest_is_order_independent_and_rejects_non_json():
    assert request_digest({"a": 1, "b": 2}) == request_digest({"b": 2, "a": 1})
    assert request_digest({"a": 1}) != request_digest({"a": 2})
    with pytest.raises(ValueError):
        request_digest({"cost": float("nan")})


@pytest.mark.parametrize("name", ["", "../escape", "-leading", "nonascii-\u00e9", "x" * 65])
def test_pin_names_are_bounded_ascii(name):
    with pytest.raises(ValueError):
        normalize_pin_name(name)
