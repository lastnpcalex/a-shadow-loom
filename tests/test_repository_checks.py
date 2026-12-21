"""The check entry point must fail on missing coverage and stale proof evidence."""
from pathlib import Path
import json
import os
import subprocess
import sys
import threading
import time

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


def test_logged_checks_stream_before_exit_and_decode_split_unicode(tmp_path, capsys):
    release = tmp_path / "release"
    log = tmp_path / "output.log"
    code = ("import pathlib,sys,time; print('ready',flush=True); "
            "sys.stdout.buffer.write(bytes([226,156]));sys.stdout.buffer.flush(); "
            f"release=pathlib.Path({str(release)!r}); "
            "\nwhile not release.exists(): time.sleep(.01)\n"
            "sys.stdout.buffer.write(bytes([148,13,10]));sys.stdout.buffer.flush()")
    errors = []
    def run():
        try:
            check.execute([sys.executable, "-c", code], log_path=log, timeout=5)
        except BaseException as error:
            errors.append(error)
    thread = threading.Thread(target=run)
    thread.start()
    observed = ""
    try:
        deadline = time.monotonic() + 3
        while "ready\n" not in observed and time.monotonic() < deadline:
            time.sleep(.02)
            observed += capsys.readouterr().out
        assert "ready\n" in observed
        assert thread.is_alive(), "Progress must arrive before the child exits"
    finally:
        release.write_text("go", encoding="utf-8")
        thread.join(8)
    assert not thread.is_alive()
    assert errors == []
    assert "\u2714\n" in capsys.readouterr().out
    assert log.read_bytes().endswith(bytes([226, 156, 148, 13, 10]))


def test_logged_check_retains_failure_output(tmp_path, capsys):
    log = tmp_path / "failure.log"
    with pytest.raises(subprocess.CalledProcessError) as error:
        check.execute([sys.executable, "-c", "import sys;print('failure evidence',flush=True);sys.exit(7)"],
                      log_path=log)
    assert error.value.returncode == 7
    assert "failure evidence" in log.read_text(encoding="utf-8")
    assert "failure evidence" in capsys.readouterr().out


def test_logged_check_timeout_stops_its_descendants(tmp_path):
    import psutil
    log = tmp_path / "timeout.log"
    child_pid = tmp_path / "child.pid"
    code = ("import subprocess,sys,time,pathlib; "
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
            "creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)); "
            f"pathlib.Path({str(child_pid)!r}).write_text(str(p.pid)); "
            "print('before timeout',flush=True);time.sleep(60)")
    with pytest.raises(subprocess.TimeoutExpired):
        check.execute([sys.executable, "-c", code], log_path=log, timeout=2)
    assert "before timeout" in log.read_text(encoding="utf-8")
    pid = int(child_pid.read_text())
    deadline = time.monotonic() + 2
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
            return
        time.sleep(.02)
    assert not psutil.pid_exists(pid), "The timed-out check left a running descendant"


def test_case_deadline_records_actual_pytest_phase_and_fails(tmp_path):
    case = tmp_path / "test_stalled.py"
    case.write_text("import time\ndef test_stalled():\n    time.sleep(60)\n", encoding="utf-8")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    env = {**os.environ, "LOOM_CHECK_EVIDENCE": str(evidence), "PYTHONUNBUFFERED": "1"}
    with pytest.raises(TimeoutError, match=r"test_stalled.*phase=call"):
        check.execute([sys.executable, "-m", "pytest", str(case), "-p", "tools.pytest_diagnostics",
                       "-p", "no:cacheprovider", f"--confcutdir={tmp_path}", "-q"],
                      env=env, timeout=15, case_timeout=.5,
                      log_path=evidence / "output.log", progress_path=evidence / "cases.jsonl")
    events = [json.loads(line) for line in (evidence / "cases.jsonl").read_text().splitlines()]
    assert events[0]["event"] == "start"
    assert any(event["phase"] == "call" for event in events)
    assert not any(event["event"] == "finish" for event in events)


def test_case_deadline_checks_completed_events_even_when_observed_together(tmp_path):
    events = tmp_path / "cases.jsonl"
    now = time.monotonic()
    events.write_text("\n".join(json.dumps(event) for event in [
        {"event": "start", "nodeid": "completed-too-slowly", "phase": "setup", "monotonic": now - 4},
        {"event": "finish", "nodeid": "completed-too-slowly", "phase": "finished", "monotonic": now - 1},
    ]) + "\n", encoding="utf-8")
    with pytest.raises(TimeoutError, match="completed-too-slowly.*phase=finished"):
        check.execute([sys.executable, "-c", "pass"], case_timeout=2,
                      log_path=tmp_path / "output.log", progress_path=events)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows tree cleanup fallback")
def test_taskkill_failure_reaps_direct_child_and_preserves_original_deadline(monkeypatch, tmp_path, capsys):
    real_popen = subprocess.Popen
    processes = []
    def popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        processes.append(process)
        return process
    def fail_taskkill(*args, **kwargs):
        raise subprocess.TimeoutExpired("taskkill", 10)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", fail_taskkill)
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        check.execute([sys.executable, "-c", "import time;time.sleep(60)"],
                      timeout=.1, log_path=tmp_path / "output.log")
    assert caught.value.timeout == .1, "Cleanup must not replace the original deadline"
    assert processes[0].poll() is not None
    assert "cleanup was not fully confirmed" in capsys.readouterr().err


def test_case_deadline_drains_finish_written_at_process_exit(monkeypatch, tmp_path):
    events = tmp_path / "cases.jsonl"
    now = time.monotonic()
    class ExitingProcess:
        returncode = 0
        def poll(self):
            events.write_text("\n".join(json.dumps(event) for event in [
                {"event": "start", "nodeid": "finish-at-exit", "phase": "setup", "monotonic": now - 4},
                {"event": "finish", "nodeid": "finish-at-exit", "phase": "finished", "monotonic": now - 1},
            ]) + "\n", encoding="utf-8")
            return 0
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: ExitingProcess())
    with pytest.raises(TimeoutError, match="finish-at-exit.*phase=finished"):
        check.execute(["controlled-exiting-check"], case_timeout=2,
                      log_path=tmp_path / "output.log", progress_path=events)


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
