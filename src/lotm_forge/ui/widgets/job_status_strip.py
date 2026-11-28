"""
@file src/lotm_forge/ui/widgets/job_status_strip.py
@brief Status-bar progress strip wired to JobManager lifecycle signals.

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
from lotm_forge.workers.job_manager import JobManager


class JobStatusStrip(QWidget):
    """
    On-demand status bar widget showing background worker progress and cancel UI.

    Parameters
    ----------
    job_manager : JobManager
        Shared worker manager whose lifecycle signals drive this strip.
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` for cancellation events.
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
        super().__init__(parent)
        self._job_manager = job_manager

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._job_label = QLabel(self)
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setFixedWidth(180)
        self._progress_bar.setRange(0, 100)

        self._cancel_button = QPushButton("Cancel", self)
        self._cancel_button.setToolTip("Cancel active background operations")
        self._cancel_button.clicked.connect(self._on_cancel_clicked)

        layout.addWidget(self._job_label)
        layout.addWidget(self._progress_bar)
        layout.addWidget(self._cancel_button)

        self.setVisible(False)
        self._connect_signals()

    @property
    def job_label(self) -> QLabel:
        """Label displaying the active operation or entry name."""
        return self._job_label

    @property
    def progress_bar(self) -> QProgressBar:
        """Determinate or busy-indicator progress bar."""
        return self._progress_bar

    @property
    def cancel_button(self) -> QPushButton:
        """Button requesting cooperative cancellation of active workers."""
        return self._cancel_button

    @property
    def is_busy(self) -> bool:
        """Whether the strip is currently visible for active background work."""
        return not self.isHidden()

    def _connect_signals(self) -> None:
        """Bind `JobManager` lifecycle signals to progress controls."""
        self._job_manager.active_count_changed.connect(
            self._on_active_count_changed,
        )
        self._job_manager.job_started.connect(self._on_job_started)
        self._job_manager.job_progress.connect(self._on_job_progress)
        self._job_manager.job_cancelled.connect(self._on_job_cancelled)

    @Slot()
    def _on_cancel_clicked(self) -> None:
        """Cooperatively cancel all active background jobs."""
        count = self._job_manager.cancel_all()
        if count > 0:
            self.log_message.emit(
                f"Cancellation requested for {count} active operation(s).",
                "WARNING",
            )
            self.status_message.emit("Cancelling...", 3_000)

    @Slot(int)
    def _on_active_count_changed(self, count: int) -> None:
        """Show or hide the status strip based on active worker count."""
        busy = count > 0
        self.setVisible(busy)
        if not busy:
            self._job_label.clear()
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(0)

    @Slot(str, str)
    def _on_job_started(self, _job_id: str, description: str) -> None:
        """Display the active operation description and switch to busy pulse."""
        label = f"Working: {description}" if description else "Working..."
        self._job_label.setText(label)
        self._progress_bar.setRange(0, 0)

    @Slot(str, object)
    def _on_job_progress(self, _job_id: str, info: object) -> None:
        """Update progress percentage and entry label from `ProgressInfo`."""
        if not isinstance(info, ProgressInfo):
            return
        if info.total_archive_size > 0:
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(round(info.percent))
        else:
            self._progress_bar.setRange(0, 0)
        if info.entry_name:
            self._job_label.setText(info.entry_name)

    @Slot(str, str)
    def _on_job_cancelled(self, _job_id: str, reason: str) -> None:
        """Forward cooperative cancellation notifications to log and status bar."""
        self.log_message.emit(reason, "WARNING")
        self.status_message.emit(reason, 4_000)


__all__ = ["JobStatusStrip"]
