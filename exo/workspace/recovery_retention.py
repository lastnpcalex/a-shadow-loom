"""Bounded retention for the external workspace-recovery store.

Two budgets, because they protect different things:

* Turn snapshots (``snapshots/conversation-N/<id>/``) are routine before/after
  manifests. Keep the newest ``keep_per_conversation`` per conversation, then
  evict the oldest anywhere until their exclusive blobs fit ``snapshot_cap``.
* Safety journals (``writes/`` pre-write preimages and ``captures/`` pre-delete
  backups) are the real backups. Turn churn never evicts them; they expire by
  age and are bounded by their own ``journal_cap``.

Blobs are content addressed and shared, so a blob is removed only when no
remaining manifest of either kind references it and it is older than a grace
period (a writer stores blobs before publishing the manifest that names them).
A manifest that cannot be parsed has unknown references; blob collection is
then skipped entirely rather than guessing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import time

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_SNAPSHOT_FILES = ("manifest.json", "after-manifest.json", "change-report.json")
_JOURNAL_DIRS = ("writes", "captures")

DEFAULT_KEEP_PER_CONVERSATION = 20
DEFAULT_SNAPSHOT_CAP_BYTES = 2 * 1024 ** 3
DEFAULT_JOURNAL_MAX_AGE_SECONDS = 14 * 86400
DEFAULT_JOURNAL_CAP_BYTES = 10 * 1024 ** 3
# Never evict anything this young: an active turn still needs its manifest.
DEFAULT_MIN_AGE_SECONDS = 6 * 3600
DEFAULT_BLOB_GRACE_SECONDS = 3600


@dataclass
class RetentionReport:
    dry_run: bool
    snapshots_kept: int = 0
    snapshots_removed: int = 0
    snapshot_bytes_removed: int = 0
    journals_kept: int = 0
    journals_removed: int = 0
    journal_bytes_removed: int = 0
    blobs_kept: int = 0
    blobs_removed: int = 0
    blob_bytes_removed: int = 0
    blob_gc_skipped: str | None = None
    unreadable_manifests: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def bytes_removed(self) -> int:
        return self.snapshot_bytes_removed + self.journal_bytes_removed + self.blob_bytes_removed

    def as_dict(self) -> dict:
        data = dict(self.__dict__)
        data["bytes_removed"] = self.bytes_removed
        data["unreadable_manifests"] = self.unreadable_manifests[:50]
        data["errors"] = self.errors[:50]
        return data


def _tree_bytes(path: Path) -> int:
    total = 0
    for current, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(current) / name).stat().st_size
            except OSError:
                pass
    return total


def _file_bytes(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _digests_in(value, into: set[str]) -> None:
    """Collect blob digests named anywhere in a manifest, conservatively."""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, str) and (key.endswith("recovery_blob") or key.endswith("sha256")):
                name = item.replace("\\", "/").rsplit("/", 1)[-1]
                if _DIGEST.match(name):
                    into.add(name)
            else:
                _digests_in(item, into)
    elif isinstance(value, list):
        for item in value:
            _digests_in(item, into)


def _manifest_digests(path: Path) -> set[str]:
    digests: set[str] = set()
    _digests_in(json.loads(path.read_text(encoding="utf-8")), digests)
    return digests


def _blob_path(blob_root: Path, digest: str) -> Path:
    return blob_root / digest[:2] / digest


def _blob_size(blob_root: Path, digest: str) -> int:
    try:
        return _blob_path(blob_root, digest).stat().st_size
    except OSError:
        return 0


def _snapshot_dirs(root: Path) -> dict[str, list[Path]]:
    by_conversation: dict[str, list[Path]] = {}
    base = root / "snapshots"
    if not base.is_dir():
        return by_conversation
    for conversation in base.iterdir():
        if conversation.is_dir() and not conversation.is_symlink():
            # Snapshot ids begin with a sortable UTC stamp.
            snaps = sorted((p for p in conversation.iterdir() if p.is_dir() and not p.is_symlink()),
                           key=lambda p: p.name, reverse=True)
            by_conversation[conversation.name] = snaps
    return by_conversation


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        # Unknown age must not turn a temporary stat failure into eviction.
        return float("inf")


def _remove_tree(path: Path, report: RetentionReport) -> bool:
    try:
        shutil.rmtree(path)
        return True
    except OSError as exc:
        report.errors.append(f"{path}: {exc.__class__.__name__}")
        return False


def _remove_file(path: Path, report: RetentionReport) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError as exc:
        report.errors.append(f"{path}: {exc.__class__.__name__}")
        return False


def prune_recovery_store(
    recovery_root: str | Path,
    *,
    keep_per_conversation: int = DEFAULT_KEEP_PER_CONVERSATION,
    snapshot_cap_bytes: int = DEFAULT_SNAPSHOT_CAP_BYTES,
    journal_max_age_seconds: float = DEFAULT_JOURNAL_MAX_AGE_SECONDS,
    journal_cap_bytes: int = DEFAULT_JOURNAL_CAP_BYTES,
    min_age_seconds: float = DEFAULT_MIN_AGE_SECONDS,
    blob_grace_seconds: float = DEFAULT_BLOB_GRACE_SECONDS,
    dry_run: bool = False,
    now: float | None = None,
) -> RetentionReport:
    root = Path(recovery_root).expanduser().resolve()
    report = RetentionReport(dry_run=dry_run)
    if not root.is_dir():
        return report
    now = time.time() if now is None else now
    blob_root = root / "blobs"
    young = lambda path: now - _mtime(path) < min_age_seconds  # noqa: E731
    unreadable = False

    # 1. Turn snapshots: count limit per conversation.
    kept_snapshots: list[Path] = []
    for snaps in _snapshot_dirs(root).values():
        for index, snap in enumerate(snaps):
            if index < keep_per_conversation or young(snap):
                kept_snapshots.append(snap)
                continue
            size = _tree_bytes(snap)
            if dry_run or _remove_tree(snap, report):
                report.snapshots_removed += 1
                report.snapshot_bytes_removed += size

    # 2. Safety journals: age limit (never touched by snapshot churn).
    kept_journals: list[Path] = []
    for name in _JOURNAL_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for path in base.rglob("*.json"):
            if path.is_symlink():
                continue
            if now - _mtime(path) > journal_max_age_seconds:
                size = _file_bytes(path)
                if dry_run or _remove_file(path, report):
                    report.journals_removed += 1
                    report.journal_bytes_removed += size
            else:
                kept_journals.append(path)

    # 3. Read references of everything that remains.
    def refs(paths: list[Path]) -> dict[Path, set[str]]:
        nonlocal unreadable
        result = {}
        for path in paths:
            try:
                result[path] = _manifest_digests(path)
            except (OSError, ValueError):
                unreadable = True
                report.unreadable_manifests.append(str(path))
        return result

    snapshot_refs = {
        snap: set().union(*(refs([snap / f for f in _SNAPSHOT_FILES if (snap / f).is_file()]).values()))
        for snap in kept_snapshots
    }
    journal_refs = refs(kept_journals)

    # 4. Byte caps, oldest first, never evicting young entries. A journal's
    # blobs count against the journal budget; a snapshot is charged only for
    # blobs no journal holds, so eviction there can actually free them.
    blob_sizes: dict[str, int] = {}

    def blob_bytes(digest: str) -> int:
        if digest not in blob_sizes:
            blob_sizes[digest] = _blob_size(blob_root, digest)
        return blob_sizes[digest]

    def evict(entries: dict[Path, set[str]], order, sizes: dict[Path, int], cap: int,
              exclude: set[str], remove) -> int:
        """Drop oldest entries until their manifests plus unshared blobs fit."""
        counts: dict[str, int] = {}
        for digests in entries.values():
            for digest in digests - exclude:
                counts[digest] = counts.get(digest, 0) + 1
        total = sum(sizes.values()) + sum(blob_bytes(d) for d in counts)
        for entry in order:
            if total <= cap:
                break
            if young(entry):
                continue
            if not remove(entry):
                continue
            total -= sizes.pop(entry)
            for digest in entries.pop(entry) - exclude:
                counts[digest] -= 1
                if not counts[digest]:
                    total -= blob_bytes(digest)
                    del counts[digest]
        return total

    def remove_journal(path: Path) -> bool:
        size = journal_sizes[path]
        if dry_run or _remove_file(path, report):
            report.journals_removed += 1
            report.journal_bytes_removed += size
            return True
        return False

    def remove_snapshot(snap: Path) -> bool:
        size = snapshot_sizes[snap]
        if dry_run or _remove_tree(snap, report):
            report.snapshots_removed += 1
            report.snapshot_bytes_removed += size
            return True
        return False

    journal_sizes = {path: _file_bytes(path) for path in journal_refs}
    evict(journal_refs, sorted(journal_refs, key=_mtime), journal_sizes,
          journal_cap_bytes, set(), remove_journal)
    journal_digests: set[str] = set().union(*journal_refs.values()) if journal_refs else set()

    snapshot_sizes = {snap: _tree_bytes(snap) for snap in snapshot_refs}
    # Created stamps sort chronologically across conversations.
    evict(snapshot_refs, sorted(snapshot_refs, key=lambda p: p.name), snapshot_sizes,
          snapshot_cap_bytes, journal_digests, remove_snapshot)
    report.snapshots_kept = len(snapshot_refs)
    report.journals_kept = len(journal_refs)

    # 5. Blob collection.
    if unreadable:
        report.blob_gc_skipped = "unreadable manifests have unknown references"
    elif blob_root.is_dir():
        live = journal_digests | (set().union(*snapshot_refs.values()) if snapshot_refs else set())
        for shard in blob_root.iterdir():
            if not shard.is_dir() or shard.is_symlink():
                continue
            for blob in shard.iterdir():
                if blob.name in live:
                    report.blobs_kept += 1
                    continue
                if now - _mtime(blob) < blob_grace_seconds:
                    report.blobs_kept += 1
                    continue
                try:
                    size = blob.stat().st_size
                except OSError:
                    size = 0
                if dry_run or _remove_file(blob, report):
                    report.blobs_removed += 1
                    report.blob_bytes_removed += size

    if not dry_run:
        for base in (root / "snapshots", blob_root, *(root / n for n in _JOURNAL_DIRS)):
            if base.is_dir():
                for current, dirs, files in os.walk(base, topdown=False):
                    if not dirs and not files and Path(current) != base:
                        try:
                            Path(current).rmdir()
                        except OSError:
                            pass
    return report


def recovery_store_usage(recovery_root: str | Path) -> dict:
    """Bytes and entry counts per area; read-only."""
    root = Path(recovery_root).expanduser().resolve()
    usage = {"root": str(root), "areas": {}, "total_bytes": 0}
    for name in ("snapshots", "blobs", "indexes", *_JOURNAL_DIRS):
        base = root / name
        files = size = 0
        if base.is_dir():
            for current, _dirs, names in os.walk(base):
                for entry in names:
                    files += 1
                    try:
                        size += (Path(current) / entry).stat().st_size
                    except OSError:
                        pass
        usage["areas"][name] = {"files": files, "bytes": size}
        usage["total_bytes"] += size
    return usage
