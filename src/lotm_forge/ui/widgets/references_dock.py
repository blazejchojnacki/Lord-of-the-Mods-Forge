"""
@file src/lotm_forge/ui/widgets/references_dock.py
@brief Collapsible References dock displaying workspace symbol trace results.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QEvent, QModelIndex, QObject, Qt, Signal, Slot
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.workspace import TraceReport
from lotm_forge.ui.models.references_model import (
    ReferenceColumn,
    ReferencesFilterProxyModel,
    ReferencesTableModel,
)

_ENTER_KEYS: frozenset[int] = frozenset({int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)})


class ReferencesDock(QDockWidget):
    """
    Collapsible bottom dock presenting definitions and usages from symbol traces.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent window.

    Attributes
    ----------
    workspace_changed : Signal(str)
        Emitted with the selected workspace ID when changed by the user.
    pin_toggled : Signal(bool)
        Emitted when the **Pin** toggle changes state.
    transitive_toggled : Signal(bool)
        Emitted when the **Transitive `#include`s** checkbox changes state.
    reference_activated : Signal(str, object)
        Emitted with ``(workspace_id, ReferenceHit)`` on double-click or Enter.
    """

    workspace_changed = Signal(str)
    pin_toggled = Signal(bool)
    transitive_toggled = Signal(bool)
    reference_activated = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("References", parent)
        self.setObjectName("referencesDock")
        self.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.TopDockWidgetArea,
        )

        self._active_workspace_id: str | None = None
        self._model = ReferencesTableModel(parent=self)
        self._proxy = ReferencesFilterProxyModel(parent=self)
        self._proxy.setSourceModel(self._model)

        self._build_ui()

    @property
    def model(self) -> ReferencesTableModel:
        """Underlying `ReferencesTableModel` instance."""
        return self._model

    @property
    def proxy_model(self) -> ReferencesFilterProxyModel:
        """Filter and sort proxy attached to the table view."""
        return self._proxy

    @property
    def table_view(self) -> QTableView:
        """Trace hits `QTableView` widget."""
        return self._table_view

    @property
    def workspace_combo(self) -> QComboBox:
        """Workspace selector `QComboBox` in the dock header."""
        return self._workspace_combo

    @property
    def pin_button(self) -> QPushButton:
        """Checkable button pinning the dock to the selected workspace."""
        return self._pin_button

    @property
    def definitions_toggle(self) -> QPushButton:
        """Checkable toggle controlling visibility of definition rows."""
        return self._definitions_button

    @property
    def references_toggle(self) -> QPushButton:
        """Checkable toggle controlling visibility of reference rows."""
        return self._references_button

    @property
    def transitive_checkbox(self) -> QCheckBox:
        """Checkbox controlling transitive `#include` reference traversal."""
        return self._transitive_checkbox

    @property
    def search_input(self) -> QLineEdit:
        """Live search filter `QLineEdit` widget."""
        return self._search_input

    @property
    def summary_label(self) -> QLabel:
        """Summary label describing the active trace query and hit count."""
        return self._summary_label

    @property
    def is_pinned(self) -> bool:
        """Whether the dock is pinned to its selected workspace."""
        return self._pin_button.isChecked()

    @property
    def is_transitive_enabled(self) -> bool:
        """Whether transitive `#include` traversal is enabled."""
        return self._transitive_checkbox.isChecked()

    def set_pinned(self, pinned: bool) -> None:
        """
        Programmatically set the **Pin** toggle state.

        Parameters
        ----------
        pinned : bool
            Whether to pin the dock to the selected workspace.
        """
        self._pin_button.setChecked(pinned)

    def set_transitive_enabled(self, enabled: bool) -> None:
        """
        Programmatically toggle the **Transitive `#include`s** checkbox.

        Parameters
        ----------
        enabled : bool
            Whether indirect `#include` callers are requested.
        """
        self._transitive_checkbox.setChecked(enabled)

    def current_workspace_id(self) -> str | None:
        """Return the currently selected workspace ID, or ``None`` if empty."""
        data = self._workspace_combo.currentData()
        if isinstance(data, str) and data:
            return data
        return self._active_workspace_id

    def set_workspaces(
        self,
        workspaces: Sequence[tuple[str, str]],
        active_workspace_id: str | None = None,
    ) -> None:
        """
        Populate the workspace selector dropdown without emitting feedback signals.

        Parameters
        ----------
        workspaces : Sequence[tuple[str, str]]
            Ordered ``(workspace_id, label)`` pairs for open workspaces.
        active_workspace_id : str | None, default=None
            Optional workspace ID to select after repopulating.
        """
        target_id = (
            active_workspace_id
            if active_workspace_id is not None
            else self.current_workspace_id()
        )
        self._workspace_combo.blockSignals(True)
        try:
            self._workspace_combo.clear()
            for ws_id, label in workspaces:
                self._workspace_combo.addItem(label, ws_id)
            selected_idx = (
                self._workspace_combo.findData(target_id)
                if target_id is not None
                else -1
            )
            if selected_idx >= 0:
                self._workspace_combo.setCurrentIndex(selected_idx)
                self._active_workspace_id = str(
                    self._workspace_combo.itemData(selected_idx),
                )
            elif self._workspace_combo.count() > 0:
                self._workspace_combo.setCurrentIndex(0)
                self._active_workspace_id = str(self._workspace_combo.itemData(0))
            else:
                self._active_workspace_id = None
        finally:
            self._workspace_combo.blockSignals(False)

    def set_current_workspace(self, workspace_id: str) -> None:
        """
        Select `workspace_id` in the dropdown with signals blocked.

        Parameters
        ----------
        workspace_id : str
            Workspace identifier to highlight.
        """
        idx = self._workspace_combo.findData(workspace_id)
        if idx < 0:
            return
        self._workspace_combo.blockSignals(True)
        try:
            self._workspace_combo.setCurrentIndex(idx)
            self._active_workspace_id = workspace_id
        finally:
            self._workspace_combo.blockSignals(False)

    def set_report(
        self,
        report: TraceReport | None,
        *,
        workspace_id: str | None = None,
    ) -> None:
        """
        Display hits from `report`, or clear the dock when ``None``.

        Parameters
        ----------
        report : TraceReport | None
            Symbol trace report to show.
        workspace_id : str | None, default=None
            Optional workspace ID owning `report`.
        """
        if workspace_id is not None:
            self._active_workspace_id = workspace_id
            idx = self._workspace_combo.findData(workspace_id)
            self._workspace_combo.blockSignals(True)
            try:
                self._workspace_combo.setCurrentIndex(idx)
            finally:
                self._workspace_combo.blockSignals(False)
        self._model.set_report(report)
        self._update_summary()

    def clear_report(self) -> None:
        """Clear all trace rows and reset the header summary."""
        self._model.clear()
        self._update_summary()

    def set_theme(self, theme: str) -> None:
        """
        Update role foreground colours in the backing table model.

        Parameters
        ----------
        theme : str
            Active theme identifier (``"dark"`` or ``"light"``).
        """
        self._model.set_theme(theme)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Emit `reference_activated` when Enter/Return is pressed in the table."""
        if (
            watched is self._table_view
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in _ENTER_KEYS
        ):
            current = self._table_view.currentIndex()
            if current.isValid():
                self._activate_index(current)
                return True
        return super().eventFilter(watched, event)

    def _build_ui(self) -> None:
        """Assemble the dock toolbar and sortable references table."""
        container = QWidget(self)
        root_layout = QVBoxLayout(container)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)

        ws_label = QLabel("Workspace:", container)
        self._workspace_combo = QComboBox(container)
        self._workspace_combo.setMinimumWidth(180)
        self._workspace_combo.currentIndexChanged.connect(
            self._on_workspace_index_changed,
        )

        self._pin_button = QPushButton("Pin", container)
        self._pin_button.setCheckable(True)
        self._pin_button.setToolTip(
            "Keep this dock pinned to the selected workspace while switching tabs",
        )
        self._pin_button.toggled.connect(self.pin_toggled.emit)

        self._definitions_button = QPushButton("Definitions", container)
        self._definitions_button.setCheckable(True)
        self._definitions_button.setChecked(True)
        self._definitions_button.toggled.connect(self._proxy.set_show_definitions)

        self._references_button = QPushButton("References", container)
        self._references_button.setCheckable(True)
        self._references_button.setChecked(True)
        self._references_button.toggled.connect(self._proxy.set_show_references)

        self._transitive_checkbox = QCheckBox("Transitive #includes", container)
        self._transitive_checkbox.setChecked(True)
        self._transitive_checkbox.toggled.connect(self.transitive_toggled.emit)

        self._search_input = QLineEdit(container)
        self._search_input.setPlaceholderText("Filter references...")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._proxy.set_search_query)

        header_row.addWidget(ws_label)
        header_row.addWidget(self._workspace_combo)
        header_row.addWidget(self._pin_button)
        header_row.addWidget(self._definitions_button)
        header_row.addWidget(self._references_button)
        header_row.addWidget(self._transitive_checkbox)
        header_row.addWidget(self._search_input, stretch=1)
        root_layout.addLayout(header_row)

        self._summary_label = QLabel("No active reference search.", container)
        root_layout.addWidget(self._summary_label)

        self._table_view = QTableView(container)
        self._table_view.setModel(self._proxy)
        self._table_view.setAlternatingRowColors(True)
        self._table_view.setSortingEnabled(True)
        self._table_view.sortByColumn(
            ReferenceColumn.ROLE,
            Qt.SortOrder.AscendingOrder,
        )
        self._table_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._table_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._table_view.verticalHeader().setVisible(False)
        self._table_view.doubleClicked.connect(self._on_table_double_clicked)
        self._table_view.installEventFilter(self)

        header = self._table_view.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(
            ReferenceColumn.ROLE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ReferenceColumn.FILE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ReferenceColumn.LINE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ReferenceColumn.CONTEXT,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ReferenceColumn.ENCLOSING_CONSTRUCT,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ReferenceColumn.BLOCK_PATH,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ReferenceColumn.SNIPPET,
            QHeaderView.ResizeMode.Stretch,
        )
        self._table_view.setColumnWidth(ReferenceColumn.ROLE, 85)
        self._table_view.setColumnWidth(ReferenceColumn.FILE, 210)
        self._table_view.setColumnWidth(ReferenceColumn.LINE, 60)
        self._table_view.setColumnWidth(ReferenceColumn.CONTEXT, 110)
        self._table_view.setColumnWidth(ReferenceColumn.ENCLOSING_CONSTRUCT, 140)
        self._table_view.setColumnWidth(ReferenceColumn.BLOCK_PATH, 140)

        root_layout.addWidget(self._table_view, stretch=1)
        self.setWidget(container)

    def _update_summary(self) -> None:
        """Refresh the summary banner for the active `TraceReport`."""
        report = self._model.report
        if report is None:
            self._summary_label.setText("No active reference search.")
            return
        count = len(report.hits)
        hit_word = "hit" if count == 1 else "hits"
        self._summary_label.setText(
            f"{report.query_kind.title()}: '{report.query_label}' — {count} {hit_word}",
        )

    def _activate_index(self, proxy_index: QModelIndex) -> None:
        """Emit `reference_activated` for the row identified by `proxy_index`."""
        hit = self._proxy.hit_from_proxy_index(proxy_index)
        if hit is not None:
            ws_id = self.current_workspace_id() or ""
            self.reference_activated.emit(ws_id, hit)

    @Slot(int)
    def _on_workspace_index_changed(self, _index: int) -> None:
        """Emit `workspace_changed` when the user chooses a different workspace."""
        ws_id = self.current_workspace_id()
        self._active_workspace_id = ws_id
        if ws_id is not None:
            self.workspace_changed.emit(ws_id)

    @Slot(QModelIndex)
    def _on_table_double_clicked(self, index: QModelIndex) -> None:
        """Navigate to the double-clicked trace hit."""
        self._activate_index(index)


__all__ = ["ReferencesDock"]
