"""
@file src/lotm_forge/ui/dialogs/resolve_load_order_dialog.py
@brief Modal dialog resolving a SAGE game launch command into override layers.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.workspace import GameLoadOrderInfo
from lotm_forge.workers.job_manager import JobHandle, JobManager
from lotm_forge.workers.workspace_jobs import (
    ResolveGameLoadOrderJob,
    ResolveGameLoadOrderResult,
)


class LoadOrderAction(StrEnum):
    """Requested action returned when accepting `ResolveLoadOrderDialog`."""

    OPEN_OVERLAY = "open_overlay"
    OPEN_WORKSPACE = "open_workspace"


@dataclass(frozen=True, slots=True)
class ResolveLoadOrderDialogResult:
    """
    Accepted load order resolution and user-selected open action.

    Attributes
    ----------
    load_order : GameLoadOrderInfo
        Resolved SAGE launch command layer metadata.
    action : LoadOrderAction
        Whether to open the resolved `.big` archives as an overlay or a folder.
    target_dir : pathlib.Path
        Selected mod target directory (or `base_game_dir` fallback).
    archive_paths : tuple[pathlib.Path, ...]
        Archive layer paths in ascending priority order.
    """

    load_order: GameLoadOrderInfo
    action: LoadOrderAction
    target_dir: Path
    archive_paths: tuple[Path, ...]


def _resolve_target_dir(load_order: GameLoadOrderInfo) -> Path:
    """Return the last directory `-mod` target, falling back to `base_game_dir`."""
    return next(
        (path for path in reversed(load_order.mod_targets) if path.is_dir()),
        load_order.base_game_dir,
    )


class ResolveLoadOrderDialog(QDialog):
    """
    Modal dialog parsing a SAGE launch command off the UI thread.

    Parameters
    ----------
    job_manager : JobManager
        Shared worker manager running `ResolveGameLoadOrderJob`.
    initial_command : str, default=""
        Optional pre-filled launch command line.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        job_manager: JobManager,
        *,
        initial_command: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Resolve Game Load Order")
        self.resize(700, 440)

        self._job_manager = job_manager
        self._active_handle: JobHandle | None = None
        self._active_job_id: str | None = None
        self._resolved: GameLoadOrderInfo | None = None
        self._chosen_action: LoadOrderAction | None = None

        self._build_ui()
        if initial_command:
            self._command_input.setText(initial_command)
        self._update_action_buttons()

    @property
    def command_input(self) -> QLineEdit:
        """SAGE game launch command input field."""
        return self._command_input

    @property
    def resolve_button(self) -> QPushButton:
        """Button triggering asynchronous load order resolution."""
        return self._resolve_button

    @property
    def status_label(self) -> QLabel:
        """Status/error message label beneath the command bar."""
        return self._status_label

    @property
    def layers_table(self) -> QTableWidget:
        """Table presenting resolved override layers in priority order."""
        return self._layers_table

    @property
    def open_overlay_button(self) -> QPushButton:
        """Accept button opening resolved `.big` archives as an overlay."""
        return self._open_overlay_button

    @property
    def open_workspace_button(self) -> QPushButton:
        """Accept button opening the resolved mod/base directory as a workspace."""
        return self._open_workspace_button

    @property
    def resolved_load_order(self) -> GameLoadOrderInfo | None:
        """Most recently resolved `GameLoadOrderInfo`, if any."""
        return self._resolved

    def cancel_pending_resolve(self) -> None:
        """Cancel any active `ResolveGameLoadOrderJob` initiated by this dialog."""
        if self._active_handle is not None:
            self._active_handle.cancel()
        self._active_handle = None
        self._active_job_id = None

    def dialog_result(self) -> ResolveLoadOrderDialogResult | None:
        """
        Return the accepted `ResolveLoadOrderDialogResult`, or ``None``.

        Returns
        -------
        ResolveLoadOrderDialogResult | None
            Structured result when resolved and an action button was chosen.
        """
        if self._resolved is None or self._chosen_action is None:
            return None
        return ResolveLoadOrderDialogResult(
            load_order=self._resolved,
            action=self._chosen_action,
            target_dir=_resolve_target_dir(self._resolved),
            archive_paths=self._resolved.archive_paths(),
        )

    def reject(self) -> None:
        """Cancel any running resolve job before dismissing the dialog."""
        self.cancel_pending_resolve()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Cancel any running resolve job when the dialog closes."""
        self.cancel_pending_resolve()
        super().closeEvent(event)

    def _build_ui(self) -> None:
        """Assemble the command bar, status label, layer table, and buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(8)

        hint = QLabel(
            "Enter a SAGE launch command (for example: "
            '"D:\\Games\\BFME2\\lotrbfme2.exe" -mod "D:\\Mods\\MyMod"):',
            self,
        )
        hint.setWordWrap(True)
        root_layout.addWidget(hint)

        cmd_row = QHBoxLayout()
        cmd_row.setContentsMargins(0, 0, 0, 0)
        cmd_row.setSpacing(6)
        self._command_input = QLineEdit(self)
        self._command_input.setPlaceholderText(
            '"D:\\Games\\BFME2\\lotrbfme2.exe" -mod "D:\\Mods\\MyMod"',
        )
        self._command_input.setClearButtonEnabled(True)
        self._command_input.returnPressed.connect(self._on_resolve_clicked)

        self._resolve_button = QPushButton("Resolve", self)
        self._resolve_button.setDefault(True)
        self._resolve_button.clicked.connect(self._on_resolve_clicked)

        cmd_row.addWidget(self._command_input, stretch=1)
        cmd_row.addWidget(self._resolve_button)
        root_layout.addLayout(cmd_row)

        self._status_label = QLabel("Enter a command and click Resolve.", self)
        self._status_label.setWordWrap(True)
        root_layout.addWidget(self._status_label)

        self._layers_table = QTableWidget(0, 4, self)
        self._layers_table.setHorizontalHeaderLabels(
            ["Priority", "Kind", "Path", "Entries"],
        )
        self._layers_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._layers_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._layers_table.setAlternatingRowColors(True)
        self._layers_table.verticalHeader().setVisible(False)
        header = self._layers_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        root_layout.addWidget(self._layers_table, stretch=1)

        buttons_row = QHBoxLayout()
        buttons_row.setContentsMargins(0, 0, 0, 0)
        buttons_row.addStretch(1)

        self._open_overlay_button = QPushButton("Open Resolved Overlay", self)
        self._open_overlay_button.clicked.connect(self._on_open_overlay_clicked)

        self._open_workspace_button = QPushButton("Open Mod / Base Folder", self)
        self._open_workspace_button.clicked.connect(self._on_open_workspace_clicked)

        cancel_button = QPushButton("Cancel", self)
        cancel_button.clicked.connect(self.reject)

        buttons_row.addWidget(self._open_overlay_button)
        buttons_row.addWidget(self._open_workspace_button)
        buttons_row.addWidget(cancel_button)
        root_layout.addLayout(buttons_row)

    def _populate_layers(self, load_order: GameLoadOrderInfo) -> None:
        """Render resolved layers and summary info into the table widget."""
        self._layers_table.setRowCount(len(load_order.layers))
        for row, layer in enumerate(load_order.layers):
            prio_item = QTableWidgetItem(str(layer.priority))
            prio_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            entries_item = QTableWidgetItem(f"{layer.entry_count:,}")
            entries_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            self._layers_table.setItem(row, 0, prio_item)
            self._layers_table.setItem(row, 1, QTableWidgetItem(layer.kind))
            self._layers_table.setItem(row, 2, QTableWidgetItem(str(layer.path)))
            self._layers_table.setItem(row, 3, entries_item)

        mod_summary = (
            ", ".join(str(path) for path in load_order.mod_targets)
            if load_order.mod_targets
            else "none"
        )
        self._status_label.setText(
            f"Resolved {len(load_order.layers)} layer(s) and "
            f"{len(load_order.entries):,} unique entry(ies). "
            f"Base: {load_order.base_game_dir} | Mods: {mod_summary}",
        )

    def _update_action_buttons(self) -> None:
        """Enable open buttons based on the resolved load order contents."""
        if self._resolved is None:
            self._open_overlay_button.setEnabled(False)
            self._open_workspace_button.setEnabled(False)
            return
        self._open_overlay_button.setEnabled(bool(self._resolved.archive_paths()))
        target_dir = _resolve_target_dir(self._resolved)
        self._open_workspace_button.setEnabled(target_dir.is_dir())

    @Slot()
    def _on_resolve_clicked(self) -> None:
        """Submit a background `ResolveGameLoadOrderJob` for the entered command."""
        command = self._command_input.text().strip()
        if not command:
            self._status_label.setText("Please enter a launch command line first.")
            return

        self.cancel_pending_resolve()
        self._resolved = None
        self._chosen_action = None
        self._layers_table.setRowCount(0)
        self._update_action_buttons()
        self._status_label.setText("Resolving game load order...")

        job = ResolveGameLoadOrderJob(command)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_resolve_succeeded, queued)
        job.signals.failed.connect(self._on_resolve_failed, queued)
        job.signals.cancelled.connect(self._on_resolve_cancelled, queued)

        self._active_job_id = job.job_id
        try:
            self._active_handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._active_job_id = None
            self._active_handle = None
            self._status_label.setText(f"Resolve failed: {exc.user_message}")

    @Slot(str, object)
    def _on_resolve_succeeded(self, job_id: str, result: object) -> None:
        """Populate the layer table when the active resolve job completes."""
        if job_id != self._active_job_id:
            return
        self._active_job_id = None
        self._active_handle = None
        if not isinstance(result, ResolveGameLoadOrderResult):
            return
        self._resolved = result.load_order
        self._populate_layers(result.load_order)
        self._update_action_buttons()

    @Slot(str, object)
    def _on_resolve_failed(self, job_id: str, error: object) -> None:
        """Display a user-friendly failure message if resolution fails."""
        if job_id != self._active_job_id:
            return
        self._active_job_id = None
        self._active_handle = None
        message = error.user_message if isinstance(error, ForgeError) else str(error)
        self._status_label.setText(f"Resolve failed: {message}")
        self._update_action_buttons()

    @Slot(str, str)
    def _on_resolve_cancelled(self, job_id: str, reason: str) -> None:
        """Update status if the active resolve job was cancelled."""
        if job_id != self._active_job_id:
            return
        self._active_job_id = None
        self._active_handle = None
        self._status_label.setText(reason or "Load order resolution cancelled.")

    @Slot()
    def _on_open_overlay_clicked(self) -> None:
        """Accept the dialog requesting to open resolved archives as an overlay."""
        if self._resolved is None or not self._resolved.archive_paths():
            return
        self._chosen_action = LoadOrderAction.OPEN_OVERLAY
        self.accept()

    @Slot()
    def _on_open_workspace_clicked(self) -> None:
        """Accept the dialog requesting to open the resolved directory."""
        if self._resolved is None:
            return
        self._chosen_action = LoadOrderAction.OPEN_WORKSPACE
        self.accept()


__all__ = [
    "LoadOrderAction",
    "ResolveLoadOrderDialog",
    "ResolveLoadOrderDialogResult",
]
