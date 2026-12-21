"""Recovery-store retention: count/byte budgets, shared blobs and safety journals."""
import hashlib
import json
import os
from pathlib import Path

from exo.workspace.recovery_retention import prune_recovery_store, recovery_store_usage
from exo.workspace.workspace_safety import capture_workspace_snapshot, finalize_workspace_snapshot

NOW = 2_000_000_000.0
DAY = 86400


def _blob(root: Path, data: bytes, age: float = DAY) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = root / "blobs" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (NOW - age, NOW - age))
    return digest


def _age(path: Path, age: float) -> None:
    for current, dirs, files in os.walk(path):
        for name in [*dirs, *files]:
            os.utime(Path(current) / name, (NOW - age, NOW - age))
    os.utime(path, (NOW - age, NOW - age))


def _snapshot(root: Path, conv: int, index: int, digests: list[str], age: float = DAY) -> Path:
    stamp = f"20260101T{index:06d}Z"
    snap = root / "snapshots" / f"conversation-{conv}" / f"{stamp}-c{conv}-g{index}-abcd1234"
    snap.mkdir(parents=True)
    files = {f"f{i}.txt": {"sha256": d, "recovery_blob": str(root / "blobs" / d[:2] / d)}
             for i, d in enumerate(digests)}
    (snap / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    _age(snap, age)
    return snap


def _journal(root: Path, conv: int, name: str, digest: str, age: float = DAY) -> Path:
    path = root / "writes" / f"conversation-{conv}" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"files": [{"sha256": digest,
        "recovery_blob": str(root / "blobs" / digest[:2] / digest)}]}), encoding="utf-8")
    os.utime(path, (NOW - age, NOW - age))
    return path


def _blob_exists(root: Path, digest: str) -> bool:
    return (root / "blobs" / digest[:2] / digest).is_file()


def test_keeps_newest_per_conversation_and_collects_only_unreferenced_blobs(tmp_path):
    root = tmp_path / "recovery"
    digests = [_blob(root, f"version {i}".encode()) for i in range(25)]
    shared = _blob(root, b"unchanged file in every snapshot")
    snaps = [_snapshot(root, 7, i, [digests[i], shared]) for i in range(25)]

    report = prune_recovery_store(root, keep_per_conversation=20, now=NOW)

    assert report.snapshots_removed == 5 and report.snapshots_kept == 20
    assert all(not s.exists() for s in snaps[:5]) and all(s.exists() for s in snaps[5:])
    assert all(not _blob_exists(root, d) for d in digests[:5])
    assert all(_blob_exists(root, d) for d in digests[5:])
    assert _blob_exists(root, shared)
    assert report.blobs_removed == 5 and report.blob_gc_skipped is None


def test_safety_journal_blob_survives_eviction_of_every_snapshot_naming_it(tmp_path):
    root = tmp_path / "recovery"
    preimage = _blob(root, b"two weeks of ignored work")
    _snapshot(root, 3, 1, [preimage])
    newer = [_snapshot(root, 3, i, [_blob(root, f"n{i}".encode())]) for i in range(2, 4)]
    _journal(root, 3, "write-1", preimage)

    report = prune_recovery_store(root, keep_per_conversation=2, now=NOW)

    assert report.snapshots_removed == 1 and all(s.exists() for s in newer)
    assert _blob_exists(root, preimage)
    assert report.journals_kept == 1


def test_young_entries_are_never_evicted_by_count_or_byte_cap(tmp_path):
    root = tmp_path / "recovery"
    snaps = [_snapshot(root, 1, i, [_blob(root, os.urandom(4096), age=60)], age=60)
             for i in range(4)]

    report = prune_recovery_store(root, keep_per_conversation=1, snapshot_cap_bytes=1, now=NOW)

    assert report.snapshots_removed == 0 and all(s.exists() for s in snaps)
    assert report.blobs_removed == 0


def test_byte_cap_evicts_oldest_snapshots_across_conversations(tmp_path):
    root = tmp_path / "recovery"
    big = 200_000
    old = _snapshot(root, 1, 1, [_blob(root, b"a" * big)])
    mid = _snapshot(root, 2, 2, [_blob(root, b"b" * big)])
    new = _snapshot(root, 1, 3, [_blob(root, b"c" * big)])

    report = prune_recovery_store(root, snapshot_cap_bytes=int(big * 1.5), now=NOW)

    assert not old.exists() and not mid.exists() and new.exists()
    assert report.snapshots_removed == 2 and report.snapshots_kept == 1


def test_journals_expire_by_age_and_turn_churn_never_counts_against_them(tmp_path):
    root = tmp_path / "recovery"
    fresh = _journal(root, 1, "fresh", _blob(root, b"fresh preimage"), age=2 * DAY)
    stale = _journal(root, 1, "stale", _blob(root, b"stale preimage"), age=20 * DAY)

    report = prune_recovery_store(root, journal_max_age_seconds=14 * DAY,
                                  snapshot_cap_bytes=1, now=NOW)

    assert fresh.exists() and not stale.exists()
    assert report.journals_removed == 1 and report.journals_kept == 1
    assert _blob_exists(root, hashlib.sha256(b"fresh preimage").hexdigest())
    assert not _blob_exists(root, hashlib.sha256(b"stale preimage").hexdigest())


def test_journal_with_unreadable_mtime_is_not_expired(tmp_path, monkeypatch):
    root = tmp_path / "recovery"
    journal = _journal(root, 1, "preimage", _blob(root, b"important"), age=DAY)
    original_stat = Path.stat
    failure = [True]

    def intermittent_stat(path, *args, **kwargs):
        if path == journal and failure[0]:
            failure[0] = False
            raise OSError("temporary stat failure")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", intermittent_stat)
    report = prune_recovery_store(root, now=NOW)

    assert not failure[0]
    assert journal.is_file()
    assert report.journals_removed == 0


def test_unreadable_manifest_skips_blob_collection(tmp_path):
    root = tmp_path / "recovery"
    orphan = _blob(root, b"maybe referenced by the corrupt manifest")
    snap = _snapshot(root, 1, 1, [])
    (snap / "manifest.json").write_text("{not json", encoding="utf-8")
    _age(snap, DAY)

    report = prune_recovery_store(root, now=NOW)

    assert report.blob_gc_skipped and _blob_exists(root, orphan)
    assert report.unreadable_manifests == [str(snap / "manifest.json")]


def test_blobs_inside_grace_period_are_kept_even_when_unreferenced(tmp_path):
    root = tmp_path / "recovery"
    pending = _blob(root, b"stored before its manifest was published", age=10)

    prune_recovery_store(root, now=NOW)

    assert _blob_exists(root, pending)


def test_dry_run_reports_without_deleting(tmp_path):
    root = tmp_path / "recovery"
    snaps = [_snapshot(root, 1, i, [_blob(root, f"d{i}".encode())]) for i in range(3)]
    before = recovery_store_usage(root)

    report = prune_recovery_store(root, keep_per_conversation=1, dry_run=True, now=NOW)

    assert report.snapshots_removed == 2 and report.blobs_removed == 2
    assert all(s.exists() for s in snaps)
    assert recovery_store_usage(root) == before


def test_real_capture_and_finalize_stay_restorable_after_pruning(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("before\n", encoding="utf-8")
    root = tmp_path / "recovery"
    snapshots = []
    for generation in range(3):
        snapshot = capture_workspace_snapshot(workspace, root, conversation_id=5,
                                              generation_id=generation)
        (workspace / "notes.txt").write_text(f"after {generation}\n", encoding="utf-8")
        finalize_workspace_snapshot(snapshot)
        snapshots.append(snapshot)

    prune_recovery_store(root, keep_per_conversation=1, min_age_seconds=0,
                         blob_grace_seconds=0, now=NOW + DAY)

    kept = Path(snapshots[-1].manifest_path)
    assert kept.is_file() and not Path(snapshots[0].manifest_path).exists()
    entry = json.loads(kept.read_text(encoding="utf-8"))["files"]["notes.txt"]
    assert Path(entry["recovery_blob"]).read_text(encoding="utf-8") == "after 1\n"
    report = json.loads((kept.parent / "change-report.json").read_text(encoding="utf-8"))
    after_blob = report["changed_files"][0]["after_recovery_blob"]
    assert Path(after_blob).read_text(encoding="utf-8") == "after 2\n"
