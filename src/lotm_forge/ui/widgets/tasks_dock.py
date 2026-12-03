"""
@file src/lotm_forge/ui/widgets/tasks_dock.py
@brief Collapsible Background Tasks dock showing concurrent user job progress.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.session import ProgressInfo
from lotm_forge.workers.job_manager import JobCategory, JobHandle, JobManager


class _TaskRow(QFrame):
    """Single active-job row displaying title, entry detail, bar, and Cancel."""

    def __init__(
        self,
        job_id: str,
        description: str,
        on_cancel: Callable[[str], object],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("taskRowFrame")
        self._job_id = job_id
        self._on_cancel = on_cancel

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        self._title_label = QLabel(description or "Running operation...", self)
        self._title_label.setObjectName("taskRowTitleLabel")

        self._detail_label = QLabel("Starting...", self)
        self._detail_label.setObjectName("taskRowDetailLabel")
        self._detail_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

        header_row.addWidget(self._title_label, stretch=1)
        header_row.addWidget(self._detail_label)

        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(8)

        self._progress_bar = QProgressBar(self)
        self._progress_bar.setRange(0, 0)

        self._cancel_button = QPushButton("Cancel", self)
        self._cancel_button.setToolTip("Cancel this background operation")
        self._cancel_button.clicked.connect(self._handle_cancel_clicked)

        progress_row.addWidget(self._progress_bar, stretch=1)
        progress_row.addWidget(self._cancel_button)

        layout.addLayout(header_row)
        layout.addLayout(progress_row)

    @property
    def title_text(self) -> str:
        """Current primary operation description label text."""
        return self._title_label.text()

    @property
    def detail_text(self) -> str:
        """Current entry or status detail text."""
        return self._detail_label.text()

    @property
    def progress_bar(self) -> QProgressBar:
        """Row-local `QProgressBar` widget."""
        return self._progress_bar

    @property
    def cancel_button(self) -> QPushButton:
        """Row-local Cancel `QPushButton`."""
        return self._cancel_button

    def set_description(self, description: str) -> None:
        """Update the operation title when a non-empty description is supplied."""
        if description:
            self._title_label.setText(description)

    def update_progress(self, info: ProgressInfo) -> None:
        """Update the progress bar and active entry detail from `ProgressInfo`."""
        if info.total_archive_size > 0:
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(round(info.percent))
        else:
            self._progress_bar.setRange(0, 0)
        if info.entry_name:
            self._detail_label.setText(info.entry_name)

    def mark_cancelling(self, detail: str = "Cancelling...") -> None:
        """Reflect cooperative cancellation in the row UI."""
        self._detail_label.setText(detail)
        self._cancel_button.setEnabled(False)

    @Slot()
    def _handle_cancel_clicked(self) -> None:
        """Trigger per-job cancellation and disable repeated clicks."""
        self.mark_cancelling()
        self._on_cancel(self._job_id)


class TasksDock(QDockWidget):
    """
    Collapsible dock listing active user-initiated jobs with individual progress.

    Parameters
    ----------
    job_manager : JobManager
        Shared worker manager whose lifecycle signals populate active rows.
    parent : QWidget | None, default=None
        Optional parent window.

    Attributes
    ----------
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` when user cancellation is requested.
    status_message : Signal(str, int)
        Emitted with ``(message, timeout_ms)`` for transient status-bar updates.
    """

    log_message = Signal(str, str)
    status_message = Signal(str, int)

    def __init__(
        self,
        job_manager: JobManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("Background Tasks", parent)
        self.setObjectName("tasksDock")
        self.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.TopDockWidgetArea,
        )
        self._job_manager = job_manager
        self._rows: dict[str, _TaskRow] = {}

        container = QWidget(self)
        root_layout = QVBoxLayout(container)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        self._empty_label = QLabel("No active background operations.", container)
        self._empty_label.setObjectName("tasksEmptyLabel")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        scroll_area = QScrollArea(container)
        scroll_area.setObjectName("tasksScrollArea")
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        self._rows_host = QWidget(scroll_area)
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(6)
        self._rows_layout.addWidget(self._empty_label)
        self._rows_layout.addStretch(1)
        scroll_area.setWidget(self._rows_host)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addStretch(1)

        self._cancel_all_button = QPushButton("Cancel All", container)
        self._cancel_all_button.setToolTip(
            "Cancel all active user background operations",
        )
        self._cancel_all_button.setEnabled(False)
        self._cancel_all_button.clicked.connect(self._on_cancel_all_clicked)
        controls.addWidget(self._cancel_all_button)

        root_layout.addWidget(scroll_area, stretch=1)
        root_layout.addLayout(controls)
        self.setWidget(container)

        self._connect_signals()
        for handle in self._job_manager.active_jobs(category=JobCategory.USER):
            self._add_row(handle.job_id, handle.description)

    @property
    def task_count(self) -> int:
        """Number of active user tasks currently listed in the dock."""
        return len(self._rows)

    @property
    def active_task_ids(self) -> list[str]:
        """Identifiers of active user tasks in display order."""
        return list(self._rows)

    @property
    def cancel_all_button(self) -> QPushButton:
        """Button cancelling every active user operation."""
        return self._cancel_all_button

    @property
    def is_empty_label_visible(self) -> bool:
        """Whether the idle placeholder message is currently visible."""
        return not self._empty_label.isHidden()

    def task_row_progress(self, job_id: str) -> tuple[int, int, int] | None:
        """
        Return ``(minimum, maximum, value)`` for `job_id`'s progress bar.

        Parameters
        ----------
        job_id : str
            Active job identifier.

        Returns
        -------
        tuple[int, int, int] | None
            Progress bar range and value, or ``None`` if `job_id` is not listed.
        """
        row = self._rows.get(job_id)
        if row is None:
            return None
        bar = row.progress_bar
        return (bar.minimum(), bar.maximum(), bar.value())

    def cancel_task(self, job_id: str) -> bool:
        """
        Request cooperative cancellation for a single listed task.

        Parameters
        ----------
        job_id : str
            Active job identifier to cancel.

        Returns
        -------
        bool
            ``True`` if the job was active and signalled, ``False`` otherwise.
        """
        row = self._rows.get(job_id)
        if row is not None:
            row.mark_cancelling()
        cancelled = self._job_manager.cancel_job(job_id)
        if cancelled:
            label = row.title_text if row is not None else job_id
            self.log_message.emit(
                f"Cancellation requested for '{label}'.",
                "WARNING",
            )
            self.status_message.emit("Cancelling...", 3_000)
        return cancelled

    def _connect_signals(self) -> None:
        """Bind `JobManager` lifecycle signals to dock row updates."""
        self._job_manager.job_submitted.connect(self._on_job_submitted)
        self._job_manager.job_started.connect(self._on_job_started)
        self._job_manager.job_progress.connect(self._on_job_progress)
        self._job_manager.job_cancelled.connect(self._on_job_cancelled)
        self._job_manager.job_finished.connect(self._on_job_finished)

    def _add_row(self, job_id: str, description: str) -> None:
        """Insert a `_TaskRow` for `job_id` if not already tracked."""
        if job_id in self._rows:
            return
        row = _TaskRow(
            job_id,
            description,
            on_cancel=self.cancel_task,
            parent=self._rows_host,
        )
        self._rows[job_id] = row
        # Insert before the trailing stretch item.
        insert_index = max(0, self._rows_layout.count() - 1)
        self._rows_layout.insertWidget(insert_index, row)
        self._update_empty_state()

    def _update_empty_state(self) -> None:
        """Toggle empty placeholder visibility and Cancel All enabled state."""
        has_tasks = bool(self._rows)
        self._empty_label.setVisible(not has_tasks)
        self._cancel_all_button.setEnabled(has_tasks)

    @Slot()
    def _on_cancel_all_clicked(self) -> None:
        """Cooperatively cancel all active user operations."""
        count = self._job_manager.cancel_all(category=JobCategory.USER)
        for row in self._rows.values():
            row.mark_cancelling()
        if count > 0:
            self.log_message.emit(
                f"Cancellation requested for {count} active operation(s).",
                "WARNING",
            )
            self.status_message.emit("Cancelling...", 3_000)

    @Slot(object)
    def _on_job_submitted(self, handle: object) -> None:
        """Add a progress row whenever a new user-initiated job is submitted."""
        if not isinstance(handle, JobHandle):
            return
        if handle.category != JobCategory.USER:
            return
        self._add_row(handle.job_id, handle.description)

    @Slot(str, str)
    def _on_job_started(self, job_id: str, description: str) -> None:
        """Refresh the row description once a user job begins executing."""
        row = self._rows.get(job_id)
        if row is not None:
            row.set_description(description)

    @Slot(str, object)
    def _on_job_progress(self, job_id: str, info: object) -> None:
        """Update a specific task row's progress bar and entry label."""
        row = self._rows.get(job_id)
        if row is not None and isinstance(info, ProgressInfo):
            row.update_progress(info)

    @Slot(str, str)
    def _on_job_cancelled(self, job_id: str, reason: str) -> None:
        """Reflect cooperative cancellation on a tracked user task row."""
        row = self._rows.get(job_id)
        if row is not None:
            row.mark_cancelling(reason or "Cancelled.")

    @Slot(str)
    def _on_job_finished(self, job_id: str) -> None:
        """Remove a completed task row from the dock cleanly."""
        row = self._rows.pop(job_id, None)
        if row is None:
            return
        self._rows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._update_empty_state()


__all__ = ["TasksDock"]
