"""
@file src/lotm_forge/ui/dialogs/export_staged_patch_dialog.py
@brief Modal dialog exporting staged workspace edits as a delta patch or full .big.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.pipeline import StagedEntry
from lotm_forge.ui.dialogs.export_patch_dialog import validate_patch_output_path
from lotm_forge.ui.models.archive_tree_model import format_byte_size


@dataclass(frozen=True, slots=True)
class ExportStagedPatchRequest:
    """
    Validated export parameters returned by `ExportStagedPatchDialog`.

    Attributes
    ----------
    output_file : pathlib.Path
        Destination `.big` file path.
    patch_only : bool
        ``True`` for a minimal delta patch; ``False`` for a full rebuilt `.big`.
    open_after_export : bool
        Whether to open the exported `.big` in a new tab upon completion.
    """

    output_file: Path
    patch_only: bool
    open_after_export: bool


class ExportStagedPatchDialog(QDialog):
    """
    Modal dialog reviewing staged edits and choosing Delta Patch vs. Full Rebuild.

    Parameters
    ----------
    source_label : str
        Display name of the originating archive or overlay workspace.
    entries : Sequence[StagedEntry]
        Current snapshot of staged entries to review.
    default_output_dir : str, default=""
        Initial folder pre-filled in the output file browser.
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    entry_unstaged : Signal(str)
        Emitted with the `virtual_path` when the user clicks Unstage on an entry.
    """

    entry_unstaged = Signal(str)

    def __init__(
        self,
        source_label: str,
        entries: Sequence[StagedEntry],
        *,
        default_output_dir: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Export Staged Changes — {source_label}")
        self.setMinimumWidth(560)
        self._entries: list[StagedEntry] = list(entries)
        self._default_output_dir = default_output_dir
        self._request: ExportStagedPatchRequest | None = None

        root = QVBoxLayout(self)
        root.setSpacing(8)

        self._summary_label = QLabel(self)
        root.addWidget(self._summary_label)

        self._table = QTableWidget(0, 3, self)
        self._table.setHorizontalHeaderLabels(["Virtual Path", "Size", "Encoding"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.verticalHeader().setVisible(False)
        self._table.horizontalHeader().setSectionResizeMode(
            0,
            QHeaderView.ResizeMode.Stretch,
        )
        root.addWidget(self._table, stretch=1)

        unstage_row = QHBoxLayout()
        self._unstage_btn = QPushButton("Unstage Selected", self)
        self._unstage_btn.clicked.connect(self._on_unstage_selected)
        unstage_row.addWidget(self._unstage_btn)
        unstage_row.addStretch(1)
        root.addLayout(unstage_row)

        mode_row = QHBoxLayout()
        self._delta_radio = QRadioButton("Delta Patch (.big) — staged files only", self)
        self._full_radio = QRadioButton(
            "Full Rebuilt Archive (.big) — all base + staged files",
            self,
        )
        self._delta_radio.setChecked(True)
        mode_row.addWidget(self._delta_radio)
        mode_row.addWidget(self._full_radio)
        root.addLayout(mode_row)

        out_row = QHBoxLayout()
        self._output_edit = QLineEdit(self)
        self._output_edit.setPlaceholderText("Select destination .big file...")
        self._output_edit.textChanged.connect(self._validate)
        browse_btn = QPushButton("Browse...", self)
        browse_btn.clicked.connect(self._on_browse_output)
        out_row.addWidget(QLabel("Output .big:", self))
        out_row.addWidget(self._output_edit, stretch=1)
        out_row.addWidget(browse_btn)
        root.addLayout(out_row)

        self._open_after_cb = QCheckBox(
            "Open exported .big archive after creation", self
        )
        self._open_after_cb.setChecked(True)
        root.addWidget(self._open_after_cb)

        self._error_label = QLabel(self)
        self._error_label.setObjectName("validationErrorLabel")
        self._error_label.setWordWrap(True)
        self._error_label.setVisible(False)
        root.addWidget(self._error_label)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self._ok_btn = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_btn.setText("Export")
        self._buttons.accepted.connect(self._on_accept)
        self._buttons.rejected.connect(self.reject)
        root.addWidget(self._buttons)

        self._refresh_table()
        self._validate()

    @property
    def staged_entries(self) -> tuple[StagedEntry, ...]:
        """Remaining staged entries shown in the dialog."""
        return tuple(self._entries)

    def export_request(self) -> ExportStagedPatchRequest | None:
        """Return the validated `ExportStagedPatchRequest` after accept."""
        return self._request

    def _refresh_table(self) -> None:
        """Repopulate the staged entries table and summary label."""
        total = sum(len(item.data) for item in self._entries)
        noun = "entry" if len(self._entries) == 1 else "entries"
        self._summary_label.setText(
            f"{len(self._entries)} staged {noun} ({format_byte_size(total)})",
        )
        self._table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            self._table.setItem(row, 0, QTableWidgetItem(entry.virtual_path))
            size_item = QTableWidgetItem(format_byte_size(len(entry.data)))
            size_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            self._table.setItem(row, 1, size_item)
            self._table.setItem(row, 2, QTableWidgetItem(entry.encoding))
        self._unstage_btn.setEnabled(bool(self._entries))

    @Slot()
    def _on_unstage_selected(self) -> None:
        """Remove the selected row from the staged list and notify the store."""
        row = self._table.currentRow()
        if row < 0 or row >= len(self._entries):
            return
        removed = self._entries.pop(row)
        self.entry_unstaged.emit(removed.virtual_path)
        self._refresh_table()
        self._validate()

    @Slot()
    def _on_browse_output(self) -> None:
        """Open a Save File dialog for the destination `.big` archive."""
        initial = self._output_edit.text().strip() or self._default_output_dir
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            "Export Staged Patch (.big)",
            initial,
            "EA BIG4 Archives (*.big);;All Files (*)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if chosen:
            self._output_edit.setText(chosen)

    @Slot()
    def _validate(self) -> None:
        """Validate staged count and output path, toggling the Export button."""
        if not self._entries:
            self._error_label.setText("No staged entries remaining to export.")
            self._error_label.setVisible(True)
            self._ok_btn.setEnabled(False)
            return
        err = validate_patch_output_path(self._output_edit.text())
        if err is not None:
            self._error_label.setText(err)
            self._error_label.setVisible(True)
            self._ok_btn.setEnabled(False)
            return
        self._error_label.clear()
        self._error_label.setVisible(False)
        self._ok_btn.setEnabled(True)

    @Slot()
    def _on_accept(self) -> None:
        """Confirm overwrite if target exists and capture `ExportStagedPatchRequest`."""
        self._validate()
        if not self._ok_btn.isEnabled():
            return
        output_path = Path(self._output_edit.text().strip())
        if output_path.suffix.lower() != ".big":
            output_path = output_path.with_name(f"{output_path.name}.big")
        final_err = validate_patch_output_path(str(output_path))
        if final_err is not None:
            self._error_label.setText(final_err)
            self._error_label.setVisible(True)
            self._ok_btn.setEnabled(False)
            return
        if output_path.exists():
            answer = QMessageBox.question(
                self,
                "Overwrite Existing Archive?",
                f"'{output_path.name}' already exists.\n\nDo you want to overwrite it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._request = ExportStagedPatchRequest(
            output_file=output_path,
            patch_only=self._delta_radio.isChecked(),
            open_after_export=self._open_after_cb.isChecked(),
        )
        self.accept()


__all__ = ["ExportStagedPatchDialog", "ExportStagedPatchRequest"]
