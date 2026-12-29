"""
@file src/lotm_forge/ui/views/workspace_folder_tab.py
@brief Read-only disk mod workspace explorer with bounded preview and analysis actions.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import QModelIndex, QPoint, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication, QUndoStack
from PySide6.QtWidgets import (
    QAbstractItemView,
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
from lotm_forge.core.paths import (
    is_same_or_nested_path,
    normalize_virtual_path,
    normalized_path_parts,
    resolve_path,
)
from lotm_forge.core.session import ArchiveEntryInfo, ArchiveSessionProtocol
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.ui.models.archive_tree_model import (
    ArchiveColumn,
    ArchiveFilterProxyModel,
    ArchiveTreeModel,
    format_byte_size,
)
from lotm_forge.workers.job_manager import JobHandle, JobManager
from lotm_forge.workers.workspace_jobs import ReadDiskPreviewJob, ReadDiskPreviewResult

from .preview_registry import (
    BasePreviewWidget,
    PreviewRegistration,
    PreviewRegistry,
)
from .previews import create_default_preview_registry

_MAX_AUTO_EXPAND_ROWS = 500
_EDITABLE_CONFIG_EXTENSIONS: frozenset[str] = frozenset({".ini", ".inc", ".str"})


def _has_unsafe_path_syntax(raw_path: str) -> bool:
    """Return whether `raw_path` contains absolute, drive, or traversal syntax."""
    stripped = raw_path.strip()
    if not stripped:
        return True
    if stripped.startswith(("\\", "/")):
        return True
    win_path = PureWindowsPath(stripped)
    if win_path.is_absolute() or win_path.drive:
        return True
    normalized = stripped.replace("/", "\\")
    return any(part == ".." for part in normalized.split("\\"))


class WorkspaceFolderTab(QWidget):
    """
    Read-only workspace tab browsing a loose-file mod directory on disk.

    Holds no OS file handles and acquires no archive lock so edited `.ini`,
    `.inc`, and `.str` files inside the directory can be saved freely through
    editor tabs.

    Parameters
    ----------
    root_dir : pathlib.Path
        Root mod directory on disk.
    tree_root : TreeNode
        Pre-built directory/file tree scanned off the UI thread.
    job_manager : JobManager
        Shared worker manager used to schedule bounded disk preview reads.
    workspace_id : str | None, default=None
        Optional stable workspace identifier; defaults to the resolved root path.
    preview_registry : PreviewRegistry | None, default=None
        Extension-based preview viewer registry; defaults to built-in viewers.
    reveal_handler : Callable[[pathlib.Path], None] | None, default=None
        Optional injectable callback handling **Reveal in Explorer** actions.
    parent : QWidget | None, default=None
        Optional parent widget.

    Raises
    ------
    ArchiveIOError
        If `root_dir` cannot be resolved by the operating system.

    Attributes
    ----------
    selection_changed : Signal(object)
        Emitted with the currently selected `TreeNode` (or ``None``).
    open_in_editor_requested : Signal(object)
        Emitted with a validated disk `pathlib.Path` to open in an editor tab.
    find_references_requested : Signal(str)
        Emitted with a relative `.inc` virtual path to trace references.
    analyze_workspace_requested : Signal()
        Emitted when the user triggers **Analyze Workspace**.
    refresh_folder_requested : Signal()
        Emitted when the user triggers **Refresh Folder**.
    pack_folder_requested : Signal(object)
        Emitted with `root_dir` when the user triggers **Pack This Folder...**.
    status_message : Signal(str)
        Emitted with short informational status messages.
    """

    selection_changed = Signal(object)
    open_in_editor_requested = Signal(object)
    find_references_requested = Signal(str)
    analyze_workspace_requested = Signal()
    refresh_folder_requested = Signal()
    pack_folder_requested = Signal(object)
    status_message = Signal(str)

    def __init__(
        self,
        root_dir: Path,
        tree_root: TreeNode,
        job_manager: JobManager,
        *,
        workspace_id: str | None = None,
        preview_registry: PreviewRegistry | None = None,
        reveal_handler: Callable[[Path], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._root_dir = resolve_path(root_dir)
        self._root_parts = normalized_path_parts(self._root_dir)
        self._workspace_id = workspace_id or str(self._root_dir)
        self._job_manager = job_manager
        self._reveal_handler = reveal_handler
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
            show_overlay_columns=False,
        )
        self._proxy_model = ArchiveFilterProxyModel(parent=self)
        self._proxy_model.setSourceModel(self._tree_model)

        self._build_ui()
        self._show_opened_placeholder(tree_root)

    @property
    def root_dir(self) -> Path:
        """Resolved root directory of this mod workspace."""
        return self._root_dir

    @property
    def workspace_id(self) -> str:
        """Stable workspace identifier used by controllers and docks."""
        return self._workspace_id

    @property
    def tab_title(self) -> str:
        """Short title displayed on the `QTabWidget` tab bar."""
        return self._root_dir.name or str(self._root_dir)

    @property
    def tab_tooltip(self) -> str:
        """Detailed tooltip displaying the resolved workspace directory."""
        return str(self._root_dir)

    @property
    def is_dirty(self) -> bool:
        """Disk workspace explorer tabs never hold unsaved editor buffers."""
        return False

    def owned_sessions(self) -> tuple[ArchiveSessionProtocol, ...]:
        """Disk workspace tabs hold no archive or overlay sessions."""
        return ()

    def cancel_pending_work(self) -> None:
        """Cooperatively cancel any in-flight preview read job."""
        self.cancel_pending_preview()

    def undo_stack(self) -> QUndoStack | None:
        """Disk workspace explorer tabs have no undo stack."""
        return None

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

    @property
    def tree_model(self) -> ArchiveTreeModel:
        """Underlying `ArchiveTreeModel` backing the folder tree."""
        return self._tree_model

    @property
    def proxy_model(self) -> ArchiveFilterProxyModel:
        """Filter and sort proxy attached to the tree view."""
        return self._proxy_model

    @property
    def tree_view(self) -> QTreeView:
        """Workspace hierarchy `QTreeView` widget."""
        return self._tree_view

    @property
    def search_input(self) -> QLineEdit:
        """Live search filter `QLineEdit` widget."""
        return self._search_input

    @property
    def selected_node(self) -> TreeNode | None:
        """Currently selected `TreeNode`, or ``None``."""
        return self._current_node

    @property
    def active_preview_widget(self) -> QWidget | None:
        """Currently visible widget in the right-hand preview stack."""
        return self._preview_stack.currentWidget()

    @property
    def placeholder_text(self) -> str:
        """Text currently displayed on the preview status placeholder."""
        return self._message_label.text()

    def replace_tree(self, tree_root: TreeNode) -> None:
        """
        Replace the displayed folder tree after a background refresh scan.

        Parameters
        ----------
        tree_root : TreeNode
            Newly scanned directory tree matching `root_dir`.
        """
        self.cancel_pending_preview()
        self._current_node = None
        self._tree_model.set_root(tree_root)
        self._tree_view.setColumnHidden(ArchiveColumn.OFFSET, True)
        self.selection_changed.emit(None)
        self._show_opened_placeholder(tree_root)

    def cancel_pending_preview(self) -> None:
        """Cancel any active `ReadDiskPreviewJob` initiated by this tab."""
        if self._active_preview_handle is not None:
            self._active_preview_handle.cancel()
        self._active_preview_handle = None
        self._active_preview_job_id = None
        self._active_preview_registration = None

    def set_search_query(self, query: str) -> None:
        """
        Programmatically update the search box and filter the folder tree.

        Parameters
        ----------
        query : str
            Substring or glob search filter.
        """
        self._search_input.setText(query)

    def select_virtual_path(self, virtual_path: str) -> bool:
        """
        Expand ancestors and select the node matching `virtual_path`.

        Parameters
        ----------
        virtual_path : str
            Workspace-relative path using ``\\`` or ``/`` separators.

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
            if self._search_input.text():
                self._search_input.clear()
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
                vpath = node.virtual_path
                open_edit_action.triggered.connect(
                    lambda _checked=False, rel=vpath: self._emit_open_in_editor(rel),
                )
            if (
                not node.is_dir
                and node.entry is not None
                and node.entry.extension == ".inc"
            ):
                find_refs_action = menu.addAction("Find References")
                inc_vpath = node.virtual_path
                find_refs_action.triggered.connect(
                    lambda _checked=False, rel=inc_vpath: (
                        self.find_references_requested.emit(rel)
                    ),
                )
            reveal_action = menu.addAction("Reveal in Explorer")
            reveal_vpath = node.virtual_path
            reveal_is_dir = node.is_dir
            reveal_action.triggered.connect(
                lambda _checked=False, rel=reveal_vpath, is_dir=reveal_is_dir: (
                    self._reveal_virtual_path(rel, is_dir=is_dir)
                ),
            )
            copy_action = menu.addAction("Copy Relative Path")
            copy_vpath = node.virtual_path
            copy_action.triggered.connect(
                lambda _checked=False, rel=copy_vpath: self._copy_path(rel),
            )
            menu.addSeparator()

        refresh_action = menu.addAction("Refresh Folder")
        refresh_action.triggered.connect(self.refresh_folder_requested.emit)
        analyze_action = menu.addAction("Analyze Workspace")
        analyze_action.triggered.connect(self.analyze_workspace_requested.emit)
        pack_action = menu.addAction("Pack This Folder...")
        pack_action.triggered.connect(
            lambda _checked=False: self.pack_folder_requested.emit(self._root_dir),
        )
        return menu

    def _build_ui(self) -> None:
        """Assemble the split folder tree and bounded preview layout."""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        left_pane = QWidget(splitter)
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        toolbar_row = QHBoxLayout()
        toolbar_row.setContentsMargins(0, 0, 0, 0)
        toolbar_row.setSpacing(4)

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

        self._analyze_button = QPushButton("Analyze Workspace", left_pane)
        self._analyze_button.setToolTip("Index and diagnose this mod workspace")
        self._analyze_button.clicked.connect(self.analyze_workspace_requested.emit)

        self._pack_button = QPushButton("Pack This Folder...", left_pane)
        self._pack_button.setToolTip("Open Pack Directory pre-filled with this folder")
        self._pack_button.clicked.connect(
            lambda _checked=False: self.pack_folder_requested.emit(self._root_dir),
        )

        toolbar_row.addWidget(self._search_input, stretch=1)
        toolbar_row.addWidget(expand_btn)
        toolbar_row.addWidget(collapse_btn)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(6)
        action_row.addWidget(self._analyze_button)
        action_row.addWidget(self._pack_button)
        action_row.addStretch(1)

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
        self._tree_view.setColumnWidth(ArchiveColumn.SIZE, 95)
        self._tree_view.setColumnWidth(ArchiveColumn.TYPE, 130)
        # Hide BIG4 offset column while preserving ArchiveColumn IntEnum indices.
        self._tree_view.setColumnHidden(ArchiveColumn.OFFSET, True)

        selection_model = self._tree_view.selectionModel()
        selection_model.currentChanged.connect(self._on_current_changed)

        left_layout.addLayout(toolbar_row)
        left_layout.addLayout(action_row)
        left_layout.addWidget(self._tree_view, stretch=1)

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

    def _resolve_disk_path(self, virtual_path: str) -> Path | None:
        """Resolve `virtual_path` safely inside `root_dir`, or reject escapes."""
        if _has_unsafe_path_syntax(virtual_path):
            self.status_message.emit(
                f"Refused unsafe path outside workspace root: '{virtual_path}'.",
            )
            return None
        segments = normalize_virtual_path(virtual_path)
        if not segments:
            self.status_message.emit("Refused empty path inside workspace.")
            return None
        candidate = self._root_dir.joinpath(*segments)
        try:
            resolved = resolve_path(candidate)
        except ForgeError as exc:
            self.status_message.emit(f"Invalid workspace path: {exc.user_message}")
            return None
        if not is_same_or_nested_path(
            normalized_path_parts(resolved),
            self._root_parts,
        ):
            self.status_message.emit(
                f"Refused path outside workspace root: '{virtual_path}'.",
            )
            return None
        return resolved

    def _emit_open_in_editor(self, virtual_path: str) -> None:
        """Validate `virtual_path` containment before emitting editor request."""
        disk_path = self._resolve_disk_path(virtual_path)
        if disk_path is not None:
            self.open_in_editor_requested.emit(disk_path)

    def _reveal_virtual_path(self, virtual_path: str, *, is_dir: bool = False) -> None:
        """Resolve `virtual_path` safely and invoke the reveal helper."""
        disk_path = self._resolve_disk_path(virtual_path)
        if disk_path is not None:
            self._reveal_in_explorer(disk_path, is_dir=is_dir)

    def _reveal_in_explorer(self, target_path: Path, *, is_dir: bool = False) -> None:
        """Reveal `target_path` via injectable handler or desktop file manager."""
        if self._reveal_handler is not None:
            self._reveal_handler(target_path)
            return
        folder = target_path if is_dir else target_path.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _copy_path(self, virtual_path: str) -> None:
        """Copy a workspace-relative path to the system clipboard."""
        QGuiApplication.clipboard().setText(virtual_path)
        self.status_message.emit(f"Copied path: {virtual_path}")

    def _show_opened_placeholder(self, tree_root: TreeNode) -> None:
        """Display the default summary message for the scanned folder."""
        self._show_placeholder(
            f"Opened workspace '{self.tab_title}' — "
            f"{tree_root.file_count:,} files "
            f"({format_byte_size(tree_root.size)}).\n"
            "Select a file in the tree to preview it.",
        )

    def _show_placeholder(self, text: str) -> None:
        """Switch the right-hand preview stack to the status message label."""
        self._message_label.setText(text)
        self._preview_stack.setCurrentWidget(self._message_label)

    def _get_or_create_viewer(
        self,
        registration: PreviewRegistration,
    ) -> BasePreviewWidget:
        """Return a cached preview viewer widget, instantiating it lazily."""
        viewer = self._viewers.get(registration.viewer_id)
        if viewer is None:
            viewer = registration.factory(self._preview_stack)
            viewer.set_theme(self._theme)
            viewer.open_in_editor_requested.connect(self._on_viewer_open_in_editor)
            self._viewers[registration.viewer_id] = viewer
            self._preview_stack.addWidget(viewer)
        return viewer

    @Slot(object)
    def _on_viewer_open_in_editor(self, entry: object) -> None:
        """Translate viewer `ArchiveEntryInfo` open requests into safe disk paths."""
        if isinstance(entry, ArchiveEntryInfo):
            self._emit_open_in_editor(entry.name)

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
        """Expand all nodes when row count stays within interactive bounds."""
        if self._count_visible_rows(_MAX_AUTO_EXPAND_ROWS) <= _MAX_AUTO_EXPAND_ROWS:
            self._tree_view.expandAll()
        else:
            self._tree_view.expandToDepth(1)
            self.status_message.emit(
                "Workspace has many visible items; expanded top-level folders.",
            )

    @Slot()
    def _on_collapse_all(self) -> None:
        """Collapse all expanded folders in the tree view."""
        self._tree_view.collapseAll()

    @Slot(str)
    def _on_search_changed(self, text: str) -> None:
        """Apply live search filtering and expand small result sets."""
        self._proxy_model.set_search_query(text)
        if self._proxy_model.search_query and (
            self._count_visible_rows(_MAX_AUTO_EXPAND_ROWS) <= _MAX_AUTO_EXPAND_ROWS
        ):
            self._tree_view.expandAll()

    @Slot(QPoint)
    def _on_context_menu(self, position: QPoint) -> None:
        """Show the folder context menu at the requested viewport coordinates."""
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
        """Update selection state and schedule bounded disk previews for files."""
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
        """Submit a background `ReadDiskPreviewJob` for `entry`."""
        disk_path = self._resolve_disk_path(entry.name)
        if disk_path is None:
            self._show_placeholder(
                f"Preview blocked: '{entry.name}' is outside the workspace root.",
            )
            return

        registration = self._preview_registry.resolve(entry.extension)
        self._show_placeholder(
            f"Loading {registration.display_name} for '{entry.name}'...",
        )

        job = ReadDiskPreviewJob(
            disk_path,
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
        """Display the preview payload if `job_id` matches the active request."""
        if job_id != self._active_preview_job_id:
            return
        registration = self._active_preview_registration
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None

        if (
            registration is None
            or not isinstance(result, ReadDiskPreviewResult)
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
        """Show a clean failure message for the active preview job."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None

        message = error.user_message if isinstance(error, ForgeError) else str(error)
        self._show_placeholder(f"Preview failed: {message}")

    @Slot(str, str)
    def _on_preview_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear active tracking state if the preview request was cancelled."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None


__all__ = ["WorkspaceFolderTab"]
