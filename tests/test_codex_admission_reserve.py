"""Codex admission uses the observed window and reserves auto-loaded AGENTS.md."""
from exo.context import replay_budget
from exo.providers import codex_client


async def test_unknown_codex_model_uses_observed_250k_window():
    capacity, source = await replay_budget.context_capacity("codex-gpt-6.1-sol", "codex")
    assert capacity == 250_000
    assert "Codex fallback" in source


async def test_runtime_window_still_wins_over_fallback():
    capacity, source = await replay_budget.context_capacity("codex-gpt-6.1-sol", "codex", runtime_context=128_000)
    assert (capacity, source) == (128_000, "harness runtime context")


def test_project_docs_follow_repo_root_to_cwd_and_global(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "AGENTS.md").write_text("GLOBAL", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    repo = tmp_path / "repo"
    sub = repo / "pkg"
    sub.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / "AGENTS.md").write_text("ROOT", encoding="utf-8")
    (sub / "AGENTS.md").write_text("SUB", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("OUTSIDE-REPO", encoding="utf-8")
    text = codex_client._codex_project_doc_text(sub)
    assert text.index("GLOBAL") < text.index("ROOT") < text.index("SUB")
    assert "OUTSIDE-REPO" not in text


def test_project_docs_are_capped_like_codex(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    (tmp_path / ".git").mkdir()
    (tmp_path / "AGENTS.md").write_text("x" * 100_000, encoding="utf-8")
    assert len(codex_client._codex_project_doc_text(tmp_path)) == codex_client._CODEX_PROJECT_DOC_MAX_BYTES


def test_app_user_input_sends_images_as_local_image_items():
    text_item = {"type": "text", "text": "look at this"}
    assert codex_client._app_user_input("look at this") == [text_item]
    assert codex_client._app_user_input("look at this", ["/abs/photo.png"]) == [
        text_item,
        {"type": "localImage", "path": "/abs/photo.png"},
    ]
