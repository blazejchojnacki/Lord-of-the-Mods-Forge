"""
@file src/lotm_forge/ui/dialogs/overwrite_conflict_dialog.py
@brief Expandable overwrite-conflict confirmation dialog for archive extraction.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.session import OverwriteEntryInfo
from lotm_forge.ui.models.archive_tree_model import format_byte_size


class OverwriteConflictDialog(QDialog):
    """
    Confirmation dialog presenting destination overwrite collisions before extraction.

    Parameters
    ----------
    output_dir : pathlib.Path
        Target extraction directory where collisions were detected.
    conflicts : Sequence[OverwriteEntryInfo]
        Detected file and directory overwrite records.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        output_dir: Path,
        conflicts: Sequence[OverwriteEntryInfo],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._output_dir = output_dir
        self._conflicts = tuple(conflicts)
        self._dir_collision_count = sum(
            1 for item in self._conflicts if item.is_directory
        )

        self.setWindowTitle("Confirm Overwrite")
        self.setMinimumWidth(560)
        self._build_ui()

    @property
    def summary_text(self) -> str:
        """Primary summary caption explaining the detected collision count."""
        return self._summary_label.text()

    @property
    def has_directory_collisions(self) -> bool:
        """Whether any detected collision targets an existing directory."""
        return self._dir_collision_count > 0

    @property
    def toggle_details_button(self) -> QPushButton:
        """Button expanding or collapsing the detailed collision table."""
        return self._toggle_details_btn

    @property
    def conflict_tree(self) -> QTreeWidget:
        """Detailed table listing each conflicting virtual and disk path."""
        return self._conflict_tree

    @property
    def overwrite_button(self) -> QPushButton:
        """Accept button proceeding with overwriting existing files."""
        return self._overwrite_btn

    @property
    def details_visible(self) -> bool:
        """Whether the detailed conflict table is currently expanded."""
        return not self._conflict_tree.isHidden()

    def accept(self) -> None:
        """Accept only when no destination directory collisions block extraction."""
        if self._dir_collision_count > 0:
            return
        super().accept()

    def _build_ui(self) -> None:
        """Construct summary header, warning callout, conflict table, and buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        count = len(self._conflicts)
        noun = "existing item" if count == 1 else "existing items"
        self._summary_label = QLabel(
            f"{count:,} {noun} in '{self._output_dir.name}' would be "
            "overwritten by this extraction.\n\n"
            f"Destination: {self._output_dir}",
            self,
        )
        self._summary_label.setWordWrap(True)
        root_layout.addWidget(self._summary_label)

        if self._dir_collision_count > 0:
            dir_noun = (
                "destination path is an existing directory"
                if self._dir_collision_count == 1
                else "destination paths are existing directories"
            )
            warning_label = QLabel(
                f"Warning: {self._dir_collision_count:,} {dir_noun}. "
                "Files cannot replace directories and extraction will fail for "
                "those entries.",
                self,
            )
            warning_label.setObjectName("validationErrorLabel")
            warning_label.setWordWrap(True)
            root_layout.addWidget(warning_label)

        toggle_row = QHBoxLayout()
        self._toggle_details_btn = QPushButton(
            f"Show Conflicts ({count:,})",
            self,
        )
        self._toggle_details_btn.setCheckable(True)
        self._toggle_details_btn.toggled.connect(self._on_toggle_details)
        toggle_row.addWidget(self._toggle_details_btn)
        toggle_row.addStretch(1)
        root_layout.addLayout(toggle_row)

        self._conflict_tree = QTreeWidget(self)
        self._conflict_tree.setRootIsDecorated(False)
        self._conflict_tree.setAlternatingRowColors(True)
        self._conflict_tree.setMinimumHeight(200)
        self._conflict_tree.setHeaderLabels(
            ["Virtual Path", "Incoming", "Existing", "Target Path"],
        )
        header = self._conflict_tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._conflict_tree.setColumnWidth(0, 210)

        for conflict in self._conflicts:
            existing_text = (
                "[Directory]"
                if conflict.is_directory
                else format_byte_size(conflict.existing_size)
            )
            item = QTreeWidgetItem(
                [
                    conflict.name,
                    format_byte_size(conflict.size),
                    existing_text,
                    str(conflict.target_path),
                ],
            )
            item.setTextAlignment(
                1,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            item.setTextAlignment(
                2,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
            self._conflict_tree.addTopLevelItem(item)

        self._conflict_tree.setVisible(False)
        root_layout.addWidget(self._conflict_tree, stretch=1)

        button_box = QDialogButtonBox(self)
        self._overwrite_btn = QPushButton("Overwrite", self)
        if self._dir_collision_count > 0:
            self._overwrite_btn.setEnabled(False)
            self._overwrite_btn.setToolTip(
                "Remove or rename the conflicting directories before extracting.",
            )
        cancel_btn = button_box.addButton(QDialogButtonBox.StandardButton.Cancel)
        button_box.addButton(
            self._overwrite_btn,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        cancel_btn.setDefault(True)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        root_layout.addWidget(button_box)

    @Slot(bool)
    def _on_toggle_details(self, expanded: bool) -> None:
        """Expand or collapse the conflict detail tree."""
        self._conflict_tree.setVisible(expanded)
        count = len(self._conflicts)
        self._toggle_details_btn.setText(
            "Hide Conflicts" if expanded else f"Show Conflicts ({count:,})",
        )
        self.adjustSize()


__all__ = ["OverwriteConflictDialog"]
