"""
@file tests/workers/test_job_manager.py
@brief pytest-qt tests for CancelToken, ProgressThrottler, BaseJob, and JobManager.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QThreadPool
from pytestqt.qtbot import QtBot

from lotm_forge.core.errors import (
    ArchiveIOError,
    ForgeError,
    OperationCancelledError,
)
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    PreviewPayload,
    ProgressInfo,
)
from lotm_forge.workers.job_manager import (
    BaseJob,
    CancelToken,
    JobCategory,
    JobHandle,
    JobManager,
    ProgressThrottler,
)


class _FakeSession:
    """Minimal ArchiveSessionProtocol stand-in for testing JobManager leases."""

    def __init__(self, label: str = "test.big") -> None:
        self._path = Path(label)
        self._closed = False
        self.close_calls = 0

    @property
    def source_path(self) -> Path:
        return self._path

    @property
    def source_label(self) -> str:
        return self._path.name

    @property
    def closed(self) -> bool:
        return self._closed

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        return []

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"", total_size=0, truncated=False)

    def close(self) -> None:
        self.close_calls += 1
        self._closed = True


class _CallableJob(BaseJob):
    """Test job delegating execute() to a provided callable."""

    def __init__(
        self,
        fn: Callable[[_CallableJob], object],
        description: str = "test job",
        *,
        session: _FakeSession | None = None,
        category: JobCategory = JobCategory.USER,
        progress_interval_sec: float = 0.05,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            description,
            session=session,
            category=category,
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )
        self._fn = fn

    def execute(self) -> object:
        return self._fn(self)


def _make_progress(done: int, total: int) -> ProgressInfo:
    """Create a ProgressInfo snapshot for throttling assertions."""
    return ProgressInfo(
        entry_name="data\\a.ini",
        bytes_transferred=done,
        file_size=total,
        total_bytes_transferred=done,
        total_archive_size=total,
    )


def test_cancel_token_lifecycle() -> None:
    token = CancelToken()
    assert token.is_cancelled is False
    token.raise_if_cancelled("not cancelled")

    token.cancel()
    token.cancel()
    assert token.is_cancelled is True

    with pytest.raises(OperationCancelledError) as exc_info:
        token.raise_if_cancelled("stopped early")
    assert exc_info.value.user_message == "stopped early"


def test_progress_throttler_validation_and_rate_limiting() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        ProgressThrottler(min_interval_sec=-0.1)

    now = 10.0
    throttler = ProgressThrottler(min_interval_sec=0.05, clock=lambda: now)

    # First report is always emitted.
    assert throttler.should_emit(_make_progress(10, 100)) is True
    # Suppressed inside the interval.
    now = 10.02
    assert throttler.should_emit(_make_progress(20, 100)) is False
    # Allowed once interval elapses.
    now = 10.05
    assert throttler.should_emit(_make_progress(50, 100)) is True
    # Final 100% report always passes even inside the interval.
    now = 10.06
    assert throttler.should_emit(_make_progress(100, 100)) is True
    # Duplicate 100% report inside the interval is throttled normally.
    now = 10.07
    assert throttler.should_emit(_make_progress(100, 100)) is False


def test_progress_throttler_first_report_already_complete() -> None:
    now = 1.0
    throttler = ProgressThrottler(min_interval_sec=0.1, clock=lambda: now)

    assert throttler.should_emit(_make_progress(100, 100)) is True
    now = 1.01
    assert throttler.should_emit(_make_progress(100, 100)) is False
    now = 1.20
    assert throttler.should_emit(_make_progress(100, 100)) is True


def test_base_job_abstract_execute_and_progress_callback() -> None:
    base = BaseJob("abstract")
    assert base.description == "abstract"
    assert base.session is None
    assert base.category == JobCategory.USER
    with pytest.raises(NotImplementedError):
        base.execute()

    bg_base = BaseJob("preview", category=JobCategory.BACKGROUND)
    assert bg_base.category == JobCategory.BACKGROUND

    now = 0.0
    job = _CallableJob(lambda _j: None, progress_interval_sec=0.1, clock=lambda: now)
    received: list[ProgressInfo] = []
    job.signals.progress.connect(lambda _jid, info: received.append(info))

    cb = job.make_progress_callback()
    assert cb(_make_progress(10, 100)) is True
    now = 0.02
    assert cb(_make_progress(20, 100)) is True
    assert len(received) == 1

    job.cancel()
    assert cb(_make_progress(30, 100)) is False
    assert len(received) == 1


def test_base_job_run_lifecycle_synchronously() -> None:
    # Direct main-thread calls verify BaseJob.run() signal ordering under coverage.
    ok_events: list[str] = []
    ok_job = _CallableJob(lambda _j: "result-value", "sync ok")
    ok_job.signals.started.connect(lambda _jid: ok_events.append("started"))
    ok_job.signals.succeeded.connect(lambda _jid, res: ok_events.append(f"ok:{res}"))
    ok_job.signals.finished.connect(lambda _jid: ok_events.append("finished"))
    ok_job.run()
    assert ok_events == ["started", "ok:result-value", "finished"]

    cancel_events: list[str] = []
    cancel_job = _CallableJob(lambda _j: "never", "sync cancel")
    cancel_job.signals.started.connect(lambda _jid: cancel_events.append("started"))
    cancel_job.signals.cancelled.connect(
        lambda _jid, reason: cancel_events.append(f"cancelled:{reason}"),
    )
    cancel_job.signals.finished.connect(lambda _jid: cancel_events.append("finished"))
    cancel_job.cancel()
    cancel_job.run()
    assert cancel_events == ["started", "cancelled:Cancelled sync cancel.", "finished"]

    forge_err = ArchiveIOError("IO broken", "lock")
    forge_failures: list[object] = []
    forge_job = _CallableJob(lambda _j: (_ for _ in ()).throw(forge_err), "sync io")
    forge_job.signals.failed.connect(lambda _jid, err: forge_failures.append(err))
    forge_job.run()
    assert forge_failures == [forge_err]

    unexpected_failures: list[object] = []
    boom_job = _CallableJob(
        lambda _j: (_ for _ in ()).throw(RuntimeError("unexpected")),
        "sync boom",
    )
    boom_job.signals.failed.connect(lambda _jid, err: unexpected_failures.append(err))
    boom_job.run()
    assert len(unexpected_failures) == 1
    assert isinstance(unexpected_failures[0], ForgeError)
    assert unexpected_failures[0].detail == "unexpected"


def test_job_manager_configuration_and_validation(qtbot: QtBot) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        JobManager(max_threads=0)

    default_mgr = JobManager()
    assert 2 <= default_mgr.max_threads <= 4

    custom_pool = QThreadPool()
    custom_pool.setMaxThreadCount(3)
    pool_mgr = JobManager(thread_pool=custom_pool)
    assert pool_mgr.max_threads == 3

    override_mgr = JobManager(thread_pool=custom_pool, max_threads=2)
    assert override_mgr.max_threads == 2

    default_mgr.shutdown()
    pool_mgr.shutdown()
    override_mgr.shutdown()


def test_job_manager_success_and_progress_signals(qtbot: QtBot) -> None:
    manager = JobManager(max_threads=2)
    now = 0.0
    events: list[str] = []
    progress_updates: list[ProgressInfo] = []
    results: list[object] = []
    active_counts: list[int] = []
    user_counts: list[int] = []
    submitted: list[JobHandle] = []

    manager.job_submitted.connect(submitted.append)
    manager.job_started.connect(lambda _jid, desc: events.append(f"start:{desc}"))
    manager.job_progress.connect(lambda _jid, info: progress_updates.append(info))
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_finished.connect(lambda _jid: events.append("finish"))
    manager.active_count_changed.connect(active_counts.append)
    manager.user_active_count_changed.connect(user_counts.append)

    def work(job: _CallableJob) -> str:
        nonlocal now
        cb = job.make_progress_callback()
        cb(_make_progress(25, 100))
        now = 0.01
        cb(_make_progress(50, 100))
        now = 0.02
        cb(_make_progress(100, 100))
        return "ok"

    job = _CallableJob(work, "compute", progress_interval_sec=0.05, clock=lambda: now)
    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            handle = manager.submit(job)
            assert handle.description == "compute"
            assert handle.category == JobCategory.USER
            assert handle.is_cancelled is False

        assert len(submitted) == 1
        assert submitted[0] == handle
        assert events == ["start:compute", "finish"]
        assert results == ["ok"]
        assert [p.total_bytes_transferred for p in progress_updates] == [25, 100]
        assert active_counts == [1, 0]
        assert user_counts == [1, 0]
        assert manager.active_job_count() == 0
        assert manager.has_active_jobs() is False
    finally:
        manager.shutdown()


def test_job_manager_categories_filtering_and_targeted_cancel(qtbot: QtBot) -> None:
    manager = JobManager(max_threads=2)
    session = _FakeSession("cat.big")
    other_session = _FakeSession("other.big")
    user_counts: list[int] = []
    submitted: list[JobHandle] = []
    manager.user_active_count_changed.connect(user_counts.append)
    manager.job_submitted.connect(submitted.append)

    user_started = threading.Event()
    user_release = threading.Event()
    bg_started = threading.Event()
    bg_release = threading.Event()

    def user_work(_job: _CallableJob) -> str:
        user_started.set()
        user_release.wait(timeout=5.0)
        return "user"

    def bg_work(_job: _CallableJob) -> str:
        bg_started.set()
        bg_release.wait(timeout=5.0)
        return "bg"

    try:
        user_handle = manager.submit(
            _CallableJob(
                user_work,
                "extract",
                session=session,
                category=JobCategory.USER,
            ),
        )
        bg_handle = manager.submit(
            _CallableJob(
                bg_work,
                "preview",
                session=session,
                category=JobCategory.BACKGROUND,
            ),
        )
        assert user_started.wait(timeout=5.0)
        assert bg_started.wait(timeout=5.0)

        assert [h.category for h in submitted] == [
            JobCategory.USER,
            JobCategory.BACKGROUND,
        ]
        # Background submission does not trigger user_active_count_changed.
        assert user_counts == [1]

        assert manager.active_job_count() == 2
        assert manager.active_job_count(category=JobCategory.USER) == 1
        assert manager.active_job_count(category=JobCategory.BACKGROUND) == 1
        assert manager.active_job_count(session) == 2
        assert manager.active_job_count(session, category=JobCategory.USER) == 1
        assert manager.active_job_count(session, category=JobCategory.BACKGROUND) == 1
        assert manager.active_job_count(other_session, category=JobCategory.USER) == 0
        assert manager.has_active_jobs(category=JobCategory.USER) is True
        assert manager.has_active_jobs(session, category=JobCategory.BACKGROUND) is True

        assert [h.job_id for h in manager.active_jobs()] == [
            user_handle.job_id,
            bg_handle.job_id,
        ]
        assert [h.job_id for h in manager.active_jobs(category=JobCategory.USER)] == [
            user_handle.job_id,
        ]
        assert [
            h.job_id for h in manager.active_jobs(category=JobCategory.BACKGROUND)
        ] == [bg_handle.job_id]

        assert manager.get_job_category(user_handle.job_id) == JobCategory.USER
        assert manager.get_job_category(bg_handle.job_id) == JobCategory.BACKGROUND
        assert manager.get_job_category("unknown-id") is None

        # Cancelling USER category leaves BACKGROUND uncancelled.
        assert manager.cancel_all(category=JobCategory.USER) == 1
        assert user_handle.is_cancelled is True
        assert bg_handle.is_cancelled is False

        assert manager.cancel_all(category=JobCategory.BACKGROUND) == 1
        assert bg_handle.is_cancelled is True

        user_release.set()
        bg_release.set()
        qtbot.waitUntil(lambda: not manager.has_active_jobs(), timeout=5_000)
        assert user_counts == [1, 0]
        assert manager.get_job_category(user_handle.job_id) is None
    finally:
        user_release.set()
        bg_release.set()
        manager.shutdown()


def test_job_manager_error_and_unexpected_exception_forwarding(qtbot: QtBot) -> None:
    manager = JobManager(max_threads=2)
    failures: list[ForgeError] = []
    manager.job_failed.connect(lambda _jid, err: failures.append(err))

    def raise_forge(_job: _CallableJob) -> object:
        raise ArchiveIOError("Disk locked", "sharing violation")

    def raise_runtime(_job: _CallableJob) -> object:
        raise RuntimeError("boom")

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(_CallableJob(raise_forge, "read disk"))

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(_CallableJob(raise_runtime, "unexpected work"))

        assert len(failures) == 2
        assert isinstance(failures[0], ArchiveIOError)
        assert failures[0].user_message == "Disk locked"
        assert isinstance(failures[1], ForgeError)
        assert "unexpected work" in failures[1].user_message
        assert failures[1].detail == "boom"
    finally:
        manager.shutdown()


def test_job_manager_pre_cancelled_and_duplicate_submission(qtbot: QtBot) -> None:
    manager = JobManager(max_threads=2)
    cancelled_reasons: list[str] = []
    manager.job_cancelled.connect(lambda _jid, reason: cancelled_reasons.append(reason))

    pre_cancelled = _CallableJob(lambda _j: "never", "pre-cancel")
    pre_cancelled.cancel()

    started = threading.Event()
    release = threading.Event()

    def blocking_work(_job: _CallableJob) -> str:
        started.set()
        release.wait(timeout=5.0)
        return "done"

    blocker = _CallableJob(blocking_work, "blocker")
    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(pre_cancelled)
        assert cancelled_reasons == ["Cancelled pre-cancel."]

        handle = manager.submit(blocker)
        assert started.wait(timeout=5.0)
        with pytest.raises(ValueError, match="already running"):
            manager.submit(blocker)

        assert manager.cancel_job("unknown-id") is False
        assert manager.cancel_job(handle.job_id) is True
        assert handle.is_cancelled is True
        handle.cancel()

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()
    finally:
        release.set()
        manager.shutdown()


def test_job_manager_session_lease_defers_close_until_all_jobs_finish(
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=2)
    session = _FakeSession("mod.big")
    closed_sessions: list[object] = []
    manager.session_closed.connect(closed_sessions.append)

    job1_started = threading.Event()
    job1_release = threading.Event()
    job2_started = threading.Event()
    job2_release = threading.Event()

    def work1(_job: _CallableJob) -> str:
        job1_started.set()
        job1_release.wait(timeout=5.0)
        return "one"

    def work2(_job: _CallableJob) -> str:
        job2_started.set()
        job2_release.wait(timeout=5.0)
        return "two"

    try:
        assert manager.active_job_count(session) == 0
        assert manager.is_session_closing(session) is False
        assert manager.cancel_session_jobs(session) == 0

        manager.submit(_CallableJob(work1, "job1", session=session))
        manager.submit(_CallableJob(work2, "job2", session=session))

        assert job1_started.wait(timeout=5.0)
        assert job2_started.wait(timeout=5.0)
        assert manager.active_job_count(session) == 2
        assert manager.has_active_jobs(session) is True

        # Defer closing while both workers hold leases.
        assert manager.request_close_session(session, cancel_active=False) is False
        assert manager.is_session_closing(session) is True
        assert session.closed is False

        # New jobs targeting a closing session must be rejected immediately.
        with pytest.raises(ArchiveIOError, match="closing or closed"):
            manager.submit(_CallableJob(lambda _j: None, "late", session=session))

        # Finishing the first job must NOT close the session yet.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            job1_release.set()
        assert manager.active_job_count(session) == 1
        assert session.closed is False
        assert closed_sessions == []

        # Finishing the final job releases the lease and closes the session.
        with qtbot.waitSignal(manager.session_closed, timeout=5_000):
            job2_release.set()

        assert session.closed is True
        assert session.close_calls == 1
        assert closed_sessions == [session]
        assert manager.active_job_count(session) == 0
        assert manager.is_session_closing(session) is False
    finally:
        job1_release.set()
        job2_release.set()
        manager.shutdown()


def test_job_manager_close_session_immediate_and_cancel_active(
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=2)
    closed_sessions: list[object] = []
    cancelled_events: list[str] = []
    manager.session_closed.connect(closed_sessions.append)
    manager.job_cancelled.connect(lambda _jid, reason: cancelled_events.append(reason))

    # Idle session closes immediately.
    idle_session = _FakeSession("idle.big")
    assert manager.request_close_session(idle_session) is True
    assert idle_session.closed is True
    assert closed_sessions == [idle_session]

    # Already-closed session is a no-op and rejects submissions.
    assert manager.request_close_session(idle_session) is True
    assert idle_session.close_calls == 1
    with pytest.raises(ArchiveIOError, match="closing or closed"):
        manager.submit(_CallableJob(lambda _j: None, "closed", session=idle_session))

    # Active session closed with cancel_active=True cancels its workers.
    busy_session = _FakeSession("busy.big")
    started = threading.Event()

    def cancellable_work(job: _CallableJob) -> str:
        started.set()
        while not job.cancel_token.is_cancelled:
            threading.Event().wait(0.01)
        job.cancel_token.raise_if_cancelled("Cancelled busy worker.")
        return "never"

    try:
        manager.submit(_CallableJob(cancellable_work, "busy", session=busy_session))
        assert started.wait(timeout=5.0)

        with qtbot.waitSignal(manager.session_closed, timeout=5_000):
            closed_now = manager.request_close_session(
                busy_session,
                cancel_active=True,
            )
            assert closed_now is False

        assert busy_session.closed is True
        assert cancelled_events == ["Cancelled busy worker."]
    finally:
        manager.shutdown()


def test_job_manager_shutdown_and_defensive_slot_guards(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    manager = JobManager(max_threads=2)
    session = _FakeSession("shutdown.big")
    started = threading.Event()

    def wait_cancel(job: _CallableJob) -> None:
        started.set()
        while not job.cancel_token.is_cancelled:
            threading.Event().wait(0.01)
        job.cancel_token.raise_if_cancelled()

    try:
        manager.submit(_CallableJob(wait_cancel, "shutdown-job", session=session))
        assert started.wait(timeout=5.0)
        assert manager.request_close_session(session, cancel_active=False) is False

        # shutdown() cancels, waits, and closes pending sessions before drain.
        assert manager.shutdown(timeout_ms=5_000) is True
        assert session.closed is True
        QCoreApplication.processEvents()
    finally:
        manager.shutdown()

    # Defensive slot guards for unknown or already-cleaned job IDs.
    started_payloads: list[tuple[str, str]] = []
    manager.job_started.connect(lambda jid, desc: started_payloads.append((jid, desc)))
    manager._on_job_started("missing-job")
    assert started_payloads == [("missing-job", "")]
    manager._on_job_finished("missing-job")

    # Already-closed session passed directly to _close_session_now does not re-close.
    prior_closes = session.close_calls
    manager._close_session_now(session)
    assert session.close_calls == prior_closes

    # Test shutdown() returning False when thread pool does not finish in time.
    other = JobManager(max_threads=1)
    monkeypatch.setattr(other._thread_pool, "waitForDone", lambda _ms: False)
    assert other.shutdown(timeout_ms=1) is False

    # Test cancel_all() count with active job.
    mgr_cancel = JobManager(max_threads=1)
    run_started = threading.Event()
    run_release = threading.Event()

    def hold(_job: _CallableJob) -> None:
        run_started.set()
        run_release.wait(timeout=5.0)

    try:
        mgr_cancel.submit(_CallableJob(hold, "hold"))
        assert run_started.wait(timeout=5.0)
        assert mgr_cancel.cancel_all() == 1
        with qtbot.waitSignal(mgr_cancel.job_finished, timeout=5_000):
            run_release.set()
    finally:
        run_release.set()
        mgr_cancel.shutdown()


def test_job_manager_shutdown_skips_non_pending_leases(qtbot: QtBot) -> None:
    manager = JobManager(max_threads=1)
    session = _FakeSession("keep_open.big")
    started = threading.Event()

    def wait_cancel(job: _CallableJob) -> None:
        started.set()
        while not job.cancel_token.is_cancelled:
            threading.Event().wait(0.01)

    try:
        manager.submit(_CallableJob(wait_cancel, "keep-open", session=session))
        assert started.wait(timeout=5.0)

        # Without request_close_session, shutdown() must not close the session itself.
        assert manager.shutdown(timeout_ms=5_000) is True
        assert session.closed is False
        QCoreApplication.processEvents()
    finally:
        manager.shutdown()


def test_job_manager_cancel_session_jobs_ignores_stale_id(qtbot: QtBot) -> None:
    manager = JobManager(max_threads=1)
    session = _FakeSession("stale.big")
    started = threading.Event()
    release = threading.Event()

    def hold(_job: _CallableJob) -> None:
        started.set()
        release.wait(timeout=5.0)

    try:
        handle = manager.submit(_CallableJob(hold, "hold", session=session))
        assert started.wait(timeout=5.0)
        # Inject a stale ID to verify defensive branch inside cancel_session_jobs.
        lease: Any = manager._leases[id(session)]
        lease.active_job_ids.add("ghost-job-id")
        assert manager.active_job_count(session, category=JobCategory.USER) == 1
        assert manager.cancel_session_jobs(session) == 1
        lease.active_job_ids.discard("ghost-job-id")
        assert handle.is_cancelled is True
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()
    finally:
        release.set()
        manager.shutdown()


def test_job_manager_multi_session_leases_and_deferred_close(
    qtbot: QtBot,
) -> None:
    class _MultiSessionJob(BaseJob):
        def __init__(
            self,
            sessions: tuple[_FakeSession, ...],
            started_evt: threading.Event,
            release_evt: threading.Event,
            *,
            primary: _FakeSession | None = None,
        ) -> None:
            super().__init__(
                "multi-session read",
                session=primary,
                sessions=sessions,
                category=JobCategory.BACKGROUND,
            )
            self._started = started_evt
            self._release = release_evt

        def execute(self) -> str:
            self._started.set()
            self._release.wait(timeout=5.0)
            return "ok"

    manager = JobManager(max_threads=1)
    s1 = _FakeSession("base.big")
    s2 = _FakeSession("target.big")
    closed_session = _FakeSession("closed.big")
    closed_session.close()
    started = threading.Event()
    release = threading.Event()

    try:
        # Submitting with one closed session fails atomically without leasing s1.
        bad_job = _MultiSessionJob((s1, closed_session), started, release)
        with pytest.raises(ArchiveIOError, match="closing or closed"):
            manager.submit(bad_job)
        assert manager.active_job_count(s1) == 0

        # Deduplicates repeated session references cleanly.
        job = _MultiSessionJob((s1, s2, s1), started, release, primary=s1)
        assert job.session is s1
        assert job.sessions == (s1, s2)

        manager.submit(job)
        assert started.wait(timeout=5.0)
        assert manager.active_job_count(s1) == 1
        assert manager.active_job_count(s2) == 1

        # Requesting close on both defers until the multi-session job finishes.
        assert manager.request_close_session(s1) is False
        assert manager.request_close_session(s2) is False
        assert s1.closed is False
        assert s2.closed is False

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()
        assert s1.closed is True
        assert s2.closed is True
        assert manager.active_job_count() == 0
    finally:
        release.set()
        manager.shutdown()
