"""
@file src/lotm_forge/ui/dialogs/workspace_analysis_dialog.py
@brief Modal dialog configuring WorkspaceScopeOptions, Lua dialect, and orphan classes.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.workspace import (
    AVAILABLE_LUA_DIALECTS,
    DEFAULT_LUA_DIALECT,
    EXTERNAL_ENTRYPOINT_CLASSES,
    REFERENCEABLE_CONSTRUCT_CLASSES,
    WorkspaceScopeOptions,
)


def _initial_checked_classes(options: WorkspaceScopeOptions) -> set[str]:
    """Compute the initial checked construct class set from `options`."""
    if options.orphan_construct_classes is not None:
        base = set(options.orphan_construct_classes)
    else:
        base = set(REFERENCEABLE_CONSTRUCT_CLASSES)
    base.difference_update(options.exclude_construct_classes)
    return base


class WorkspaceAnalysisDialog(QDialog):
    """
    Modal dialog configuring indexing scope, Lua dialect, and orphan checks.

    Parameters
    ----------
    options : WorkspaceScopeOptions
        Current workspace scope options populating the form.
    show_include_archives : bool, default=True
        Whether to display the nested `.big` archive toggle (disk workspaces).
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        options: WorkspaceScopeOptions,
        *,
        show_include_archives: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Workspace Analysis Scope & Options")
        self.resize(540, 520)

        self._show_include_archives = show_include_archives
        all_classes = set(REFERENCEABLE_CONSTRUCT_CLASSES) | set(
            EXTERNAL_ENTRYPOINT_CLASSES,
        )
        if options.orphan_construct_classes is not None:
            all_classes.update(options.orphan_construct_classes)
        self._all_classes: tuple[str, ...] = tuple(sorted(all_classes))
        self._extra_excluded_classes: tuple[str, ...] = tuple(
            sorted(set(options.exclude_construct_classes) - all_classes),
        )

        self._build_ui()
        self._load_options(options)

    @property
    def virtual_root_input(self) -> QLineEdit:
        """Virtual `#include` root directory input."""
        return self._virtual_root_input

    @property
    def filter_pattern_input(self) -> QLineEdit:
        """Glob filter input restricting indexed/analyzed entries."""
        return self._filter_pattern_input

    @property
    def include_scripts_checkbox(self) -> QCheckBox:
        """Checkbox controlling Lua script scanning."""
        return self._include_scripts_checkbox

    @property
    def include_archives_checkbox(self) -> QCheckBox:
        """Checkbox controlling nested `.big` archive mounting."""
        return self._include_archives_checkbox

    @property
    def lua_dialect_combo(self) -> QComboBox:
        """Combo box selecting the Lua dialect version."""
        return self._lua_dialect_combo

    @property
    def classes_list(self) -> QListWidget:
        """Checkable list of construct classes checked for orphan diagnostics."""
        return self._classes_list

    @property
    def button_box(self) -> QDialogButtonBox:
        """Standard OK, Cancel, and Restore Defaults button box."""
        return self._button_box

    def checked_classes(self) -> set[str]:
        """
        Return the set of construct class names currently checked.

        Returns
        -------
        set[str]
            Checked construct class names.
        """
        selected: set[str] = set()
        for row in range(self._classes_list.count()):
            item = self._classes_list.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                raw = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(raw, str):
                    selected.add(raw)
        return selected

    def select_default_classes(self) -> None:
        """Check only the default `REFERENCEABLE_CONSTRUCT_CLASSES`."""
        self._set_checked_classes(REFERENCEABLE_CONSTRUCT_CLASSES)

    def select_all_classes(self) -> None:
        """Check every listed construct class."""
        self._set_checked_classes(self._all_classes)

    def exclude_entrypoint_classes(self) -> None:
        """Uncheck all `EXTERNAL_ENTRYPOINT_CLASSES` from the current set."""
        current = self.checked_classes()
        current.difference_update(EXTERNAL_ENTRYPOINT_CLASSES)
        self._set_checked_classes(current)

    def clear_all_classes(self) -> None:
        """Uncheck every construct class."""
        self._set_checked_classes(())

    def restore_defaults(self) -> None:
        """Reset all dialog controls to default `WorkspaceScopeOptions`."""
        self._extra_excluded_classes = ()
        self._load_options(WorkspaceScopeOptions())

    def scope_options(self) -> WorkspaceScopeOptions:
        """
        Return the configured values as an immutable `WorkspaceScopeOptions`.

        Returns
        -------
        WorkspaceScopeOptions
            Validated scope configuration preserving default vs. explicit lists.
        """
        pattern = self._filter_pattern_input.text().strip() or "*"
        dialect_data = self._lua_dialect_combo.currentData()
        lua_dialect = (
            str(dialect_data)
            if isinstance(dialect_data, str) and dialect_data
            else DEFAULT_LUA_DIALECT
        )
        checked = self.checked_classes()
        if checked == REFERENCEABLE_CONSTRUCT_CLASSES:
            orphan_classes: tuple[str, ...] | None = None
            exclude_classes: tuple[str, ...] = self._extra_excluded_classes
        elif checked < REFERENCEABLE_CONSTRUCT_CLASSES:
            orphan_classes = None
            exclude_classes = tuple(
                sorted(
                    (REFERENCEABLE_CONSTRUCT_CLASSES - checked)
                    | set(self._extra_excluded_classes),
                ),
            )
        else:
            orphan_classes = tuple(sorted(checked))
            exclude_classes = ()

        return WorkspaceScopeOptions(
            virtual_root=self._virtual_root_input.text().strip(),
            filter_pattern=pattern,
            include_scripts=self._include_scripts_checkbox.isChecked(),
            include_archives=self._include_archives_checkbox.isChecked(),
            lua_dialect=lua_dialect,
            orphan_construct_classes=orphan_classes,
            exclude_construct_classes=exclude_classes,
        )

    def _build_ui(self) -> None:
        """Construct the scope form, construct class checklist, and buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self._virtual_root_input = QLineEdit(self)
        self._virtual_root_input.setPlaceholderText(
            "Optional #include root prefix (e.g. data\\ini)",
        )

        self._filter_pattern_input = QLineEdit(self)
        self._filter_pattern_input.setPlaceholderText("Glob pattern (default: *)")

        self._lua_dialect_combo = QComboBox(self)
        for version, display_name in AVAILABLE_LUA_DIALECTS:
            self._lua_dialect_combo.addItem(display_name, version)

        form.addRow("Virtual #include root:", self._virtual_root_input)
        form.addRow("File filter pattern:", self._filter_pattern_input)
        form.addRow("Lua dialect:", self._lua_dialect_combo)
        root_layout.addLayout(form)

        self._include_scripts_checkbox = QCheckBox(
            "Include embedded and standalone Lua scripts in analysis",
            self,
        )
        root_layout.addWidget(self._include_scripts_checkbox)

        self._include_archives_checkbox = QCheckBox(
            "Mount nested .big archives underneath loose disk files",
            self,
        )
        self._include_archives_checkbox.setVisible(self._show_include_archives)
        self._include_archives_checkbox.setEnabled(self._show_include_archives)
        root_layout.addWidget(self._include_archives_checkbox)

        classes_label = QLabel("Orphan Construct Classes:", self)
        root_layout.addWidget(classes_label)

        presets_row = QHBoxLayout()
        presets_row.setContentsMargins(0, 0, 0, 0)
        presets_row.setSpacing(4)

        default_btn = QPushButton("Default (Referenceable)", self)
        default_btn.clicked.connect(self.select_default_classes)
        all_btn = QPushButton("Select All", self)
        all_btn.clicked.connect(self.select_all_classes)
        exclude_entry_btn = QPushButton("Exclude Entrypoints", self)
        exclude_entry_btn.clicked.connect(self.exclude_entrypoint_classes)
        clear_btn = QPushButton("Clear All", self)
        clear_btn.clicked.connect(self.clear_all_classes)

        presets_row.addWidget(default_btn)
        presets_row.addWidget(all_btn)
        presets_row.addWidget(exclude_entry_btn)
        presets_row.addWidget(clear_btn)
        presets_row.addStretch(1)
        root_layout.addLayout(presets_row)

        self._classes_list = QListWidget(self)
        for cls_name in self._all_classes:
            suffix = " (entrypoint)" if cls_name in EXTERNAL_ENTRYPOINT_CLASSES else ""
            item = QListWidgetItem(f"{cls_name}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, cls_name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self._classes_list.addItem(item)
        root_layout.addWidget(self._classes_list, stretch=1)

        self._button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults,
            self,
        )
        self._button_box.accepted.connect(self.accept)
        self._button_box.rejected.connect(self.reject)
        self._button_box.clicked.connect(self._on_button_clicked)
        root_layout.addWidget(self._button_box)

    def _load_options(self, options: WorkspaceScopeOptions) -> None:
        """Populate form widgets from `options`."""
        self._virtual_root_input.setText(options.virtual_root)
        self._filter_pattern_input.setText(options.filter_pattern)
        self._include_scripts_checkbox.setChecked(options.include_scripts)
        self._include_archives_checkbox.setChecked(options.include_archives)

        dialect_idx = self._lua_dialect_combo.findData(options.lua_dialect)
        if dialect_idx < 0:
            dialect_idx = self._lua_dialect_combo.findData(DEFAULT_LUA_DIALECT)
        self._lua_dialect_combo.setCurrentIndex(dialect_idx if dialect_idx >= 0 else 0)

        self._set_checked_classes(_initial_checked_classes(options))

    def _set_checked_classes(
        self,
        selected: set[str] | frozenset[str] | tuple[str, ...],
    ) -> None:
        """Update check states across the construct class list widget."""
        target = set(selected)
        for row in range(self._classes_list.count()):
            item = self._classes_list.item(row)
            raw = item.data(Qt.ItemDataRole.UserRole)
            checked = isinstance(raw, str) and raw in target
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
            )

    @Slot(QAbstractButton)
    def _on_button_clicked(self, button: QAbstractButton) -> None:
        """Handle Restore Defaults without closing the dialog."""
        if (
            self._button_box.standardButton(button)
            == QDialogButtonBox.StandardButton.RestoreDefaults
        ):
            self.restore_defaults()


__all__ = ["WorkspaceAnalysisDialog"]
