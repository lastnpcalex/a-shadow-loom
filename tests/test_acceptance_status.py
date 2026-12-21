import pytest
from unittest.mock import AsyncMock

from exo.validation.acceptance_status import evaluate_acceptance, publish_passing_report, read_published_report


IDENTITY = {"commit": "abc", "tested_source_sha256": "123"}


def test_only_passing_source_stable_report_can_publish(tmp_path):
    target = tmp_path / "acceptance" / "report.json"
    for report in (
        {"passed": False, "source_unchanged": True, "source": IDENTITY},
        {"passed": True, "source_unchanged": False, "source": IDENTITY},
        {"passed": True, "source_unchanged": True, "source": {}},
    ):
        with pytest.raises(ValueError):
            publish_passing_report(report, target)
    report = {"passed": True, "source_unchanged": True, "source": IDENTITY}
    assert publish_passing_report(report, target) == target
    assert read_published_report(target) == report


def test_acceptance_is_verified_only_on_three_way_identity_match():
    report = {"passed": True, "source_unchanged": True, "source": IDENTITY}
    assert evaluate_acceptance(report, IDENTITY, IDENTITY)["state"] == "verified"
    assert evaluate_acceptance(report, {**IDENTITY, "commit": "new"}, IDENTITY)["state"] == "stale"
    assert evaluate_acceptance(report, IDENTITY, {**IDENTITY, "commit": "old"})["state"] == "stale"
    assert evaluate_acceptance(report, IDENTITY, None)["state"] == "unverified"
    assert evaluate_acceptance(None, IDENTITY, IDENTITY)["state"] == "unverified"


def test_source_identity_covers_formal_portable_context_inputs(tmp_path, monkeypatch):
    import subprocess
    from exo.validation.acceptance_status import source_identity

    (tmp_path / "formal" / "portable_context").mkdir(parents=True)
    model = tmp_path / "formal" / "portable_context" / "Model.lean"
    cases = tmp_path / "formal" / "portable_context" / "cases.json"
    model.write_text("def version := 1", encoding="utf-8")
    cases.write_text('{"version": 1}', encoding="utf-8")

    def fake_run(args, **_kwargs):
        if args[1] == "ls-files":
            return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")
        return subprocess.CompletedProcess(args, 0, stdout="deadbeef\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    before = source_identity(tmp_path)["tested_source_sha256"]
    model.write_text("def version := 2", encoding="utf-8")
    after_model = source_identity(tmp_path)["tested_source_sha256"]
    cases.write_text('{"version": 2}', encoding="utf-8")
    after_cases = source_identity(tmp_path)["tested_source_sha256"]
    assert before != after_model != after_cases


@pytest.mark.asyncio
async def test_main_reports_the_identity_captured_at_startup(monkeypatch):
    import json
    import server

    monkeypatch.setattr(server, "_STARTUP_SOURCE_IDENTITY", IDENTITY)
    response = await server.api_build_identity()
    assert json.loads(response.body)["source"] == IDENTITY


def test_source_identity_covers_uncommitted_modules_and_check_inventory(tmp_path, monkeypatch):
    import subprocess
    from exo.validation.acceptance_status import source_identity

    def fake_run(args, **_kwargs):
        value = b"operator_nrol.py\0extensions/example/server.py\0" if args[1] == "ls-files" else "deadbeef\n"
        return subprocess.CompletedProcess(args, 0, stdout=value)

    monkeypatch.setattr(subprocess, "run", fake_run)
    previous = source_identity(tmp_path)["tested_source_sha256"]
    for name in ("static/chat/permissions.js", "static/ui/model-controls.js",
                 "tests/suites.toml", "formal/projects.toml", "tools/check.py",
                 "requirements-test.txt", ".github/workflows/checks.yml", "operator_nrol.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        for text in ("first", "changed"):
            path.write_text(text, encoding="utf-8")
            current = source_identity(tmp_path)["tested_source_sha256"]
            assert current != previous, name
            previous = current
    # A standalone extension's implementation is outside core acceptance.
    external = tmp_path / "extensions/example/server.py"
    external.parent.mkdir(parents=True)
    external.write_text("extension change", encoding="utf-8")
    assert source_identity(tmp_path)["tested_source_sha256"] == previous


@pytest.mark.parametrize("relative", [
    "exo/workspace/new_stage.py", "tests/test_new_stage.py",
    "tests/new_oracle.test.cjs", "tools/new_check.py",
], ids=["backend", "python-test", "node-test", "checker"])
def test_untracked_core_edits_invalidate_acceptance(tmp_path, monkeypatch, relative):
    import subprocess
    from exo.validation.acceptance_status import source_identity

    def fake_run(args, **kwargs):
        # Git has not seen this new source yet; discovery must cover it.
        return subprocess.CompletedProcess(args, 0, stdout=b"" if args[1] == "ls-files" else "fixture-head\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    before = source_identity(tmp_path)
    source = tmp_path / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("first source version\n", encoding="utf-8")
    accepted = source_identity(tmp_path)
    assert accepted != before, "Adding core source must invalidate the old identity"
    report = {"passed": True, "source_unchanged": True, "source": accepted}
    assert evaluate_acceptance(report, accepted, accepted)["state"] == "verified"
    source.write_text("changed source version\n", encoding="utf-8")
    assert evaluate_acceptance(report, source_identity(tmp_path), accepted)["state"] == "stale"
    source.unlink()
    assert source_identity(tmp_path) == before

    # Personal workspaces remain outside core-source discovery.
    personal = tmp_path / "ExoHome" / "personal.py"
    personal.parent.mkdir()
    personal.write_text("personal workspace content\n", encoding="utf-8")
    assert source_identity(tmp_path) == before


@pytest.mark.asyncio
async def test_admin_requires_report_checkout_and_running_main_to_match(monkeypatch):
    import json
    import admin_server

    report = {"passed": True, "source_unchanged": True, "source": IDENTITY}
    response = type("Response", (), {
        "status_code": 200,
        "json": lambda self: {"source": IDENTITY},
    })()
    monkeypatch.setattr(admin_server, "source_identity", lambda: IDENTITY)
    monkeypatch.setattr(admin_server, "read_published_report", lambda: report)
    monkeypatch.setattr(admin_server, "_get_instance", AsyncMock(return_value=response))
    result = await admin_server.api_acceptance()
    assert json.loads(result.body)["state"] == "verified"


def test_admin_renders_acceptance_as_a_distinct_operator_status():
    from pathlib import Path

    html = Path("static/admin/index.html").read_text(encoding="utf-8")
    js = Path("static/admin/admin.js").read_text(encoding="utf-8")
    assert 'id="acceptance-state"' in html
    assert "accepted ${short(data.tested_source)}" in js
    assert "data.state === 'verified'" in js
