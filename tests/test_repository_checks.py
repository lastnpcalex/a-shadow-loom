"""The check entry point must fail on missing coverage and stale proof evidence."""
from pathlib import Path

import pytest

from tools import check


def suite(*files):
    return {"description": "Disposable test suite", "native": False, "files": list(files)}


def test_test_inventory_rejects_missing_stale_and_duplicate_entries(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_example.py").write_text("", encoding="utf-8")
    (tests / "example.test.cjs").write_text("", encoding="utf-8")
    assert len(check.inventory_errors(tmp_path, {})) == 2
    suites = {"core": suite("tests/test_example.py", "tests/example.test.cjs")}
    assert check.inventory_errors(tmp_path, suites) == []
    suites["other"] = suite("tests/test_example.py", "tests/test_missing.py")
    errors = check.inventory_errors(tmp_path, suites)
    assert any("multiple suites" in e for e in errors)
    assert any("Missing or invalid" in e for e in errors)


def test_proof_inventory_requires_all_projects(tmp_path):
    project = tmp_path / "formal/example"
    project.mkdir(parents=True)
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.33.1", encoding="utf-8")
    assert check.proof_errors(tmp_path, {}) == ["Unclassified proof project: example"]
    assert check.proof_errors(tmp_path, {"example": {"oracles": []}}) == []


def test_proof_comparison_rejects_drift_and_missing_output(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "ROOT", tmp_path)
    (tmp_path / "expected.json").write_bytes(b"[]\n")
    generated = tmp_path / "generated.json"
    with pytest.raises(RuntimeError, match="drift"):
        check.compare_oracles(tmp_path, [{"path": "expected.json"}], generated)
    generated.write_bytes(b"[]\n")
    check.compare_oracles(tmp_path, [{"path": "expected.json"}], generated)
    generated.write_bytes(b"[1]\n")
    with pytest.raises(RuntimeError, match="drift"):
        check.compare_oracles(tmp_path, [{"path": "expected.json"}], generated)
    assert (tmp_path / "expected.json").read_bytes() == b"[]\n"


def test_native_suite_cannot_be_selected_without_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(check, "load_inventory", lambda: {"native": {**suite(), "native": True}})
    with pytest.raises(ValueError, match="--native"):
        check.test_suites(["native"])


def test_repository_test_and_proof_inventory_is_complete():
    assert check.inventory_errors(check.ROOT, check.load_inventory()) == []
    assert check.proof_errors(check.ROOT, check.load_proofs()) == []


def test_agent_maps_have_no_missing_local_targets():
    assert check.layout_errors(check.ROOT) == []


def test_agent_map_audit_rejects_missing_and_broken_navigation(tmp_path):
    (tmp_path / "INDEX.md").write_text("[missing](absent.md)\n", encoding="utf-8")
    errors = check.layout_errors(tmp_path)
    assert any("Missing agent navigation" in error for error in errors)
    assert any("Broken agent navigation" in error for error in errors)


@pytest.mark.parametrize("folder", ["tests", "formal", "tools", "extensions", "search_space"])
def test_agent_map_audit_checks_every_required_folder(tmp_path, folder):
    page = tmp_path / folder / "AGENTS.md"
    page.parent.mkdir()
    page.write_text("[missing](absent.md)\n", encoding="utf-8")
    assert f"Broken agent navigation: {folder}/AGENTS.md -> absent.md" in check.layout_errors(tmp_path)


def test_agent_map_audit_follows_linked_maps_without_looping(tmp_path):
    (tmp_path / "INDEX.md").write_text("[portal](portal/AGENTS.md)\n", encoding="utf-8")
    page = tmp_path / "portal" / "AGENTS.md"
    page.parent.mkdir()
    page.write_text("[self](AGENTS.md#again)\n[missing](absent.md)\n", encoding="utf-8")
    errors = check.layout_errors(tmp_path)
    assert errors.count("Broken agent navigation: portal/AGENTS.md -> absent.md") == 1


def test_agent_map_audit_rejects_resolved_external_seed_without_reading_it(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    seed = root / "exo" / "AGENTS.md"
    seed.parent.mkdir(parents=True)
    seed.write_text("local map", encoding="utf-8")
    outside = tmp_path / "outside" / "AGENTS.md"
    outside.parent.mkdir()
    outside.write_text("[missing](absent.md)", encoding="utf-8")
    resolve, read_text = Path.resolve, Path.read_text
    reads = []

    # Simulate a symlink target without requiring Windows symlink privileges.
    monkeypatch.setattr(Path, "resolve", lambda path, *a, **kw: outside if path == seed else resolve(path, *a, **kw))

    def observed_read(path, *args, **kwargs):
        reads.append(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observed_read)
    assert any(error.startswith("Agent navigation outside checkout:") for error in check.layout_errors(root))
    assert outside not in reads


def test_package_move_keeps_checkout_resource_paths(monkeypatch, tmp_path):
    from exo.core import config, model_registry
    from exo.paths import ROOT
    from exo.workspace.loom_agent_prompt import load_loom_agent_prompt
    import server

    monkeypatch.delenv("LOOM_DATA_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    # The global fixture replaces config_path to prevent writes to live config.
    # Verify its resource root without undoing that isolation boundary.
    assert config.ROOT == ROOT
    assert model_registry._catalog_path() == ROOT / "model_catalog.json"
    assert model_registry._overrides_path() == ROOT / "model_overrides.json"
    assert server.config is config.config
    assert "inside the active Loom instance" in load_loom_agent_prompt()


@pytest.mark.parametrize("name", ["mcp_loom_workspace", "mcp_loom_agents", "mcp_search_space", "mcp_state_cards", "mcp_web_tools"])
def test_packaged_mcp_entry_points_start_from_another_directory(tmp_path, name):
    import os
    import subprocess
    import sys
    from exo.paths import ROOT

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run([sys.executable, str(ROOT / "exo" / "mcp" / (name + ".py"))],
                            input="", capture_output=True, text=True, cwd=tmp_path, env=env, timeout=20)
    assert result.returncode == 0, result.stderr
