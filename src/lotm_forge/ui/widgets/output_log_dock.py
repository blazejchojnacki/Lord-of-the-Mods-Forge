"""
@file src/lotm_forge/ui/widgets/output_log_dock.py
@brief Collapsible Output/Log dock widget displaying timestamped activity logs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

DEFAULT_MAX_LOG_LINES = 1000


class OutputLogDock(QDockWidget):
    """
    Collapsible dock panel rendering timestamped application log entries.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent window.
    max_lines : int, default=DEFAULT_MAX_LOG_LINES
        Maximum number of log lines retained in the console buffer.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        max_lines: int = DEFAULT_MAX_LOG_LINES,
    ) -> None:
        super().__init__("Output Log", parent)
        self.setObjectName("outputLogDock")
        self.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.TopDockWidgetArea,
        )

        container = QWidget(self)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self._log_edit = QPlainTextEdit(container)
        self._log_edit.setObjectName("logTextEdit")
        self._log_edit.setReadOnly(True)
        self._log_edit.setMaximumBlockCount(max_lines)
        self._log_edit.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addStretch(1)

        self._clear_button = QPushButton("Clear Log", container)
        self._clear_button.clicked.connect(self.clear_log)
        controls.addWidget(self._clear_button)

        layout.addWidget(self._log_edit, stretch=1)
        layout.addLayout(controls)
        self.setWidget(container)

    @property
    def log_text(self) -> str:
        """Current plain-text contents of the output console."""
        return self._log_edit.toPlainText()

    @property
    def text_edit(self) -> QPlainTextEdit:
        """Underlying read-only `QPlainTextEdit` console widget."""
        return self._log_edit

    @property
    def clear_button(self) -> QPushButton:
        """Button clearing the console buffer."""
        return self._clear_button

    @Slot(str)
    @Slot(str, str)
    def append_log(self, message: str, level: str = "INFO") -> None:
        """
        Append a timestamped log line to the console.

        Parameters
        ----------
        message : str
            Log text to append.
        level : str, default="INFO"
            Short severity label (e.g., ``"INFO"``, ``"WARNING"``, ``"ERROR"``).
        """
        timestamp = datetime.now().strftime("%H:%M:%S")
        self._log_edit.appendPlainText(f"[{timestamp}] [{level.upper()}] {message}")

    @Slot()
    def clear_log(self) -> None:
        """Clear all accumulated log entries."""
        self._log_edit.clear()


__all__ = [
    "DEFAULT_MAX_LOG_LINES",
    "OutputLogDock",
]
