"""
@file src/lotm_forge/ui/dialogs/export_patch_dialog.py
@brief Modal dialog for configuring delta patch `.big` export from a BigDiff.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.diff import DiffSummary
from lotm_forge.ui.models.archive_tree_model import format_byte_size


@dataclass(frozen=True, slots=True)
class ExportPatchRequest:
    """
    Validated parameters collected by `ExportPatchDialog`.

    Attributes
    ----------
    output_file : pathlib.Path
        Destination delta patch ``.big`` file path.
    open_after_export : bool
        Whether to open the exported patch archive in a tab once finished.
    """

    output_file: Path
    open_after_export: bool


def validate_patch_output_path(output_text: str) -> str | None:
    """
    Validate a destination `.big` path string for delta patch export.

    Parameters
    ----------
    output_text : str
        User-entered destination file path.

    Returns
    -------
    str | None
        Human-readable validation error message, or ``None`` if valid.

    Examples
    --------
    >>> validate_patch_output_path("")
    'Specify a destination .big patch path.'
    """
    raw = output_text.strip()
    if not raw:
        return "Specify a destination .big patch path."

    out_path = Path(raw)
    if out_path.exists() and out_path.is_dir():
        return "Destination path cannot be an existing directory."
    if not out_path.parent.is_dir():
        return "Destination parent directory does not exist."
    return None


class ExportPatchDialog(QDialog):
    """
    Modal dialog displaying delta patch summary, deletion notice, and output path.

    Parameters
    ----------
    summary : DiffSummary
        Comparison summary describing the entries that will be exported.
    initial_output_dir : str, default=""
        Optional preferred directory for the suggested patch filename.
    open_after_export : bool, default=True
        Initial checked state of the "Open exported patch when finished" option.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        summary: DiffSummary,
        *,
        initial_output_dir: str = "",
        open_after_export: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._summary = summary
        self._initial_output_dir = initial_output_dir

        self.setWindowTitle("Export Delta Patch (.big)")
        self.setMinimumWidth(540)

        self._build_ui(open_after_export=open_after_export)
        self._update_validation()

    @property
    def output_input(self) -> QLineEdit:
        """Destination `.big` file text input."""
        return self._output_edit

    @property
    def open_after_checkbox(self) -> QCheckBox:
        """Checkbox controlling whether the exported patch opens automatically."""
        return self._open_checkbox

    @property
    def export_button(self) -> QPushButton:
        """Primary accept button enabled only when destination path is valid."""
        return self._export_button

    @property
    def validation_message(self) -> str:
        """Current inline validation message (empty when valid)."""
        return self._validation_label.text()

    @property
    def removed_notice_text(self) -> str:
        """Informational deletion notice text (empty when no removed entries)."""
        return self._removed_notice_label.text()

    def export_request(self) -> ExportPatchRequest | None:
        """
        Return the validated `ExportPatchRequest`, or ``None`` if invalid.

        Returns
        -------
        ExportPatchRequest | None
            Structured export parameters when destination path passes validation.
        """
        if validate_patch_output_path(self._output_edit.text()) is not None:
            return None
        return ExportPatchRequest(
            output_file=Path(self._output_edit.text().strip()),
            open_after_export=self._open_checkbox.isChecked(),
        )

    def accept(self) -> None:
        """Accept the dialog when valid and any existing-file overwrite is confirmed."""
        if not self._update_validation():
            return
        request = self.export_request()
        if (
            request is not None
            and request.output_file.exists()
            and not self._confirm_overwrite(request.output_file)
        ):
            return
        super().accept()

    def _confirm_overwrite(self, output_file: Path) -> bool:
        """Prompt the user to confirm overwriting an existing `.big` file."""
        choice = QMessageBox.question(
            self,
            "Overwrite Existing Patch",
            f"The file '{output_file.name}' already exists.\n\n"
            f"Destination: {output_file}\n\n"
            "Do you want to overwrite it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    def _suggest_output_path(self) -> Path:
        """Compute a suggested default delta patch `.big` destination path."""
        default_name = f"{self._summary.target_path.stem}_patch.big"
        if self._initial_output_dir:
            candidate_dir = Path(self._initial_output_dir)
            if candidate_dir.is_dir():
                return candidate_dir / default_name
        return self._summary.target_path.parent / default_name

    def _build_ui(self, *, open_after_export: bool) -> None:
        """Construct summary details, deletion notice, output field, and buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        patch_count = self._summary.added_count + self._summary.modified_count
        entry_noun = "entry" if patch_count == 1 else "entries"
        summary_lines = [
            f"Comparison: {self._summary.base_path.name}  →  "
            f"{self._summary.target_path.name}",
            f"Patch contents: {patch_count:,} {entry_noun} "
            f"({self._summary.added_count:,} added, "
            f"{self._summary.modified_count:,} modified) — "
            f"{format_byte_size(self._summary.patch_payload_bytes)}",
        ]
        if self._summary.filter_pattern:
            summary_lines.append(f"Filter: {self._summary.filter_pattern}")

        summary_label = QLabel("\n".join(summary_lines), self)
        summary_label.setWordWrap(True)
        root_layout.addWidget(summary_label)

        self._removed_notice_label = QLabel(self)
        self._removed_notice_label.setObjectName("previewTruncationBanner")
        self._removed_notice_label.setWordWrap(True)
        if self._summary.removed_count > 0:
            rem_noun = "entry" if self._summary.removed_count == 1 else "entries"
            self._removed_notice_label.setText(
                f"Note: {self._summary.removed_count:,} removed {rem_noun} will not "
                "be included because EA BIG4 delta patches cannot encode deletions.",
            )
            self._removed_notice_label.setVisible(True)
        else:
            self._removed_notice_label.setVisible(False)
        root_layout.addWidget(self._removed_notice_label)

        form = QFormLayout()
        form.setSpacing(8)

        self._output_edit = QLineEdit(str(self._suggest_output_path()), self)
        self._output_edit.setPlaceholderText("Choose output delta patch .big path...")
        self._output_edit.textChanged.connect(self._on_output_changed)

        browse_btn = QPushButton("Browse...", self)
        browse_btn.clicked.connect(self._on_browse_output)

        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.setSpacing(6)
        output_row.addWidget(self._output_edit, stretch=1)
        output_row.addWidget(browse_btn)
        form.addRow("Output .big file:", output_row)
        root_layout.addLayout(form)

        self._open_checkbox = QCheckBox(
            "Open exported patch when finished",
            self,
        )
        self._open_checkbox.setChecked(open_after_export)
        root_layout.addWidget(self._open_checkbox)

        self._validation_label = QLabel(self)
        self._validation_label.setObjectName("validationErrorLabel")
        self._validation_label.setWordWrap(True)
        root_layout.addWidget(self._validation_label)

        root_layout.addStretch(1)

        button_box = QDialogButtonBox(self)
        self._export_button = QPushButton("Export Patch", self)
        self._export_button.setDefault(True)
        button_box.addButton(
            self._export_button,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        button_box.addButton(QDialogButtonBox.StandardButton.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        root_layout.addWidget(button_box)

    def _update_validation(self) -> bool:
        """Refresh the inline validation notice and Export button enabled state."""
        error = validate_patch_output_path(self._output_edit.text())
        if error is None:
            self._validation_label.clear()
            self._validation_label.setVisible(False)
            self._export_button.setEnabled(True)
            return True

        self._validation_label.setText(error)
        self._validation_label.setVisible(True)
        self._export_button.setEnabled(False)
        return False

    @Slot(str)
    def _on_output_changed(self, _text: str) -> None:
        """Re-validate the output path whenever the text field changes."""
        self._update_validation()

    @Slot()
    def _on_browse_output(self) -> None:
        """Display a native Save File chooser for the destination `.big` patch."""
        start_path = self._output_edit.text().strip() or str(
            self._suggest_output_path(),
        )
        selected, _filter = QFileDialog.getSaveFileName(
            self,
            "Export Delta Patch (.big)",
            start_path,
            "BIG Archives (*.big);;All Files (*.*)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if selected:
            self._output_edit.setText(selected)


__all__ = [
    "ExportPatchDialog",
    "ExportPatchRequest",
    "validate_patch_output_path",
]
