"""
@file src/lotm_forge/ui/widgets/job_status_strip.py
@brief Status-bar progress strip wired to JobManager user-operation signals.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QWidget,
)

from lotm_forge.core.session import ProgressInfo
from lotm_forge.workers.job_manager import JobCategory, JobHandle, JobManager


class JobStatusStrip(QWidget):
    """
    On-demand status bar widget showing user-initiated job progress and cancel UI.

    Parameters
    ----------
    job_manager : JobManager
        Shared worker manager whose user-job lifecycle signals drive this strip.
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` for user-job cancellation events.
    status_message : Signal(str, int)
        Emitted with ``(message, timeout_ms)`` for transient status-bar updates.
    tasks_toggle_requested : Signal()
        Emitted when the user clicks the Tasks button to expand/collapse the dock.
    """

    log_message = Signal(str, str)
    status_message = Signal(str, int)
    tasks_toggle_requested = Signal()

    def __init__(
        self,
        job_manager: JobManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._job_manager = job_manager
        self._user_jobs: dict[str, str] = {}
        self._job_progress: dict[str, int | None] = {}
        self._job_entries: dict[str, str] = {}

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._job_label = QLabel(self)
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setFixedWidth(180)
        self._progress_bar.setRange(0, 100)

        self._tasks_button = QPushButton("Tasks", self)
        self._tasks_button.setToolTip(
            "Show or hide the Background Tasks panel",
        )
        self._tasks_button.clicked.connect(self.tasks_toggle_requested.emit)

        self._cancel_button = QPushButton("Cancel", self)
        self._cancel_button.setToolTip("Cancel active background operations")
        self._cancel_button.clicked.connect(self._on_cancel_clicked)

        layout.addWidget(self._job_label)
        layout.addWidget(self._progress_bar)
        layout.addWidget(self._tasks_button)
        layout.addWidget(self._cancel_button)

        self._connect_signals()
        for handle in self._job_manager.active_jobs(category=JobCategory.USER):
            self._user_jobs[handle.job_id] = handle.description
            self._job_progress[handle.job_id] = None
            self._job_entries[handle.job_id] = ""
        self._refresh_display()

    @property
    def job_label(self) -> QLabel:
        """Label displaying the active operation, entry name, or job count."""
        return self._job_label

    @property
    def progress_bar(self) -> QProgressBar:
        """Determinate or busy-indicator progress bar."""
        return self._progress_bar

    @property
    def tasks_button(self) -> QPushButton:
        """Button toggling the expandable `TasksDock` panel."""
        return self._tasks_button

    @property
    def cancel_button(self) -> QPushButton:
        """Button requesting cooperative cancellation of active user workers."""
        return self._cancel_button

    @property
    def is_busy(self) -> bool:
        """Whether the strip is currently visible for active user operations."""
        return not self.isHidden()

    def _connect_signals(self) -> None:
        """Bind `JobManager` lifecycle signals to progress controls."""
        self._job_manager.job_submitted.connect(self._on_job_submitted)
        self._job_manager.job_started.connect(self._on_job_started)
        self._job_manager.job_progress.connect(self._on_job_progress)
        self._job_manager.job_cancelled.connect(self._on_job_cancelled)
        self._job_manager.job_finished.connect(self._on_job_finished)

    def _refresh_display(self) -> None:
        """Synchronize strip visibility, label, progress bar, and button captions."""
        count = len(self._user_jobs)
        if count == 0:
            self.setVisible(False)
            self._job_label.clear()
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(0)
            self._tasks_button.setText("Tasks")
            self._cancel_button.setText("Cancel")
            return

        self.setVisible(True)
        if count == 1:
            job_id, description = next(iter(self._user_jobs.items()))
            entry_name = self._job_entries.get(job_id, "")
            if entry_name:
                self._job_label.setText(entry_name)
            elif description:
                self._job_label.setText(f"Working: {description}")
            else:
                self._job_label.setText("Working...")

            percent = self._job_progress.get(job_id)
            if percent is not None:
                self._progress_bar.setRange(0, 100)
                self._progress_bar.setValue(percent)
            else:
                self._progress_bar.setRange(0, 0)

            self._tasks_button.setText("Tasks")
            self._cancel_button.setText("Cancel")
            return

        self._job_label.setText(f"{count} operations running")
        self._tasks_button.setText(f"Tasks ({count})")
        self._cancel_button.setText("Cancel All")

        values = [self._job_progress.get(jid) for jid in self._user_jobs]
        if all(val is not None for val in values):
            determinate = [val for val in values if val is not None]
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(round(sum(determinate) / len(determinate)))
        else:
            self._progress_bar.setRange(0, 0)

    @Slot()
    def _on_cancel_clicked(self) -> None:
        """Cooperatively cancel all active user-initiated background jobs."""
        count = self._job_manager.cancel_all(category=JobCategory.USER)
        if count > 0:
            self.log_message.emit(
                f"Cancellation requested for {count} active operation(s).",
                "WARNING",
            )
            self.status_message.emit("Cancelling...", 3_000)

    @Slot(object)
    def _on_job_submitted(self, handle: object) -> None:
        """Track newly submitted user-initiated operations and ignore previews."""
        if not isinstance(handle, JobHandle):
            return
        if handle.category != JobCategory.USER:
            return
        self._user_jobs[handle.job_id] = handle.description
        self._job_progress[handle.job_id] = None
        self._job_entries[handle.job_id] = ""
        self._refresh_display()

    @Slot(str, str)
    def _on_job_started(self, job_id: str, description: str) -> None:
        """Update description for a tracked user operation when execution starts."""
        if job_id not in self._user_jobs:
            return
        self._user_jobs[job_id] = description
        self._refresh_display()

    @Slot(str, object)
    def _on_job_progress(self, job_id: str, info: object) -> None:
        """Update progress percentage and entry label for a tracked user job."""
        if job_id not in self._user_jobs or not isinstance(info, ProgressInfo):
            return
        self._job_progress[job_id] = (
            round(info.percent) if info.total_archive_size > 0 else None
        )
        if info.entry_name:
            self._job_entries[job_id] = info.entry_name
        self._refresh_display()

    @Slot(str, str)
    def _on_job_cancelled(self, job_id: str, reason: str) -> None:
        """Forward user-operation cancellation notices while keeping previews quiet."""
        if job_id not in self._user_jobs:
            return
        self.log_message.emit(reason, "WARNING")
        self.status_message.emit(reason, 4_000)

    @Slot(str)
    def _on_job_finished(self, job_id: str) -> None:
        """Remove a finished user job and refresh or hide the status strip."""
        if job_id not in self._user_jobs:
            return
        self._user_jobs.pop(job_id, None)
        self._job_progress.pop(job_id, None)
        self._job_entries.pop(job_id, None)
        self._refresh_display()


__all__ = ["JobStatusStrip"]
