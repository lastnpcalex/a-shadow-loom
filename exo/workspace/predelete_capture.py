"""Pre-delete captures for destructive shell commands.

Before Loom lets a recognised destructive command run, it copies the files that
command would remove into the recovery blob store, including ignored files and
``.git``. A target that cannot be bounded, lies outside the workspace, passes
through a link, or exceeds the budget becomes a ``NOT BACKED UP`` review reason,
so the approval prompt warns instead of auto-allowing. Covered captures are
checked again before approval through the per-file digests and tree fingerprints.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from exo.permissions.destructive_targets import ResolvedTarget, resolve_destructive_targets
from exo.workspace.workspace_safety import MAX_RECOVERY_FILE_BYTES, _store_blob, _write_json_atomic

PREDELETE_MAX_FILES = 20_000
PREDELETE_MAX_BYTES = 1024 ** 3
PREDELETE_MAX_TARGETS = 64
_GIT_TIMEOUT_SECONDS = 20
_COMMAND_LIMIT = 4000
_WINDOWS_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0


@dataclass
class PredeleteCapture:
    entries: list[dict] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    manifest_path: str = ""


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _inside(root: Path, path: Path) -> bool:
    base = os.path.normcase(os.path.abspath(root))
    text = os.path.normcase(os.path.abspath(path))
    return text == base or text.startswith(base.rstrip(os.sep) + os.sep)


def _crosses_link(root: Path, path: Path) -> bool:
    base = os.path.normcase(os.path.abspath(root))
    cursor = path.parent
    while os.path.normcase(os.path.abspath(cursor)) != base and _inside(root, cursor):
        if _is_link(cursor):
            return True
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    return False


def _raise(exc: OSError) -> None:
    raise exc


def tree_fingerprint(directory: Path) -> tuple[int, int]:
    """Regular-file count and byte total under ``directory``, counted as capture counts them."""
    count = total = 0
    for current, dirnames, filenames in os.walk(directory, followlinks=False, onerror=_raise):
        base = Path(current)
        dirnames[:] = [name for name in dirnames if not _is_link(base / name)]
        for name in filenames:
            path = base / name
            if _is_link(path):
                continue
            st = path.stat(follow_symlinks=False)
            if stat.S_ISREG(st.st_mode):
                count += 1
                total += st.st_size
    return count, total


def _measure(directory: Path) -> tuple[int, int, bool]:
    """Count regular files and bytes without reading contents; stop once the budget is exceeded."""
    count = total = 0
    for current, dirnames, filenames in os.walk(directory, followlinks=False, onerror=_raise):
        base = Path(current)
        dirnames[:] = [name for name in dirnames if not _is_link(base / name)]
        for name in filenames:
            path = base / name
            if _is_link(path):
                continue
            st = path.stat(follow_symlinks=False)
            if stat.S_ISREG(st.st_mode):
                count += 1
                total += st.st_size
                if count > PREDELETE_MAX_FILES or total > PREDELETE_MAX_BYTES:
                    return count, total, True
    return count, total, False


def _measure_paths(paths: list[Path]) -> bool:
    """True when the listed files and trees together exceed the budget. Nothing is read."""
    count = total = 0
    for path in paths:
        if _is_link(path) or not os.path.lexists(path):
            continue
        st = path.stat(follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            dir_count, dir_total, exceeded = _measure(path)
            if exceeded:
                return True
        elif stat.S_ISREG(st.st_mode):
            dir_count, dir_total = 1, st.st_size
        else:
            continue
        count += dir_count
        total += dir_total
        if count > PREDELETE_MAX_FILES or total > PREDELETE_MAX_BYTES:
            return True
    return False


def _pathspecs(args: list[str]) -> list[str]:
    specs = args[args.index("--") + 1:] if "--" in args else [arg for arg in args if not arg.startswith("-")]
    return [spec.strip("\"'") for spec in specs]


def _plain_spec(spec: str) -> bool:
    return bool(spec) and not any(char in spec for char in "*?[]:")


class _Capture:
    def __init__(self, root: Path, blob_root: Path) -> None:
        self.root = root
        self.blob_root = blob_root
        self.entries: list[dict] = []
        self.reasons: list[str] = []
        self.files = 0
        self.total = 0
        self.exhausted = False
        self.seen: set[str] = set()

    def note(self, text: str) -> None:
        if text not in self.reasons:
            self.reasons.append(text)

    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def file(self, path: Path, size: int) -> None:
        key = os.path.normcase(str(path))
        if self.exhausted or key in self.seen:
            return
        self.seen.add(key)
        label = self.rel(path)
        if size > MAX_RECOVERY_FILE_BYTES:
            self.note(f"NOT BACKED UP: {label} is larger than the {MAX_RECOVERY_FILE_BYTES}-byte per-file recovery limit.")
            return
        if self.files + 1 > PREDELETE_MAX_FILES or self.total + size > PREDELETE_MAX_BYTES:
            self.exhausted = True
            self.note(f"NOT BACKED UP: the deletion exceeds the pre-delete budget ({PREDELETE_MAX_FILES} files or {PREDELETE_MAX_BYTES} bytes) at {label}.")
            return
        self.files += 1
        self.total += size
        try:
            with path.open("rb") as handle:
                data = handle.read(MAX_RECOVERY_FILE_BYTES + 1)
        except OSError as exc:
            self.note(f"NOT BACKED UP: {label} could not be read ({exc.strerror or type(exc).__name__}).")
            return
        if len(data) > MAX_RECOVERY_FILE_BYTES:
            self.note(f"NOT BACKED UP: {label} changed size during capture.")
            return
        digest = hashlib.sha256(data).hexdigest()
        blob = _store_blob(self.blob_root, digest, data)
        # Verify the stored bytes before the copy can authorise a delete.
        if hashlib.sha256(Path(blob).read_bytes()).hexdigest() != digest:
            self.note(f"NOT BACKED UP: the recovery copy of {label} failed verification.")
            return
        self.entries.append({"path": str(path), "workspace": str(self.root), "sha256": digest,
                             "size": len(data), "kind": "predelete", "recovery_blob": blob})

    def tree(self, directory: Path) -> None:
        # Measure before reading: an over-budget tree is refused without copying a byte.
        if _measure(directory)[2]:
            self.exhausted = True
            self.note(f"NOT BACKED UP: the deletion exceeds the pre-delete budget ({PREDELETE_MAX_FILES} files or {PREDELETE_MAX_BYTES} bytes) at {self.rel(directory)}.")
            return
        count = total = 0

        def fail(exc: OSError) -> None:
            self.note(f"NOT BACKED UP: {self.rel(directory)} could not be fully enumerated ({exc.strerror or type(exc).__name__}).")

        for current, dirnames, filenames in os.walk(directory, followlinks=False, onerror=fail):
            if self.exhausted:
                return
            base = Path(current)
            for name in dirnames:
                if _is_link(base / name):
                    self.note(f"NOT BACKED UP: {self.rel(base / name)} is a link inside the target; its contents are not copied.")
            dirnames[:] = [name for name in dirnames if not _is_link(base / name)]
            for name in filenames:
                path = base / name
                if _is_link(path):
                    self.note(f"NOT BACKED UP: {self.rel(path)} is a link inside the target; its contents are not copied.")
                    continue
                st = path.stat(follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    self.note(f"NOT BACKED UP: {self.rel(path)} is not a regular file.")
                    continue
                count += 1
                total += st.st_size
                self.file(path, st.st_size)
        if not self.exhausted:
            self.entries.append({"kind": "predelete_tree", "path": str(directory), "workspace": str(self.root),
                                 "file_count": count, "total_bytes": total})

    def one(self, path: Path, *, recursive: bool) -> None:
        if not os.path.lexists(path):
            return
        if _is_link(path):
            self.note(f"NOT BACKED UP: {self.rel(path)} is a link; its target is not copied.")
            return
        st = path.stat(follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            # Without a recursive flag only empty directories can be removed, so no content is lost.
            if recursive:
                self.tree(path)
            return
        if not stat.S_ISREG(st.st_mode):
            self.note(f"NOT BACKED UP: {self.rel(path)} is not a regular file.")
            return
        self.file(path, st.st_size)

    def target(self, target: ResolvedTarget) -> None:
        candidate = Path(target.path)
        if not _inside(self.root, candidate):
            self.note(f"NOT BACKED UP: {target.path} is outside the workspace.")
            return
        if _crosses_link(self.root, candidate):
            self.note(f"NOT BACKED UP: {target.path} passes through a link.")
            return
        if not target.pattern:
            self.one(candidate, recursive=target.recursive)
            return
        if not candidate.parent.is_dir():
            return
        pattern = candidate.name.lower()
        for child in sorted(candidate.parent.iterdir()):
            if self.exhausted:
                return
            if fnmatch.fnmatchcase(child.name.lower(), pattern):
                self.one(child, recursive=target.recursive)

    def git(self, operation: str) -> None:
        tokens = operation.split()
        if len(tokens) > 1 and tokens[1].lower() in {"checkout", "restore"}:
            # A discard limited to named paths only touches those paths.
            specs = _pathspecs(tokens[2:])
            paths = [self.root / spec for spec in specs]
            if specs and all(_plain_spec(spec) and os.path.lexists(path) for spec, path in zip(specs, paths)):
                for path in paths:
                    if _inside(self.root, path) and not _crosses_link(self.root, path):
                        self.one(path, recursive=True)
                return
        include_ignored = operation.startswith("git clean") and any(
            token.startswith("-") and not token.startswith("--") and ("x" in token or "X" in token)
            for token in tokens[2:]
        )
        listed = _git_work_paths(self.root, include_ignored=include_ignored)
        if listed is None:
            self.note(f"NOT BACKED UP: uncommitted files could not be listed for `{operation}`.")
            return
        if _measure_paths([path for path in listed if _inside(self.root, path)]):
            self.exhausted = True
            self.note(f"NOT BACKED UP: the uncommitted work discarded by `{operation}` exceeds the pre-delete budget ({PREDELETE_MAX_FILES} files or {PREDELETE_MAX_BYTES} bytes).")
            return
        for path in listed:
            if self.exhausted:
                return
            if _inside(self.root, path):
                # An untracked nested repository is listed as a directory; `git clean -d` removes it whole.
                self.one(path, recursive=True)


def _git_work_paths(root: Path, *, include_ignored: bool) -> list[Path] | None:
    """Uncommitted and untracked paths a Git discard or clean could remove, or None when Git cannot say."""
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True,
                             check=True, timeout=_GIT_TIMEOUT_SECONDS,
                             creationflags=_WINDOWS_NO_WINDOW).stdout.decode("utf-8", "surrogateescape").strip()
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                                capture_output=True, check=True, timeout=_GIT_TIMEOUT_SECONDS,
                                creationflags=_WINDOWS_NO_WINDOW).stdout
        ignored = b""
        if include_ignored:
            ignored = subprocess.run(["git", "-C", str(root), "ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
                                     capture_output=True, check=True, timeout=_GIT_TIMEOUT_SECONDS,
                                     creationflags=_WINDOWS_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    paths: list[Path] = []
    items = status.split(b"\0")
    index = 0
    while index < len(items):
        item = items[index]
        index += 1
        if len(item) < 4:
            continue
        if b"R" in item[:2] or b"C" in item[:2]:
            index += 1  # The rename origin follows as its own NUL-terminated item.
        paths.append(Path(top) / os.fsdecode(item[3:]))
    paths.extend(Path(root) / os.fsdecode(item) for item in ignored.split(b"\0") if item)
    return paths


def capture_predelete(command: str, cwd: str, *, workspace: Path, recovery: Path, conversation_id,
                      scope: str = "", env=None) -> PredeleteCapture:
    """Copy what a destructive shell command would remove, before the command may run."""
    resolution = resolve_destructive_targets(command, cwd, env=env)
    capture = PredeleteCapture()
    if not (resolution.targets or resolution.git_operations or resolution.unresolved):
        return capture
    work = _Capture(workspace, recovery / "blobs")
    for text in resolution.unresolved:
        work.note(f"NOT BACKED UP: {text}.")
    if len(resolution.targets) > PREDELETE_MAX_TARGETS:
        work.note(f"NOT BACKED UP: {len(resolution.targets)} targets exceed the per-command limit of {PREDELETE_MAX_TARGETS}.")
    else:
        for target in resolution.targets:
            if work.exhausted:
                break
            try:
                work.target(target)
            except OSError as exc:
                work.note(f"NOT BACKED UP: {target.path} could not be inspected ({exc.strerror or type(exc).__name__}).")
    for operation in resolution.git_operations:
        try:
            work.git(operation)
        except OSError as exc:
            work.note(f"NOT BACKED UP: uncommitted files could not be inspected for `{operation}` ({exc.strerror or type(exc).__name__}).")
    capture.entries = work.entries
    capture.reasons = work.reasons
    if work.entries or work.reasons:
        manifest = recovery / "captures" / f"conversation-{int(conversation_id)}" / f"{uuid.uuid4().hex}.json"
        _write_json_atomic(manifest, {
            "version": 1, "created_at": time.time(), "conversation_id": int(conversation_id), "scope": scope,
            "workspace": str(workspace), "cwd": str(cwd), "command": command[:_COMMAND_LIMIT],
            "coverage": "partial" if work.reasons else "complete", "reasons": work.reasons, "files": work.entries,
        })
        capture.manifest_path = str(manifest)
    return capture
