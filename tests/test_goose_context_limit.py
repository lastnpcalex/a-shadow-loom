"""A goose session must be told the context window Loom already knows.

Goose leaves ``model_config_json.context_limit`` null when its own provider
inventory carries no window for a model (several newer OpenRouter entries), and
then renders a nonsense "tokens remaining" figure in the turn context. Loom's
catalogue has the real value, so hand it over at spawn time.

The catalogue is never allowed to supply a local window: llama-server's served
n_ctx varies per launch and per instance.
"""

import pytest

from exo.core import model_context
from exo.providers import goose_client

pytestmark = pytest.mark.usefixtures('shipped_model_registry')


def test_openrouter_window_comes_from_the_catalogue():
    assert model_context.goose_context_limit("openrouter", "z-ai/glm-5.3-flash") == 1_310_720


@pytest.mark.parametrize(
    "selector",
    [
        "z-ai/glm-5.2",
        "openrouter:z-ai/glm-5.2",
        "goose:openrouter:z-ai/glm-5.2",
    ],
)
def test_selector_wrappers_resolve_to_the_same_window(selector):
    assert model_context.goose_context_limit("openrouter", selector) == 1_000_000


@pytest.mark.parametrize("backend", ["llama", "dream", "local"])
def test_local_backends_never_take_a_catalogue_window(backend):
    """A catalogue value here would override llama-server's real served n_ctx."""
    assert model_context.goose_context_limit(backend, "z-ai/glm-5.2") is None


def test_unknown_model_returns_none_rather_than_guessing():
    assert model_context.goose_context_limit("openrouter", "nobody/nothing-9") is None
    assert model_context.goose_context_limit("openrouter", "") is None


def test_goose_env_hands_openrouter_the_window(monkeypatch):
    monkeypatch.delenv("GOOSE_CONTEXT_LIMIT", raising=False)
    env = goose_client._goose_env("goose:openrouter:z-ai/glm-5.3-flash")
    assert env["GOOSE_CONTEXT_LIMIT"] == "1310720"


def test_goose_env_overstates_not_from_a_stale_environment_value(monkeypatch):
    """A stale ambient limit must not survive into another model's turn."""
    monkeypatch.setenv("GOOSE_CONTEXT_LIMIT", "9999999")
    env = goose_client._goose_env("goose:openrouter:z-ai/glm-5.2")
    assert env["GOOSE_CONTEXT_LIMIT"] == "1000000"


def test_goose_env_leaves_unknown_models_unset(monkeypatch):
    monkeypatch.delenv("GOOSE_CONTEXT_LIMIT", raising=False)
    env = goose_client._goose_env("goose:openrouter:nobody/nothing-9")
    assert "GOOSE_CONTEXT_LIMIT" not in env


def test_a_switch_is_only_in_session_when_the_window_does_not_shrink():
    """Downshifts must take the preparation path; Loom cannot size a native session."""
    assert goose_client.can_switch_model_in_session(
        "goose:openrouter:z-ai/glm-5.2", "goose:openrouter:z-ai/glm-5.3-flash"
    ) is True
    assert goose_client.can_switch_model_in_session(
        "goose:openrouter:z-ai/glm-5.3-flash", "goose:openrouter:z-ai/glm-5.2"
    ) is False
    # Unknown windows (local llama-server capacity, unlisted models) cannot prove
    # fit, and a backend change is not retargetable at all.
    assert goose_client.can_switch_model_in_session(
        "goose:openrouter:z-ai/glm-5.3-flash", "goose:openrouter:nobody/nothing-9"
    ) is False
    assert goose_client.can_switch_model_in_session(
        "goose:openrouter:z-ai/glm-5.3-flash",
        "goose:llama:Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
    ) is False


def test_in_place_model_switch_narrows_a_stale_session_window(tmp_path, monkeypatch):
    """A switch must be able to lower the stored window, not only raise it."""
    import json
    import sqlite3
    from contextlib import closing

    db_path = tmp_path / "sessions.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model_config_json TEXT)")
        conn.execute(
            "INSERT INTO sessions VALUES ('s1', ?)",
            (json.dumps({"model_name": "big-model", "context_limit": 1_310_720}),),
        )
        conn.commit()
    monkeypatch.setattr(goose_client, "_find_goose_sessions_db", lambda: db_path)

    # Resume-style sync never lowers a larger stored window.
    assert goose_client._sync_goose_session_context_limit("s1", 1_000_000) is False
    # A model switch needs the new model's real window.
    assert goose_client._sync_goose_session_context_limit("s1", 1_000_000, exact=True) is True
    with closing(sqlite3.connect(db_path)) as conn:
        stored = json.loads(
            conn.execute("SELECT model_config_json FROM sessions WHERE id='s1'").fetchone()[0]
        )
    assert stored["context_limit"] == 1_000_000
    assert stored["model_name"] == "big-model"
