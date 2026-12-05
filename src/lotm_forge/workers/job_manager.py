"""
@file src/lotm_forge/workers/job_manager.py
@brief QThreadPool job manager with session lease guards and throttled progress.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot

from lotm_forge.core.errors import (
    ArchiveIOError,
    ForgeError,
    OperationCancelledError,
)
from lotm_forge.core.session import (
    ArchiveSessionProtocol,
    ProgressCallback,
    ProgressInfo,
)

logger = logging.getLogger("lotm_forge.workers.job_manager")

DEFAULT_PROGRESS_INTERVAL_SEC = 0.05


class JobCategory(StrEnum):
    """Classification distinguishing user-initiated tasks from internal previews."""

    USER = "user"
    BACKGROUND = "background"


class CancelToken:
    """
    Thread-safe cooperative cancellation token shared between UI and workers.
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def is_cancelled(self) -> bool:
        """Whether cancellation has been requested."""
        return self._event.is_set()

    def cancel(self) -> None:
        """Signal cooperative cancellation idempotently."""
        self._event.set()

    def raise_if_cancelled(self, message: str = "Operation cancelled.") -> None:
        """
        Raise `OperationCancelledError` if cancellation has been requested.

        Parameters
        ----------
        message : str, default="Operation cancelled."
            User-facing cancellation summary message.

        Raises
        ------
        OperationCancelledError
            If `is_cancelled` is ``True``.
        """
        if self._event.is_set():
            raise OperationCancelledError(message)


class ProgressThrottler:
    """
    Rate-limiter preventing high-frequency C++ progress callbacks from flooding Qt.

    Parameters
    ----------
    min_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum elapsed seconds between consecutive intermediate progress updates.
    clock : Callable[[], float] | None, default=None
        Monotonic clock source (defaults to `time.monotonic`).

    Raises
    ------
    ValueError
        If `min_interval_sec` is negative.
    """

    def __init__(
        self,
        min_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if min_interval_sec < 0.0:
            raise ValueError("min_interval_sec must be non-negative.")
        self._min_interval_sec = min_interval_sec
        self._clock = clock if clock is not None else time.monotonic
        self._last_emit_time: float | None = None
        self._completed_emitted = False

    def should_emit(self, info: ProgressInfo) -> bool:
        """
        Decide whether a progress report should be forwarded to the UI thread.

        Always permits the first progress report and the first final 100% report,
        while throttling intermediate updates to `min_interval_sec`.

        Parameters
        ----------
        info : ProgressInfo
            Incoming progress telemetry snapshot.

        Returns
        -------
        bool
            ``True`` when the report should be emitted as a Qt signal.
        """
        now = self._clock()
        if self._last_emit_time is None:
            self._last_emit_time = now
            if (
                info.total_archive_size > 0
                and info.total_bytes_transferred >= info.total_archive_size
            ):
                self._completed_emitted = True
            return True

        is_complete = (
            info.total_archive_size > 0
            and info.total_bytes_transferred >= info.total_archive_size
        )
        if is_complete and not self._completed_emitted:
            self._completed_emitted = True
            self._last_emit_time = now
            return True

        if now - self._last_emit_time >= self._min_interval_sec:
            self._last_emit_time = now
            return True

        return False


class JobSignals(QObject):
    """
    Qt signal carrier for a single background job lifecycle.

    Attributes
    ----------
    started : Signal(str)
        Emitted with ``job_id`` when execution begins on a worker thread.
    progress : Signal(str, object)
        Emitted with ``(job_id, ProgressInfo)`` on throttled progress updates.
    succeeded : Signal(str, object)
        Emitted with ``(job_id, result)`` when `execute()` completes normally.
    failed : Signal(str, object)
        Emitted with ``(job_id, ForgeError)`` when execution raises an error.
    cancelled : Signal(str, str)
        Emitted with ``(job_id, reason)`` when cooperatively cancelled.
    finished : Signal(str)
        Always emitted last with ``job_id`` regardless of outcome.
    """

    started = Signal(str)
    progress = Signal(str, object)
    succeeded = Signal(str, object)
    failed = Signal(str, object)
    cancelled = Signal(str, str)
    finished = Signal(str)


class BaseJob(QRunnable):
    """
    Base `QRunnable` for background tasks executed by `JobManager`.

    Parameters
    ----------
    description : str
        Short human-readable description shown in logs and error dialogs.
    session : ArchiveSessionProtocol | None, default=None
        Optional archive session leased for the lifetime of this job.
    category : JobCategory, default=JobCategory.USER
        Execution category distinguishing user-initiated operations from
        internal UI background previews.
    progress_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum interval in seconds between emitted progress signals.
    clock : Callable[[], float] | None, default=None
        Optional monotonic clock override for deterministic throttling tests.

    Notes
    -----
    `setAutoDelete(False)` is enforced so `JobManager` owns the Python object
    lifetime until the main-thread completion slot runs.
    """

    def __init__(
        self,
        description: str,
        *,
        session: ArchiveSessionProtocol | None = None,
        sessions: Sequence[ArchiveSessionProtocol] = (),
        category: JobCategory = JobCategory.USER,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._job_id = uuid.uuid4().hex
        self._description = description
        unique_sessions: list[ArchiveSessionProtocol] = []
        seen_ids: set[int] = set()
        if session is not None:
            seen_ids.add(id(session))
            unique_sessions.append(session)
        for extra in sessions:
            if id(extra) not in seen_ids:
                seen_ids.add(id(extra))
                unique_sessions.append(extra)
        self._sessions = tuple(unique_sessions)
        self._category = category
        self._cancel_token = CancelToken()
        self._signals = JobSignals()
        self._throttler = ProgressThrottler(
            min_interval_sec=progress_interval_sec,
            clock=clock,
        )

    @property
    def job_id(self) -> str:
        """Unique identifier assigned to this job."""
        return self._job_id

    @property
    def description(self) -> str:
        """Short description of the job."""
        return self._description

    @property
    def session(self) -> ArchiveSessionProtocol | None:
        """Primary archive session leased by this job, if any."""
        return self._sessions[0] if self._sessions else None

    @property
    def sessions(self) -> tuple[ArchiveSessionProtocol, ...]:
        """All archive sessions leased by this job."""
        return self._sessions

    @property
    def category(self) -> JobCategory:
        """Execution category (user-initiated task or internal background work)."""
        return self._category

    @property
    def cancel_token(self) -> CancelToken:
        """Cooperative cancellation token for this job."""
        return self._cancel_token

    @property
    def signals(self) -> JobSignals:
        """Per-job Qt signal carrier; connect before calling `JobManager.submit`."""
        return self._signals

    def cancel(self) -> None:
        """Request cooperative cancellation for this job."""
        self._cancel_token.cancel()

    def emit_progress(self, info: ProgressInfo) -> None:
        """
        Emit a throttled progress signal for this job.

        Parameters
        ----------
        info : ProgressInfo
            Progress telemetry snapshot from the active operation.
        """
        if self._throttler.should_emit(info):
            self._signals.progress.emit(self._job_id, info)

    def make_progress_callback(self) -> ProgressCallback:
        """
        Build a `ProgressCallback` wired to this job's cancel token and throttler.

        Returns
        -------
        ProgressCallback
            Callback suitable for passing into `BigArchiveSession` or `pack_directory`.
        """

        def on_progress(info: ProgressInfo) -> bool:
            if self._cancel_token.is_cancelled:
                return False
            self.emit_progress(info)
            return True

        return on_progress

    def execute(self) -> object:
        """
        Perform the background work and return its result payload.

        Returns
        -------
        object
            Result emitted via `signals.succeeded`.
        """
        raise NotImplementedError("Subclasses of BaseJob must implement execute().")

    def run(self) -> None:
        """Execute the job on a worker thread and emit lifecycle signals."""
        self._signals.started.emit(self._job_id)
        try:
            self._cancel_token.raise_if_cancelled(
                f"Cancelled {self._description}.",
            )
            result = self.execute()
        except OperationCancelledError as exc:
            self._signals.cancelled.emit(self._job_id, exc.user_message)
        except ForgeError as exc:
            self._signals.failed.emit(self._job_id, exc)
        except Exception as exc:
            logger.exception("Unhandled error in worker job '%s'", self._description)
            wrapped = ForgeError(
                f"Unexpected error during {self._description}.",
                str(exc),
            )
            self._signals.failed.emit(self._job_id, wrapped)
        else:
            self._signals.succeeded.emit(self._job_id, result)
        finally:
            self._signals.finished.emit(self._job_id)


@dataclass(frozen=True, slots=True)
class JobHandle:
    """
    Lightweight handle returned by `JobManager.submit` for tracking a job.

    Attributes
    ----------
    job_id : str
        Unique job identifier.
    description : str
        Human-readable job description.
    signals : JobSignals
        Per-job signal carrier.
    cancel_token : CancelToken
        Cooperative cancellation token.
    category : JobCategory, default=JobCategory.USER
        Execution category for UI progress and shutdown policies.
    """

    job_id: str
    description: str
    signals: JobSignals
    cancel_token: CancelToken
    category: JobCategory = JobCategory.USER

    @property
    def is_cancelled(self) -> bool:
        """Whether cancellation has been requested for this job."""
        return self.cancel_token.is_cancelled

    def cancel(self) -> None:
        """Request cooperative cancellation for this job."""
        self.cancel_token.cancel()


@dataclass(slots=True)
class _RunningJob:
    """Internal tracking record keeping a submitted job alive until completion."""

    job: BaseJob
    sessions: tuple[ArchiveSessionProtocol, ...]


@dataclass(slots=True)
class _SessionLease:
    """Internal lease counter guarding an open lock-free archive session."""

    session: ArchiveSessionProtocol
    active_job_ids: set[str] = field(default_factory=set)
    close_pending: bool = False


class JobManager(QObject):
    """
    Manages `QThreadPool` jobs and enforces archive session lifetime safety.

    Parameters
    ----------
    max_threads : int | None, default=None
        Optional worker thread limit. When ``None`` and no external `thread_pool`
        is supplied, defaults to between 2 and 4 threads based on CPU count.
    thread_pool : QThreadPool | None, default=None
        Optional custom `QThreadPool` instance.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Raises
    ------
    ValueError
        If `max_threads` is less than 1.

    Notes
    -----
    Because `lotm`'s native `BigArchive` instances are intentionally lock-free,
    every job referencing an archive session acquires a lease here. Calling
    `request_close_session` closes the session immediately if idle, or defers
    `session.close()` until all leased worker jobs finish and blocks new jobs
    targeting that session.
    """

    job_submitted = Signal(object)
    job_started = Signal(str, str)
    job_progress = Signal(str, object)
    job_succeeded = Signal(str, object)
    job_failed = Signal(str, object)
    job_cancelled = Signal(str, str)
    job_finished = Signal(str)
    active_count_changed = Signal(int)
    user_active_count_changed = Signal(int)
    session_closed = Signal(object)

    def __init__(
        self,
        *,
        max_threads: int | None = None,
        thread_pool: QThreadPool | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        if max_threads is not None and max_threads < 1:
            raise ValueError("max_threads must be at least 1.")

        if thread_pool is not None:
            self._thread_pool = thread_pool
            if max_threads is not None:
                self._thread_pool.setMaxThreadCount(max_threads)
        else:
            self._thread_pool = QThreadPool(self)
            default_threads = max(2, min(4, os.cpu_count() or 2))
            self._thread_pool.setMaxThreadCount(
                max_threads if max_threads is not None else default_threads,
            )

        self._running_jobs: dict[str, _RunningJob] = {}
        self._leases: dict[int, _SessionLease] = {}

    @property
    def max_threads(self) -> int:
        """Maximum concurrent worker threads configured on the thread pool."""
        return self._thread_pool.maxThreadCount()

    def active_job_count(
        self,
        session: ArchiveSessionProtocol | None = None,
        *,
        category: JobCategory | None = None,
    ) -> int:
        """
        Return the number of active jobs, optionally filtered by session/category.

        Parameters
        ----------
        session : ArchiveSessionProtocol | None, default=None
            Optional archive session to filter by.
        category : JobCategory | None, default=None
            Optional job category to filter by.

        Returns
        -------
        int
            Count of matching in-flight jobs.
        """
        if session is None:
            if category is None:
                return len(self._running_jobs)
            return sum(
                1
                for running in self._running_jobs.values()
                if running.job.category == category
            )

        lease = self._leases.get(id(session))
        if lease is None:
            return 0
        if category is None:
            return len(lease.active_job_ids)
        return sum(
            1
            for job_id in lease.active_job_ids
            if (running := self._running_jobs.get(job_id)) is not None
            and running.job.category == category
        )

    def has_active_jobs(
        self,
        session: ArchiveSessionProtocol | None = None,
        *,
        category: JobCategory | None = None,
    ) -> bool:
        """
        Check whether any matching jobs are currently running.

        Parameters
        ----------
        session : ArchiveSessionProtocol | None, default=None
            Optional archive session to check.
        category : JobCategory | None, default=None
            Optional job category to filter by.

        Returns
        -------
        bool
            ``True`` if at least one matching job is active.
        """
        return self.active_job_count(session, category=category) > 0

    def active_jobs(
        self,
        *,
        category: JobCategory | None = None,
    ) -> list[JobHandle]:
        """
        Return `JobHandle` snapshots for all active jobs matching `category`.

        Parameters
        ----------
        category : JobCategory | None, default=None
            Optional category filter; returns all active jobs when ``None``.

        Returns
        -------
        list[JobHandle]
            Active job handles in submission order.
        """
        return [
            JobHandle(
                job_id=running.job.job_id,
                description=running.job.description,
                signals=running.job.signals,
                cancel_token=running.job.cancel_token,
                category=running.job.category,
            )
            for running in self._running_jobs.values()
            if category is None or running.job.category == category
        ]

    def get_job_category(self, job_id: str) -> JobCategory | None:
        """
        Return the `JobCategory` of an active job, or ``None`` if not active.

        Parameters
        ----------
        job_id : str
            Unique job identifier.

        Returns
        -------
        JobCategory | None
            Category of the active job, or ``None`` if unknown/finished.
        """
        running = self._running_jobs.get(job_id)
        return running.job.category if running is not None else None

    def is_session_closing(self, session: ArchiveSessionProtocol) -> bool:
        """
        Return whether `session` has a deferred close pending active workers.

        Parameters
        ----------
        session : ArchiveSessionProtocol
            Archive session to inspect.

        Returns
        -------
        bool
            ``True`` when close was requested while jobs were still active.
        """
        lease = self._leases.get(id(session))
        return lease.close_pending if lease is not None else False

    def submit(self, job: BaseJob) -> JobHandle:
        """
        Acquire any required session lease and schedule `job` on the thread pool.

        Parameters
        ----------
        job : BaseJob
            Job instance to execute. Connect to `job.signals` prior to calling
            `submit` to avoid missing early emissions on fast jobs.

        Returns
        -------
        JobHandle
            Handle referencing the submitted job.

        Raises
        ------
        ValueError
            If `job` is already active in this manager.
        ArchiveIOError
            If `job.session` is already closed or has a pending close request.
        """
        if job.job_id in self._running_jobs:
            raise ValueError(f"Job '{job.job_id}' is already running.")

        sessions = job.sessions
        for session in sessions:
            sid = id(session)
            lease = self._leases.get(sid)
            if session.closed or (lease is not None and lease.close_pending):
                raise ArchiveIOError(
                    f"Archive '{session.source_label}' is closing or closed.",
                )

        for session in sessions:
            sid = id(session)
            lease = self._leases.get(sid)
            if lease is None:
                lease = _SessionLease(session=session)
                self._leases[sid] = lease
            lease.active_job_ids.add(job.job_id)

        self._running_jobs[job.job_id] = _RunningJob(job=job, sessions=sessions)

        queued = Qt.ConnectionType.QueuedConnection
        job.signals.started.connect(self._on_job_started, queued)
        job.signals.progress.connect(self._on_job_progress, queued)
        job.signals.succeeded.connect(self._on_job_succeeded, queued)
        job.signals.failed.connect(self._on_job_failed, queued)
        job.signals.cancelled.connect(self._on_job_cancelled, queued)
        job.signals.finished.connect(self._on_job_finished, queued)

        handle = JobHandle(
            job_id=job.job_id,
            description=job.description,
            signals=job.signals,
            cancel_token=job.cancel_token,
            category=job.category,
        )

        self.active_count_changed.emit(len(self._running_jobs))
        if job.category == JobCategory.USER:
            self.user_active_count_changed.emit(
                self.active_job_count(category=JobCategory.USER),
            )
        self.job_submitted.emit(handle)
        self._thread_pool.start(job)

        return handle

    def cancel_job(self, job_id: str) -> bool:
        """
        Request cooperative cancellation for a specific active job.

        Parameters
        ----------
        job_id : str
            Identifier of the job to cancel.

        Returns
        -------
        bool
            ``True`` if the job was found and signalled, ``False`` otherwise.
        """
        running = self._running_jobs.get(job_id)
        if running is None:
            return False
        running.job.cancel()
        return True

    def cancel_session_jobs(self, session: ArchiveSessionProtocol) -> int:
        """
        Request cooperative cancellation for all active jobs using `session`.

        Parameters
        ----------
        session : ArchiveSessionProtocol
            Archive session whose in-flight jobs should be cancelled.

        Returns
        -------
        int
            Number of active jobs signalled to cancel.
        """
        lease = self._leases.get(id(session))
        if lease is None:
            return 0
        cancelled = 0
        for job_id in list(lease.active_job_ids):
            if self.cancel_job(job_id):
                cancelled += 1
        return cancelled

    def cancel_all(self, *, category: JobCategory | None = None) -> int:
        """
        Request cooperative cancellation for active jobs matching `category`.

        Parameters
        ----------
        category : JobCategory | None, default=None
            Optional category filter; cancels every active job when ``None``.

        Returns
        -------
        int
            Number of active jobs signalled to cancel.
        """
        running_jobs = [
            running
            for running in self._running_jobs.values()
            if category is None or running.job.category == category
        ]
        for running in running_jobs:
            running.job.cancel()
        return len(running_jobs)

    def request_close_session(
        self,
        session: ArchiveSessionProtocol,
        *,
        cancel_active: bool = False,
    ) -> bool:
        """
        Close `session` immediately if idle, or defer closing until jobs finish.

        Parameters
        ----------
        session : ArchiveSessionProtocol
            Archive session to close safely.
        cancel_active : bool, default=False
            When ``True``, cooperatively cancels any active jobs holding a lease
            on `session`.

        Returns
        -------
        bool
            ``True`` if `session` was closed immediately (or already closed),
            ``False`` if closing was deferred until active jobs complete.
        """
        lease = self._leases.get(id(session))
        if lease is None or not lease.active_job_ids:
            self._leases.pop(id(session), None)
            if not session.closed:
                self._close_session_now(session)
            return True

        lease.close_pending = True
        if cancel_active:
            self.cancel_session_jobs(session)
        return False

    def shutdown(self, timeout_ms: int = 5_000) -> bool:
        """
        Cancel all active jobs, wait for worker threads, and close pending sessions.

        Parameters
        ----------
        timeout_ms : int, default=5000
            Maximum milliseconds to wait for active workers to exit.

        Returns
        -------
        bool
            ``True`` if all worker threads finished within `timeout_ms`.
        """
        self.cancel_all()
        done = self._thread_pool.waitForDone(timeout_ms)
        if done:
            for sid, lease in list(self._leases.items()):
                if lease.close_pending:
                    self._leases.pop(sid, None)
                    self._close_session_now(lease.session)
        return done

    def _close_session_now(self, session: ArchiveSessionProtocol) -> None:
        """Close an idle archive session and emit session_closed."""
        if not session.closed:
            session.close()
        self.session_closed.emit(session)

    @Slot(str)
    def _on_job_started(self, job_id: str) -> None:
        """Forward per-job started signal with its description."""
        running = self._running_jobs.get(job_id)
        description = running.job.description if running is not None else ""
        self.job_started.emit(job_id, description)

    @Slot(str, object)
    def _on_job_progress(self, job_id: str, info: object) -> None:
        """Forward throttled per-job progress updates."""
        self.job_progress.emit(job_id, info)

    @Slot(str, object)
    def _on_job_succeeded(self, job_id: str, result: object) -> None:
        """Forward per-job completion results."""
        self.job_succeeded.emit(job_id, result)

    @Slot(str, object)
    def _on_job_failed(self, job_id: str, error: object) -> None:
        """Forward per-job failure errors."""
        self.job_failed.emit(job_id, error)

    @Slot(str, str)
    def _on_job_cancelled(self, job_id: str, reason: str) -> None:
        """Forward per-job cancellation notifications."""
        self.job_cancelled.emit(job_id, reason)

    @Slot(str)
    def _on_job_finished(self, job_id: str) -> None:
        """Release job references and session leases once execution ends."""
        running = self._running_jobs.pop(job_id, None)
        if running is None:
            return

        for session in running.sessions:
            sid = id(session)
            lease = self._leases.get(sid)
            if lease is not None:
                lease.active_job_ids.discard(job_id)
                if not lease.active_job_ids:
                    del self._leases[sid]
                    if lease.close_pending:
                        self._close_session_now(lease.session)

        self.job_finished.emit(job_id)
        self.active_count_changed.emit(len(self._running_jobs))
        if running.job.category == JobCategory.USER:
            self.user_active_count_changed.emit(
                self.active_job_count(category=JobCategory.USER),
            )


__all__ = [
    "DEFAULT_PROGRESS_INTERVAL_SEC",
    "BaseJob",
    "CancelToken",
    "JobCategory",
    "JobHandle",
    "JobManager",
    "JobSignals",
    "ProgressThrottler",
]
