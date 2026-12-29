"""
@file src/lotm_forge/ui/widgets/welcome_view.py
@brief Empty-workspace welcome landing view with quick action buttons.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lotm_forge import APP_NAME


class WelcomeView(QWidget):
    """
    Landing screen displayed when no archive tabs are currently open.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    open_archive_requested : Signal()
        Emitted when the user clicks "Open Archive...".
    open_config_requested : Signal()
        Emitted when the user clicks "Open Config File...".
    open_overlay_requested : Signal()
        Emitted when the user clicks "Open Overlay...".
    open_workspace_requested : Signal()
        Emitted when the user clicks "Open Mod Workspace...".
    compare_archives_requested : Signal()
        Emitted when the user clicks "Compare Archives...".
    pack_directory_requested : Signal()
        Emitted when the user clicks "Pack Directory...".
    """

    open_archive_requested = Signal()
    open_config_requested = Signal()
    open_overlay_requested = Signal()
    open_workspace_requested = Signal()
    compare_archives_requested = Signal()
    pack_directory_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("welcomeWidget")

        layout = QVBoxLayout(self)
        layout.addStretch(1)

        title = QLabel(APP_NAME, self)
        title.setObjectName("welcomeTitleLabel")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        subtitle = QLabel(
            "Open an EA BIG4 (.big) archive, edit .ini/.inc/.str mod files, "
            "mount a multi-archive overlay, compare two archives, pack a mod "
            "directory, or drag and drop files onto this window.",
            self,
        )
        subtitle.setObjectName("welcomeSubtitleLabel")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)

        self._open_button = QPushButton("Open Archive...", self)
        self._open_button.clicked.connect(self.open_archive_requested.emit)

        self._config_button = QPushButton("Open Config File...", self)
        self._config_button.clicked.connect(self.open_config_requested.emit)

        self._overlay_button = QPushButton("Open Overlay...", self)
        self._overlay_button.clicked.connect(self.open_overlay_requested.emit)

        self._workspace_button = QPushButton("Open Mod Workspace...", self)
        self._workspace_button.clicked.connect(self.open_workspace_requested.emit)

        self._compare_button = QPushButton("Compare Archives...", self)
        self._compare_button.clicked.connect(self.compare_archives_requested.emit)

        self._pack_button = QPushButton("Pack Directory...", self)
        self._pack_button.clicked.connect(self.pack_directory_requested.emit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        btn_row.addWidget(self._open_button)
        btn_row.addWidget(self._config_button)
        btn_row.addWidget(self._workspace_button)
        btn_row.addWidget(self._overlay_button)
        btn_row.addWidget(self._compare_button)
        btn_row.addWidget(self._pack_button)
        btn_row.addStretch(1)

        layout.addWidget(title)
        layout.addSpacing(6)
        layout.addWidget(subtitle)
        layout.addSpacing(16)
        layout.addLayout(btn_row)
        layout.addStretch(1)

    @property
    def open_button(self) -> QPushButton:
        """Quick-launch button for opening an archive."""
        return self._open_button

    @property
    def config_button(self) -> QPushButton:
        """Quick-launch button for opening an `.ini`, `.inc`, or `.str` file."""
        return self._config_button

    @property
    def overlay_button(self) -> QPushButton:
        """Quick-launch button for opening a multi-archive overlay."""
        return self._overlay_button

    @property
    def open_workspace_button(self) -> QPushButton:
        """Quick-launch button for opening a disk mod workspace folder."""
        return self._workspace_button

    @property
    def compare_button(self) -> QPushButton:
        """Quick-launch button for comparing two BIG4 archives."""
        return self._compare_button

    @property
    def pack_button(self) -> QPushButton:
        """Quick-launch button for packing a directory."""
        return self._pack_button


__all__ = ["WelcomeView"]
