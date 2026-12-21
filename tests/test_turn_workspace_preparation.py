"""Direct preparation regressions using real recovery files and controlled providers.

No installed provider, inference, network, SQLite, or actual launch-lease adapter
is exercised here. The caller's lock models lease ownership, not provider exit.
"""

import asyncio
import json
from pathlib import Path
import threading

import pytest

from exo.runtime.generation_timing import GenerationTiming
from exo.workspace import turn_preparation as preparation


WAIT = 10


@pytest.fixture(autouse=True)
def tmp_database():
    """Override the shared SQLite fixture: this module has no database boundary."""


@pytest.fixture(autouse=True)
def isolated_runtime_locks():
    """Override the server-global fixture; patch only the extracted module."""


class Turn:
    def __init__(self, workspace, recovery):
        self.workspace = workspace
        self.recovery = recovery
        self.events = []
        self.reports = []
        self.records = []
        self.timing = GenerationTiming(
            {"conversation_id": 71, "run_id": 83}, sink=self.records.append,
        )

    async def preparing(self, phase, message, **metadata):
        self.events.append({"phase": phase, "message": message, **metadata})

    async def report(self, value):
        # Check persistence at delivery, independently of the report's prose.
        persisted = Path(value["manifest_path"]).with_name("change-report.json")
        assert json.loads(persisted.read_text(encoding="utf-8")) == value
        self.reports.append(value)

    async def timed(self, stage, operation):
        with self.timing.span(stage):
            return await operation

    async def run(self, provider, **overrides):
        options = dict(
            project_dir=str(self.workspace), conversation_id=71,
            generation_id=83, recovery_enabled=True, canvas_enabled=False,
            snapshot_timeout=WAIT, canvas_guidance="Keep existing Canvas tools.",
            on_preparing=self.preparing, on_report=self.report,
            run_provider=provider, timed_await=self.timed,
        )
        options.update(overrides)
        await preparation.run_prepared_turn(**options)

    def status(self, stage):
        return [r["status"] for r in self.records if r["stage"] == stage]

    def before(self):
        manifests = list(self.recovery.rglob("manifest.json"))
        assert len(manifests) == 1
        return json.loads(manifests[0].read_text(encoding="utf-8"))


@pytest.fixture
def turn(tmp_path, monkeypatch):
    workspace = tmp_path / "project"
    workspace.mkdir()
    recovery = tmp_path / "recovery"
    monkeypatch.setattr(preparation, "default_recovery_root", lambda: recovery)
    return Turn(workspace, recovery)


async def reached(event):
    assert await asyncio.wait_for(asyncio.to_thread(event.wait, WAIT), WAIT + 1)


async def cleanup(task, release, entered, exited):
    """Always release and observe thread exit, even after assertion failures."""
    release.set()
    try:
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), WAIT + 1)
    finally:
        if entered.is_set():
            await reached(exited)


def blob(entry):
    return Path(entry["recovery_blob"]).read_bytes()


@pytest.mark.asyncio
async def test_real_before_after_canvas_and_finalization_precede_return(turn, monkeypatch):
    edited = turn.workspace / "notes.txt"
    deleted = turn.workspace / "remove.txt"
    edited.write_bytes(b"inherited unsaved content\n")
    deleted.write_bytes(b"keep a recovery copy\n")
    canvas = turn.workspace / "canvas"
    canvas.mkdir()
    (canvas / "index.html").write_bytes(b"<main>Existing tools</main>\n")
    entered, release, exited = (threading.Event() for _ in range(3))
    real_finalize = preparation.finalize_workspace_snapshot
    lease = asyncio.Lock()
    await lease.acquire()  # The caller acquires/releases its own launch lease.

    def finalize(snapshot):
        entered.set()
        try:
            assert release.wait(WAIT), "test did not release finalization"
            return real_finalize(snapshot)
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)

    async def provider():
        assert lease.locked()
        before = turn.before()
        assert before["conversation_id"] == 71
        assert before["generation_id"] == 83
        assert blob(before["files"]["notes.txt"]) == b"inherited unsaved content\n"
        assert blob(before["files"]["remove.txt"]) == b"keep a recovery copy\n"
        assert blob(before["files"]["canvas/index.html"]) == b"<main>Existing tools</main>\n"
        # Capture precedes bootstrap; bootstrap completes before provider entry.
        assert "canvas/CLAUDE.md" not in before["files"]
        assert (canvas / "CLAUDE.md").read_text() == "Keep existing Canvas tools."
        assert (canvas / "CANVAS_GUIDE.md").is_file()
        assert (canvas / "index.html").read_bytes() == b"<main>Existing tools</main>\n"
        edited.write_bytes(b"provider edit\n")
        deleted.unlink()
        (turn.workspace / "new.txt").write_bytes(b"provider created\n")

    task = asyncio.create_task(turn.run(provider, canvas_enabled=True))
    try:
        await reached(entered)
        assert not task.done()
        assert lease.locked()
        assert not turn.reports
        release.set()
        await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
        assert exited.is_set()
        assert lease.locked(), "preparation must not release the caller's lease"
        report, = turn.reports
        changes = {item["path"]: item for item in report["changed_files"]}
        assert changes["notes.txt"]["status"] == "modified"
        assert Path(changes["notes.txt"]["after_recovery_blob"]).read_bytes() == b"provider edit\n"
        assert changes["remove.txt"]["status"] == "deleted"
        assert Path(changes["remove.txt"]["recovery_blob"]).read_bytes() == b"keep a recovery copy\n"
        assert changes["new.txt"]["status"] == "created"
        after = json.loads(Path(report["after_manifest_path"]).read_text())
        assert blob(after["files"]["notes.txt"]) == b"provider edit\n"
        assert "remove.txt" not in after["files"]
        assert edited.read_bytes() == b"provider edit\n"  # No automatic restore.
        assert all(turn.status(stage) == ["ok"] for stage in (
            "safety_capture", "canvas_preparation", "provider_handler", "finalize",
        ))
        assert not turn.status("lease_released")
    finally:
        await cleanup(task, release, entered, exited)
        lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("finalization_failure", [False, True])
async def test_provider_error_keeps_original_exception_and_real_finalization(
    turn, monkeypatch, finalization_failure,
):
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before failure\n")
    original = RuntimeError("controlled provider failure")
    real_finalize = preparation.finalize_workspace_snapshot

    def finalize(snapshot):
        report = real_finalize(snapshot)
        if finalization_failure:
            raise OSError("controlled failure after persisting recovery report")
        return report

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)

    async def provider():
        assert blob(turn.before()["files"]["notes.txt"]) == b"before failure\n"
        path.write_bytes(b"edit before failure\n")
        raise original

    with pytest.raises(RuntimeError) as caught:
        await turn.run(provider)
    assert caught.value is original
    report_path, = turn.recovery.rglob("change-report.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert turn.reports == ([] if finalization_failure else [report])
    assert Path(report["changed_files"][0]["after_recovery_blob"]).read_bytes() == b"edit before failure\n"
    assert turn.status("provider_handler") == ["error"]
    assert turn.status("finalize") == ["error" if finalization_failure else "ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["cancel", "timeout"])
async def test_capture_abandonment_does_not_mistake_cancelled_task_for_thread_exit(
    turn, monkeypatch, outcome,
):
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before\n")
    entered, release, exited = (threading.Event() for _ in range(3))
    observed = {}
    real_capture = preparation.capture_workspace_snapshot

    def capture(*args, **kwargs):
        observed["stop"] = kwargs["stop_event"]
        entered.set()
        try:
            assert release.wait(WAIT), "test did not release capture worker"
            try:
                return real_capture(*args, **kwargs)
            except preparation.SnapshotAbandoned:
                observed["abandoned"] = True
                raise
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "capture_workspace_snapshot", capture)
    launched = []

    async def provider():
        launched.append(True)
        assert observed["stop"].is_set()
        assert not exited.is_set(), "worker exit needs separate acknowledgement"
        path.write_bytes(b"provider already launched\n")

    task = asyncio.create_task(turn.run(
        provider, snapshot_timeout=0.01 if outcome == "timeout" else WAIT,
    ))
    try:
        await reached(entered)
        if outcome == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
            assert not launched
            assert turn.status("safety_capture") == ["cancelled"]
        else:
            # Exercise the real hard deadline (minimum 0.51s), not a sleep or
            # a stubbed timeout exception. The worker stays gated throughout.
            await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
            assert launched == [True]
            launching = [e for e in turn.events if e["phase"] == "launching"]
            assert "unavailable" in launching[-1]["message"].lower()
            assert "timed out" in launching[-1]["message"].lower()
            assert turn.status("safety_capture") == ["error"]
        assert observed["stop"].is_set()
        assert not exited.is_set()
        assert not turn.reports
        assert not turn.status("finalize")
    finally:
        await cleanup(task, release, entered, exited)
    assert observed["abandoned"] is True
    assert not list(turn.recovery.rglob("manifest.json"))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_finalization_failure_is_advisory_but_cancellation_propagates(
    turn, monkeypatch, failure,
):
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before\n")
    original = failure("controlled finalization outcome")

    def finalize(snapshot):
        assert Path(snapshot.manifest_path).is_file()
        raise original

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)

    async def provider():
        path.write_bytes(b"after\n")

    if failure is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError) as caught:
            await turn.run(provider)
        assert caught.value is original
        assert turn.status("finalize") == ["cancelled"]
    else:
        await turn.run(provider)
        assert turn.status("finalize") == ["error"]
    assert path.read_bytes() == b"after\n"
    assert blob(turn.before()["files"]["notes.txt"]) == b"before\n"
    assert not turn.reports
    assert turn.status("provider_handler") == ["ok"]


@pytest.mark.asyncio
async def test_real_partial_capture_reports_skips_without_claiming_protection(turn):
    (turn.workspace / "small.txt").write_bytes(b"protected\n")
    # Sparse oversized input triggers the real safety cap without patching its
    # constants or allocating a large buffer. Eight MiB is the shipped cap.
    with (turn.workspace / "large.bin").open("wb") as stream:
        stream.truncate(8 * 1024 * 1024 + 1)

    async def provider():
        before = turn.before()
        assert blob(before["files"]["small.txt"]) == b"protected\n"
        assert before["files"]["large.bin"]["recovery_blob"] is None
        assert {s["path"]: s["reason"] for s in before["skipped"]} == {
            "large.bin": "file_too_large",
        }

    await turn.run(provider)
    launching = [e for e in turn.events if e["phase"] == "launching"]
    assert "partial" in launching[-1]["message"].lower()
    assert "protected" not in launching[-1]["message"].lower()
    assert launching[-1]["recovery_stats"]["skipped_count"] == 1
    report, = turn.reports  # Warnings alone must surface, even with no edits.
    assert report["changed_count"] == 0
    assert report["unverified_files"] == ["large.bin"]
    assert report["unverified_count"] == 1
    assert any("partial" in message.lower() for message in report["warnings"])


@pytest.mark.asyncio
async def test_unchanged_workspace_finalizes_without_emitting_empty_report(turn):
    (turn.workspace / "notes.txt").write_bytes(b"unchanged\n")

    async def provider():
        assert blob(turn.before()["files"]["notes.txt"]) == b"unchanged\n"

    await turn.run(provider)
    report_path, = turn.recovery.rglob("change-report.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["changed_count"] == 0
    assert report["warnings"] == []
    assert Path(report["after_manifest_path"]).is_file()
    assert turn.reports == []
    assert turn.status("finalize") == ["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize("coverage", ["disabled", "no_project", "absent", "error"])
async def test_absent_recovery_still_runs_provider_without_false_report(turn, monkeypatch, coverage):
    options = {}
    if coverage == "disabled":
        options["recovery_enabled"] = False
    elif coverage == "no_project":
        options["project_dir"] = None
    elif coverage == "absent":
        options["project_dir"] = str(turn.workspace / "does-not-exist")
    else:
        def capture(*args, **kwargs):
            raise OSError("controlled unreadable storage")
        monkeypatch.setattr(preparation, "capture_workspace_snapshot", capture)
    launched = []

    async def provider():
        launched.append(True)

    await turn.run(provider, **options)
    assert launched == [True]
    assert turn.status("provider_handler") == ["ok"]
    assert not turn.reports
    assert not turn.status("finalize")
    assert not list(turn.recovery.rglob("manifest.json"))
    assert not any("protected" in e["message"].lower() for e in turn.events)
    if coverage in {"absent", "error"}:
        assert "unavailable" in turn.events[-1]["message"].lower()
    else:
        assert not turn.status("safety_capture")


@pytest.mark.asyncio
async def test_canvas_timeout_is_advisory_and_worker_exit_is_observed(turn, monkeypatch):
    entered, release, exited = (threading.Event() for _ in range(3))
    launched = []

    def canvas(project, guidance):
        assert Path(project) == turn.workspace
        entered.set()
        try:
            assert release.wait(WAIT), "test did not release Canvas worker"
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "ensure_canvas_workspace", canvas)

    async def provider():
        assert entered.is_set()
        assert not exited.is_set()
        launched.append(True)

    # The Canvas timeout must allow enough time for thread dispatch on CI.
    task = asyncio.create_task(turn.run(
        provider, recovery_enabled=False, canvas_enabled=True, snapshot_timeout=0.25,
    ))
    try:
        await reached(entered)
        await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
        assert launched == [True]
        assert turn.status("canvas_preparation") == ["error"]
        assert turn.status("provider_handler") == ["ok"]
    finally:
        await cleanup(task, release, entered, exited)


@pytest.mark.asyncio
async def test_provider_cancellation_waits_for_real_finalization_before_propagating(turn, monkeypatch):
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before cancellation\n")
    provider_entered = asyncio.Event()
    provider_release = asyncio.Event()
    entered, release, exited = (threading.Event() for _ in range(3))
    real_finalize = preparation.finalize_workspace_snapshot

    async def provider():
        path.write_bytes(b"edit before cancellation\n")
        provider_entered.set()
        await asyncio.wait_for(provider_release.wait(), WAIT)

    def finalize(snapshot):
        entered.set()
        try:
            assert release.wait(WAIT), "test did not release finalization"
            return real_finalize(snapshot)
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)
    task = asyncio.create_task(turn.run(provider))
    try:
        await asyncio.wait_for(provider_entered.wait(), WAIT + 1)
        task.cancel()
        await reached(entered)
        assert not task.done()
        assert not turn.reports
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
        report, = turn.reports
        assert Path(report["changed_files"][0]["after_recovery_blob"]).read_bytes() == b"edit before cancellation\n"
        assert turn.status("provider_handler") == ["cancelled"]
        assert turn.status("finalize") == ["ok"]
    finally:
        provider_release.set()
        await cleanup(task, release, entered, exited)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_failed", [False, True])
@pytest.mark.parametrize("worker_failure", [None, OSError, asyncio.CancelledError])
async def test_repeated_cancellation_settles_worker_and_observes_failure(
    turn, monkeypatch, capsys, provider_failed, worker_failure,
):
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before\n")
    entered, release, exited = (threading.Event() for _ in range(3))
    real_finalize = preparation.finalize_workspace_snapshot
    original = worker_failure("controlled worker outcome") if worker_failure else None

    async def provider():
        path.write_bytes(b"after\n")
        if provider_failed:
            raise ValueError("provider failed before cleanup")

    def finalize(snapshot):
        entered.set()
        try:
            assert release.wait(WAIT), "test did not release finalization"
            report = real_finalize(snapshot)
            if original is not None:
                raise original
            return report
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)
    propagated = []

    async def run():
        try:
            await turn.run(provider)
        except asyncio.CancelledError as exc:
            propagated.append(exc)
            raise

    task = asyncio.create_task(run())
    try:
        await reached(entered)
        for index in range(3):
            task.cancel(f"cleanup stop {index}")
            await asyncio.wait({task}, timeout=0.01)
            assert not task.done()
            assert not exited.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
        # asyncio.shield normalizes cancellation on its own future; inspect
        # the exception leaving preparation inside the original caller task.
        assert len(propagated) == 1
        assert propagated[0].args == ("cleanup stop 0",)
        assert task.cancelling() == 3, "Cleanup must not erase cancellation requests"
        await reached(exited)
        report_path, = turn.recovery.rglob("change-report.json")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        change, = report["changed_files"]
        assert Path(change["after_recovery_blob"]).read_bytes() == b"after\n"
        assert turn.reports == [], "Cancelled callers do not deliver a live report"
        assert turn.status("finalize") == ["cancelled"]
        assert turn.status("provider_handler") == ["error" if provider_failed else "ok"]
        logged = capsys.readouterr().out
        assert logged.count("Change report failed") == (1 if worker_failure is OSError else 0)
    finally:
        await cleanup(task, release, entered, exited)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at", ["before_worker", "worker_completion"])
async def test_cancellation_at_worker_boundaries_preserves_real_report(turn, monkeypatch, cancel_at):
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before\n")
    real_finalize = preparation.finalize_workspace_snapshot
    loop = asyncio.get_running_loop()
    exited = threading.Event()
    task = None

    async def provider():
        path.write_bytes(b"after\n")

    async def timed(stage, operation):
        if stage == "finalize" and cancel_at == "before_worker":
            asyncio.current_task().cancel("before worker dispatch")
        return await turn.timed(stage, operation)

    def finalize(snapshot):
        try:
            report = real_finalize(snapshot)
            if cancel_at == "worker_completion":
                # Queue cancellation before the thread's result callback. This
                # exercises completion and cancellation in the same loop turn.
                loop.call_soon_threadsafe(task.cancel, "worker completed")
            return report
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)
    task = asyncio.create_task(turn.run(provider, timed_await=timed))
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
        assert exited.is_set()
        report_path, = turn.recovery.rglob("change-report.json")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert Path(report["changed_files"][0]["after_recovery_blob"]).read_bytes() == b"after\n"
        assert turn.reports == []
        assert turn.status("finalize") == ["cancelled"]
    finally:
        await asyncio.gather(task, return_exceptions=True)
        await reached(exited)


@pytest.mark.asyncio
async def test_shutdown_style_cancellation_of_owned_tasks_waits_for_thread(turn, monkeypatch):
    """Cancel only tasks created by this scenario, as loop teardown would."""
    path = turn.workspace / "notes.txt"
    path.write_bytes(b"before\n")
    entered, release, exited = (threading.Event() for _ in range(3))
    real_finalize = preparation.finalize_workspace_snapshot

    async def provider():
        path.write_bytes(b"after\n")

    def finalize(snapshot):
        entered.set()
        try:
            assert release.wait(WAIT), "test did not release finalization"
            return real_finalize(snapshot)
        finally:
            exited.set()

    monkeypatch.setattr(preparation, "finalize_workspace_snapshot", finalize)
    previous_tasks = asyncio.all_tasks()
    task = asyncio.create_task(turn.run(provider))
    try:
        await reached(entered)
        owned_tasks = asyncio.all_tasks() - previous_tasks
        assert task in owned_tasks
        for owned in owned_tasks:
            owned.cancel("shutdown-style stop")
        await asyncio.wait({task}, timeout=0.05)
        assert not task.done(), "Cancelling child awaiters must not stand for filesystem exit"
        assert not exited.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), WAIT + 1)
        assert exited.is_set()
        report_path, = turn.recovery.rglob("change-report.json")
        assert json.loads(report_path.read_text(encoding="utf-8"))["changed_count"] == 1
    finally:
        await cleanup(task, release, entered, exited)
