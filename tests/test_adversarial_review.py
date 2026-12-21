"""Deterministic negative controls for probabilistic adversarial review."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
from tools.adversarial_review import capture, unchanged, inputs_unchanged, assess, review_evidence, review_task, digest, MODEL

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def snapshot():
    return {"files": {"server.py": {"lines": 50, "sha256": "synthetic"}},
            "diff": {"lines": 3, "sha256": "synthetic-diff"}}


def run(result=None):
    text = json.dumps(result or {"verdict": "clean", "coverage": ["server.py"], "limitations": [], "findings": []})
    return {"run_id": "r", "status": "completed", "pid": None,
            "model_attestation": {"status": "verified", "effective_model": MODEL, "verification_level": "harness"},
            "review_evidence": {"schema_version": 2, "trace_complete": True, "tool_calls": 2, "tool_errors": 0,
                                "tool_names": ["Read"], "successful_reads": ["review.diff", "code/server.py"],
                                "verified_reads": {"review.diff": {"lines": 3, "sha256": "synthetic-diff", "ranges": [[1,3]]},
                                    "code/server.py": {"lines": 50, "sha256": "synthetic", "ranges": [[1,50]]}}},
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


def test_scope_notes_cannot_override_missing_inputs_or_forbidden_tools():
    value = {"verdict":"clean","coverage":["server.py"],"limitations":[],
             "scope_notes":["Native execution is outside this static review"],"findings":[]}
    row = run(value)
    assert assess(row, snapshot())["passed"]
    row["review_evidence"]["verified_reads"]["code/server.py"]["ranges"] = [[1,1]]
    assert not assess(row, snapshot())["passed"]
    row = run(value)
    row["review_evidence"]["tool_names"].append("ReportFindings")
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
    (tmp_path / "code").mkdir()
    (tmp_path / "code/server.py").write_text("print('actual bytes')\n", encoding="utf-8")
    def stored(kind, **fields):
        return {"event_kind": kind, "payload": fields}
    events = [stored("tool_start", tool_id="r", name="Read"),
              stored("tool_input_delta", tool_id="r", json=json.dumps({"file_path": "code/server.py"})),
              stored("tool_result", tool_id="r", is_error=False, content="     1→print('actual bytes')")]
    evidence = review_evidence(events, tmp_path)
    assert evidence["successful_reads"] == ["code/server.py"] and evidence["tool_calls"] == 1
    events[-1]["payload"]["is_error"] = True
    assert not review_evidence(events, tmp_path)["successful_reads"]
    assert not review_evidence(events, tmp_path, scan_limit=3)["trace_complete"]


def _source_fixture(tmp_path):
    (tmp_path / "code").mkdir()
    contents = {"code/server.py": [f"line_{i}" for i in range(1, 11)], "review.diff": ["diff", "actual change"]}
    for path, lines in contents.items():
        (tmp_path / path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    scope = {"files": {"server.py": {"lines": 10, "sha256": digest((tmp_path / "code/server.py").read_bytes())}},
             "diff": {"lines": 2, "sha256": digest((tmp_path / "review.diff").read_bytes())}}
    return contents, scope


def _read_events(identity, path, lines, first=1, last=None, separator="→"):
    last = len(lines) if last is None else last
    return [
        {"event_kind": "tool_start", "payload": {"tool_id": identity, "name": "Read"}},
        {"event_kind": "tool_input_delta", "payload": {"tool_id": identity,
            "json": json.dumps({"file_path": path, "offset": first, "limit": 220})}},
        {"event_kind": "tool_result", "payload": {"tool_id": identity, "is_error": False,
            "content": "\n".join(f"{n:6}{separator}{lines[n-1]}" for n in range(first, last+1))}},
    ]


def test_actual_bytes_and_split_overlapping_reads_establish_full_coverage(tmp_path):
    contents, scope = _source_fixture(tmp_path)
    events = _read_events("diff", "review.diff", contents["review.diff"], separator="\t")
    events += _read_events("first", "code/server.py", contents["code/server.py"], 1, 6)
    events += _read_events("last", "code/server.py", contents["code/server.py"], 5, 10)
    row = run()
    row["review_evidence"] = review_evidence(events, tmp_path)
    result = assess(row, scope)
    assert result["passed"] and result["incomplete_inputs"] == []
    assert row["review_evidence"]["verified_reads"]["code/server.py"]["ranges"] == [[1,10]]


@pytest.mark.parametrize("corruption", ["missing_result", "provisional", "unrecorded", "wrong_bytes", "truncated",
                                          "missing_line", "outside_request", "changed_hash", "unfinished", "reused_id"])
def test_read_requests_and_clean_prose_cannot_replace_delivered_bytes(tmp_path, corruption):
    contents, scope = _source_fixture(tmp_path)
    events = _read_events("diff", "review.diff", contents["review.diff"])
    source = _read_events("source", "code/server.py", contents["code/server.py"])
    if corruption == "missing_result":
        source[-1]["payload"].pop("content")
    elif corruption in {"provisional", "unrecorded"}:
        source[-1]["payload"]["provisional" if corruption == "provisional" else "outcome_recorded"] = corruption == "provisional"
    elif corruption == "wrong_bytes":
        source[-1]["payload"]["content"] = source[-1]["payload"]["content"].replace("line_5", "other content")
    elif corruption == "truncated":
        source[-1]["payload"]["content"] = "     1→line_1\n[output truncated]"
    elif corruption == "missing_line":
        source[-1]["payload"]["content"] = source[-1]["payload"]["content"].replace("     5→line_5\n", "")
    elif corruption == "outside_request":
        source[1]["payload"]["json"] = json.dumps({"file_path":"code/server.py","offset":9,"limit":1})
    elif corruption == "changed_hash":
        scope["files"]["server.py"]["sha256"] = "different snapshot"
    elif corruption == "unfinished":
        source.pop()
    elif corruption == "reused_id":
        source += _read_events("source", "code/server.py", contents["code/server.py"])
    row = run()
    row["review_evidence"] = review_evidence(events + source, tmp_path)
    result = assess(row, scope)
    assert not result["passed"] and result["status"] == "incomplete_review"


def test_finding_citation_requires_observed_source_line(tmp_path):
    contents, scope = _source_fixture(tmp_path)
    events = _read_events("diff", "review.diff", contents["review.diff"])
    events += _read_events("source", "code/server.py", contents["code/server.py"], 1, 4)
    finding = {"severity":"high","path":"server.py","line":8,"description":"claimed defect","reproduce":"trigger"}
    row = run({"verdict":"findings","coverage":["server.py"],"limitations":[],"findings":[finding]})
    row["review_evidence"] = review_evidence(events, tmp_path)
    result = assess(row, scope)
    assert result["status"] == "unverified_findings" and not result["passed"]
    assert result["unverified_citations"] == [{"path":"server.py","line":8}]


def test_one_line_reads_cannot_certify_full_source(tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    (code / "server.py").write_text("".join(f"value_{i} = {i}\n" for i in range(1, 51)), encoding="utf-8")
    (tmp_path / "review.diff").write_text("first\nsecond\nthird\n", encoding="utf-8")
    events = []
    for identity, path, text in (("diff", "review.diff", "first"), ("code", "code/server.py", "value_1 = 1")):
        events.extend([
            {"event_kind": "tool_start", "payload": {"tool_id": identity, "name": "Read"}},
            {"event_kind": "tool_input_delta", "payload": {"tool_id": identity,
                "json": json.dumps({"file_path": path, "offset": 1, "limit": 1})}},
            {"event_kind": "tool_result", "payload": {"tool_id": identity, "is_error": False,
                "content": f"     1→{text}"}},
        ])
    row = run()
    row["review_evidence"] = review_evidence(events, tmp_path)
    scope = {"files":{"server.py":{"lines":50,"sha256":digest((code / "server.py").read_bytes())}},
             "diff":{"lines":3,"sha256":digest((tmp_path / "review.diff").read_bytes())}}
    result = assess(row, scope)
    assert not result["passed"] and "code/server.py" in result["incomplete_inputs"]
    assert row["review_evidence"]["verified_reads"]["code/server.py"]["sha256"] == scope["files"]["server.py"]["sha256"]
    full = _read_events("diff", "review.diff", ["first","second","third"])
    full += _read_events("code", "code/server.py", [f"value_{i} = {i}" for i in range(1,51)])
    row["review_evidence"] = review_evidence(full, tmp_path)
    assert assess(row, scope)["passed"], "the same real hashes must pass when all fifty lines are delivered"


@pytest.mark.parametrize("separator", ["\u2028", "\u0085", "\x0c"])
def test_unicode_separators_stay_inside_a_physical_read_line(tmp_path, monkeypatch, separator):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    root, inputs = tmp_path / "repo", tmp_path / "inputs"
    root.mkdir()
    inputs.mkdir()
    text = f"first{separator}second"
    (root / "note.md").write_text(text + "\n", encoding="utf-8")
    monkeypatch.setattr(runner.subprocess, "run", lambda argv, **kw:
        SimpleNamespace(stdout="a" * 40 if "rev-parse" in argv else b""))
    scope = runner.capture(root, "HEAD", ["note.md"], inputs, kind="writing")
    assert scope["files"]["note.md"]["lines"] == 1
    diff = (inputs / "review.diff").read_text(encoding="utf-8").split("\n")[:-1]
    assert "+" + text in diff
    events = _read_events("source", "code/note.md", [text]) + _read_events("diff", "review.diff", diff)
    row = run({"verdict":"clean","coverage":["note.md"],"limitations":[],"findings":[]})
    row["review_evidence"] = review_evidence(events, inputs)
    assert assess(row, scope)["passed"]


@pytest.mark.parametrize("after, expected", [(b"same", "LF -> EOF"), (b"same\r\n", "LF -> CRLF")])
def test_byte_only_line_ending_changes_remain_visible_in_diff(tmp_path, monkeypatch, after, expected):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    root, inputs = tmp_path / "repo", tmp_path / "inputs"
    root.mkdir()
    inputs.mkdir()
    (root / "a.py").write_bytes(after)
    def git(argv, **kw):
        return SimpleNamespace(stdout="a" * 40 if "rev-parse" in argv else b"a.py\0" if "ls-tree" in argv else b"same\n")
    monkeypatch.setattr(runner.subprocess, "run", git)
    scope = runner.capture(root, "HEAD", ["a.py"], inputs)
    assert expected in (inputs / "review.diff").read_text()
    assert scope["files"]["a.py"]["lines"] == 1


def test_missing_tool_identity_cannot_hide_forbidden_execution(tmp_path):
    contents, scope = _source_fixture(tmp_path)
    events = _read_events("diff", "review.diff", contents["review.diff"])
    events += _read_events("source", "code/server.py", contents["code/server.py"])
    events += [{"event_kind":"tool_start","payload":{"name":"Bash"}}]
    row = run()
    row["review_evidence"] = review_evidence(events, tmp_path)
    assert not assess(row, scope)["passed"]
    assert row["review_evidence"]["trace_errors"] == 1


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
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True, creationflags=NO_WINDOW)
    (root / "a.py").write_text("before\n")
    subprocess.run(["git", "add", "a.py"], cwd=root, check=True, capture_output=True, creationflags=NO_WINDOW)
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "base"],
                   cwd=root, check=True, capture_output=True, creationflags=NO_WINDOW)
    (root / "a.py").write_text("after\n")
    (root / "new[1].py").write_text("new_selected_file\n")
    (root / "new1.py").write_text("unselected_secret_control\n")
    scope = capture(root, "HEAD", ["a.py", "new[1].py"], out)
    assert unchanged(root, scope) and (out / "code/a.py").read_text() == "after\n"
    assert "+after" in (out / "review.diff").read_text()
    assert "+new_selected_file" in (out / "review.diff").read_text()
    assert "unselected_secret_control" not in (out / "review.diff").read_text()
    assert inputs_unchanged(out, scope)
    frozen = out / "code/a.py"
    before = frozen.read_bytes()
    frozen.write_bytes(b"changed frozen input\n")
    assert not inputs_unchanged(out, scope)
    frozen.write_bytes(before)
    diff = out / "review.diff"
    before = diff.read_bytes()
    diff.write_bytes(before + b"tampered diff\n")
    assert not inputs_unchanged(out, scope)
    diff.write_bytes(before)
    (out / "manifest.json").write_text("{}")
    assert not inputs_unchanged(out, scope)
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
    with pytest.raises(ValueError, match="unique"):
        capture(root, "HEAD", ["a.py", "./a.py"], out)


@pytest.mark.parametrize("stable,exit_code", [(False, 0), (True, 1), (True, 0)])
def test_cli_checks_source_drift_and_worker_exit(tmp_path, monkeypatch, stable, exit_code):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    output = tmp_path / "review"
    monkeypatch.setattr(runner, "capture", lambda *a, **kw: snapshot())
    monkeypatch.setattr(runner, "unchanged", lambda *a: stable)
    monkeypatch.setattr(runner, "inputs_unchanged", lambda *a: True)
    def worker(*a, **kw):
        (output / "worker.json").write_text(json.dumps({"status": "reviewed_clean", "passed": True}))
        return SimpleNamespace(returncode=exit_code)
    monkeypatch.setattr(runner.subprocess, "run", worker)
    expected = stable and exit_code == 0
    assert runner.main(["--base", "HEAD", "--path", "server.py", "--output-dir", str(output)]) == (0 if expected else 1)
    assert json.loads((output / "report.json").read_text())["passed"] is expected


def test_cli_rejects_changed_frozen_inputs_even_when_worker_claims_clean(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    output = tmp_path / "review"
    monkeypatch.setattr(runner, "capture", lambda *a, **kw: snapshot())
    monkeypatch.setattr(runner, "unchanged", lambda *a: True)
    monkeypatch.setattr(runner, "inputs_unchanged", lambda *a: False)
    def worker(*a, **kw):
        (output / "worker.json").write_text(json.dumps({"status":"reviewed_clean","passed":True}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(runner.subprocess, "run", worker)
    assert runner.main(["--base","HEAD","--path","server.py","--output-dir",str(output)]) == 1
    assert json.loads((output / "report.json").read_text())["inputs_unchanged"] is False


def test_writing_review_uses_specific_criteria_without_execution_authority():
    scope = snapshot()
    scope.update(kind="writing", criteria="Challenge internal consistency and unsupported numerical claims")
    task = review_task(scope)
    assert "Review writing" in task and scope["criteria"] in task
    assert "Do not edit, execute commands, access network/history, or delegate" in task
    assert "Page through ALL lines" in task


@pytest.mark.parametrize("flags", [0, 0x08000000])
def test_every_review_git_and_worker_launch_uses_platform_flags(tmp_path, monkeypatch, flags):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("changed\n")
    calls = []
    def command(argv, **kw):
        calls.append((argv, kw))
        if argv[0] == "git":
            if "rev-parse" in argv:
                return SimpleNamespace(stdout="a" * 40 + "\n")
            if "ls-tree" in argv:
                return SimpleNamespace(stdout=b"a.py\0")
            return SimpleNamespace(stdout=b"original\n")
        destination = Path(kw["env"]["LOOM_REVIEW_OUTPUT"])
        destination.write_text(json.dumps({"status":"reviewed_clean","passed":True}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(runner, "ROOT", root)
    monkeypatch.setattr(runner, "_WINDOWS_NO_WINDOW", flags)
    monkeypatch.setattr(runner.subprocess, "run", command)
    output = tmp_path / "review"
    assert runner.main(["--base","HEAD","--path","a.py","--output-dir",str(output)]) == 0
    assert len(calls) == 4
    assert all(kw["creationflags"] == flags for _, kw in calls)


def test_impossible_full_read_budget_is_rejected_before_worker_launch(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import tools.adversarial_review as runner
    root, out = tmp_path / "repo", tmp_path / "inputs"
    root.mkdir()
    out.mkdir()
    (root / "large.py").write_text("value = 1\n" * 5000)
    def git(argv, **kw):
        assert argv[0] == "git", "inference must not be launched"
        return SimpleNamespace(stdout="a" * 40 if "rev-parse" in argv else b"")
    monkeypatch.setattr(runner.subprocess, "run", git)
    with pytest.raises(ValueError, match="read budget"):
        runner.capture(root, "HEAD", ["large.py"], out)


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
