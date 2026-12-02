"""
@file src/lotm_forge/ui/dialogs/pack_dialog.py
@brief Dialog and validation logic for packing a directory into a BIG4 archive.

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

from lotm_forge.core.errors import ArchiveIOError
from lotm_forge.core.paths import is_path_inside


@dataclass(frozen=True, slots=True)
class PackRequest:
    """
    Validated parameters collected by `PackDirectoryDialog`.

    Attributes
    ----------
    source_dir : pathlib.Path
        Existing directory whose contents will be archived.
    output_file : pathlib.Path
        Destination ``.big`` archive file path.
    open_after_pack : bool
        Whether to open the newly created archive in a tab once packing finishes.
    """

    source_dir: Path
    output_file: Path
    open_after_pack: bool


def validate_pack_paths(source_text: str, output_text: str) -> str | None:
    """
    Validate raw source directory and destination archive path strings.

    Parameters
    ----------
    source_text : str
        User-entered source directory path.
    output_text : str
        User-entered destination ``.big`` file path.

    Returns
    -------
    str | None
        Human-readable validation error message, or ``None`` if paths are valid.

    Examples
    --------
    >>> validate_pack_paths("", "out.big")
    'Select a source directory to pack.'
    """
    src_raw = source_text.strip()
    if not src_raw:
        return "Select a source directory to pack."

    src_path = Path(src_raw)
    if not src_path.is_dir():
        return "Source directory does not exist."

    out_raw = output_text.strip()
    if not out_raw:
        return "Specify a destination .big archive path."

    out_path = Path(out_raw)
    if out_path.exists() and out_path.is_dir():
        return "Destination path cannot be an existing directory."

    if not out_path.parent.is_dir():
        return "Destination parent directory does not exist."

    try:
        inside_source = is_path_inside(out_path, src_path)
    except ArchiveIOError:
        return "Unable to resolve source or destination path."

    if inside_source:
        return "Destination archive cannot be placed inside the source directory."

    return None


class PackDirectoryDialog(QDialog):
    """
    Modal dialog for selecting a source folder and target `.big` output path.

    Parameters
    ----------
    initial_source_dir : str, default=""
        Optional initial source directory pre-populated from user settings.
    initial_output_dir : str, default=""
        Optional preferred output directory used when suggesting archive names.
    open_after_pack : bool, default=True
        Initial checked state of the "Open packed archive when finished" option.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        *,
        initial_source_dir: str = "",
        initial_output_dir: str = "",
        open_after_pack: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._initial_source_dir = initial_source_dir
        self._initial_output_dir = initial_output_dir

        self.setWindowTitle("Pack Directory into BIG Archive")
        self.setMinimumWidth(520)

        self._build_ui(
            initial_source_dir=initial_source_dir,
            open_after_pack=open_after_pack,
        )
        self._update_validation()

    @property
    def source_input(self) -> QLineEdit:
        """Source directory text input."""
        return self._source_edit

    @property
    def output_input(self) -> QLineEdit:
        """Destination `.big` file text input."""
        return self._output_edit

    @property
    def open_after_checkbox(self) -> QCheckBox:
        """Checkbox controlling whether the packed archive opens automatically."""
        return self._open_checkbox

    @property
    def pack_button(self) -> QPushButton:
        """Primary accept button enabled only when paths pass validation."""
        return self._pack_button

    @property
    def validation_message(self) -> str:
        """Current inline validation message (empty when valid)."""
        return self._validation_label.text()

    def pack_request(self) -> PackRequest | None:
        """
        Return the validated `PackRequest`, or ``None`` if inputs are invalid.

        Returns
        -------
        PackRequest | None
            Structured packing parameters when inputs are valid.
        """
        if (
            validate_pack_paths(
                self._source_edit.text(),
                self._output_edit.text(),
            )
            is not None
        ):
            return None
        return PackRequest(
            source_dir=Path(self._source_edit.text().strip()),
            output_file=Path(self._output_edit.text().strip()),
            open_after_pack=self._open_checkbox.isChecked(),
        )

    def accept(self) -> None:
        """Accept the dialog when inputs are valid and any overwrite is confirmed."""
        if not self._update_validation():
            return
        request = self.pack_request()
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
            "Overwrite Existing Archive",
            f"The file '{output_file.name}' already exists.\n\n"
            f"Destination: {output_file}\n\n"
            "Do you want to overwrite it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    def _build_ui(
        self,
        *,
        initial_source_dir: str,
        open_after_pack: bool,
    ) -> None:
        """Construct the form inputs, inline validation label, and action buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self._source_edit = QLineEdit(initial_source_dir, self)
        self._source_edit.setPlaceholderText("Select directory containing mod files...")
        self._source_edit.textChanged.connect(self._on_inputs_changed)

        source_browse = QPushButton("Browse...", self)
        source_browse.clicked.connect(self._on_browse_source)

        source_row = QHBoxLayout()
        source_row.setContentsMargins(0, 0, 0, 0)
        source_row.setSpacing(6)
        source_row.addWidget(self._source_edit, stretch=1)
        source_row.addWidget(source_browse)

        self._output_edit = QLineEdit(self)
        self._output_edit.setPlaceholderText("Choose output .big archive path...")
        self._output_edit.textChanged.connect(self._on_inputs_changed)

        output_browse = QPushButton("Browse...", self)
        output_browse.clicked.connect(self._on_browse_output)

        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.setSpacing(6)
        output_row.addWidget(self._output_edit, stretch=1)
        output_row.addWidget(output_browse)

        form.addRow("Source directory:", source_row)
        form.addRow("Output .big file:", output_row)

        self._open_checkbox = QCheckBox(
            "Open packed archive when finished",
            self,
        )
        self._open_checkbox.setChecked(open_after_pack)

        self._validation_label = QLabel(self)
        self._validation_label.setObjectName("validationErrorLabel")
        self._validation_label.setWordWrap(True)

        self._button_box = QDialogButtonBox(self)
        self._pack_button = QPushButton("Pack", self)
        self._pack_button.setDefault(True)
        self._button_box.addButton(
            self._pack_button,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        self._button_box.addButton(QDialogButtonBox.StandardButton.Cancel)
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)

        root_layout.addLayout(form)
        root_layout.addWidget(self._open_checkbox)
        root_layout.addWidget(self._validation_label)
        root_layout.addStretch(1)
        root_layout.addWidget(self._button_box)

    def _suggest_output_path(self, source_dir: Path) -> Path:
        """Compute a sensible default `.big` destination path outside `source_dir`."""
        filename = f"{source_dir.name or 'archive'}.big"
        if self._initial_output_dir:
            candidate_dir = Path(self._initial_output_dir)
            if candidate_dir.is_dir():
                try:
                    if not is_path_inside(candidate_dir, source_dir):
                        return candidate_dir / filename
                except ArchiveIOError:
                    pass
        return source_dir.parent / filename

    def _update_validation(self) -> bool:
        """Refresh the validation notice and Pack button enabled state."""
        error = validate_pack_paths(
            self._source_edit.text(),
            self._output_edit.text(),
        )
        if error is None:
            self._validation_label.clear()
            self._validation_label.setVisible(False)
            self._pack_button.setEnabled(True)
            return True

        self._validation_label.setText(error)
        self._validation_label.setVisible(True)
        self._pack_button.setEnabled(False)
        return False

    @Slot(str)
    def _on_inputs_changed(self, _text: str) -> None:
        """Re-validate form paths whenever either path field changes."""
        self._update_validation()

    @Slot()
    def _on_browse_source(self) -> None:
        """Open a folder chooser for the source directory to pack."""
        start_dir = self._source_edit.text().strip() or self._initial_source_dir
        selected = QFileDialog.getExistingDirectory(
            self,
            "Select Source Directory to Pack",
            start_dir,
        )
        if not selected:
            return
        self._source_edit.setText(selected)
        if not self._output_edit.text().strip():
            suggested = self._suggest_output_path(Path(selected))
            self._output_edit.setText(str(suggested))

    @Slot()
    def _on_browse_output(self) -> None:
        """Open a Save File chooser for the destination `.big` archive path."""
        current_out = self._output_edit.text().strip()
        if current_out:
            start_path = current_out
        elif self._source_edit.text().strip():
            start_path = str(
                self._suggest_output_path(Path(self._source_edit.text().strip())),
            )
        else:
            start_path = self._initial_output_dir

        selected, _filter = QFileDialog.getSaveFileName(
            self,
            "Save EA BIG4 Archive As",
            start_path,
            "BIG Archives (*.big);;All Files (*.*)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if selected:
            self._output_edit.setText(selected)


__all__ = [
    "PackDirectoryDialog",
    "PackRequest",
    "validate_pack_paths",
]
