"""
@file src/lotm_forge/ui/views/diff_tab.py
@brief Archive comparison workspace tab with category filters, inline
       side-by-side / unified preview, and delta patch export.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import difflib

from PySide6.QtCore import QModelIndex, QPoint, Qt, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextDocument,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollBar,
    QSplitter,
    QStackedWidget,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.diff import DiffEntryInfo, DiffStatus, DiffSummary
from lotm_forge.core.errors import ForgeError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
    PreviewPayload,
)
from lotm_forge.ui.models.archive_tree_model import format_byte_size
from lotm_forge.ui.models.diff_table_model import (
    DiffColumn,
    DiffFilterProxyModel,
    DiffTableModel,
)
from lotm_forge.workers.archive_jobs import ExtractableArchiveSession
from lotm_forge.workers.diff_jobs import ReadDiffPreviewJob, ReadDiffPreviewResult
from lotm_forge.workers.job_manager import JobHandle, JobManager

from .preview_registry import (
    BasePreviewWidget,
    PreviewRegistration,
    PreviewRegistry,
)
from .previews import (
    create_default_preview_registry,
    decode_preview_text,
)


class UnifiedDiffHighlighter(QSyntaxHighlighter):
    """
    Syntax highlighter styling unified diff headers, hunks, additions, and removals.

    Parameters
    ----------
    document : QTextDocument
        Target text document belonging to the unified diff viewer.
    """

    def __init__(self, document: QTextDocument) -> None:
        super().__init__(document)
        self._header_format = QTextCharFormat()
        self._header_format.setForeground(QColor("#3b82f6"))
        self._header_format.setFontWeight(QFont.Weight.Bold)

        self._hunk_format = QTextCharFormat()
        self._hunk_format.setForeground(QColor("#a855f7"))
        self._hunk_format.setFontWeight(QFont.Weight.Bold)

        self._added_format = QTextCharFormat()
        self._added_format.setForeground(QColor("#2ea043"))
        self._added_format.setBackground(QColor(46, 160, 67, 36))

        self._removed_format = QTextCharFormat()
        self._removed_format.setForeground(QColor("#d9534f"))
        self._removed_format.setBackground(QColor(217, 83, 79, 36))

    def highlightBlock(self, text: str) -> None:
        """Apply unified diff formatting based on the leading line marker."""
        if not text:
            return
        if text.startswith(("+++ ", "--- ")):
            self.setFormat(0, len(text), self._header_format)
        elif text.startswith("@@ "):
            self.setFormat(0, len(text), self._hunk_format)
        elif text.startswith("+"):
            self.setFormat(0, len(text), self._added_format)
        elif text.startswith("-"):
            self.setFormat(0, len(text), self._removed_format)


def build_unified_text_diff(
    entry_name: str,
    base_label: str,
    target_label: str,
    base_payload: PreviewPayload | None,
    target_payload: PreviewPayload | None,
) -> str:
    """
    Build a unified text diff between base and target preview payloads.

    Parameters
    ----------
    entry_name : str
        Virtual BIG4 path of the compared entry.
    base_label : str
        Short label identifying the baseline archive.
    target_label : str
        Short label identifying the target archive.
    base_payload : PreviewPayload | None
        Decoded baseline bytes, or ``None`` if added.
    target_payload : PreviewPayload | None
        Decoded target bytes, or ``None`` if removed.

    Returns
    -------
    str
        Unified diff text, or an explanatory note when no line changes exist.
    """
    base_lines = (
        decode_preview_text(base_payload.data)[0].splitlines()
        if base_payload is not None
        else []
    )
    target_lines = (
        decode_preview_text(target_payload.data)[0].splitlines()
        if target_payload is not None
        else []
    )
    diff_lines = list(
        difflib.unified_diff(
            base_lines,
            target_lines,
            fromfile=f"{base_label}/{entry_name}",
            tofile=f"{target_label}/{entry_name}",
            lineterm="",
        ),
    )
    if not diff_lines:
        return "No textual line differences within the loaded preview slice."
    return "\n".join(diff_lines)


class _SingleSidePreviewPane(QWidget):
    """Lazily instantiated single-side preview host used in side-by-side diff view."""

    def __init__(self, heading: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._viewers: dict[str, BasePreviewWidget] = {}
        self._theme: str = "dark"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._title_label = QLabel(heading, self)
        self._title_label.setObjectName("diffPaneTitleLabel")

        self._stack = QStackedWidget(self)
        self._placeholder = QLabel(self._stack)
        self._placeholder.setObjectName("previewPlaceholderLabel")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._stack.addWidget(self._placeholder)

        layout.addWidget(self._title_label)
        layout.addWidget(self._stack, stretch=1)

    @property
    def placeholder_text(self) -> str:
        """Current placeholder message text for this side."""
        return self._placeholder.text()

    @property
    def active_widget(self) -> QWidget | None:
        """Currently displayed widget inside this side's preview stack."""
        return self._stack.currentWidget()

    def show_placeholder(self, text: str) -> None:
        """Display an informational placeholder message on this side."""
        self._placeholder.setText(text)
        self._stack.setCurrentWidget(self._placeholder)

    def set_theme(self, theme: str) -> None:
        """Forward theme changes to cached preview viewers on this side."""
        self._theme = theme
        for viewer in self._viewers.values():
            viewer.set_theme(theme)

    def show_payload(
        self,
        registration: PreviewRegistration,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
        prepared: object | None = None,
    ) -> None:
        """Render `payload` via the cached viewer for `registration`."""
        viewer = self._viewers.get(registration.viewer_id)
        if viewer is None:
            viewer = registration.factory(self._stack)
            viewer.set_theme(self._theme)
            viewer.set_open_in_editor_visible(False)
            self._viewers[registration.viewer_id] = viewer
            self._stack.addWidget(viewer)
        viewer.display_prepared(entry, payload, prepared)
        self._stack.setCurrentWidget(viewer)


class DiffTab(QWidget):
    """
    Workspace tab presenting a categorized `BigDiff` comparison, inline
    side-by-side / unified preview, and delta patch export action.

    Parameters
    ----------
    summary : DiffSummary
        Categorized diff records and counts.
    base_session : ExtractableArchiveSession
        Open baseline archive session used for preview and version extraction.
    target_session : ExtractableArchiveSession
        Open target archive session used for preview and version extraction.
    job_manager : JobManager
        Shared background worker manager used to schedule preview reads.
    preview_registry : PreviewRegistry | None, default=None
        Extension-based preview viewer registry.
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    export_patch_requested : Signal()
        Emitted when the user clicks "Export Delta Patch (.big)...".
    extract_version_requested : Signal(object, str)
        Emitted with ``(session, entry_name)`` from context-menu extraction.
    status_message : Signal(str)
        Emitted with short informational status bar notifications.
    """

    export_patch_requested = Signal()
    extract_version_requested = Signal(object, str)
    status_message = Signal(str)

    def __init__(
        self,
        summary: DiffSummary,
        base_session: ExtractableArchiveSession,
        target_session: ExtractableArchiveSession,
        job_manager: JobManager,
        *,
        preview_registry: PreviewRegistry | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._summary = summary
        self._base_session = base_session
        self._target_session = target_session
        self._job_manager = job_manager
        self._preview_registry = (
            preview_registry
            if preview_registry is not None
            else create_default_preview_registry()
        )
        self._current_entry: DiffEntryInfo | None = None
        self._active_preview_handle: JobHandle | None = None
        self._active_preview_job_id: str | None = None
        self._active_preview_registration: PreviewRegistration | None = None
        self._last_preview_result: ReadDiffPreviewResult | None = None
        self._last_preview_registration: PreviewRegistration | None = None
        self._preview_mode: str = "side_by_side"
        self._syncing_scroll = False
        self._linked_scrollbars: tuple[QScrollBar, QScrollBar] | None = None

        self._table_model = DiffTableModel(summary.entries, parent=self)
        self._proxy_model = DiffFilterProxyModel(parent=self)
        self._proxy_model.setSourceModel(self._table_model)

        self._build_ui()
        self._apply_initial_filters()
        self._show_summary_placeholder()

    @property
    def summary(self) -> DiffSummary:
        """Comparison summary backing this tab."""
        return self._summary

    @property
    def base_session(self) -> ExtractableArchiveSession:
        """Open baseline archive session owned by this tab."""
        return self._base_session

    @property
    def target_session(self) -> ExtractableArchiveSession:
        """Open target archive session owned by this tab."""
        return self._target_session

    @property
    def tab_title(self) -> str:
        """Tab bar caption representing this comparison."""
        return (
            f"Diff: {self._summary.base_path.name} -> {self._summary.target_path.name}"
        )

    @property
    def tab_tooltip(self) -> str:
        """Hover tooltip detailing both compared archive paths and counts."""
        lines = [
            f"Base: {self._summary.base_path}",
            f"Target: {self._summary.target_path}",
        ]
        if self._summary.filter_pattern:
            lines.append(f"Filter: {self._summary.filter_pattern}")
        lines.append(
            f"Added: {self._summary.added_count:,} | "
            f"Modified: {self._summary.modified_count:,} | "
            f"Removed: {self._summary.removed_count:,} | "
            f"Unchanged: {self._summary.unchanged_count:,}",
        )
        return "\n".join(lines)

    @property
    def is_dirty(self) -> bool:
        """Read-only comparison tabs never hold unsaved edits."""
        return False

    def undo_stack(self) -> QUndoStack | None:
        """Comparison tabs have no undo stack."""
        return None

    @property
    def table_model(self) -> DiffTableModel:
        """Underlying `DiffTableModel` instance."""
        return self._table_model

    @property
    def proxy_model(self) -> DiffFilterProxyModel:
        """Category/search/sort `DiffFilterProxyModel` attached to the table view."""
        return self._proxy_model

    @property
    def diff_view(self) -> QTreeView:
        """Virtualized comparison table view."""
        return self._diff_view

    @property
    def search_input(self) -> QLineEdit:
        """Live search filter input."""
        return self._search_input

    @property
    def export_patch_button(self) -> QPushButton:
        """One-click Export Delta Patch (.big)... button."""
        return self._export_patch_btn

    @property
    def status_toggles(self) -> dict[DiffStatus, QPushButton]:
        """Mapping from `DiffStatus` to its checkable filter toggle button."""
        return self._status_toggles

    @property
    def side_by_side_button(self) -> QPushButton:
        """Toggle button activating side-by-side preview mode."""
        return self._side_by_side_btn

    @property
    def unified_diff_button(self) -> QPushButton:
        """Toggle button activating unified text diff preview mode."""
        return self._unified_diff_btn

    @property
    def sync_scroll_checkbox(self) -> QCheckBox:
        """Checkbox controlling synchronized scrolling between side-by-side panes."""
        return self._sync_scroll_checkbox

    @property
    def unified_highlighter(self) -> UnifiedDiffHighlighter:
        """Syntax highlighter attached to the unified diff document."""
        return self._unified_highlighter

    @property
    def selected_entry(self) -> DiffEntryInfo | None:
        """Currently selected `DiffEntryInfo` row, or ``None``."""
        return self._current_entry

    @property
    def base_preview_pane(self) -> _SingleSidePreviewPane:
        """Left-hand baseline preview pane."""
        return self._base_pane

    @property
    def target_preview_pane(self) -> _SingleSidePreviewPane:
        """Right-hand target preview pane."""
        return self._target_pane

    @property
    def unified_diff_text(self) -> str:
        """Current text displayed in the unified diff viewer."""
        return self._unified_editor.toPlainText()

    @property
    def preview_mode(self) -> str:
        """Active preview mode (``"side_by_side"`` or ``"unified"``)."""
        return self._preview_mode

    def owned_sessions(self) -> tuple[ArchiveSessionProtocol, ...]:
        """Return both base and target archive sessions for safe tab close."""
        return (self._base_session, self._target_session)

    def cancel_pending_work(self) -> None:
        """Cancel any in-flight `ReadDiffPreviewJob` owned by this tab."""
        if self._active_preview_handle is not None:
            self._active_preview_handle.cancel()
        self._active_preview_handle = None
        self._active_preview_job_id = None
        self._active_preview_registration = None

    def set_preview_mode(self, mode: str) -> None:
        """Switch between ``"side_by_side"`` and ``"unified"`` preview modes."""
        if mode not in ("side_by_side", "unified"):
            return
        self._preview_mode = mode
        self._side_by_side_btn.setChecked(mode == "side_by_side")
        self._unified_diff_btn.setChecked(mode == "unified")
        self._sync_scroll_checkbox.setEnabled(mode == "side_by_side")
        if (
            self._current_entry is not None
            and self._last_preview_result is not None
            and self._last_preview_registration is not None
            and self._last_preview_result.entry_name == self._current_entry.name
        ):
            self._render_loaded_preview(
                self._current_entry,
                self._last_preview_registration,
                self._last_preview_result,
            )

    def build_context_menu(self, entry: DiffEntryInfo | None) -> QMenu:
        """Build the diff table context menu for `entry`."""
        menu = QMenu(self)
        if entry is not None:
            copy_action = menu.addAction("Copy Virtual Path")
            copy_action.triggered.connect(
                lambda _checked=False, vp=entry.name: self._copy_path(vp),
            )
            if entry.status in (
                DiffStatus.MODIFIED,
                DiffStatus.REMOVED,
                DiffStatus.UNCHANGED,
            ):
                base_action = menu.addAction("Extract Base Version...")
                base_action.triggered.connect(
                    lambda _checked=False, vp=entry.name: (
                        self.extract_version_requested.emit(self._base_session, vp)
                    ),
                )
            if entry.status in (
                DiffStatus.ADDED,
                DiffStatus.MODIFIED,
                DiffStatus.UNCHANGED,
            ):
                target_action = menu.addAction("Extract Target Version...")
                target_action.triggered.connect(
                    lambda _checked=False, vp=entry.name: (
                        self.extract_version_requested.emit(self._target_session, vp)
                    ),
                )
            menu.addSeparator()

        export_action = menu.addAction("Export Delta Patch (.big)...")
        export_action.setEnabled(self._summary.has_patchable_entries)
        export_action.triggered.connect(self.export_patch_requested.emit)
        return menu

    def _build_ui(self) -> None:
        """Construct the summary strip, diff table, and side-by-side/unified preview."""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        # Top summary and filter bar.
        summary_bar = QFrame(self)
        summary_bar.setObjectName("diffSummaryBar")
        summary_layout = QVBoxLayout(summary_bar)
        summary_layout.setContentsMargins(8, 6, 8, 6)
        summary_layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        title_text = (
            f"Base: {self._summary.base_path.name}   →   "
            f"Target: {self._summary.target_path.name}"
        )
        if self._summary.filter_pattern:
            title_text += f"   (Filter: {self._summary.filter_pattern})"
        header_label = QLabel(title_text, summary_bar)
        header_label.setObjectName("diffHeaderLabel")

        self._export_patch_btn = QPushButton(
            "Export Delta Patch (.big)...", summary_bar
        )
        self._export_patch_btn.setEnabled(self._summary.has_patchable_entries)
        if not self._summary.has_patchable_entries:
            self._export_patch_btn.setToolTip(
                "No added or modified entries to export "
                "(EA BIG4 patches do not encode deletions).",
            )
        elif self._summary.removed_count > 0:
            self._export_patch_btn.setToolTip(
                f"Export {self._summary.added_count + self._summary.modified_count:,} "
                f"added/modified entries "
                f"({format_byte_size(self._summary.patch_payload_bytes)}). "
                f"Note: {self._summary.removed_count:,} removed entries are not "
                "included because EA BIG4 patches cannot encode deletions.",
            )
        else:
            self._export_patch_btn.setToolTip(
                f"Export {self._summary.added_count + self._summary.modified_count:,} "
                f"added/modified entries "
                f"({format_byte_size(self._summary.patch_payload_bytes)}).",
            )
        self._export_patch_btn.clicked.connect(self.export_patch_requested.emit)

        header_row.addWidget(header_label, stretch=1)
        header_row.addWidget(self._export_patch_btn)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(6)

        toggle_specs = (
            (
                DiffStatus.ADDED,
                f"Added ({self._summary.added_count:,})",
                "diffAddedToggle",
            ),
            (
                DiffStatus.MODIFIED,
                f"Modified ({self._summary.modified_count:,})",
                "diffModifiedToggle",
            ),
            (
                DiffStatus.REMOVED,
                f"Removed ({self._summary.removed_count:,})",
                "diffRemovedToggle",
            ),
            (
                DiffStatus.UNCHANGED,
                f"Unchanged ({self._summary.unchanged_count:,})",
                "diffUnchangedToggle",
            ),
        )
        self._status_toggles: dict[DiffStatus, QPushButton] = {}
        for status, caption, obj_name in toggle_specs:
            btn = QPushButton(caption, summary_bar)
            btn.setObjectName(obj_name)
            btn.setCheckable(True)
            btn.setChecked(True)
            btn.toggled.connect(
                lambda checked, st=status: self._proxy_model.set_status_visible(
                    st,
                    checked,
                ),
            )
            self._status_toggles[status] = btn
            filter_row.addWidget(btn)

        self._search_input = QLineEdit(summary_bar)
        self._search_input.setPlaceholderText(
            "Filter virtual paths (substring or glob, e.g. *.ini)...",
        )
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._proxy_model.set_search_query)
        filter_row.addWidget(self._search_input, stretch=1)

        summary_layout.addLayout(header_row)
        summary_layout.addLayout(filter_row)
        root_layout.addWidget(summary_bar)

        # Vertical splitter: comparison table on top, inline preview below.
        splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter.setChildrenCollapsible(False)

        self._diff_view = QTreeView(splitter)
        self._diff_view.setModel(self._proxy_model)
        self._diff_view.setRootIsDecorated(False)
        self._diff_view.setItemsExpandable(False)
        self._diff_view.setUniformRowHeights(True)
        self._diff_view.setAlternatingRowColors(True)
        self._diff_view.setSortingEnabled(True)
        self._diff_view.sortByColumn(DiffColumn.STATUS, Qt.SortOrder.AscendingOrder)
        self._diff_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._diff_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._diff_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._diff_view.customContextMenuRequested.connect(self._on_context_menu)

        header = self._diff_view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(
            DiffColumn.STATUS, QHeaderView.ResizeMode.Interactive
        )
        header.setSectionResizeMode(DiffColumn.PATH, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(
            DiffColumn.BASE_SIZE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            DiffColumn.TARGET_SIZE,
            QHeaderView.ResizeMode.Interactive,
        )
        header.setSectionResizeMode(
            DiffColumn.DELTA, QHeaderView.ResizeMode.Interactive
        )
        self._diff_view.setColumnWidth(DiffColumn.STATUS, 95)
        self._diff_view.setColumnWidth(DiffColumn.BASE_SIZE, 95)
        self._diff_view.setColumnWidth(DiffColumn.TARGET_SIZE, 95)
        self._diff_view.setColumnWidth(DiffColumn.DELTA, 95)

        self._diff_view.selectionModel().currentChanged.connect(
            self._on_current_changed
        )

        # Bottom preview host with Side-by-Side / Unified Diff toggle.
        preview_container = QWidget(splitter)
        preview_layout = QVBoxLayout(preview_container)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(4)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(6)

        self._preview_entry_label = QLabel("Inline Preview", preview_container)
        self._preview_entry_label.setObjectName("previewHeaderLabel")

        self._side_by_side_btn = QPushButton("Side-by-Side", preview_container)
        self._side_by_side_btn.setCheckable(True)
        self._side_by_side_btn.setChecked(True)
        self._side_by_side_btn.clicked.connect(
            lambda: self.set_preview_mode("side_by_side"),
        )

        self._unified_diff_btn = QPushButton("Unified Diff", preview_container)
        self._unified_diff_btn.setCheckable(True)
        self._unified_diff_btn.clicked.connect(lambda: self.set_preview_mode("unified"))

        mode_group = QButtonGroup(self)
        mode_group.setExclusive(True)
        mode_group.addButton(self._side_by_side_btn)
        mode_group.addButton(self._unified_diff_btn)

        self._sync_scroll_checkbox = QCheckBox("Sync scroll", preview_container)
        self._sync_scroll_checkbox.setChecked(True)
        self._sync_scroll_checkbox.setToolTip(
            "Synchronize vertical scrolling between Base and Target text panes",
        )
        self._sync_scroll_checkbox.toggled.connect(self._on_sync_scroll_toggled)

        mode_row.addWidget(self._preview_entry_label, stretch=1)
        mode_row.addWidget(self._sync_scroll_checkbox)
        mode_row.addWidget(self._side_by_side_btn)
        mode_row.addWidget(self._unified_diff_btn)

        self._preview_stack = QStackedWidget(preview_container)

        self._placeholder_label = QLabel(self._preview_stack)
        self._placeholder_label.setObjectName("previewPlaceholderLabel")
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_label.setWordWrap(True)

        self._side_splitter = QSplitter(Qt.Orientation.Horizontal, self._preview_stack)
        self._side_splitter.setChildrenCollapsible(False)
        self._base_pane = _SingleSidePreviewPane(
            f"Base ({self._summary.base_path.name})",
            self._side_splitter,
        )
        self._target_pane = _SingleSidePreviewPane(
            f"Target ({self._summary.target_path.name})",
            self._side_splitter,
        )
        self._side_splitter.addWidget(self._base_pane)
        self._side_splitter.addWidget(self._target_pane)

        unified_page = QWidget(self._preview_stack)
        unified_layout = QVBoxLayout(unified_page)
        unified_layout.setContentsMargins(0, 0, 0, 0)
        unified_layout.setSpacing(4)

        self._unified_banner = QLabel(unified_page)
        self._unified_banner.setObjectName("previewTruncationBanner")
        self._unified_banner.setWordWrap(True)
        self._unified_banner.setVisible(False)

        self._unified_editor = QPlainTextEdit(unified_page)
        self._unified_editor.setObjectName("unifiedDiffEditor")
        self._unified_editor.setReadOnly(True)
        self._unified_editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._unified_editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )
        self._unified_highlighter = UnifiedDiffHighlighter(
            self._unified_editor.document(),
        )
        unified_layout.addWidget(self._unified_banner)
        unified_layout.addWidget(self._unified_editor, stretch=1)

        self._preview_stack.addWidget(self._placeholder_label)
        self._preview_stack.addWidget(self._side_splitter)
        self._preview_stack.addWidget(unified_page)
        self._unified_page = unified_page

        preview_layout.addLayout(mode_row)
        preview_layout.addWidget(self._preview_stack, stretch=1)

        splitter.addWidget(self._diff_view)
        splitter.addWidget(preview_container)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 3)
        root_layout.addWidget(splitter, stretch=1)

    def _apply_initial_filters(self) -> None:
        """Hide unchanged entries by default when differences exist."""
        if self._summary.has_differences:
            self._status_toggles[DiffStatus.UNCHANGED].setChecked(False)

    def _show_placeholder(self, text: str) -> None:
        """Display a centered status or prompt message in the preview pane."""
        self._disconnect_scroll_sync()
        self._placeholder_label.setText(text)
        self._preview_stack.setCurrentWidget(self._placeholder_label)

    def _show_summary_placeholder(self) -> None:
        """Show the initial comparison overview placeholder."""
        if not self._summary.has_differences:
            self._show_placeholder(
                "Archives are identical for the selected scope "
                f"({self._summary.unchanged_count:,} unchanged entries).\n"
                "Select any entry to inspect it.",
            )
            return
        self._show_placeholder(
            f"{self._summary.added_count:,} added, "
            f"{self._summary.modified_count:,} modified, "
            f"{self._summary.removed_count:,} removed, "
            f"{self._summary.unchanged_count:,} unchanged.\n"
            "Select an entry above to preview Base vs. Target side-by-side.",
        )

    def _copy_path(self, virtual_path: str) -> None:
        """Copy an entry's virtual path to the system clipboard."""
        QGuiApplication.clipboard().setText(virtual_path)
        self.status_message.emit(f"Copied path: {virtual_path}")

    @Slot(QPoint)
    def _on_context_menu(self, position: QPoint) -> None:
        """Display the comparison context menu at the requested viewport position."""
        index = self._diff_view.indexAt(position)
        entry = self._proxy_model.entry_from_proxy_index(index)
        menu = self.build_context_menu(entry)
        menu.exec(self._diff_view.viewport().mapToGlobal(position))

    @Slot(QModelIndex, QModelIndex)
    def _on_current_changed(
        self,
        current: QModelIndex,
        _previous: QModelIndex,
    ) -> None:
        """Load asynchronous Base and Target previews for the selected diff row."""
        entry = self._proxy_model.entry_from_proxy_index(current)
        self._current_entry = entry
        self.cancel_pending_work()
        self._last_preview_result = None
        self._last_preview_registration = None

        if entry is None:
            self._preview_entry_label.setText("Inline Preview")
            self._show_summary_placeholder()
            return

        self._preview_entry_label.setText(f"{entry.name}  ({entry.status.value})")
        registration = self._preview_registry.resolve(entry.extension)
        self._show_placeholder(
            f"Loading {registration.display_name} for '{entry.name}'...",
        )

        base_sess = self._base_session if entry.status != DiffStatus.ADDED else None
        target_sess = (
            self._target_session if entry.status != DiffStatus.REMOVED else None
        )
        base_entry_meta = (
            ArchiveEntryInfo(
                name=entry.name,
                size=entry.base_size or 0,
                offset=entry.base_offset or 0,
            )
            if base_sess is not None
            else None
        )
        target_entry_meta = (
            ArchiveEntryInfo(
                name=entry.name,
                size=entry.target_size or 0,
                offset=entry.target_offset or 0,
            )
            if target_sess is not None
            else None
        )

        job = ReadDiffPreviewJob(
            entry.name,
            registration.max_bytes,
            base_session=base_sess,
            target_session=target_sess,
            base_entry=base_entry_meta,
            target_entry=target_entry_meta,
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

    def _render_loaded_preview(
        self,
        entry: DiffEntryInfo,
        registration: PreviewRegistration,
        result: ReadDiffPreviewResult,
    ) -> None:
        """Populate either the side-by-side panes or the unified diff editor."""
        if self._preview_mode == "unified":
            self._disconnect_scroll_sync()
            if not registration.supports_text_diff:
                self._unified_banner.clear()
                self._unified_banner.setVisible(False)
                self._unified_editor.setPlainText(
                    "Unified diff is available for text entries only. "
                    "Switch to Side-by-Side to inspect binary hex previews.",
                )
                self._preview_stack.setCurrentWidget(self._unified_page)
                return

            truncated = bool(
                (result.base_payload is not None and result.base_payload.truncated)
                or (
                    result.target_payload is not None
                    and result.target_payload.truncated
                ),
            )
            if truncated:
                self._unified_banner.setText(
                    "One or both sides were truncated to the preview memory cap; "
                    "unified diff covers only the loaded prefix.",
                )
                self._unified_banner.setVisible(True)
            else:
                self._unified_banner.clear()
                self._unified_banner.setVisible(False)

            diff_text = build_unified_text_diff(
                entry.name,
                self._summary.base_path.name,
                self._summary.target_path.name,
                result.base_payload,
                result.target_payload,
            )
            self._unified_editor.setPlainText(diff_text)
            self._preview_stack.setCurrentWidget(self._unified_page)
            return

        if result.base_payload is not None:
            base_meta = ArchiveEntryInfo(
                name=entry.name,
                size=entry.base_size or result.base_payload.total_size,
                offset=entry.base_offset or 0,
            )
            self._base_pane.show_payload(
                registration,
                base_meta,
                result.base_payload,
                result.base_prepared,
            )
        else:
            self._base_pane.show_placeholder("Not present in base archive (Added).")

        if result.target_payload is not None:
            target_meta = ArchiveEntryInfo(
                name=entry.name,
                size=entry.target_size or result.target_payload.total_size,
                offset=entry.target_offset or 0,
            )
            self._target_pane.show_payload(
                registration,
                target_meta,
                result.target_payload,
                result.target_prepared,
            )
        else:
            self._target_pane.show_placeholder(
                "Not present in target archive (Removed).",
            )

        self._preview_stack.setCurrentWidget(self._side_splitter)
        self._update_scroll_sync()

    def _disconnect_scroll_sync(self) -> None:
        """Disconnect any linked Base/Target vertical scrollbars."""
        if self._linked_scrollbars is None:
            return
        base_bar, target_bar = self._linked_scrollbars
        with contextlib.suppress(RuntimeError, TypeError):
            base_bar.valueChanged.disconnect(self._on_base_scroll_changed)
        with contextlib.suppress(RuntimeError, TypeError):
            target_bar.valueChanged.disconnect(self._on_target_scroll_changed)
        self._linked_scrollbars = None

    def set_theme(self, theme: str) -> None:
        """
        Update cached Base and Target preview viewers for `theme`.

        Parameters
        ----------
        theme : str
            Active theme identifier (``"dark"`` or ``"light"``).
        """
        self._base_pane.set_theme(theme)
        self._target_pane.set_theme(theme)

    def _update_scroll_sync(self) -> None:
        """Link Base and Target vertical scrollbars when both sides expose one."""
        self._disconnect_scroll_sync()
        if (
            self._preview_mode != "side_by_side"
            or not self._sync_scroll_checkbox.isChecked()
        ):
            return
        base_widget = self._base_pane.active_widget
        target_widget = self._target_pane.active_widget
        if not isinstance(base_widget, BasePreviewWidget) or not isinstance(
            target_widget,
            BasePreviewWidget,
        ):
            return
        base_bar = base_widget.vertical_scroll_bar()
        target_bar = target_widget.vertical_scroll_bar()
        if base_bar is None or target_bar is None:
            return
        base_bar.valueChanged.connect(self._on_base_scroll_changed)
        target_bar.valueChanged.connect(self._on_target_scroll_changed)
        self._linked_scrollbars = (base_bar, target_bar)

    @Slot(bool)
    def _on_sync_scroll_toggled(self, _checked: bool) -> None:
        """Reconnect or unlink synchronized scrolling when toggled by the user."""
        self._update_scroll_sync()

    @Slot(int)
    def _on_base_scroll_changed(self, value: int) -> None:
        """Mirror Base vertical scroll position into the Target text pane."""
        if self._syncing_scroll or self._linked_scrollbars is None:
            return
        _base_bar, target_bar = self._linked_scrollbars
        self._syncing_scroll = True
        try:
            target_bar.setValue(value)
        finally:
            self._syncing_scroll = False

    @Slot(int)
    def _on_target_scroll_changed(self, value: int) -> None:
        """Mirror Target vertical scroll position into the Base text pane."""
        if self._syncing_scroll or self._linked_scrollbars is None:
            return
        base_bar, _target_bar = self._linked_scrollbars
        self._syncing_scroll = True
        try:
            base_bar.setValue(value)
        finally:
            self._syncing_scroll = False

    @Slot(str, object)
    def _on_preview_succeeded(self, job_id: str, result: object) -> None:
        """Render the loaded diff preview if `job_id` still matches selection."""
        if job_id != self._active_preview_job_id:
            return
        registration = self._active_preview_registration
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None

        if (
            registration is None
            or not isinstance(result, ReadDiffPreviewResult)
            or self._current_entry is None
            or self._current_entry.name != result.entry_name
        ):
            return

        self._last_preview_result = result
        self._last_preview_registration = registration
        self._render_loaded_preview(self._current_entry, registration, result)

    @Slot(str, object)
    def _on_preview_failed(self, job_id: str, error: object) -> None:
        """Display a clean preview failure message for the active diff request."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None

        message = error.user_message if isinstance(error, ForgeError) else str(error)
        self._show_placeholder(f"Preview failed: {message}")

    @Slot(str, str)
    def _on_preview_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear tracking state if the active diff preview was cancelled."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        self._active_preview_registration = None


__all__ = [
    "DiffTab",
    "UnifiedDiffHighlighter",
    "build_unified_text_diff",
]
