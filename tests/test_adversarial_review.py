"""Deterministic negative controls for probabilistic adversarial review."""
import json
from pathlib import Path
import subprocess

import pytest
from tools.adversarial_review import capture, unchanged, assess, review_evidence, MODEL


def snapshot():
    return {"files": {"server.py": {"lines": 50, "sha256": "synthetic"}}}


def run(result=None):
    text = json.dumps(result or {"verdict": "clean", "coverage": ["server.py"], "limitations": [], "findings": []})
    return {"run_id": "r", "status": "completed", "pid": None,
            "model_attestation": {"status": "verified", "effective_model": MODEL, "verification_level": "harness"},
            "review_evidence": {"trace_complete": True, "tool_calls": 2, "tool_errors": 0,
                                "tool_names": ["Read"], "successful_reads": ["review.diff", "code/server.py"]},
            "result": {"text": text, "result": {"result_text": text}}}


def test_clean_review_is_distinct_from_findings_and_runtime_failure():
    assert assess(run(), snapshot())["passed"]
    failed = run()
    failed.update(status="failed", error="quota exceeded")
    assert assess(failed, snapshot())["status"] == "unavailable"
    finding = {"severity": "high", "path": "server.py", "line": 12, "description": "race", "reproduce": "parallel clicks"}
    found = assess(run({"verdict": "findings", "coverage": ["server.py"], "limitations": [], "findings": [finding]}), snapshot())
    assert not found["passed"] and found["status"] == "findings"


@pytest.mark.parametrize("change", ["configured", "other_model", "live_pid", "malformed", "empty_coverage", "unknown_path", "bool_line"])
def test_review_cannot_pass_without_identity_scope_and_evidence(change):
    row = run()
    if change == "configured":
        row["model_attestation"]["verification_level"] = "launch_config"
    elif change == "other_model":
        row["model_attestation"]["effective_model"] = "claude-sonnet-4-6"
    elif change == "live_pid":
        row["pid"] = 123
    elif change == "malformed":
        row["result"]["result"]["result_text"] = "looks good"
    else:
        value = json.loads(row["result"]["text"])
        if change == "empty_coverage":
            value["coverage"] = []
        elif change == "unknown_path":
            value["coverage"] = ["secret.txt"]
        else:
            value.update(verdict="findings", findings=[{"severity": "high", "path": "server.py", "line": True,
                                                        "description": "x", "reproduce": "y"}])
        row["result"]["result"]["result_text"] = json.dumps(value)
    assert not assess(row, snapshot())["passed"]


def test_partial_clean_coverage_cannot_satisfy_acceptance():
    scope = snapshot()
    scope["files"]["other.py"] = {"lines": 10}
    result = assess(run(), scope)
    assert result["status"] == "incomplete_review" and not result["passed"]


def test_final_answer_is_not_confused_with_accumulated_progress():
    row = run()
    final = row["result"]["text"]
    row["result"].update(text="Reading files..." + final, result={"result_text": "```json\n" + final + "\n```"})
    assert assess(row, snapshot())["passed"]
    row["result"].pop("result")
    assert not assess(row, snapshot())["passed"]


@pytest.mark.parametrize("bad", ["no_trace", "too_many_calls", "errors", "shell", "unread_file", "limitations"])
def test_clean_prose_cannot_override_host_recorded_evidence(bad):
    row = run()
    evidence = row["review_evidence"]
    if bad == "no_trace":
        row.pop("review_evidence")
    elif bad == "too_many_calls":
        evidence["tool_calls"] = 25
    elif bad == "errors":
        evidence["tool_errors"] = 2
    elif bad == "shell":
        evidence["tool_names"].append("Bash")
    elif bad == "unread_file":
        evidence["successful_reads"] = ["review.diff"]
    else:
        value = json.loads(row["result"]["text"])
        value["limitations"] = ["Could not finish reading"]
        row["result"]["result"]["result_text"] = json.dumps(value)
    assert not assess(row, snapshot())["passed"]


def test_read_evidence_requires_success_and_literal_input_path(tmp_path):
    def stored(kind, **fields):
        return {"event_kind": kind, "payload": fields}
    events = [stored("tool_start", tool_id="r", name="Read"),
              stored("tool_input_delta", tool_id="r", json=json.dumps({"file_path": "code/server.py"})),
              stored("tool_result", tool_id="r", is_error=False)]
    evidence = review_evidence(events, tmp_path)
    assert evidence["successful_reads"] == ["code/server.py"] and evidence["tool_calls"] == 1
    events[-1]["payload"]["is_error"] = True
    assert not review_evidence(events, tmp_path)["successful_reads"]
    assert not review_evidence(events, tmp_path, scan_limit=3)["trace_complete"]


def test_stale_cached_protocol_is_probed_before_one_mutation(monkeypatch):
    import httpx
    from exo.mcp import mcp_loom_agents as control
    calls = []
    def handle(request):
        calls.append((request.method, request.url.scheme))
        if request.url.scheme == "http":
            raise httpx.ConnectError("fixture changed to TLS", request=request)
        return httpx.Response(200, json={"run_id": "one-child"})
    factory = httpx.Client
    monkeypatch.setattr(control, "_protocols", {"1234": "http"})
    monkeypatch.setattr(control.httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(handle), **kw))
    assert control._post("1234", "/api/agent-runs/r/cancel")["run_id"] == "one-child"
    assert calls == [("GET", "http"), ("GET", "https"), ("POST", "https")]


def test_capture_freezes_current_code_and_detects_edits(tmp_path):
    root, out = tmp_path / "repo", tmp_path / "inputs"
    root.mkdir()
    out.mkdir()
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    (root / "a.py").write_text("before\n")
    subprocess.run(["git", "add", "a.py"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "base"],
                   cwd=root, check=True, capture_output=True)
    (root / "a.py").write_text("after\n")
    (root / "new[1].py").write_text("new_selected_file\n")
    (root / "new1.py").write_text("unselected_secret_control\n")
    scope = capture(root, "HEAD", ["a.py", "new[1].py"], out)
    assert unchanged(root, scope) and (out / "code/a.py").read_text() == "after\n"
    assert "+after" in (out / "review.diff").read_text()
    assert "+new_selected_file" in (out / "review.diff").read_text()
    assert "unselected_secret_control" not in (out / "review.diff").read_text()
    (root / "a.py").write_text("later\n")
    assert not unchanged(root, scope)
    for path in ("../a.py", "config.json", ".git/config"):
        with pytest.raises(ValueError):
            capture(root, "HEAD", [path], out)
    for path in (str(root / "a.py"), "missing.py"):
        with pytest.raises(ValueError):
            capture(root, "HEAD", [path], out)
    with pytest.raises(ValueError):
        capture(root, "--help", ["a.py"], out)
    with pytest.raises(ValueError):
        capture(root, "HEAD", ["a.py"] * 41, out)


@pytest.mark.parametrize("stable,exit_code", [(False, 0), (True, 1), (True, 0)])
def test_cli_checks_source_drift_and_worker_exit(tmp_path, monkeypatch, stable, exit_code):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    output = tmp_path / "review"
    monkeypatch.setattr(runner, "capture", lambda *a: snapshot())
    monkeypatch.setattr(runner, "unchanged", lambda *a: stable)
    def worker(*a, **kw):
        (output / "worker.json").write_text(json.dumps({"status": "reviewed_clean", "passed": True}))
        return SimpleNamespace(returncode=exit_code)
    monkeypatch.setattr(runner.subprocess, "run", worker)
    expected = stable and exit_code == 0
    assert runner.main(["--base", "HEAD", "--path", "server.py", "--output-dir", str(output)]) == (0 if expected else 1)
    assert json.loads((output / "report.json").read_text())["passed"] is expected


@pytest.mark.parametrize("stable,exit_code", [(False, 0), (True, 1), (True, 0)])
def test_preflight_strips_raw_review_and_requires_stable_worker(tmp_path, monkeypatch, stable, exit_code):
    from types import SimpleNamespace
    import tools.lifecycle_preflight as runner
    def worker(*a, **kw):
        destination = tmp_path / "adversarial"
        destination.mkdir()
        (destination / "report.json").write_text(json.dumps({"passed": True, "source_unchanged": stable,
            "status": "reviewed_clean", "raw_result": "source-derived text", "review": {"claims": "private to artifact"}}))
        return SimpleNamespace(returncode=exit_code)
    monkeypatch.setattr(runner.subprocess, "run", worker)
    result = runner.run_adversarial_stage("HEAD", ["server.py"], tmp_path)
    assert result["passed"] is (stable and exit_code == 0)
    assert "raw_result" not in result and "review" not in result


def test_preflight_review_runs_only_after_checks_and_blocks_failed_publish(tmp_path, monkeypatch):
    import tools.lifecycle_preflight as runner
    monkeypatch.setattr(runner, "source_identity", lambda: {"commit": "fixture"})
    monkeypatch.setattr(runner, "run_stage", lambda *a: {"passed": True})
    calls = []
    monkeypatch.setattr(runner, "run_adversarial_stage", lambda *a: calls.append(a) or {"passed": False, "status": "findings"})
    flags = ["--adversarial-review", "--review-base", "HEAD~1", "--review-path", "server.py"]
    assert runner.main(flags + ["--output-dir", str(tmp_path / "reviewed")]) == 1
    report = json.loads((tmp_path / "reviewed/report.json").read_text())
    assert calls and report["planned_stages"][-1] == "adversarial" and not report["passed"]
    calls.clear()
    monkeypatch.setattr(runner, "run_stage", lambda *a: {"passed": False})
    assert runner.main(flags + ["--output-dir", str(tmp_path / "failed")]) == 1
    assert not calls
    with pytest.raises(SystemExit):
        runner.main(["--adversarial-review"])
