"""Repository checks shared by contributors, Loom agents, and CI.

Run from any directory with the project interpreter. Checks use disposable
state; native model calls remain separate, explicit opt-ins.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "tests/suites.toml"
PROOFS = ROOT / "formal/projects.toml"


def inventory_errors(root: Path, suites: dict) -> list[str]:
    """Require exactly one maintained suite for every repository test file."""
    discovered = {p.relative_to(root).as_posix() for pattern in
                  ("test_*.py", "*.test.cjs") for p in (root / "tests").rglob(pattern)}
    owners: dict[str, list[str]] = {}
    errors = []
    for name, suite in suites.items():
        if not suite.get("description") or type(suite.get("native")) is not bool:
            errors.append(f"Suite {name} needs a description and native boolean")
        for path in suite.get("files", []):
            owners.setdefault(path, []).append(name)
            if path not in discovered:
                errors.append(f"Missing or invalid test in {name}: {path}")
    errors += [f"Unclassified test: {path}" for path in sorted(discovered - owners.keys())]
    errors += [f"Test belongs to multiple suites: {path} ({', '.join(names)})"
               for path, names in sorted(owners.items()) if len(names) != 1]
    return errors


def proof_errors(root: Path, projects: dict) -> list[str]:
    discovered = {p.parent.relative_to(root / "formal").as_posix()
                  for p in (root / "formal").glob("*/lean-toolchain")}
    errors = [f"Unclassified proof project: {name}" for name in sorted(discovered - projects.keys())]
    for name, project in projects.items():
        folder = root / "formal" / name
        if name not in discovered:
            errors.append(f"Missing proof project: {name}")
        for oracle in project.get("oracles", []):
            for output in oracle["outputs"]:
                path = output["path"]
                if not (folder / path).is_file():
                    errors.append(f"Missing proof oracle: {name}/{path}")
    return errors


def load_inventory():
    return tomllib.loads(INVENTORY.read_text(encoding="utf-8"))["suite"]


def load_proofs():
    return tomllib.loads(PROOFS.read_text(encoding="utf-8"))["project"]


def layout_errors(root: Path) -> list[str]:
    """Keep agent navigation complete and its local links valid."""
    import re
    from urllib.parse import unquote
    root = root.resolve()
    required = ["INDEX.md", "AGENTS.md", "exo/AGENTS.md", "docs/AGENTS.md",
                "static/AGENTS.md", "tests/AGENTS.md", "formal/AGENTS.md",
                "tools/AGENTS.md", "extensions/AGENTS.md", "search_space/AGENTS.md"]
    required += [str(p.relative_to(root).parent / "AGENTS.md")
                 for p in (root / "exo").glob("*/__init__.py")]
    errors = [f"Missing agent navigation: {name}" for name in required if not (root/name).is_file()]
    maps = [*(root/name for name in required), *(root/"exo").rglob("AGENTS.md"),
            *(root/"docs").rglob("AGENTS.md"), *(root/"static").rglob("AGENTS.md")]
    seen = set()
    while maps:
        page = maps.pop().resolve()
        if page in seen:
            continue
        seen.add(page)
        if not page.is_relative_to(root):
            errors.append(f"Agent navigation outside checkout: {page}")
            continue
        if not page.is_file():
            continue
        for match in re.finditer(r"\]\((?:<([^>]+)>|([^\s)]+))\)", page.read_text(encoding="utf-8-sig")):
            target = (match.group(1) or match.group(2)).split("#", 1)[0]
            if not target or re.match(r"[a-zA-Z][\w+.-]*:", target):
                continue
            linked = (page.parent / unquote(target)).resolve()
            if not linked.exists():
                errors.append(f"Broken agent navigation: {page.relative_to(root).as_posix()} -> {target}")
            elif linked.name == "AGENTS.md" and linked.is_relative_to(root):
                # Follow maintained navigation without scanning personal workspaces.
                maps.append(linked)
    return errors


def audit() -> int:
    errors = inventory_errors(ROOT, load_inventory()) + proof_errors(ROOT, load_proofs()) + layout_errors(ROOT)
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print("Test inventory and proof projects are complete.", flush=True)
    return int(bool(errors))


def execute(command, *, cwd=ROOT, env=None, timeout=1800):
    print("+ " + subprocess.list2cmdline([str(x) for x in command]), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True, timeout=timeout)


def executable(name: str) -> str:
    found = shutil.which(name)
    if not found and name in {"lake", "lean"}:
        candidate = Path.home() / ".elan/bin" / (name + (".exe" if os.name == "nt" else ""))
        if candidate.is_file():
            found = str(candidate)
    if not found:
        raise RuntimeError(f"Required executable is missing: {name}")
    return found


def syntax() -> int:
    # Tracked sources plus new production/frontend modules; no ignored workspace
    # crawl (Canvas, personal config, and native binaries are not check inputs).
    tracked = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT
    ).decode().split("\0")
    files = {ROOT / name for name in tracked if name}
    for folder in ("static/chat", "static/ui"):
        files.update((ROOT / folder).glob("*.js"))
    count = 0
    node = executable("node")
    for path in sorted(files):
        if not path.is_file():
            continue
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            count += 1
        elif path.suffix in {".js", ".cjs", ".mjs"}:
            execute([node, "--check", str(path)], timeout=30)
            count += 1
    print(f"Syntax checked {count} source files.")
    return 0


def test_suites(names, *, native=False, pytest_args=()) -> int:
    suites = load_inventory()
    selected = names or [name for name, suite in suites.items() if not suite["native"]]
    unknown = set(selected) - suites.keys()
    if unknown:
        raise ValueError(f"Unknown suites: {', '.join(sorted(unknown))}")
    if any(suites[name]["native"] for name in selected) and not native:
        raise ValueError("Native suites require --native and each test's documented opt-in environment")
    if native and not any(value == "1" for key, value in os.environ.items()
                          if key.startswith(("LOOM_RUN_LIVE_", "LOOM_RUN_NATIVE_", "LOOM_RUN_ADVERSARIAL_"))):
        raise ValueError("Native checks require an explicit documented LOOM_RUN_* opt-in flag")
    paths = [path for name in selected for path in suites[name]["files"]]
    py = [path for path in paths if path.endswith(".py")]
    js = [path for path in paths if path.endswith(".cjs")]
    # Keep project configuration and run identity out of child test processes.
    sys.path.insert(0, str(ROOT))
    from tools.permission_preflight import test_environment
    env = test_environment(False, False)
    for key in list(env):
        if key.startswith("LOOM_RUN_"):
            env.pop(key)
    if native:
        # Preserve only explicit model-test flags; never the caller's run IDs.
        for key, value in os.environ.items():
            if key.startswith(("LOOM_RUN_LIVE_", "LOOM_RUN_NATIVE_", "LOOM_NATIVE_AGY_TRUST_", "LOOM_RUN_ADVERSARIAL_")):
                env[key] = value
    with tempfile.TemporaryDirectory(prefix="loom-check-tests-") as directory:
        env["EXO_STATE_DIR"] = str(Path(directory) / "state")
        env["LOOM_DB"] = str(Path(directory) / "guard.db")
        if py:
            report = Path(directory) / "pytest.xml"
            execute([sys.executable, "-m", "pytest", *py, "-q", "-p", "no:cacheprovider",
                     "-o", "junit_family=xunit1",
                     f"--basetemp={Path(directory) / 'pytest'}", f"--junitxml={report}",
                     *pytest_args], env=env, timeout=3600)
            cases = list(ET.parse(report).iter("testcase"))
            skipped = sum(case.find("skipped") is not None for case in cases)
            print(f"Observed tests: {len(cases) - skipped} passed, {skipped} skipped (unverified).", flush=True)
            if not cases or skipped == len(cases):
                raise RuntimeError("No executed Python tests; an all-skipped selection is not verification")
        if js:
            execute([executable("node"), "--test", *js], env=env, timeout=120)
    return 0


def compare_oracles(folder: Path, outputs: list[dict], generated: Path) -> None:
    """Never regenerate over tracked evidence: compare exact output bytes."""
    for output in outputs:
        source = output["path"]
        produced = Path(str(generated) + output.get("suffix", ""))
        expected = folder / source
        if not produced.is_file() or produced.read_bytes() != expected.read_bytes():
            raise RuntimeError(f"Lean oracle drift: {expected.relative_to(ROOT)}; regenerate and review explicitly")


def formal(names) -> int:
    projects = load_proofs()
    selected = names or list(projects)
    unknown = set(selected) - projects.keys()
    if unknown:
        raise ValueError(f"Unknown proof projects: {', '.join(sorted(unknown))}")
    with tempfile.TemporaryDirectory(prefix="loom-check-proofs-") as directory:
        for name in selected:
            project = projects[name]
            folder = ROOT / "formal" / name
            if project["build"] == "lake":
                execute([executable("lake"), "build", "--wfail"], cwd=folder)
            for index, oracle in enumerate(project["oracles"]):
                generated = Path(directory) / f"{name}-{index}.json"
                command = ([executable("lake"), "exe", oracle["entry"]] if project["build"] == "lake" else
                           [executable("lean"), "-DwarningAsError=true", "--run", oracle["entry"]])
                execute([*command, str(generated)], cwd=folder)
                compare_oracles(folder, oracle["outputs"], generated)
            print(f"{name}: proofs compiled and checked-in oracles match.", flush=True)
    return 0


def acceptance(names) -> int:
    selected = names or ["lifecycle", "permission"]
    if set(selected) - {"lifecycle", "permission"}:
        raise ValueError("Acceptance boundaries are lifecycle and permission")
    sys.path.insert(0, str(ROOT))
    from tools.permission_preflight import test_environment
    env = test_environment(False, False)
    for key in list(env):
        if key.startswith("LOOM_RUN_"):
            env.pop(key)
    # Retain evidence for the human while isolating status publication from
    # the live Admin's acceptance inbox. Each runner creates its own report.
    artifacts = Path(tempfile.mkdtemp(prefix="loom-check-acceptance-"))
    env["EXO_STATE_DIR"] = str(artifacts / "state")
    print(f"Acceptance evidence: {artifacts}", flush=True)
    for name in selected:
        execute([sys.executable, str(ROOT / f"tools/{name}_preflight.py"),
                 "--output-dir", str(artifacts / name)], env=env, timeout=3600)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("audit", help="Reject missing, duplicate, or stale test/proof inventory entries")
    sub.add_parser("list", help="Show maintained test suites and proof projects")
    sub.add_parser("matrix", help="Emit the CI suite/project matrix from the maintained inventory")
    sub.add_parser("syntax", help="Parse Python and check JavaScript without running application code")
    tests = sub.add_parser("test", help="Run named suites; default is all offline suites")
    tests.add_argument("--suite", action="append", default=[])
    tests.add_argument("--native", action="store_true")
    tests.add_argument("pytest_args", nargs=argparse.REMAINDER)
    proofs = sub.add_parser("formal", help="Compile pinned Lean projects and compare generated oracles")
    proofs.add_argument("projects", nargs="*")
    counted = sub.add_parser("acceptance", help="Run counted, isolated lifecycle/permission preflights")
    counted.add_argument("boundaries", nargs="*")
    sub.add_parser("all", help="Audit, syntax, all proofs, offline tests, and counted acceptance")
    args = parser.parse_args(argv)
    try:
        if args.action == "matrix":
            print(json.dumps({"suites": [name for name, s in load_inventory().items() if not s["native"]],
                              "projects": list(load_proofs())}))
            return 0
        if args.action == "list":
            print(json.dumps({"suites": {name: {"files": len(s["files"]), "native": s["native"],
                                                  "description": s["description"]}
                                        for name, s in load_inventory().items()},
                              "proofs": list(load_proofs())}, indent=2))
            return 0
        if args.action == "audit":
            return audit()
        if audit():
            return 1
        if args.action == "syntax":
            return syntax()
        if args.action == "test":
            extra = args.pytest_args
            return test_suites(args.suite, native=args.native, pytest_args=extra[1:] if extra[:1] == ["--"] else extra)
        if args.action == "formal":
            return formal(args.projects)
        if args.action == "acceptance":
            return acceptance(args.boundaries)
        syntax()
        formal([])
        test_suites([])
        return acceptance([])
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ET.ParseError, subprocess.SubprocessError) as exc:
        print(f"Check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
