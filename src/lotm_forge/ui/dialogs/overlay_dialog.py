"""
@file src/lotm_forge/ui/dialogs/overlay_dialog.py
@brief Modal dialog for building and reordering a SAGE BigOverlay archive stack.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QModelIndex, Qt, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ArchiveIOError
from lotm_forge.core.paths import normalize_path_key


@dataclass(frozen=True, slots=True)
class OverlayRequest:
    """
    Validated ordered archive stack collected by `OverlayConfigDialog`.

    Attributes
    ----------
    archive_paths : tuple[pathlib.Path, ...]
        Non-empty `.big` archive paths ordered from base to highest priority.
    """

    archive_paths: tuple[Path, ...]


def validate_overlay_paths(paths: Sequence[Path]) -> str | None:
    """
    Validate a proposed ordered sequence of `.big` files for a `BigOverlay`.

    Parameters
    ----------
    paths : Sequence[pathlib.Path]
        Candidate `.big` archive paths in load order.

    Returns
    -------
    str | None
        Human-readable validation error message, or ``None`` if valid.

    Examples
    --------
    >>> validate_overlay_paths([])
    'Add at least one .big archive to build an overlay.'
    """
    if not paths:
        return "Add at least one .big archive to build an overlay."

    seen: set[str] = set()
    for path in paths:
        if not path.is_file():
            return f"Archive file not found: '{path.name}'."
        try:
            key = normalize_path_key(path)
        except ArchiveIOError:
            return f"Unable to resolve archive path: '{path}'."
        if key in seen:
            return f"Duplicate archive in load order: '{path.name}'."
        seen.add(key)

    return None


class OverlayConfigDialog(QDialog):
    """
    Modal dialog for assembling or reordering a multi-archive SAGE overlay stack.

    Parameters
    ----------
    initial_paths : Sequence[pathlib.Path], default=()
        Optional existing mounted archive paths to pre-populate.
    initial_dir : str, default=""
        Optional starting directory for file and folder pickers.
    title : str, default="Configure BIG Overlay Load Order"
        Dialog window title.
    accept_label : str, default="Open Overlay"
        Caption for the primary accept button (e.g., ``"Apply"`` when editing).
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        *,
        initial_paths: Sequence[Path] = (),
        initial_dir: str = "",
        title: str = "Configure BIG Overlay Load Order",
        accept_label: str = "Open Overlay",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._initial_dir = initial_dir
        self._accept_label = accept_label

        self.setWindowTitle(title)
        self.setMinimumSize(560, 400)

        self._build_ui()
        self.add_archives(initial_paths)
        self._update_controls()

    @property
    def archive_list(self) -> QListWidget:
        """List widget displaying mounted archives in load order."""
        return self._archive_list

    @property
    def accept_button(self) -> QPushButton:
        """Primary accept button enabled only when the load order is valid."""
        return self._accept_button

    @property
    def move_up_button(self) -> QPushButton:
        """Button moving the selected archive earlier (lower priority)."""
        return self._move_up_btn

    @property
    def move_down_button(self) -> QPushButton:
        """Button moving the selected archive later (higher priority)."""
        return self._move_down_btn

    @property
    def remove_button(self) -> QPushButton:
        """Button removing the selected archive from the stack."""
        return self._remove_btn

    @property
    def clear_button(self) -> QPushButton:
        """Button clearing all archives from the stack."""
        return self._clear_btn

    @property
    def validation_message(self) -> str:
        """Current inline validation message (empty when valid)."""
        return self._validation_label.text()

    def archive_paths(self) -> tuple[Path, ...]:
        """Return the current ordered sequence of `.big` paths in the list."""
        paths: list[Path] = []
        for row in range(self._archive_list.count()):
            item = self._archive_list.item(row)
            raw = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(raw, Path):
                paths.append(raw)
        return tuple(paths)

    def overlay_request(self) -> OverlayRequest | None:
        """
        Return a validated `OverlayRequest`, or ``None`` if inputs are invalid.

        Returns
        -------
        OverlayRequest | None
            Validated ordered archive paths ready for `OpenOverlayJob`.
        """
        paths = self.archive_paths()
        if validate_overlay_paths(paths) is not None:
            return None
        return OverlayRequest(archive_paths=paths)

    def add_archives(self, paths: Sequence[Path]) -> int:
        """
        Append `.big` archives to the load order, skipping already-listed files.

        Parameters
        ----------
        paths : Sequence[pathlib.Path]
            Candidate archive paths to append.

        Returns
        -------
        int
            Number of new archives appended.
        """
        existing_keys: set[str] = set()
        for existing in self.archive_paths():
            try:
                existing_keys.add(normalize_path_key(existing))
            except ArchiveIOError:
                existing_keys.add(str(existing).lower())

        added = 0
        for raw_path in paths:
            path = Path(raw_path)
            try:
                key = normalize_path_key(path)
            except ArchiveIOError:
                key = str(path).lower()
            if key in existing_keys:
                continue
            existing_keys.add(key)
            item = QListWidgetItem(self._format_row_label(path))
            item.setToolTip(str(path))
            item.setData(Qt.ItemDataRole.UserRole, path)
            self._archive_list.addItem(item)
            added += 1

        if added > 0:
            self._refresh_row_numbers()
        self._update_controls()
        return added

    def move_selected_up(self) -> bool:
        """Move the currently selected archive one position earlier in load order."""
        row = self._archive_list.currentRow()
        if row <= 0:
            return False
        item = self._archive_list.takeItem(row)
        self._archive_list.insertItem(row - 1, item)
        self._archive_list.setCurrentRow(row - 1)
        self._refresh_row_numbers()
        self._update_controls()
        return True

    def move_selected_down(self) -> bool:
        """Move the currently selected archive one position later in load order."""
        row = self._archive_list.currentRow()
        if row < 0 or row >= self._archive_list.count() - 1:
            return False
        item = self._archive_list.takeItem(row)
        self._archive_list.insertItem(row + 1, item)
        self._archive_list.setCurrentRow(row + 1)
        self._refresh_row_numbers()
        self._update_controls()
        return True

    def remove_selected(self) -> bool:
        """Remove the currently selected archive from the load order."""
        row = self._archive_list.currentRow()
        if row < 0:
            return False
        self._archive_list.takeItem(row)
        self._refresh_row_numbers()
        self._update_controls()
        return True

    def accept(self) -> None:
        """Accept the dialog only when the load order passes validation."""
        if not self._update_controls():
            return
        super().accept()

    def _build_ui(self) -> None:
        """Assemble the load-order list, reorder controls, and action buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        legend = QLabel(
            "Load order (top to bottom): drag rows or use Move Up/Down — "
            "later archives override earlier archives (SAGE engine load order).",
            self,
        )
        legend.setWordWrap(True)
        root_layout.addWidget(legend)

        body_row = QHBoxLayout()
        body_row.setSpacing(8)

        self._archive_list = QListWidget(self)
        self._archive_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._archive_list.setAlternatingRowColors(True)
        self._archive_list.setDragEnabled(True)
        self._archive_list.setAcceptDrops(True)
        self._archive_list.setDropIndicatorShown(True)
        self._archive_list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove,
        )
        self._archive_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._archive_list.currentRowChanged.connect(self._on_selection_changed)
        self._archive_list.model().rowsMoved.connect(self._on_rows_moved)
        body_row.addWidget(self._archive_list, stretch=1)

        controls_col = QVBoxLayout()
        controls_col.setSpacing(6)

        add_files_btn = QPushButton("Add Archives...", self)
        add_files_btn.clicked.connect(self._on_add_files)

        add_folder_btn = QPushButton("Add Folder...", self)
        add_folder_btn.setToolTip(
            "Scan a directory and append all .big files in alphabetical order",
        )
        add_folder_btn.clicked.connect(self._on_add_folder)

        self._move_up_btn = QPushButton("Move Up", self)
        self._move_up_btn.clicked.connect(self._on_move_up)

        self._move_down_btn = QPushButton("Move Down", self)
        self._move_down_btn.clicked.connect(self._on_move_down)

        self._remove_btn = QPushButton("Remove", self)
        self._remove_btn.clicked.connect(self._on_remove)

        self._clear_btn = QPushButton("Clear", self)
        self._clear_btn.clicked.connect(self._on_clear)

        controls_col.addWidget(add_files_btn)
        controls_col.addWidget(add_folder_btn)
        controls_col.addSpacing(8)
        controls_col.addWidget(self._move_up_btn)
        controls_col.addWidget(self._move_down_btn)
        controls_col.addSpacing(8)
        controls_col.addWidget(self._remove_btn)
        controls_col.addWidget(self._clear_btn)
        controls_col.addStretch(1)

        body_row.addLayout(controls_col)
        root_layout.addLayout(body_row, stretch=1)

        self._validation_label = QLabel(self)
        self._validation_label.setObjectName("validationErrorLabel")
        self._validation_label.setWordWrap(True)
        root_layout.addWidget(self._validation_label)

        self._button_box = QDialogButtonBox(self)
        self._accept_button = QPushButton(self._accept_label, self)
        self._accept_button.setDefault(True)
        self._button_box.addButton(
            self._accept_button,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        self._button_box.addButton(QDialogButtonBox.StandardButton.Cancel)
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)
        root_layout.addWidget(self._button_box)

    @staticmethod
    def _format_row_label(path: Path, index: int = 0) -> str:
        """Format a single archive row with 1-based load-order index and path."""
        prefix = f"{index}. " if index > 0 else ""
        return f"{prefix}{path.name}  ({path.parent})"

    def _refresh_row_numbers(self) -> None:
        """Update 1-based load-order prefixes on every list row."""
        for row in range(self._archive_list.count()):
            item = self._archive_list.item(row)
            raw = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(raw, Path):
                item.setText(self._format_row_label(raw, index=row + 1))

    def _update_controls(self) -> bool:
        """Refresh reorder button states and inline validation banner."""
        count = self._archive_list.count()
        row = self._archive_list.currentRow()
        self._move_up_btn.setEnabled(row > 0)
        self._move_down_btn.setEnabled(0 <= row < count - 1)
        self._remove_btn.setEnabled(row >= 0)
        self._clear_btn.setEnabled(count > 0)

        error = validate_overlay_paths(self.archive_paths())
        if error is None:
            self._validation_label.clear()
            self._validation_label.setVisible(False)
            self._accept_button.setEnabled(True)
            return True

        self._validation_label.setText(error)
        self._validation_label.setVisible(True)
        self._accept_button.setEnabled(False)
        return False

    def _prompt_add_files(self) -> list[Path]:
        """Display a native multi-file chooser for selecting `.big` archives."""
        selected, _filter = QFileDialog.getOpenFileNames(
            self,
            "Add BIG4 Archives to Overlay",
            self._initial_dir,
            "BIG Archives (*.big);;All Files (*.*)",
        )
        return [Path(item) for item in selected]

    def _prompt_add_folder(self) -> Path | None:
        """Display a native folder chooser to scan for `.big` archives."""
        selected = QFileDialog.getExistingDirectory(
            self,
            "Add All .big Archives From Folder",
            self._initial_dir,
        )
        return Path(selected) if selected else None

    @Slot(int)
    def _on_selection_changed(self, _row: int) -> None:
        """Update Move Up/Down and Remove button enablement on selection change."""
        self._update_controls()

    @Slot(QModelIndex, int, int, QModelIndex, int)
    def _on_rows_moved(
        self,
        _parent: QModelIndex,
        _start: int,
        _end: int,
        _destination: QModelIndex,
        _row: int,
    ) -> None:
        """Renumber rows and refresh controls after internal drag-and-drop reorder."""
        self._refresh_row_numbers()
        self._update_controls()

    @Slot()
    def _on_add_files(self) -> None:
        """Append user-selected `.big` files to the load order."""
        files = self._prompt_add_files()
        if files:
            self._initial_dir = str(files[0].parent)
            self.add_archives(files)

    @Slot()
    def _on_add_folder(self) -> None:
        """Scan a chosen folder for `.big` files sorted alphabetically."""
        folder = self._prompt_add_folder()
        if folder is None or not folder.is_dir():
            return
        self._initial_dir = str(folder)
        found = sorted(
            (
                child
                for child in folder.iterdir()
                if child.is_file() and child.suffix.lower() == ".big"
            ),
            key=lambda p: p.name.lower(),
        )
        self.add_archives(found)

    @Slot()
    def _on_move_up(self) -> None:
        """Handle Move Up button clicks."""
        self.move_selected_up()

    @Slot()
    def _on_move_down(self) -> None:
        """Handle Move Down button clicks."""
        self.move_selected_down()

    @Slot()
    def _on_remove(self) -> None:
        """Handle Remove button clicks."""
        self.remove_selected()

    @Slot()
    def _on_clear(self) -> None:
        """Clear all archives from the load-order list."""
        self._archive_list.clear()
        self._update_controls()


__all__ = [
    "OverlayConfigDialog",
    "OverlayRequest",
    "validate_overlay_paths",
]
