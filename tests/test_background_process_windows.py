"""Guard every production process launch against recurring Windows console flashes.

Source coverage includes rarely exercised maintenance paths. Behavioral checks
verify real launch kwargs; these do not claim desktop focus/UI verification.
"""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
LAUNCHERS = {"run", "Popen", "call", "check_call", "check_output",
             "create_subprocess_exec", "create_subprocess_shell"}


def test_all_production_launch_sites_explicitly_suppress_windows_consoles():
    paths = sorted((ROOT / "exo").rglob("*.py"))
    paths += [ROOT / name for name in
              ("server.py", "admin_server.py", "instance_runtime.py", "cc_permission_hook.py")]
    paths += [ROOT / "tools" / name for name in
              ("check.py", "lifecycle_preflight.py", "permission_preflight.py", "adversarial_review.py")]
    failures = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            target = node.func
            # Cancellation can offload subprocess.run to a worker thread.
            if (ast.unparse(target) == "asyncio.to_thread" and node.args and
                    isinstance(node.args[0], ast.Attribute)):
                target = node.args[0]
            if target.attr not in LAUNCHERS:
                continue
            owner = ast.unparse(target.value)
            if owner not in {"subprocess", "asyncio"}:
                continue
            if owner == "asyncio" and target.attr not in {"create_subprocess_exec", "create_subprocess_shell"}:
                continue
            scope = node
            while not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                scope = parents[scope]
            source = ast.unparse(scope)
            # Some launchers build a platform-specific kwargs dict first.
            has_flags = any(k.arg == "creationflags" for k in node.keywords)
            has_flags |= any(k.arg is None for k in node.keywords) and "creationflags" in source
            has_no_window = any(marker in source for marker in
                                ("CREATE_NO_WINDOW", "134217728", "134218240"))
            # The workspace/validation modules share a module-level flag.
            for keyword in node.keywords:
                if keyword.arg == "creationflags" and isinstance(keyword.value, ast.Name):
                    for assignment in tree.body:
                        if (isinstance(assignment, ast.Assign) and
                                any(isinstance(t, ast.Name) and t.id == keyword.value.id
                                    for t in assignment.targets)):
                            has_no_window |= "CREATE_NO_WINDOW" in ast.unparse(assignment.value)
            if not has_flags or not has_no_window:
                failures.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        # Either conflicting flag cancels CREATE_NO_WINDOW, even when both are set.
        for node in ast.walk(tree):
            forbidden = {"DETACHED_PROCESS", "CREATE_NEW_CONSOLE"}
            if ((isinstance(node, ast.Attribute) and node.attr in forbidden) or
                    (isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in forbidden)):
                failures.append(f"{path.relative_to(ROOT)}:{node.lineno}: conflicting console flag")
    assert not failures, "Background launches may open consoles:\n" + "\n".join(failures)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_model_discovery_and_canvas_probe_pass_platform_flags(monkeypatch, platform):
    from exo.providers import gemini_client
    from exo.workspace import canvas_links

    calls = []
    def run(argv, **kwargs):
        calls.append(kwargs)
        if argv[1] == "models":
            return SimpleNamespace(returncode=0, stdout="")
        return SimpleNamespace(stdout=json.dumps({"Self": {"DNSName": "host.tail123.ts.net."}}))

    # Replace module references, avoiding changes to the interpreter's platform.
    monkeypatch.setattr(gemini_client, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(canvas_links, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(gemini_client, "_find_agy_exe", lambda: "agy")
    monkeypatch.setattr(canvas_links.shutil, "which", lambda _: "tailscale")
    monkeypatch.setattr(subprocess, "run", run)
    gemini_client.discover_agy_models()
    canvas_links.canvas_tailnet_url("example", "https", 3000)
    assert len(calls) == 2
    assert all(call["creationflags"] == (0x08000000 if platform == "win32" else 0) for call in calls)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console API")
def test_windowless_command_and_grandchild_have_no_console():
    code = "import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True,
                            text=True, check=True, timeout=10, creationflags=0x08000000)
    assert result.stdout.strip() == "0"
    # Exercise a shell wrapper, the shape used by installed Windows CLI shims.
    command = subprocess.list2cmdline([sys.executable, "-c", code])
    result = subprocess.run(command, shell=True, capture_output=True, text=True,
                            check=True, timeout=10, creationflags=0x08000000)
    assert result.stdout.strip() == "0"


@pytest.mark.parametrize("exit_code", [0, 7])
def test_check_runner_preserves_child_diagnostics(capsys, exit_code):
    from tools import check

    command = [sys.executable, "-c",
               f"import sys; print('child stdout'); print('child stderr', file=sys.stderr); sys.exit({exit_code})"]
    if exit_code:
        with pytest.raises(subprocess.CalledProcessError) as error:
            check.execute(command)
        assert error.value.returncode == exit_code
    else:
        check.execute(command)
    output = capsys.readouterr()
    if sys.platform == "win32":
        assert "child stdout\n" in output.out
        assert "child stderr\n" in output.out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows check-runner output")
def test_check_runner_handles_unicode_with_legacy_parent_encoding():
    child = "import sys; sys.stdout.buffer.write(bytes([226, 156, 148, 10]))"
    code = f"import sys; from tools.check import execute; execute([sys.executable, '-c', {child!r}])"
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
                            capture_output=True, timeout=20, creationflags=0x08000000)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert "\u2714".encode("utf-8") in result.stdout
