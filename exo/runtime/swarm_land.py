"""Fan-in for Mycelium swarm worker workspaces.

`share` workers own a git worktree and `branch` workers own a local clone.
`land` merges their work into a swarm-owned integration worktree and leaves the
user's checkout alone unless it is asked to apply and every check holds:

1. Uncommitted edits in a worker workspace are auto-committed there, so a
   worker that forgot `git commit` does not lose its work.
2. Clone branches are fetched into the project repository.
3. Each member merges `--no-ff` in a deterministic order. When a merge
   conflicts, it is aborted, the member is recorded with the conflicting files
   and the already-landed members that touched them, and landing continues.
4. An optional gate command runs in the integration worktree. If it fails,
   the merges are bisected, the first failing member is removed from the
   branch, and the gate runs again.
5. With `apply`, the project branch is fast-forwarded to the integration head
   only when nothing conflicted or was rejected, the gate passed (or none was
   given), and tracked files in the project are clean.

The integration branch is based on the commit recorded when the swarm was
created (legacy/non-git swarms fall back to the first isolated add), or
`base_ref`, not on whatever the user's checkout points at by then. Archiving a
swarm keeps the integration branch.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Awaitable, Callable

GitRunner = Callable[..., Awaitable[tuple[int, str, str]]]

INTEGRATION_DIR = "_integration"
SNAPSHOT_NAME = "Loom Swarm"
SNAPSHOT_EMAIL = "swarm@loom.local"
DEFAULT_GATE_TIMEOUT = 900.0
MAX_GATE_TIMEOUT = 3600.0
GATE_TAIL_CHARS = 4000
ISOLATED_MODES = frozenset({"share", "branch"})


def branch_prefix(swarm: dict[str, Any]) -> str:
    return f"loom-swarm/{swarm['swarm_id'][-6:]}"


def member_branch(swarm: dict[str, Any], name: str) -> str:
    return f"{branch_prefix(swarm)}/{name}"


def integration_branch(swarm: dict[str, Any]) -> str:
    return f"{branch_prefix(swarm)}/integration"


def integration_dir(swarm: dict[str, Any]) -> Path:
    return Path(swarm["swarm_dir"]) / "worktrees" / INTEGRATION_DIR


def gate_timeout(raw: Any) -> float:
    try:
        value = float(raw) if raw not in (None, "", 0) and not isinstance(raw, bool) else DEFAULT_GATE_TIMEOUT
    except (TypeError, ValueError):
        value = DEFAULT_GATE_TIMEOUT
    return max(10.0, min(value, MAX_GATE_TIMEOUT))


async def _identity(git: GitRunner, cwd: str) -> list[str]:
    """Supply a committer only where the repository has none configured."""
    rc, out, _ = await git(["-C", cwd, "config", "user.email"], timeout=10.0)
    if rc == 0 and out.strip():
        return []
    return ["-c", f"user.name={SNAPSHOT_NAME}", "-c", f"user.email={SNAPSHOT_EMAIL}"]


async def _head(git: GitRunner, cwd: str) -> str:
    rc, out, _ = await git(["-C", cwd, "rev-parse", "HEAD"], timeout=10.0)
    return out.strip() if rc == 0 else ""


async def _is_ancestor(git: GitRunner, cwd: str, commit: str, ref: str) -> bool:
    rc, _, _ = await git(["-C", cwd, "merge-base", "--is-ancestor", commit, ref], timeout=15.0)
    return rc == 0


async def _changed_files(git: GitRunner, cwd: str, base: str, tip: str) -> set[str]:
    rc, out, _ = await git(["-C", cwd, "diff", "--name-only", base, tip], timeout=20.0)
    return {line.strip() for line in out.splitlines() if line.strip()} if rc == 0 else set()


async def _dirty_lines(git: GitRunner, cwd: str, *, tracked_only: bool = False) -> list[str]:
    args = ["-C", cwd, "status", "--porcelain"]
    if tracked_only:
        args.append("--untracked-files=no")
    rc, out, _ = await git(args, timeout=20.0)
    if rc != 0:
        return [f"?? (git status failed: {out or 'unknown error'})"]
    return [line for line in out.splitlines() if line.strip()]


async def _ahead_count(git: GitRunner, project: str, member: dict[str, Any], base: str, tip: str) -> int:
    """Count commits on the member tip that its base does not contain."""
    cwd = str(member.get("worktree_path") or "")
    if base:
        rc, out, _ = await git(["-C", cwd, "rev-list", "--count", f"{base}..{tip}"], timeout=15.0)
        if rc == 0 and out.strip().isdigit():
            return int(out.strip())
    # Members created before base tracking: compare against what the project
    # (share) or the clone's origin refs (branch) already contain.
    if member.get("workspace_mode") == "branch":
        args = ["-C", cwd, "rev-list", "--count", tip, "--not", "--remotes"]
    else:
        args = ["-C", project, "rev-list", "--count", tip, "--not", "HEAD"]
    rc, out, _ = await git(args, timeout=15.0)
    return int(out.strip()) if rc == 0 and out.strip().isdigit() else 0


async def member_unlanded(git: GitRunner, swarm: dict[str, Any], member: dict[str, Any]) -> dict[str, Any] | None:
    """Describe the work cleanup would destroy, or None when nothing is at risk."""
    if member.get("workspace_mode") not in ISOLATED_MODES:
        return None
    path = str(member.get("worktree_path") or "")
    if not path or not (Path(path) / ".git").exists():
        return None
    project = str(Path(swarm["project_dir"]).resolve())
    dirty = await _dirty_lines(git, path)
    tip = await _head(git, path)
    base = str(member.get("base_sha") or swarm.get("base_sha") or "")
    ahead = await _ahead_count(git, project, member, base, tip) if tip else 0
    unlanded = 0
    if ahead:
        refs = ["HEAD"]
        integ = integration_branch(swarm)
        rc, _, _ = await git(["-C", project, "rev-parse", "--verify", "--quiet", f"refs/heads/{integ}"], timeout=10.0)
        if rc == 0:
            refs.append(integ)
        landed = False
        for ref in refs:
            if await _is_ancestor(git, project, tip, ref):
                landed = True
                break
        unlanded = 0 if landed else ahead
    if not dirty and not unlanded:
        return None
    return {
        "member": member["name"],
        "workspace": path,
        "uncommitted_files": len(dirty),
        "unlanded_commits": unlanded,
    }


def describe_unlanded(issues: list[dict[str, Any]]) -> str:
    parts = []
    for item in issues:
        bits = []
        if item["unlanded_commits"]:
            bits.append(f"{item['unlanded_commits']} unlanded commit(s)")
        if item["uncommitted_files"]:
            bits.append(f"{item['uncommitted_files']} uncommitted file(s)")
        parts.append(f"'{item['member']}' ({', '.join(bits)} in {item['workspace']})")
    return (
        "Refusing to delete swarm worker workspaces that hold work not merged anywhere: "
        + "; ".join(parts)
        + ". Run swarm(action='land') first, or pass force=true to discard it."
    )


async def run_gate(command: str, cwd: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    timed_out = False
    try:
        out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        await _kill_tree(proc)
        try:
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        except Exception:
            out_b = b""
    text = (out_b or b"").decode("utf-8", errors="replace")
    rc = proc.returncode if proc.returncode is not None else 1
    return {
        "command": command,
        "rc": 124 if timed_out else rc,
        "passed": (not timed_out) and rc == 0,
        "timed_out": timed_out,
        "duration_s": round(time.monotonic() - started, 1),
        "tail": text[-GATE_TAIL_CHARS:],
    }


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/F", "/T", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            await asyncio.wait_for(killer.wait(), timeout=15.0)
            return
        except Exception:
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


async def prepare_integration(
    git: GitRunner, git_lock: asyncio.Lock, swarm: dict[str, Any], project: str, base_sha: str, rebuild: bool
) -> str:
    """Return a clean integration worktree on the swarm's integration branch."""
    target = integration_dir(swarm)
    branch = integration_branch(swarm)
    async with git_lock:
        rc, _, _ = await git(["-C", project, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], timeout=10.0)
        start_fresh = rebuild or rc != 0
        if (target / ".git").exists():
            args = ["checkout", "-f", "-B", branch, base_sha] if start_fresh else ["checkout", "-f", branch]
            rc, _, err = await git(["-C", str(target), *args], timeout=30.0)
            if rc != 0:
                raise ValueError(f"Cannot reset swarm integration worktree: {err}")
        else:
            if target.exists():
                await asyncio.to_thread(shutil.rmtree, target, True)
            target.parent.mkdir(parents=True, exist_ok=True)
            await git(["-C", project, "worktree", "prune"], timeout=10.0)
            args = (["worktree", "add", "-f", "-B", branch, str(target), base_sha] if start_fresh
                    else ["worktree", "add", "-f", str(target), branch])
            rc, _, err = await git(["-C", project, *args], timeout=30.0)
            if rc != 0 or not (target / ".git").exists():
                raise ValueError(f"Cannot create swarm integration worktree: {err}")
        # Only gate artifacts can live here; the tree is swarm-owned.
        await git(["-C", str(target), "reset", "--hard", "HEAD"], timeout=30.0)
        await git(["-C", str(target), "clean", "-fd"], timeout=30.0)
    return str(target)


async def remove_integration_worktree(git: GitRunner, swarm: dict[str, Any]) -> None:
    """Delete the integration checkout but keep its branch: it may hold the only merged copy."""
    target = integration_dir(swarm)
    if not target.exists():
        return
    project = str(Path(swarm["project_dir"]).resolve())
    if (target / ".git").exists():
        await git(["-C", project, "worktree", "remove", "--force", str(target)], timeout=15.0)
    if target.exists():
        await asyncio.to_thread(shutil.rmtree, target, True)
    await git(["-C", project, "worktree", "prune"], timeout=10.0)


async def _merge(git: GitRunner, integ: str, ident: list[str], name: str, tip: str) -> tuple[bool, list[str], str]:
    pre = await _head(git, integ)
    rc, out, err = await git(
        ["-C", integ, *ident, "merge", "--no-ff", "--no-edit", "-m", f"swarm land: {name}", tip],
        timeout=60.0,
    )
    if rc == 0:
        return True, [], ""
    _, unmerged, _ = await git(["-C", integ, "diff", "--name-only", "--diff-filter=U"], timeout=15.0)
    await git(["-C", integ, "merge", "--abort"], timeout=15.0)
    if pre:
        await git(["-C", integ, "reset", "--hard", pre], timeout=30.0)
    files = [line.strip() for line in unmerged.splitlines() if line.strip()]
    return False, files, (err or out)[-600:]


async def _bisect(
    git: GitRunner,
    integ: str,
    branch: str,
    ident: list[str],
    merged: list[dict[str, Any]],
    start_tip: str,
    command: str,
    timeout: float,
    landed_files: dict[str, set[str]],
    conflicts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Find the first merge after which the gate fails, drop it and re-merge the rest."""
    runs: list[dict[str, Any]] = []

    async def gate_at(commit: str) -> bool:
        await git(["-C", integ, "checkout", "-f", "--detach", commit], timeout=30.0)
        await git(["-C", integ, "clean", "-fd"], timeout=30.0)
        res = await run_gate(command, integ, timeout)
        runs.append({"commit": commit, "passed": res["passed"], "rc": res["rc"]})
        return res["passed"]

    if not await gate_at(start_tip):
        await git(["-C", integ, "checkout", "-f", branch], timeout=30.0)
        return {"baseline_failed": True, "runs": runs, "rejected": None, "merged": merged, "final": None}
    lo, hi = -1, len(merged) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if await gate_at(merged[mid]["merge_sha"]):
            lo = mid
        else:
            hi = mid
    culprit = merged[hi]
    await git(["-C", integ, "checkout", "-f", "-B", branch, culprit["pre_sha"]], timeout=30.0)
    await git(["-C", integ, "clean", "-fd"], timeout=30.0)
    landed_files.pop(culprit["member"], None)
    kept = merged[:hi]
    for item in merged[hi + 1:]:
        pre = await _head(git, integ)
        ok, files, detail = await _merge(git, integ, ident, item["member"], item["tip"])
        if not ok:
            mine = landed_files.pop(item["member"], set())
            overlap = set(files) or mine
            conflicts.append({
                "member": item["member"],
                "files": files,
                "conflicts_with": sorted(o for o, f in landed_files.items() if f & overlap),
                "detail": detail,
            })
            continue
        kept.append(dict(item, pre_sha=pre, merge_sha=await _head(git, integ)))
    final = await run_gate(command, integ, timeout)
    return {"baseline_failed": False, "runs": runs, "rejected": culprit, "merged": kept, "final": final}


async def land(mgr: Any, swarm: dict[str, Any], actor: str, payload: dict[str, Any], *, default_gate: str = "") -> dict[str, Any]:
    if actor not in {"coordinator", "user"}:
        raise PermissionError("Only the coordinator or user may land swarm work")
    git: GitRunner = mgr._run_git
    sid = swarm["swarm_id"]
    project = str(Path(swarm["project_dir"]).resolve())
    rc, _, err = await git(["-C", project, "rev-parse", "--show-toplevel"], timeout=10.0)
    if rc != 0:
        raise ValueError(f"Cannot land: '{project}' is not a git repository ({err or 'no repository'})")

    _db_mod, conn = await mgr._db()
    rows = [
        dict(r)
        for r in await conn.execute_fetchall(
            "SELECT * FROM swarm_members WHERE swarm_id = ? ORDER BY created_at ASC, name ASC", (sid,)
        )
    ]
    by_name = {r["name"]: r for r in rows}
    requested = [str(m).strip().lower() for m in (payload.get("members") or []) if str(m).strip()]
    unknown = [n for n in requested if n not in by_name]
    if unknown:
        raise ValueError(f"Unknown swarm member(s) for land: {', '.join(unknown)}")
    if requested:
        candidates = [by_name[n] for n in dict.fromkeys(requested)]
    else:
        candidates = [
            r for r in rows
            if r.get("workspace_mode") in ISOLATED_MODES and r.get("role") in {"worker", "verifier"}
            and r.get("state") != "killed"
        ]

    base_ref = str(payload.get("base_ref") or swarm.get("base_sha") or "HEAD").strip()
    rc, base_sha, err = await git(["-C", project, "rev-parse", "--verify", f"{base_ref}^{{commit}}"], timeout=10.0)
    if rc != 0 or not base_sha.strip():
        raise ValueError(f"Cannot resolve land base '{base_ref}': {err}")
    base_sha = base_sha.strip()
    command = str(payload.get("gate") or "").strip() or str(default_gate or "").strip()
    explicit_gate = bool(str(payload.get("gate") or "").strip())
    timeout = gate_timeout(payload.get("gate_timeout"))
    bisect = payload.get("bisect")
    bisect = True if bisect is None else bool(bisect)
    branch = integration_branch(swarm)

    merged: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    already: list[str] = []
    snapshots: list[str] = []
    landed_files: dict[str, set[str]] = {}
    gate: dict[str, Any] | None = None
    bisect_info: dict[str, Any] | None = None
    rejected: dict[str, Any] | None = None

    async with mgr._get_lock(f"land:{sid}"):
        integ = await prepare_integration(git, mgr._git_lock, swarm, project, base_sha, bool(payload.get("rebuild")))
        start_tip = await _head(git, integ)
        ident = await _identity(git, integ)
        for member in candidates:
            name = member["name"]
            mode = member.get("workspace_mode")
            path = str(member.get("worktree_path") or "")
            if mode not in ISOLATED_MODES:
                skipped.append({"member": name, "reason": "workspace=inherit edits are already in the project"})
                continue
            if member.get("state") == "killed":
                skipped.append({"member": name, "reason": "killed"})
                continue
            if member.get("state") == "working" and name not in requested:
                skipped.append({"member": name, "reason": "still working; name it in members=[...] to land anyway"})
                continue
            if not path or not (Path(path) / ".git").exists():
                skipped.append({"member": name, "reason": "workspace missing"})
                continue
            if await _dirty_lines(git, path):
                wident = await _identity(git, path)
                await git(["-C", path, "add", "-A"], timeout=60.0)
                rc, _, err = await git(
                    ["-C", path, *wident, "commit", "--no-verify", "-m", f"[swarm snapshot] {name}"], timeout=60.0
                )
                if rc != 0:
                    skipped.append({"member": name, "reason": f"could not commit uncommitted edits: {err[-300:]}"})
                    continue
                snapshots.append(name)
            tip = await _head(git, path)
            mbase = str(member.get("base_sha") or base_sha)
            if not tip or not await _ahead_count(git, project, member, mbase, tip):
                skipped.append({"member": name, "reason": "no commits since its base"})
                continue
            if mode == "branch":
                async with mgr._git_lock:
                    rc, _, err = await git(
                        ["-C", project, "fetch", "--no-tags", path, f"+HEAD:refs/heads/{member_branch(swarm, name)}"],
                        timeout=120.0,
                    )
                if rc != 0:
                    skipped.append({"member": name, "reason": f"fetch from clone failed: {err[-300:]}"})
                    continue
            files = await _changed_files(git, path, mbase, tip)
            if await _is_ancestor(git, integ, tip, "HEAD"):
                already.append(name)
                landed_files[name] = files
                continue
            pre = await _head(git, integ)
            ok, conflict_files, detail = await _merge(git, integ, ident, name, tip)
            if not ok:
                overlap = set(conflict_files) or files
                conflicts.append({
                    "member": name,
                    "files": conflict_files,
                    "conflicts_with": sorted(o for o, f in landed_files.items() if f & overlap),
                    "detail": detail,
                })
                continue
            landed_files[name] = files
            merged.append({
                "member": name, "tip": tip, "pre_sha": pre,
                "merge_sha": await _head(git, integ), "files": len(files),
            })

        if command and (merged or explicit_gate):
            gate = await run_gate(command, integ, timeout)
            if not gate["passed"] and bisect and merged:
                bisect_info = await _bisect(
                    git, integ, branch, ident, merged, start_tip, command, timeout, landed_files, conflicts
                )
                merged = bisect_info["merged"]
                rejected = bisect_info["rejected"]
                if bisect_info["final"] is not None:
                    gate = dict(bisect_info["final"], initial_rc=gate["rc"])
        head = await _head(git, integ)

        applied = False
        refusals: list[str] = []
        if payload.get("apply"):
            if conflicts:
                refusals.append("some members conflicted")
            if rejected:
                refusals.append(f"gate rejected '{rejected['member']}'")
            if gate is not None and not gate["passed"]:
                refusals.append("gate failed")
            if await _dirty_lines(git, project, tracked_only=True):
                refusals.append("project has uncommitted changes to tracked files")
            if not refusals:
                rc, _, err = await git(["-C", project, "merge", "--ff-only", head], timeout=60.0)
                if rc == 0:
                    applied = True
                else:
                    refusals.append(f"fast-forward impossible (project branch moved?): {err[-300:]}")

    result = {
        "status": "ok",
        "swarm_id": sid,
        "integration_branch": branch,
        "integration_worktree": integ,
        "base_sha": base_sha,
        "head": head,
        "merged": merged,
        "already_landed": already,
        "conflicts": conflicts,
        "rejected": ({"member": rejected["member"], "reason": "gate failed after this merge (bisected)"}
                     if rejected else None),
        "skipped": skipped,
        "snapshots": snapshots,
        "gate": gate,
        "bisect": ({"baseline_failed": bisect_info["baseline_failed"], "runs": bisect_info["runs"]}
                   if bisect_info else None),
        "applied": applied,
        "apply_refused": refusals,
        "review_command": f"git diff HEAD...{branch}",
        "pull_command": f"git merge --ff-only {branch}",
    }
    await _post_summary(mgr, swarm, actor, result, project)
    return result


async def _post_summary(mgr: Any, swarm: dict[str, Any], actor: str, res: dict[str, Any], project: str) -> None:
    branch = res["integration_branch"]
    lines = [f"[land] `{branch}` @ {res['head'][:10]}: merged {len(res['merged'])}"
             + (f" ({', '.join(m['member'] for m in res['merged'])})" if res["merged"] else "")]
    if res["snapshots"]:
        lines.append(f"Auto-committed uncommitted edits for: {', '.join(res['snapshots'])}.")
    rebase = (f"Bring `{branch}` into your workspace (worktree: `git merge {branch}`; clone: "
              f"`git fetch {project} {branch}` then `git merge FETCH_HEAD`), resolve, commit, and report back.")
    for c in res["conflicts"]:
        against = f" against {', '.join('@' + o for o in c['conflicts_with'])}" if c["conflicts_with"] else ""
        files = ", ".join(c["files"][:8]) or "unknown files"
        lines.append(f"@{c['member']} merge conflict in {files}{against}. {rebase}")
    if res["rejected"]:
        lines.append(f"@{res['rejected']['member']} the gate failed after your merge and it was removed from the "
                     f"integration branch. {rebase}")
    gate = res["gate"]
    if gate:
        state = "passed" if gate["passed"] else ("timed out" if gate["timed_out"] else f"failed (rc {gate['rc']})")
        lines.append(f"Gate `{gate['command']}` {state}.")
        if res["bisect"] and res["bisect"]["baseline_failed"]:
            lines.append("The gate already fails on the integration base, so no member was blamed.")
    else:
        lines.append("No gate ran; nothing here is verified.")
    if res["applied"]:
        lines.append("Fast-forwarded the project branch.")
    else:
        if res["apply_refused"]:
            lines.append(f"Not applied: {'; '.join(res['apply_refused'])}.")
        lines.append(f"Review: `{res['review_command']}`. Take it: `{res['pull_command']}`.")
    try:
        await mgr.post_message("\n".join(lines), channel="main", swarm_id=swarm["swarm_id"], sender=actor, kind="land")
    except Exception:
        # The structured result is authoritative; the board post is a courtesy.
        pass
