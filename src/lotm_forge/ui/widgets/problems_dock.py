"""
@file src/lotm_forge/ui/widgets/problems_dock.py
@brief Collapsible Problems dock with chips and duplicate patch-chain inspector.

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
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTreeView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.workspace import (
    ConstructDeclarationInfo,
    DuplicateConstructInfo,
    ProblemCategory,
    WorkspaceAnalysisSnapshot,
)
from lotm_forge.ui.models.problems_model import (
    PROBLEM_CATEGORY_LABELS,
    ProblemColumn,
    ProblemsFilterProxyModel,
    ProblemsTreeModel,
    format_problem_category,
)

_ALL_CATEGORIES: tuple[ProblemCategory, ...] = tuple(PROBLEM_CATEGORY_LABELS.keys())
_ENTER_KEYS: frozenset[int] = frozenset({int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)})


class ProblemsDock(QDockWidget):
    """
    Collapsible bottom dock surfacing workspace diagnostics and patch chains.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent window.

    Attributes
    ----------
    workspace_changed : Signal(str)
        Emitted with the selected workspace ID when the user changes the combo box.
    pin_toggled : Signal(bool)
        Emitted when the **Pin** toggle button changes state.
    analyze_requested : Signal(str)
        Emitted with the current workspace ID when **Analyze** is clicked.
    reindex_requested : Signal(str)
        Emitted with the current workspace ID when **Re-index** is clicked.
    scope_options_requested : Signal(str)
        Emitted with the current workspace ID when **Scope / Options...** is clicked.
    problem_activated : Signal(str, object)
        Emitted with ``(workspace_id, WorkspaceProblem)`` on double-click or Enter.
    declaration_activated : Signal(str, object)
        Emitted with ``(workspace_id, ConstructDeclarationInfo)`` from the inspector.
    """

    workspace_changed = Signal(str)
    pin_toggled = Signal(bool)
    analyze_requested = Signal(str)
    reindex_requested = Signal(str)
    scope_options_requested = Signal(str)
    problem_activated = Signal(str, object)
    declaration_activated = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Problems", parent)
        self.setObjectName("problemsDock")
        self.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.TopDockWidgetArea,
        )

        self._active_workspace_id: str | None = None
        self._is_stale = False
        self._model = ProblemsTreeModel(parent=self)
        self._proxy = ProblemsFilterProxyModel(parent=self)
        self._proxy.setSourceModel(self._model)
        self._category_chips: dict[ProblemCategory, QPushButton] = {}
        self._updating_chips = False

        self._build_ui()
        self._refresh_chip_counts()

    @property
    def model(self) -> ProblemsTreeModel:
        """Underlying `ProblemsTreeModel` instance."""
        return self._model

    @property
    def proxy_model(self) -> ProblemsFilterProxyModel:
        """Recursive filter/sort proxy attached to the tree view."""
        return self._proxy

    @property
    def tree_view(self) -> QTreeView:
        """Diagnostics hierarchy `QTreeView` widget."""
        return self._tree_view

    @property
    def workspace_combo(self) -> QComboBox:
        """Workspace selector `QComboBox` in the dock header."""
        return self._workspace_combo

    @property
    def pin_button(self) -> QPushButton:
        """Checkable button pinning the dock to the selected workspace."""
        return self._pin_button

    @property
    def search_input(self) -> QLineEdit:
        """Live diagnostic search `QLineEdit` widget."""
        return self._search_input

    @property
    def group_checkbox(self) -> QCheckBox:
        """Toggle switching between category-grouped and flat list layouts."""
        return self._group_checkbox

    @property
    def all_chip_button(self) -> QPushButton:
        """Summary chip clearing category filters to show all diagnostics."""
        return self._all_chip

    @property
    def stale_banner(self) -> QFrame:
        """Banner widget shown when the indexed workspace may be stale."""
        return self._stale_banner

    @property
    def duplicate_chain_pane(self) -> QFrame:
        """Split inspector pane shown for `DUPLICATE_CONSTRUCT` selections."""
        return self._duplicate_pane

    @property
    def declarations_list(self) -> QListWidget:
        """List of duplicate construct declarations in the inspector pane."""
        return self._declarations_list

    @property
    def patch_summary_tree(self) -> QTreeWidget:
        """Tree summarizing overridden, added, effective properties, and blocks."""
        return self._patch_tree

    @property
    def is_pinned(self) -> bool:
        """Whether the dock is pinned to its currently selected workspace."""
        return self._pin_button.isChecked()

    @property
    def is_stale(self) -> bool:
        """Whether the stale-index banner is currently active."""
        return self._is_stale

    def category_chip(self, category: ProblemCategory) -> QPushButton:
        """
        Return the filter chip button corresponding to `category`.

        Parameters
        ----------
        category : ProblemCategory
            Diagnostic category.

        Returns
        -------
        QPushButton
            Checkable category chip button.
        """
        return self._category_chips[category]

    def set_pinned(self, pinned: bool) -> None:
        """
        Programmatically set the **Pin** toggle state.

        Parameters
        ----------
        pinned : bool
            Whether to pin the dock to the currently selected workspace.
        """
        self._pin_button.setChecked(pinned)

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
        target_id = active_workspace_id
        if target_id is None:
            target_id = self.current_workspace_id()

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

        self._update_header_buttons()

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
        self._update_header_buttons()

    def set_snapshot(
        self,
        snapshot: WorkspaceAnalysisSnapshot | None,
        *,
        workspace_id: str | None = None,
    ) -> None:
        """
        Display diagnostics from `snapshot` and refresh category count chips.

        Parameters
        ----------
        snapshot : WorkspaceAnalysisSnapshot | None
            Completed analysis snapshot, or ``None`` to clear the view.
        workspace_id : str | None, default=None
            Optional workspace ID associated with `snapshot`.
        """
        if workspace_id is not None:
            self._active_workspace_id = workspace_id
            idx = self._workspace_combo.findData(workspace_id)
            self._workspace_combo.blockSignals(True)
            try:
                self._workspace_combo.setCurrentIndex(idx)
            finally:
                self._workspace_combo.blockSignals(False)
        self._model.set_snapshot(snapshot)
        self._refresh_chip_counts()
        self._hide_duplicate_inspector()
        if self._model.grouped and self._model.problem_count <= 250:
            self._tree_view.expandAll()
        self._update_header_buttons()

    def clear_problems(self) -> None:
        """Clear all displayed diagnostics, reset chips, and hide the inspector."""
        self._model.clear()
        self._refresh_chip_counts()
        self._hide_duplicate_inspector()
        self.set_stale(False)

    def set_stale(self, is_stale: bool, reason: str = "") -> None:
        """
        Show or hide the `#staleIndexBanner` warning strip.

        Parameters
        ----------
        is_stale : bool
            Whether the current workspace index may be out of date.
        reason : str, default=""
            Optional user-facing explanation appended to the banner text.
        """
        self._is_stale = is_stale
        if is_stale:
            message = reason or "Workspace files changed since the last index."
            self._stale_label.setText(message)
        self._stale_banner.setVisible(is_stale)

    def set_theme(self, theme: str) -> None:
        """
        Update theme-sensitive severity foreground colours in the tree model.

        Parameters
        ----------
        theme : str
            Active theme identifier (``"dark"`` or ``"light"``).
        """
        self._model.set_theme(theme)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Handle Enter/Return activation on the diagnostics tree and inspector list."""
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in _ENTER_KEYS
        ):
            if watched is self._tree_view:
                current = self._tree_view.currentIndex()
                if current.isValid():
                    self._activate_tree_index(current)
                    return True
            elif watched is self._declarations_list:
                item = self._declarations_list.currentItem()
                if item is not None:
                    self._activate_declaration_item(item)
                    return True
        return super().eventFilter(watched, event)

    def _build_ui(self) -> None:
        """Construct the dock header, filter chips, stale banner, and splitter."""
        container = QWidget(self)
        root_layout = QVBoxLayout(container)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        # Header controls row.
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

        self._analyze_button = QPushButton("Analyze", container)
        self._analyze_button.setToolTip("Run workspace diagnostics (Ctrl+Shift+A)")
        self._analyze_button.clicked.connect(self._on_analyze_clicked)

        self._reindex_button = QPushButton("Re-index", container)
        self._reindex_button.setToolTip("Rebuild the workspace index from scratch")
        self._reindex_button.clicked.connect(self._on_reindex_clicked)

        self._scope_button = QPushButton("Scope / Options...", container)
        self._scope_button.setToolTip("Configure indexing scope and orphan checks")
        self._scope_button.clicked.connect(self._on_scope_clicked)

        self._group_checkbox = QCheckBox("Group by Category", container)
        self._group_checkbox.setChecked(True)
        self._group_checkbox.toggled.connect(self._on_group_toggled)

        self._search_input = QLineEdit(container)
        self._search_input.setPlaceholderText("Filter diagnostics...")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_search_changed)

        header_row.addWidget(ws_label)
        header_row.addWidget(self._workspace_combo)
        header_row.addWidget(self._pin_button)
        header_row.addWidget(self._analyze_button)
        header_row.addWidget(self._reindex_button)
        header_row.addWidget(self._scope_button)
        header_row.addWidget(self._group_checkbox)
        header_row.addWidget(self._search_input, stretch=1)
        root_layout.addLayout(header_row)

        # Scrollable category count chip strip covering all 13 categories.
        chips_scroll = QScrollArea(container)
        chips_scroll.setWidgetResizable(True)
        chips_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chips_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chips_scroll.setMaximumHeight(36)

        chips_host = QWidget(chips_scroll)
        chips_layout = QHBoxLayout(chips_host)
        chips_layout.setContentsMargins(0, 0, 0, 0)
        chips_layout.setSpacing(4)

        self._all_chip = QPushButton("All (0)", chips_host)
        self._all_chip.setObjectName("problemChipButton")
        self._all_chip.setCheckable(True)
        self._all_chip.setChecked(True)
        self._all_chip.clicked.connect(self._on_all_chip_clicked)
        chips_layout.addWidget(self._all_chip)

        for category in _ALL_CATEGORIES:
            chip = QPushButton(f"{format_problem_category(category)} (0)", chips_host)
            chip.setObjectName("problemChipButton")
            chip.setCheckable(True)
            chip.setChecked(False)
            chip.toggled.connect(self._on_category_chip_toggled)
            self._category_chips[category] = chip
            chips_layout.addWidget(chip)

        chips_layout.addStretch(1)
        chips_scroll.setWidget(chips_host)
        root_layout.addWidget(chips_scroll)

        # Stale index warning banner (hidden by default).
        self._stale_banner = QFrame(container)
        self._stale_banner.setObjectName("staleIndexBanner")
        stale_layout = QHBoxLayout(self._stale_banner)
        stale_layout.setContentsMargins(8, 4, 8, 4)
        stale_layout.setSpacing(8)
        self._stale_label = QLabel(self._stale_banner)
        self._stale_reindex_button = QPushButton("Re-index Now", self._stale_banner)
        self._stale_reindex_button.clicked.connect(self._on_reindex_clicked)
        stale_layout.addWidget(self._stale_label, stretch=1)
        stale_layout.addWidget(self._stale_reindex_button)
        self._stale_banner.setVisible(False)
        root_layout.addWidget(self._stale_banner)

        # Main split view: problems tree + duplicate patch-chain inspector.
        splitter = QSplitter(Qt.Orientation.Horizontal, container)
        splitter.setChildrenCollapsible(False)

        self._tree_view = QTreeView(splitter)
        self._tree_view.setModel(self._proxy)
        self._tree_view.setUniformRowHeights(True)
        self._tree_view.setAlternatingRowColors(True)
        self._tree_view.setSortingEnabled(True)
        self._tree_view.sortByColumn(
            ProblemColumn.SEVERITY,
            Qt.SortOrder.AscendingOrder,
        )
        self._tree_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._tree_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._tree_view.doubleClicked.connect(self._on_tree_double_clicked)
        self._tree_view.selectionModel().currentChanged.connect(
            self._on_tree_current_changed,
        )
        self._tree_view.installEventFilter(self)

        header = self._tree_view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(
            ProblemColumn.SEVERITY,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ProblemColumn.CATEGORY,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ProblemColumn.MESSAGE,
            QHeaderView.ResizeMode.Stretch,
        )
        header.setSectionResizeMode(
            ProblemColumn.FILE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ProblemColumn.LINE,
            QHeaderView.ResizeMode.Interactive,
        )
        self._tree_view.setColumnWidth(ProblemColumn.SEVERITY, 80)
        self._tree_view.setColumnWidth(ProblemColumn.CATEGORY, 170)
        self._tree_view.setColumnWidth(ProblemColumn.FILE, 220)
        self._tree_view.setColumnWidth(ProblemColumn.LINE, 60)

        self._duplicate_pane = QFrame(splitter)
        self._duplicate_pane.setObjectName("duplicateChainPane")
        inspector_layout = QVBoxLayout(self._duplicate_pane)
        inspector_layout.setContentsMargins(6, 6, 6, 6)
        inspector_layout.setSpacing(6)

        self._inspector_header = QLabel("Duplicate Patch Chain", self._duplicate_pane)
        inspector_layout.addWidget(self._inspector_header)

        decls_label = QLabel(
            "Declarations (double-click to jump):", self._duplicate_pane
        )
        inspector_layout.addWidget(decls_label)
        self._declarations_list = QListWidget(self._duplicate_pane)
        self._declarations_list.itemDoubleClicked.connect(
            self._on_declaration_double_clicked,
        )
        self._declarations_list.installEventFilter(self)
        inspector_layout.addWidget(self._declarations_list, stretch=1)

        patch_label = QLabel("Patch Summary:", self._duplicate_pane)
        inspector_layout.addWidget(patch_label)
        self._patch_tree = QTreeWidget(self._duplicate_pane)
        self._patch_tree.setHeaderLabels(["Key / Block", "Value / Change", "File"])
        self._patch_tree.setAlternatingRowColors(True)
        self._patch_tree.header().setSectionResizeMode(
            0,
            QHeaderView.ResizeMode.ResizeToContents,
        )
        self._patch_tree.header().setSectionResizeMode(
            1,
            QHeaderView.ResizeMode.Stretch,
        )
        self._patch_tree.header().setSectionResizeMode(
            2,
            QHeaderView.ResizeMode.Interactive,
        )
        inspector_layout.addWidget(self._patch_tree, stretch=2)
        self._duplicate_pane.setVisible(False)

        splitter.addWidget(self._tree_view)
        splitter.addWidget(self._duplicate_pane)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        root_layout.addWidget(splitter, stretch=1)
        self.setWidget(container)
        self._update_header_buttons()

    def _refresh_chip_counts(self) -> None:
        """Synchronize chip counts and visibility with the underlying model."""
        total = self._model.problem_count
        self._all_chip.setText(f"All ({total})")
        for category, chip in self._category_chips.items():
            count = self._model.category_count(category)
            chip.setText(f"{format_problem_category(category)} ({count})")
            chip.setVisible(count > 0 or chip.isChecked())

    def _update_header_buttons(self) -> None:
        """Enable workspace actions only when a workspace ID is selected."""
        has_ws = bool(self.current_workspace_id())
        self._analyze_button.setEnabled(has_ws)
        self._reindex_button.setEnabled(has_ws)
        self._scope_button.setEnabled(has_ws)
        self._stale_reindex_button.setEnabled(has_ws)

    def _hide_duplicate_inspector(self) -> None:
        """Clear and hide the duplicate construct patch-chain inspector pane."""
        self._declarations_list.clear()
        self._patch_tree.clear()
        self._duplicate_pane.setVisible(False)

    def _populate_duplicate_inspector(self, info: DuplicateConstructInfo) -> None:
        """Fill the split inspector pane with patch-chain details from `info`."""
        scope = "cross-file" if info.cross_file else "same-file"
        self._inspector_header.setText(
            f"{info.namespace} '{info.name}' — "
            f"{len(info.declarations)} declarations ({scope})",
        )
        self._declarations_list.clear()
        for idx, decl in enumerate(info.declarations, start=1):
            label = f"#{idx}  {decl.file_path}:{decl.line}  [{decl.delimiter}]"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, decl)
            self._declarations_list.addItem(item)

        self._patch_tree.clear()
        if info.overridden_properties:
            section = QTreeWidgetItem(
                [f"Overridden Properties ({len(info.overridden_properties)})", "", ""],
            )
            for override in info.overridden_properties:
                QTreeWidgetItem(
                    section,
                    [
                        override.key,
                        f"{override.previous_value} -> {override.new_value}",
                        f"{override.previous_file} -> {override.new_file}",
                    ],
                )
            self._patch_tree.addTopLevelItem(section)
            section.setExpanded(True)

        if info.added_properties:
            section = QTreeWidgetItem(
                [f"Added Properties ({len(info.added_properties)})", "", ""],
            )
            for added in info.added_properties:
                QTreeWidgetItem(section, [added.key, added.value, added.file_path])
            self._patch_tree.addTopLevelItem(section)
            section.setExpanded(True)

        if info.effective_properties:
            section = QTreeWidgetItem(
                [f"Effective Properties ({len(info.effective_properties)})", "", ""],
            )
            for key, value in info.effective_properties:
                QTreeWidgetItem(section, [key, value, ""])
            self._patch_tree.addTopLevelItem(section)

        if info.patched_child_blocks:
            section = QTreeWidgetItem(
                [f"Patched Child Blocks ({len(info.patched_child_blocks)})", "", ""],
            )
            for block in info.patched_child_blocks:
                QTreeWidgetItem(section, [block.label, "", block.file_path])
            self._patch_tree.addTopLevelItem(section)
            section.setExpanded(True)

        self._duplicate_pane.setVisible(True)

    def _activate_tree_index(self, proxy_index: QModelIndex) -> None:
        """Emit `problem_activated` for leaf rows or toggle group expansion."""
        problem = self._proxy.problem_from_proxy_index(proxy_index)
        if problem is None:
            if self._tree_view.isExpanded(proxy_index):
                self._tree_view.collapse(proxy_index)
            else:
                self._tree_view.expand(proxy_index)
            return
        ws_id = self.current_workspace_id() or ""
        self.problem_activated.emit(ws_id, problem)

    def _activate_declaration_item(self, item: QListWidgetItem) -> None:
        """Emit `declaration_activated` for the selected patch-chain declaration."""
        raw = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(raw, ConstructDeclarationInfo):
            ws_id = self.current_workspace_id() or ""
            self.declaration_activated.emit(ws_id, raw)

    @Slot(int)
    def _on_workspace_index_changed(self, _index: int) -> None:
        """Emit `workspace_changed` when the user picks a different workspace."""
        ws_id = self.current_workspace_id()
        self._active_workspace_id = ws_id
        self._update_header_buttons()
        if ws_id is not None:
            self.workspace_changed.emit(ws_id)

    @Slot()
    def _on_analyze_clicked(self) -> None:
        """Emit `analyze_requested` for the active workspace."""
        ws_id = self.current_workspace_id()
        if ws_id is not None:
            self.analyze_requested.emit(ws_id)

    @Slot()
    def _on_reindex_clicked(self) -> None:
        """Emit `reindex_requested` for the active workspace."""
        ws_id = self.current_workspace_id()
        if ws_id is not None:
            self.reindex_requested.emit(ws_id)

    @Slot()
    def _on_scope_clicked(self) -> None:
        """Emit `scope_options_requested` for the active workspace."""
        ws_id = self.current_workspace_id()
        if ws_id is not None:
            self.scope_options_requested.emit(ws_id)

    @Slot(bool)
    def _on_group_toggled(self, grouped: bool) -> None:
        """Switch between grouped category headers and a flat list."""
        self._model.set_grouped(grouped)
        if grouped and self._model.problem_count <= 250:
            self._tree_view.expandAll()

    @Slot(str)
    def _on_search_changed(self, text: str) -> None:
        """Apply live search filtering and expand matching groups."""
        self._proxy.set_search_query(text)
        if self._model.grouped and self._proxy.search_query:
            self._tree_view.expandAll()

    @Slot()
    def _on_all_chip_clicked(self) -> None:
        """Reset category filters to display all diagnostic categories."""
        self._updating_chips = True
        try:
            self._all_chip.setChecked(True)
            for chip in self._category_chips.values():
                chip.setChecked(False)
        finally:
            self._updating_chips = False
        self._proxy.set_enabled_categories(None)
        self._refresh_chip_counts()

    @Slot(bool)
    def _on_category_chip_toggled(self, _checked: bool) -> None:
        """Filter the problems tree to all checked category chips."""
        if self._updating_chips:
            return
        selected = [
            cat for cat, chip in self._category_chips.items() if chip.isChecked()
        ]
        self._updating_chips = True
        try:
            self._all_chip.setChecked(not selected)
        finally:
            self._updating_chips = False
        self._proxy.set_enabled_categories(selected if selected else None)
        self._refresh_chip_counts()

    @Slot(QModelIndex)
    def _on_tree_double_clicked(self, index: QModelIndex) -> None:
        """Handle double-click activation on a tree row."""
        self._activate_tree_index(index)

    @Slot(QModelIndex, QModelIndex)
    def _on_tree_current_changed(
        self,
        current: QModelIndex,
        _previous: QModelIndex,
    ) -> None:
        """Show the duplicate patch-chain inspector for `DUPLICATE_CONSTRUCT` rows."""
        problem = self._proxy.problem_from_proxy_index(current)
        if problem is not None and isinstance(
            problem.detail_payload,
            DuplicateConstructInfo,
        ):
            self._populate_duplicate_inspector(problem.detail_payload)
        else:
            self._hide_duplicate_inspector()

    @Slot(QListWidgetItem)
    def _on_declaration_double_clicked(self, item: QListWidgetItem) -> None:
        """Jump to the double-clicked declaration in the inspector pane."""
        self._activate_declaration_item(item)


__all__ = ["ProblemsDock"]
