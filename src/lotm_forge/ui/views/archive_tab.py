"""
@file src/lotm_forge/ui/views/archive_tab.py
@brief Split archive explorer and zero-disk preview tab for a single workspace.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QPoint, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QUndoStack
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.paths import normalize_virtual_path
from lotm_forge.core.session import ArchiveEntryInfo, ArchiveSessionProtocol
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.ui.models.archive_tree_model import (
    ArchiveColumn,
    ArchiveFilterProxyModel,
    ArchiveTreeModel,
    format_byte_size,
)
from lotm_forge.workers.archive_jobs import (
    ExtractableArchiveSession,
    ReadPreviewJob,
    ReadPreviewResult,
)
from lotm_forge.workers.job_manager import JobHandle, JobManager

from .preview_registry import (
    BasePreviewWidget,
    PreviewRegistration,
    PreviewRegistry,
)
from .previews import create_default_preview_registry

_MAX_AUTO_EXPAND_ROWS = 500
_EDITABLE_CONFIG_EXTENSIONS: frozenset[str] = frozenset({".ini", ".inc", ".str"})


class ArchiveTab(QWidget):
    """
    Workspace tab displaying a virtual BIG archive tree and asynchronous preview.

    Parameters
    ----------
    session : ExtractableArchiveSession
        Open archive session backing this workspace tab.
    tree_root : TreeNode
        Pre-built virtual directory/file tree for `session`.
    job_manager : JobManager
        Shared application worker manager used to schedule preview reads.
    preview_registry : PreviewRegistry | None, default=None
        Extension-based preview viewer registry; defaults to the built-in
        text and hex registry when ``None``.
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    selection_changed : Signal(object)
        Emitted with the currently selected `TreeNode` (or ``None``).
    extract_requested : Signal(object)
        Emitted with a `TreeNode` when the user triggers Extract Selected.
    extract_all_requested : Signal()
        Emitted when the user triggers Extract All from the context menu.
    open_in_editor_requested : Signal(object)
        Emitted with an `ArchiveEntryInfo` when the user clicks 'Open in Editor...'
        inside a structured preview viewer or tree context menu.
    export_staged_requested : Signal()
        Emitted when the user clicks 'Export Patch (.big)...' in the staged bar.
    discard_staged_requested : Signal()
        Emitted when the user clicks 'Discard Staged' in the staged bar.
    analyze_workspace_requested : Signal()
        Emitted when the user triggers workspace analysis from this tab.
    status_message : Signal(str)
        Emitted with short informational status messages for the status bar.
    """

    selection_changed = Signal(object)
    extract_requested = Signal(object)
    extract_all_requested = Signal()
    open_in_editor_requested = Signal(object)
    export_staged_requested = Signal()
    discard_staged_requested = Signal()
    analyze_workspace_requested = Signal()
    status_message = Signal(str)

    def __init__(
        self,
        session: ExtractableArchiveSession,
        tree_root: TreeNode,
        job_manager: JobManager,
        *,
        preview_registry: PreviewRegistry | None = None,
        show_overlay_columns: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._job_manager = job_manager
        self._show_overlay_columns = show_overlay_columns
        self._preview_registry = (
            preview_registry
            if preview_registry is not None
            else create_default_preview_registry()
        )
        self._current_node: TreeNode | None = None
        self._active_preview_handle: JobHandle | None = None
        self._active_preview_job_id: str | None = None
        self._active_preview_registration: PreviewRegistration | None = None
        self._viewers: dict[str, BasePreviewWidget] = {}
        self._theme: str = "dark"

        self._tree_model = ArchiveTreeModel(
            tree_root,
            parent=self,
            show_overlay_columns=show_overlay_columns,
        )
        self._proxy_model = ArchiveFilterProxyModel(parent=self)
        self._proxy_model.setSourceModel(self._tree_model)

        self._build_ui()
        self._show_opened_placeholder(session, tree_root)

    @property
    def tab_title(self) -> str:
        """Tab bar caption representing this workspace."""
        return self._session.source_label

    @property
    def tab_tooltip(self) -> str:
        """Hover tooltip shown on this workspace's tab bar item."""
        return str(self._session.source_path)

    def owned_sessions(self) -> tuple[ArchiveSessionProtocol, ...]:
        """Return all archive sessions owned by this tab for safe close cleanup."""
        return (self._session,)

    def cancel_pending_work(self) -> None:
        """Cancel any in-flight background reads initiated by this tab."""
        self.cancel_pending_preview()

    def replace_session_and_tree(
        self,
        session: ExtractableArchiveSession,
        tree_root: TreeNode,
    ) -> None:
        """
        Swap the backing session and rebuild the view in-place (e.g., overlay reload).

        Parameters
        ----------
        session : ExtractableArchiveSession
            Newly opened session replacing the current handle.
        tree_root : TreeNode
            Pre-built tree matching `session`.
        """
        self.cancel_pending_preview()
        self._session = session
        self._current_node = None
        self._tree_model.set_root(tree_root)
        self.selection_changed.emit(None)
        self._show_opened_placeholder(session, tree_root)

    @property
    def session(self) -> ExtractableArchiveSession:
        """Archive session bound to this tab."""
        return self._session

    @property
    def tree_model(self) -> ArchiveTreeModel:
        """Underlying `ArchiveTreeModel` instance."""
        return self._tree_model

    @property
    def proxy_model(self) -> ArchiveFilterProxyModel:
        """Filter and sort proxy model attached to the tree view."""
        return self._proxy_model

    @property
    def tree_view(self) -> QTreeView:
        """Archive hierarchy `QTreeView` widget."""
        return self._tree_view

    @property
    def search_input(self) -> QLineEdit:
        """Live search filter `QLineEdit` widget."""
        return self._search_input

    @property
    def selected_node(self) -> TreeNode | None:
        """Currently selected `TreeNode` in the tree view, or ``None``."""
        return self._current_node

    @property
    def active_preview_widget(self) -> QWidget | None:
        """Currently visible widget inside the right-hand preview stack."""
        return self._preview_stack.currentWidget()

    @property
    def placeholder_text(self) -> str:
        """Text currently set on the preview placeholder/status message label."""
        return self._message_label.text()

    @property
    def is_dirty(self) -> bool:
        """Archive browser tabs never hold direct unsaved editor buffers."""
        return False

    def undo_stack(self) -> QUndoStack | None:
        """Archive browser tabs have no undo stack."""
        return None

    def cancel_pending_preview(self) -> None:
        """Cancel any in-flight preview read job owned by this tab."""
        if self._active_preview_handle is not None:
            self._active_preview_handle.cancel()
        self._active_preview_handle = None
        self._active_preview_job_id = None
        self._active_preview_registration = None

    def set_search_query(self, query: str) -> None:
        """
        Programmatically update the search box and filter the archive tree.

        Parameters
        ----------
        query : str
            Substring or glob search filter.
        """
        self._search_input.setText(query)

    def build_context_menu(self, node: TreeNode | None) -> QMenu:
        """
        Build the tree context menu for `node`.

        Parameters
        ----------
        node : TreeNode | None
            Node under the cursor, or ``None`` when right-clicking empty space.

        Returns
        -------
        QMenu
            Populated context menu ready to execute or inspect in tests.
        """
        menu = QMenu(self)
        if node is not None:
            if (
                not node.is_dir
                and node.entry is not None
                and node.entry.extension in _EDITABLE_CONFIG_EXTENSIONS
            ):
                open_edit_action = menu.addAction("Open in Editor...")
                entry_target = node.entry
                open_edit_action.triggered.connect(
                    lambda _checked=False, target=entry_target: (
                        self.open_in_editor_requested.emit(target)
                    ),
                )
            extract_label = "Extract Folder..." if node.is_dir else "Extract File..."
            extract_action = menu.addAction(extract_label)
            extract_action.triggered.connect(
                lambda _checked=False, target=node: self.extract_requested.emit(target),
            )
            copy_action = menu.addAction("Copy Virtual Path")
            copy_action.triggered.connect(
                lambda _checked=False, vpath=node.virtual_path: self._copy_path(vpath),
            )
            menu.addSeparator()

        extract_all_action = menu.addAction("Extract All...")
        extract_all_action.triggered.connect(self.extract_all_requested.emit)
        menu.addSeparator()
        analyze_action = menu.addAction("Analyze Workspace")
        analyze_action.triggered.connect(self.analyze_workspace_requested.emit)
        return menu

    def select_virtual_path(self, virtual_path: str) -> bool:
        """
        Expand ancestors and select the node matching `virtual_path`.

        Parameters
        ----------
        virtual_path : str
            Archive-internal path using ``\\`` or ``/`` separators.

        Returns
        -------
        bool
            ``True`` if a matching node was found and selected.
        """
        target_key = "\\".join(normalize_virtual_path(virtual_path)).casefold()
        if not target_key:
            return False
        source_index = self._find_source_index_by_key(QModelIndex(), target_key)
        if not source_index.isValid():
            return False
        proxy_index = self._proxy_model.mapFromSource(source_index)
        if not proxy_index.isValid():
            self._clear_filters()
            proxy_index = self._proxy_model.mapFromSource(source_index)
        if not proxy_index.isValid():
            return False
        parent = proxy_index.parent()
        while parent.isValid():
            self._tree_view.expand(parent)
            parent = parent.parent()
        self._tree_view.setCurrentIndex(proxy_index)
        self._tree_view.scrollTo(proxy_index)
        return True

    def _clear_filters(self) -> None:
        """Clear active tree filters so hidden target nodes become visible."""
        if self._search_input.text():
            self._search_input.clear()

    def _find_source_index_by_key(
        self,
        parent: QModelIndex,
        target_key: str,
    ) -> QModelIndex:
        """Recursively locate the source model index matching `target_key`."""
        rows = self._tree_model.rowCount(parent)
        for row in range(rows):
            idx = self._tree_model.index(row, ArchiveColumn.NAME, parent)
            node = self._tree_model.node_from_index(idx)
            if node is not None:
                node_key = "\\".join(
                    normalize_virtual_path(node.virtual_path),
                ).casefold()
                if node_key == target_key:
                    return idx
                if node.is_dir:
                    nested = self._find_source_index_by_key(idx, target_key)
                    if nested.isValid():
                        return nested
        return QModelIndex()

    def _build_ui(self) -> None:
        """Assemble the split tree-browser and preview layout."""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # Left pane: search bar + archive tree.
        left_pane = QWidget(splitter)
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(4)

        self._search_input = QLineEdit(left_pane)
        self._search_input.setPlaceholderText(
            "Filter files (substring or glob, e.g. *.ini)...",
        )
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_search_changed)

        expand_btn = QPushButton("Expand", left_pane)
        expand_btn.setToolTip("Expand all folders in the current view")
        expand_btn.clicked.connect(self._expand_all_safe)

        collapse_btn = QPushButton("Collapse", left_pane)
        collapse_btn.setToolTip("Collapse all folders")
        collapse_btn.clicked.connect(self._on_collapse_all)

        analyze_btn = QPushButton("Analyze", left_pane)
        analyze_btn.setToolTip("Index and diagnose this workspace (Ctrl+Shift+A)")
        analyze_btn.clicked.connect(self.analyze_workspace_requested.emit)

        search_row.addWidget(self._search_input, stretch=1)
        search_row.addWidget(expand_btn)
        search_row.addWidget(collapse_btn)
        search_row.addWidget(analyze_btn)

        self._tree_view = QTreeView(left_pane)
        self._tree_view.setModel(self._proxy_model)
        self._tree_view.setUniformRowHeights(True)
        self._tree_view.setAlternatingRowColors(True)
        self._tree_view.setSortingEnabled(True)
        self._tree_view.sortByColumn(ArchiveColumn.NAME, Qt.SortOrder.AscendingOrder)
        self._tree_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._tree_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._tree_view.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu,
        )
        self._tree_view.customContextMenuRequested.connect(self._on_context_menu)

        header = self._tree_view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(
            ArchiveColumn.NAME,
            QHeaderView.ResizeMode.Stretch,
        )
        header.setSectionResizeMode(
            ArchiveColumn.SIZE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ArchiveColumn.TYPE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            ArchiveColumn.OFFSET,
            QHeaderView.ResizeMode.Interactive,
        )
        self._tree_view.setColumnWidth(ArchiveColumn.SIZE, 95)
        self._tree_view.setColumnWidth(ArchiveColumn.TYPE, 130)
        self._tree_view.setColumnWidth(ArchiveColumn.OFFSET, 100)
        if self._show_overlay_columns:
            header.setSectionResizeMode(
                ArchiveColumn.SOURCE_ARCHIVE,
                QHeaderView.ResizeMode.Interactive,
            )
            header.setSectionResizeMode(
                ArchiveColumn.OVERRIDES,
                QHeaderView.ResizeMode.Interactive,
            )
            self._tree_view.setColumnWidth(ArchiveColumn.SOURCE_ARCHIVE, 170)
            self._tree_view.setColumnWidth(ArchiveColumn.OVERRIDES, 80)

        selection_model = self._tree_view.selectionModel()
        selection_model.currentChanged.connect(self._on_current_changed)

        left_layout.addLayout(search_row)
        left_layout.addWidget(self._tree_view, stretch=1)

        # Right pane: stacked placeholder + lazily instantiated preview widgets.
        self._preview_stack = QStackedWidget(splitter)
        self._message_label = QLabel(self._preview_stack)
        self._message_label.setObjectName("previewPlaceholderLabel")
        self._message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._message_label.setWordWrap(True)
        self._preview_stack.addWidget(self._message_label)

        splitter.addWidget(left_pane)
        splitter.addWidget(self._preview_stack)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)

        root_layout.addWidget(splitter, stretch=1)

        # Per-workspace staged changes bar (hidden while no entries are staged).
        self._staged_bar = QFrame(self)
        self._staged_bar.setObjectName("stagedChangesBar")
        staged_layout = QHBoxLayout(self._staged_bar)
        staged_layout.setContentsMargins(8, 4, 8, 4)
        staged_layout.setSpacing(8)
        self._staged_label = QLabel(self._staged_bar)
        self._export_staged_btn = QPushButton(
            "Export Patch (.big)...", self._staged_bar
        )
        self._export_staged_btn.clicked.connect(self.export_staged_requested.emit)
        self._discard_staged_btn = QPushButton("Discard Staged", self._staged_bar)
        self._discard_staged_btn.clicked.connect(self.discard_staged_requested.emit)
        staged_layout.addWidget(self._staged_label, stretch=1)
        staged_layout.addWidget(self._export_staged_btn)
        staged_layout.addWidget(self._discard_staged_btn)
        self._staged_bar.setVisible(False)
        root_layout.addWidget(self._staged_bar)

        self._root_layout = root_layout

    @property
    def staged_bar_visible(self) -> bool:
        """Whether the `#stagedChangesBar` footer is currently visible."""
        return not self._staged_bar.isHidden()

    @property
    def staged_summary_text(self) -> str:
        """Current summary label displayed on `#stagedChangesBar`."""
        return self._staged_label.text()

    def update_staged_summary(self, count: int, total_bytes: int) -> None:
        """
        Update visibility and text of `#stagedChangesBar` for staged edits.

        Parameters
        ----------
        count : int
            Number of currently staged entries for this workspace.
        total_bytes : int
            Combined byte size of all staged entries.
        """
        if count <= 0:
            self._staged_label.clear()
            self._staged_bar.setVisible(False)
            return
        self._staged_label.setText(
            f"Staged Changes ({count}) — {format_byte_size(total_bytes)}",
        )
        self._staged_bar.setVisible(True)

    def _show_opened_placeholder(
        self,
        session: ExtractableArchiveSession,
        tree_root: TreeNode,
    ) -> None:
        """Display the default summary placeholder for an opened session."""
        self._show_placeholder(
            f"Opened '{session.source_label}' — "
            f"{tree_root.file_count:,} files "
            f"({format_byte_size(tree_root.size)}).\n"
            "Select a file in the tree to preview it.",
        )

    def _copy_path(self, virtual_path: str) -> None:
        """Copy an archive entry's virtual path to the system clipboard."""
        QGuiApplication.clipboard().setText(virtual_path)
        self.status_message.emit(f"Copied path: {virtual_path}")

    def _show_placeholder(self, text: str) -> None:
        """Switch the right-hand preview pane to the informational message page."""
        self._message_label.setText(text)
        self._preview_stack.setCurrentWidget(self._message_label)

    def set_theme(self, theme: str) -> None:
        """
        Update cached preview viewers to match the active application theme.

        Parameters
        ----------
        theme : str
            Active theme identifier (``"dark"`` or ``"light"``).
        """
        self._theme = theme
        for viewer in self._viewers.values():
            viewer.set_theme(theme)

    def _get_or_create_viewer(
        self,
        registration: PreviewRegistration,
    ) -> BasePreviewWidget:
        """Return a cached preview viewer widget, instantiating it on first use."""
        viewer = self._viewers.get(registration.viewer_id)
        if viewer is None:
            viewer = registration.factory(self._preview_stack)
            viewer.set_theme(self._theme)
            viewer.open_in_editor_requested.connect(
                self.open_in_editor_requested.emit,
            )
            self._viewers[registration.viewer_id] = viewer
            self._preview_stack.addWidget(viewer)
        return viewer

    def _count_visible_rows(self, limit: int) -> int:
        """Count visible proxy rows up to `limit` to guard against slow expansions."""
        total = 0
        stack: list[QModelIndex] = [QModelIndex()]
        while stack and total <= limit:
            parent = stack.pop()
            rows = self._proxy_model.rowCount(parent)
            total += rows
            for row in range(rows):
                child = self._proxy_model.index(row, ArchiveColumn.NAME, parent)
                if self._proxy_model.hasChildren(child):
                    stack.append(child)
        return total

    @Slot()
    def _expand_all_safe(self) -> None:
        """Expand the tree view when visible node count is within interactive bounds."""
        if self._count_visible_rows(_MAX_AUTO_EXPAND_ROWS) <= _MAX_AUTO_EXPAND_ROWS:
            self._tree_view.expandAll()
        else:
            self._tree_view.expandToDepth(1)
            self.status_message.emit(
                "Archive has many visible items; expanded top-level folders.",
            )

    @Slot()
    def _on_collapse_all(self) -> None:
        """Collapse all expanded folders in the tree view."""
        self._tree_view.collapseAll()

    @Slot(str)
    def _on_search_changed(self, text: str) -> None:
        """Apply live search filtering and expand matching branches when small."""
        self._proxy_model.set_search_query(text)
        if self._proxy_model.search_query and (
            self._count_visible_rows(_MAX_AUTO_EXPAND_ROWS) <= _MAX_AUTO_EXPAND_ROWS
        ):
            self._tree_view.expandAll()

    @Slot(QPoint)
    def _on_context_menu(self, position: QPoint) -> None:
        """Show the tree context menu at the requested viewport position."""
        index = self._tree_view.indexAt(position)
        node = self._proxy_model.source_node_from_proxy_index(index)
        menu = self.build_context_menu(node)
        menu.exec(self._tree_view.viewport().mapToGlobal(position))

    @Slot(QModelIndex, QModelIndex)
    def _on_current_changed(
        self,
        current: QModelIndex,
        _previous: QModelIndex,
    ) -> None:
        """Update selection state and schedule a zero-disk preview for file leaves."""
        node = self._proxy_model.source_node_from_proxy_index(current)
        self._current_node = node
        self.selection_changed.emit(node)

        self.cancel_pending_preview()

        if node is None:
            self._show_placeholder("Select a file in the tree to preview it.")
            return

        if node.is_dir or node.entry is None:
            item_word = "file" if node.file_count == 1 else "files"
            self._show_placeholder(
                f"Folder: {node.virtual_path}\n"
                f"{node.file_count:,} {item_word} — {format_byte_size(node.size)}",
            )
            return

        self._request_preview(node.entry)

    def _request_preview(self, entry: ArchiveEntryInfo) -> None:
        """Submit a background `ReadPreviewJob` for `entry` via `JobManager`."""
        registration = self._preview_registry.resolve(entry.extension)
        self._show_placeholder(
            f"Loading {registration.display_name} for '{entry.name}'...",
        )

        job = ReadPreviewJob(
            self._session,
            entry.name,
            registration.max_bytes,
            entry=entry,
            prepare_fn=registration.prepare_preview,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_preview_succeeded, queued)
        job.signals.failed.connect(self._on_preview_failed, queued)
        job.signals.cancelled.connect(self._on_preview_cancelled, queued)

        self._active_preview_job_id = job.job_id
        self._active_preview_registration = registration
        try:
            self._active_preview_handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._active_preview_job_id = None
            self._active_preview_registration = None
            self._active_preview_handle = None
            self._show_placeholder(f"Preview unavailable: {exc.user_message}")

    @Slot(str, object)
    def _on_preview_succeeded(self, job_id: str, result: object) -> None:
        """Render the preview payload if `job_id` still matches the active request."""
        if job_id != self._active_preview_job_id:
            return
        registration = self._active_preview_registration
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None

        if (
            registration is None
            or not isinstance(result, ReadPreviewResult)
            or self._current_node is None
            or self._current_node.entry is None
            or self._current_node.entry.name != result.entry_name
        ):
            return

        viewer = self._get_or_create_viewer(registration)
        viewer.display_prepared(
            self._current_node.entry,
            result.payload,
            result.prepared,
        )
        self._preview_stack.setCurrentWidget(viewer)

    @Slot(str, object)
    def _on_preview_failed(self, job_id: str, error: object) -> None:
        """Display a clean preview failure message for the active request."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None

        message = error.user_message if isinstance(error, ForgeError) else str(error)
        self._show_placeholder(f"Preview failed: {message}")

    @Slot(str, str)
    def _on_preview_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear tracking state if the active preview request was cancelled."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None


__all__ = ["ArchiveTab"]
