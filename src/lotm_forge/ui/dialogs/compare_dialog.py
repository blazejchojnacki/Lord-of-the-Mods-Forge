"""
@file src/lotm_forge/ui/dialogs/compare_dialog.py
@brief Modal dialog and validation for selecting two BIG4 archives to compare.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Slot
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ArchiveIOError
from lotm_forge.core.paths import normalize_path_key


@dataclass(frozen=True, slots=True)
class CompareRequest:
    """
    Validated comparison parameters collected by `CompareArchivesDialog`.

    Attributes
    ----------
    base_archive : pathlib.Path
        Existing baseline `.big` archive path.
    target_archive : pathlib.Path
        Existing target/modified `.big` archive path.
    filter_pattern : str
        Optional glob filter restricting compared entries.
    """

    base_archive: Path
    target_archive: Path
    filter_pattern: str = ""


def validate_compare_paths(base_text: str, target_text: str) -> str | None:
    """
    Validate raw baseline and target `.big` archive path strings.

    Parameters
    ----------
    base_text : str
        Baseline `.big` file path entered by the user.
    target_text : str
        Target `.big` file path entered by the user.

    Returns
    -------
    str | None
        Human-readable validation error message, or ``None`` if valid.

    Examples
    --------
    >>> validate_compare_paths("", "mod.big")
    'Select a baseline .big archive.'
    """
    base_raw = base_text.strip()
    if not base_raw:
        return "Select a baseline .big archive."

    base_path = Path(base_raw)
    if not base_path.is_file():
        return "Baseline archive file does not exist."

    target_raw = target_text.strip()
    if not target_raw:
        return "Select a target .big archive to compare against."

    target_path = Path(target_raw)
    if not target_path.is_file():
        return "Target archive file does not exist."

    try:
        same_file = normalize_path_key(base_path) == normalize_path_key(target_path)
    except ArchiveIOError:
        return "Unable to resolve baseline or target archive path."

    if same_file:
        return "Baseline and target archives must be different files."

    return None


class CompareArchivesDialog(QDialog):
    """
    Modal dialog for choosing baseline and target `.big` archives to diff.

    Parameters
    ----------
    initial_base : str, default=""
        Optional initial baseline archive path.
    initial_target : str, default=""
        Optional initial target archive path.
    initial_dir : str, default=""
        Optional starting directory for file choosers.
    open_archives : Sequence[pathlib.Path], default=()
        Currently open archive paths used to pre-fill Base/Target when empty.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        *,
        initial_base: str = "",
        initial_target: str = "",
        initial_dir: str = "",
        open_archives: Sequence[Path] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._initial_dir = initial_dir

        resolved_base = initial_base
        resolved_target = initial_target
        if not resolved_base and len(open_archives) >= 1:
            resolved_base = str(open_archives[0])
        if not resolved_target and len(open_archives) >= 2:
            resolved_target = str(open_archives[1])

        self.setWindowTitle("Compare BIG4 Archives")
        self.setMinimumWidth(540)

        self._build_ui(
            initial_base=resolved_base,
            initial_target=resolved_target,
        )
        self._update_validation()

    @property
    def base_input(self) -> QLineEdit:
        """Baseline archive path input field."""
        return self._base_edit

    @property
    def target_input(self) -> QLineEdit:
        """Target archive path input field."""
        return self._target_edit

    @property
    def filter_input(self) -> QLineEdit:
        """Optional glob filter pattern input field."""
        return self._filter_edit

    @property
    def swap_button(self) -> QPushButton:
        """Button swapping the baseline and target archive fields."""
        return self._swap_button

    @property
    def compare_button(self) -> QPushButton:
        """Primary accept button enabled only when paths are valid."""
        return self._compare_button

    @property
    def validation_message(self) -> str:
        """Current inline validation error text (empty when valid)."""
        return self._validation_label.text()

    def compare_request(self) -> CompareRequest | None:
        """Return a validated `CompareRequest`, or ``None`` if inputs are invalid."""
        if (
            validate_compare_paths(
                self._base_edit.text(),
                self._target_edit.text(),
            )
            is not None
        ):
            return None
        return CompareRequest(
            base_archive=Path(self._base_edit.text().strip()),
            target_archive=Path(self._target_edit.text().strip()),
            filter_pattern=self._filter_edit.text().strip(),
        )

    def accept(self) -> None:
        """Accept the dialog only when both archive paths pass validation."""
        if not self._update_validation():
            return
        super().accept()

    def _build_ui(self, *, initial_base: str, initial_target: str) -> None:
        """Assemble the base/target pickers, filter box, and action buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self._base_edit = QLineEdit(initial_base, self)
        self._base_edit.setPlaceholderText("Select baseline (vanilla/old) .big...")
        self._base_edit.textChanged.connect(self._on_inputs_changed)
        base_browse = QPushButton("Browse...", self)
        base_browse.clicked.connect(self._on_browse_base)

        base_row = QHBoxLayout()
        base_row.setContentsMargins(0, 0, 0, 0)
        base_row.setSpacing(6)
        base_row.addWidget(self._base_edit, stretch=1)
        base_row.addWidget(base_browse)

        self._target_edit = QLineEdit(initial_target, self)
        self._target_edit.setPlaceholderText("Select target (modded/new) .big...")
        self._target_edit.textChanged.connect(self._on_inputs_changed)
        target_browse = QPushButton("Browse...", self)
        target_browse.clicked.connect(self._on_browse_target)

        target_row = QHBoxLayout()
        target_row.setContentsMargins(0, 0, 0, 0)
        target_row.setSpacing(6)
        target_row.addWidget(self._target_edit, stretch=1)
        target_row.addWidget(target_browse)

        self._filter_edit = QLineEdit(self)
        self._filter_edit.setPlaceholderText(
            "Optional glob filter (e.g. data\\ini\\*.ini)...",
        )

        self._swap_button = QPushButton("Swap Base / Target", self)
        self._swap_button.clicked.connect(self._on_swap_paths)

        form.addRow("Base archive:", base_row)
        form.addRow("Target archive:", target_row)
        form.addRow("Filter pattern:", self._filter_edit)

        swap_row = QHBoxLayout()
        swap_row.addStretch(1)
        swap_row.addWidget(self._swap_button)

        self._validation_label = QLabel(self)
        self._validation_label.setObjectName("validationErrorLabel")
        self._validation_label.setWordWrap(True)

        self._button_box = QDialogButtonBox(self)
        self._compare_button = QPushButton("Compare", self)
        self._compare_button.setDefault(True)
        self._button_box.addButton(
            self._compare_button,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        self._button_box.addButton(QDialogButtonBox.StandardButton.Cancel)
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)

        root_layout.addLayout(form)
        root_layout.addLayout(swap_row)
        root_layout.addWidget(self._validation_label)
        root_layout.addStretch(1)
        root_layout.addWidget(self._button_box)

    def _update_validation(self) -> bool:
        """Refresh the validation notice and Compare button enablement."""
        error = validate_compare_paths(
            self._base_edit.text(),
            self._target_edit.text(),
        )
        if error is None:
            self._validation_label.clear()
            self._validation_label.setVisible(False)
            self._compare_button.setEnabled(True)
            return True

        self._validation_label.setText(error)
        self._validation_label.setVisible(True)
        self._compare_button.setEnabled(False)
        return False

    def _start_dir_for(self, raw_text: str) -> str:
        """Resolve an intuitive starting directory for native file choosers."""
        cleaned = raw_text.strip()
        if cleaned:
            parent = Path(cleaned).parent
            if parent.is_dir():
                return str(parent)
        return self._initial_dir

    @Slot(str)
    def _on_inputs_changed(self, _text: str) -> None:
        """Re-validate inputs whenever either path field changes."""
        self._update_validation()

    @Slot()
    def _on_browse_base(self) -> None:
        """Pick the baseline `.big` archive via a native file dialog."""
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            "Select Baseline BIG4 Archive",
            self._start_dir_for(self._base_edit.text()),
            "BIG Archives (*.big);;All Files (*.*)",
        )
        if selected:
            self._base_edit.setText(selected)
            self._initial_dir = str(Path(selected).parent)

    @Slot()
    def _on_browse_target(self) -> None:
        """Pick the target `.big` archive via a native file dialog."""
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            "Select Target BIG4 Archive",
            self._start_dir_for(self._target_edit.text()),
            "BIG Archives (*.big);;All Files (*.*)",
        )
        if selected:
            self._target_edit.setText(selected)
            self._initial_dir = str(Path(selected).parent)

    @Slot()
    def _on_swap_paths(self) -> None:
        """Swap baseline and target archive path strings."""
        base_text = self._base_edit.text()
        target_text = self._target_edit.text()
        self._base_edit.setText(target_text)
        self._target_edit.setText(base_text)


__all__ = [
    "CompareArchivesDialog",
    "CompareRequest",
    "validate_compare_paths",
]
