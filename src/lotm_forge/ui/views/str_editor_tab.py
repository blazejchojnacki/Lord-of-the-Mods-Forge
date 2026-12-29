"""
@file src/lotm_forge/ui/views/str_editor_tab.py
@brief Virtualized table and inspector editor tab for `.str` localization files.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QPoint, Qt, Signal, Slot
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.format_options import FormatPreset, StrFormatOptionsSpec
from lotm_forge.core.pipeline import DiskOrigin, DocumentOrigin
from lotm_forge.core.session import ArchiveSessionProtocol
from lotm_forge.core.str_document import StrDocumentSession, StrEntrySnapshot
from lotm_forge.ui.commands.ini_commands import (
    EditStrEntryCommand,
    FormatDocumentCommand,
    InsertStrEntryCommand,
    MoveStrEntryCommand,
    RemoveStrEntryCommand,
)
from lotm_forge.ui.models.str_table_model import (
    StrColumn,
    StrFilterProxyModel,
    StrTableModel,
)
from lotm_forge.workers.ini_jobs import FormatStrJob, FormatStrResult
from lotm_forge.workers.job_manager import JobCategory, JobHandle, JobManager


def _format_str_key(category: str, identifier: str) -> str:
    """Format a `.str` entry key consistently with or without category."""
    return f"{category}:{identifier}" if category else identifier


def _origin_display_name(origin: DocumentOrigin) -> str:
    """Return short display filename for disk or archive origins."""
    if isinstance(origin, DiskOrigin):
        return origin.file_path.name
    return origin.entry_name.rsplit("\\", 1)[-1]


def _origin_tooltip(origin: DocumentOrigin, *, detached: bool) -> str:
    """Format a descriptive tooltip for the STR editor tab."""
    if isinstance(origin, DiskOrigin):
        return str(origin.file_path)
    base = f"{origin.source_label} :: {origin.entry_name}"
    if detached:
        return f"{base} (Detached — use Save Copy As...)"
    return base


class StrEditorTab(QWidget):
    """
    Virtualized `.str` localization editor tab implementing `WorkspaceTabProtocol`.

    Parameters
    ----------
    session : StrDocumentSession
        Parsed `.str` document session backing this editor tab.
    origin : DocumentOrigin
        Disk or archive/overlay origin descriptor.
    job_manager : JobManager
        Shared background worker manager used for off-thread `FormatStrJob` runs.
    format_options : StrFormatOptionsSpec | None, default=None
        Initial formatting specification (defaults to lossless `PRESERVE`).
    theme : str, default="dark"
        Initial theme identifier (``"dark"`` or ``"light"``).
    parent : QWidget | None, default=None
        Optional parent widget.

    Attributes
    ----------
    dirty_changed : Signal(bool)
        Emitted whenever the tab's dirty state transitions.
    title_changed : Signal(str)
        Emitted whenever `tab_title` changes (e.g., ``*`` dirty prefix).
    status_message : Signal(str)
        Emitted with transient status bar updates.
    format_options_requested : Signal()
        Emitted when the user clicks 'Format Options...' in the editor toolbar.
    find_references_requested : Signal(str)
        Emitted with the full `.str` key when requesting cross-file references.
    """

    dirty_changed = Signal(bool)
    title_changed = Signal(str)
    status_message = Signal(str)
    format_options_requested = Signal()
    find_references_requested = Signal(str)

    def __init__(
        self,
        session: StrDocumentSession,
        origin: DocumentOrigin,
        job_manager: JobManager,
        *,
        format_options: StrFormatOptionsSpec | None = None,
        theme: str = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._origin: DocumentOrigin = origin
        self._job_manager = job_manager
        self._format_options = (
            format_options if format_options is not None else StrFormatOptionsSpec()
        )
        self._theme = "light" if theme == "light" else "dark"
        self._detached = False
        self._reverted_to_original = False
        self._reverting = False
        self._revision = 0
        self._selected_row = -1
        self._updating_combos = False

        self._active_format_job_id: str | None = None
        self._active_format_handle: JobHandle | None = None
        self._pending_format_before_bytes: bytes | None = None

        self._undo_stack = QUndoStack(self)
        self._undo_stack.indexChanged.connect(self._on_undo_index_changed)
        self._undo_stack.cleanChanged.connect(self._on_clean_changed)

        self._model = StrTableModel(session, theme=self._theme, parent=self)
        self._proxy_model = StrFilterProxyModel(parent=self)
        self._proxy_model.setSourceModel(self._model)

        self._build_ui()
        self._refresh_encoding_label()
        self._refresh_banners_and_categories()
        self._sync_preset_combo()
        self._update_row_action_states()

    @property
    def session(self) -> StrDocumentSession:
        """Underlying pure-Python `StrDocumentSession`."""
        return self._session

    @property
    def origin(self) -> DocumentOrigin:
        """Disk or archive/overlay origin descriptor."""
        return self._origin

    @property
    def is_detached(self) -> bool:
        """Whether an archive-backed editor has been detached to Save Copy As mode."""
        return self._detached

    @property
    def is_reverted_to_original(self) -> bool:
        """Whether the buffer was explicitly reverted to `original_bytes`."""
        return self._reverted_to_original

    @property
    def revision(self) -> int:
        """Monotonic edit revision incremented on every undo-stack change."""
        return self._revision

    @property
    def model(self) -> StrTableModel:
        """Qt STR table model bound to this editor."""
        return self._model

    @property
    def proxy_model(self) -> StrFilterProxyModel:
        """Filter proxy model bound to the localization table view."""
        return self._proxy_model

    @property
    def table_view(self) -> QTableView:
        """Virtualized localization `QTableView`."""
        return self._table_view

    @property
    def format_options(self) -> StrFormatOptionsSpec:
        """Active STR formatting specification."""
        return self._format_options

    @property
    def selected_row(self) -> int:
        """Currently selected source row index, or ``-1``."""
        return self._selected_row

    @property
    def tab_title(self) -> str:
        """Tab title prefixed with ``*`` while unsaved/unstaged edits exist."""
        base = _origin_display_name(self._origin)
        return f"*{base}" if self.is_dirty else base

    @property
    def tab_tooltip(self) -> str:
        """Full origin tooltip for the workspace tab bar."""
        return _origin_tooltip(self._origin, detached=self._detached)

    @property
    def is_dirty(self) -> bool:
        """Whether the undo stack currently diverges from its clean save/stage state."""
        return not self._undo_stack.isClean()

    def owned_sessions(self) -> tuple[ArchiveSessionProtocol, ...]:
        """Editor tabs do not own `.big` archive sessions."""
        return ()

    def undo_stack(self) -> QUndoStack | None:
        """Return this tab's `QUndoStack` for `QUndoGroup` synchronization."""
        return self._undo_stack

    def set_theme(self, theme: str) -> None:
        """
        Update duplicate-key warning contrast for `theme`.

        Parameters
        ----------
        theme : str
            Active application theme (``"dark"`` or ``"light"``).
        """
        self._theme = "light" if theme == "light" else "dark"
        self._model.set_theme(self._theme)

    def set_format_options(self, options: StrFormatOptionsSpec) -> None:
        """
        Update active STR formatting options.

        Parameters
        ----------
        options : StrFormatOptionsSpec
            New STR formatting specification.
        """
        self._format_options = options
        self._sync_preset_combo()

    def cancel_pending_work(self) -> None:
        """Cancel any active background `FormatStrJob`."""
        if self._active_format_handle is not None:
            self._active_format_handle.cancel()
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None

    def release_resources(self) -> None:
        """Cancel pending work and release native AST nodes before destruction."""
        self.cancel_pending_work()
        self._reverting = True
        was_blocked = self._undo_stack.blockSignals(True)
        try:
            self._undo_stack.clear()
            self._session.clear()
            self._model.reset_from_session(self._session)
        finally:
            self._undo_stack.blockSignals(was_blocked)
            self._reverting = False

    def serialize_current_bytes(
        self,
        *,
        options: StrFormatOptionsSpec | None = None,
    ) -> tuple[bytes, str | None]:
        """
        Serialize current `.str` document bytes preserving encoding and line endings.

        Parameters
        ----------
        options : StrFormatOptionsSpec | None, default=None
            Optional formatting override; defaults to lossless preservation (`None`).

        Returns
        -------
        tuple[bytes, str | None]
            Pair of `(encoded_bytes, encoding_warning)`.
        """
        return self._session.serialize_bytes(options=options)

    def apply_saved_session(
        self,
        fresh_session: StrDocumentSession,
        *,
        expected_revision: int,
    ) -> bool:
        """
        Swap in a freshly parsed post-save session if no newer edits occurred.

        Parameters
        ----------
        fresh_session : StrDocumentSession
            Re-parsed session returned by `SaveDocumentJob`.
        expected_revision : int
            Document revision captured when `SaveDocumentJob` was submitted.

        Returns
        -------
        bool
            ``True`` if revisions matched and clean state was applied.
        """
        if expected_revision != self._revision:
            return False
        self._session = fresh_session
        self._reverted_to_original = False
        self._model.reset_from_session(fresh_session)
        self._undo_stack.setClean()
        self._refresh_encoding_label()
        self._refresh_banners_and_categories()
        self._refresh_selected_inspector()
        return True

    def mark_staged(
        self,
        staged_bytes: bytes | None = None,
        *,
        expected_revision: int,
    ) -> bool:
        """
        Mark archive-backed edits clean after staging into `StagedPatchStore`.

        Parameters
        ----------
        staged_bytes : bytes | None, default=None
            Optional replacement bytes (e.g., when codec fell back to UTF-8);
            when ``None``, reclaims retired `StableVector` slots via `.clone()`.
        expected_revision : int
            Document revision captured when staging started.

        Returns
        -------
        bool
            ``True`` if revisions matched and the tab was marked clean.
        """
        if expected_revision != self._revision:
            return False
        if staged_bytes is None:
            self._session.reclaim_retired()
        else:
            self._session.reload_from_bytes(staged_bytes, update_original=False)
            self._model.reset_from_session(self._session)
        self._reverted_to_original = False
        self._undo_stack.setClean()
        self._refresh_encoding_label()
        self._refresh_banners_and_categories()
        self._refresh_selected_inspector()
        return True

    def revert_to_original(self) -> None:
        """Reload `session.original_bytes`, clear undo history, and mark clean."""
        self.cancel_pending_work()
        self._reverting = True
        try:
            self._session.reload_from_bytes(
                self._session.original_bytes,
                update_original=False,
            )
            self._model.reset_from_session(self._session)
            self._undo_stack.clear()
        finally:
            self._reverting = False
        self._reverted_to_original = True
        self._revision += 1
        self._selected_row = -1
        self._refresh_encoding_label()
        self._refresh_banners_and_categories()
        self._populate_inspector(-1)
        self._update_row_action_states()
        self.dirty_changed.emit(False)
        self.title_changed.emit(self.tab_title)
        self.status_message.emit(f"Reverted '{_origin_display_name(self._origin)}'.")

    def detach_to_save_copy_mode(self, reason: str) -> None:
        """
        Detach an archive-backed editor when its parent archive/overlay tab closes.

        Parameters
        ----------
        reason : str
            Human-readable notice shown above the table.
        """
        self._detached = True
        self._detached_label.setText(reason)
        self._detached_label.setVisible(True)
        self.title_changed.emit(self.tab_title)

    def request_format_document(
        self,
        options: StrFormatOptionsSpec | None = None,
    ) -> None:
        """
        Run `FormatStrJob` off-thread and push `FormatDocumentCommand` on completion.

        Parameters
        ----------
        options : StrFormatOptionsSpec | None, default=None
            Optional explicit formatting options; defaults to active `format_options`.
        """
        target_opts = options if options is not None else self._format_options
        if self._active_format_handle is not None:
            self._active_format_handle.cancel()
        try:
            raw_bytes, _warn = self._session.serialize_bytes()
        except ForgeError as exc:
            self.status_message.emit(f"Format failed: {exc.user_message}")
            return
        job = FormatStrJob(
            self._session.name,
            raw_bytes,
            target_opts,
            self._revision,
            encoding=self._session.source_encoding,
            line_ending=self._session.line_ending,
            original_bytes=self._session.original_bytes,
            category=JobCategory.USER,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_explicit_format_succeeded, queued)
        job.signals.failed.connect(self._on_explicit_format_failed, queued)
        job.signals.cancelled.connect(self._on_explicit_format_cancelled, queued)

        self._active_format_job_id = job.job_id
        self._pending_format_before_bytes = raw_bytes
        try:
            self._active_format_handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._active_format_job_id = None
            self._active_format_handle = None
            self._pending_format_before_bytes = None
            self.status_message.emit(f"Format failed: {exc.user_message}")

    def select_source_row(self, source_row: int) -> None:
        """Select `source_row` in the table view when visible in the proxy."""
        if source_row < 0 or source_row >= self._model.rowCount():
            return
        src_idx = self._model.index(source_row, StrColumn.CATEGORY)
        proxy_idx = self._proxy_model.mapFromSource(src_idx)
        if proxy_idx.isValid():
            self._table_view.selectRow(proxy_idx.row())
            self._table_view.scrollTo(proxy_idx)

    def navigate_to_target(
        self,
        *,
        entry_index: int | None = None,
        str_key: str | None = None,
    ) -> bool:
        """
        Select a localization entry by `entry_index` or case-insensitive `str_key`.

        Parameters
        ----------
        entry_index : int | None, default=None
            Preferred zero-based row index inside the model.
        str_key : str | None, default=None
            Optional full ``CATEGORY:Identifier`` key used as verification/fallback.

        Returns
        -------
        bool
            ``True`` if a matching row was located and selected.
        """
        target_row: int | None = None
        row_count = self._model.rowCount()
        key_cf = str_key.strip().casefold() if str_key else ""

        if entry_index is not None and 0 <= entry_index < row_count:
            entry = self._model.entry_at(entry_index)
            entry_key = _format_str_key(entry.category, entry.identifier).casefold()
            if not key_cf or entry_key == key_cf:
                target_row = entry_index

        if target_row is None and key_cf:
            for row in range(row_count):
                entry = self._model.entry_at(row)
                entry_key = _format_str_key(entry.category, entry.identifier).casefold()
                if entry_key == key_cf:
                    target_row = row
                    break

        if target_row is None:
            return False

        src_idx = self._model.index(target_row, StrColumn.CATEGORY)
        if not self._proxy_model.mapFromSource(src_idx).isValid():
            self._search_input.clear()
            self._category_combo.setCurrentIndex(0)
            self._dups_only_cb.setChecked(False)
        self.select_source_row(target_row)
        return True

    def build_context_menu(self, source_row: int) -> QMenu:
        """
        Build the table context menu for `source_row`.

        Parameters
        ----------
        source_row : int
            Zero-based source model row index.

        Returns
        -------
        QMenu
            Populated context menu exposing **Find All References** for valid rows.
        """
        menu = QMenu(self)
        if 0 <= source_row < self._model.rowCount():
            entry = self._model.entry_at(source_row)
            full_key = _format_str_key(entry.category, entry.identifier)
            if full_key:
                refs_act = menu.addAction("Find All References")
                refs_act.triggered.connect(
                    lambda _chk=False, key=full_key: (
                        self.find_references_requested.emit(key)
                    ),
                )
        return menu

    def _build_ui(self) -> None:
        """Construct the toolbar, filter bar, virtualized table, and entry inspector."""
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Toolbar bar.
        toolbar_frame = QFrame(self)
        toolbar_frame.setObjectName("editorToolbar")
        tb_layout = QHBoxLayout(toolbar_frame)
        tb_layout.setContentsMargins(8, 4, 8, 4)
        tb_layout.setSpacing(6)

        tb_layout.addWidget(QLabel("Format:", toolbar_frame))
        self._preset_combo = QComboBox(toolbar_frame)
        self._preset_combo.addItem("Preserve", FormatPreset.PRESERVE.value)
        self._preset_combo.addItem("Canonical", FormatPreset.CANONICAL.value)
        self._preset_combo.addItem("Custom", "custom")
        self._preset_combo.currentIndexChanged.connect(self._on_preset_changed)

        self._format_opts_btn = QPushButton("Format Options...", toolbar_frame)
        self._format_opts_btn.clicked.connect(self.format_options_requested.emit)

        self._format_doc_btn = QPushButton("Format Document", toolbar_frame)
        self._format_doc_btn.clicked.connect(lambda: self.request_format_document())

        self._duplicate_badge = QLabel(toolbar_frame)
        self._duplicate_badge.setObjectName("strDuplicateBadge")
        self._duplicate_badge.setVisible(False)

        self._encoding_label = QLabel(toolbar_frame)
        self._encoding_label.setObjectName("editorEncodingLabel")

        tb_layout.addWidget(self._preset_combo)
        tb_layout.addWidget(self._format_opts_btn)
        tb_layout.addWidget(self._format_doc_btn)
        tb_layout.addWidget(self._duplicate_badge)
        tb_layout.addStretch(1)
        tb_layout.addWidget(self._encoding_label)
        root.addWidget(toolbar_frame)

        # Detached parent notice.
        self._detached_label = QLabel(self)
        self._detached_label.setObjectName("previewTruncationBanner")
        self._detached_label.setWordWrap(True)
        self._detached_label.setVisible(False)
        root.addWidget(self._detached_label)

        # Parse errors banner (when StrDocument.errors is non-empty).
        self._errors_banner = QFrame(self)
        self._errors_banner.setObjectName("iniDiagnosticsBanner")
        err_layout = QVBoxLayout(self._errors_banner)
        err_layout.setContentsMargins(8, 4, 8, 4)
        self._errors_label = QLabel(self._errors_banner)
        self._errors_label.setWordWrap(True)
        err_layout.addWidget(self._errors_label)
        self._errors_banner.setVisible(False)
        root.addWidget(self._errors_banner)

        # Filter & row-action bar.
        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(6)

        self._category_combo = QComboBox(self)
        self._category_combo.currentIndexChanged.connect(self._on_category_changed)

        self._search_input = QLineEdit(self)
        self._search_input.setPlaceholderText(
            "Filter by key, text, or comment...",
        )
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_search_changed)

        self._dups_only_cb = QCheckBox("Duplicates Only", self)
        self._dups_only_cb.toggled.connect(self._on_duplicates_only_toggled)

        self._add_btn = QPushButton("Add", self)
        self._add_btn.clicked.connect(self._on_add_entry)
        self._dup_btn = QPushButton("Duplicate", self)
        self._dup_btn.clicked.connect(self._on_duplicate_entry)
        self._up_btn = QPushButton("Move Up", self)
        self._up_btn.clicked.connect(lambda: self._on_move_entry(-1))
        self._down_btn = QPushButton("Move Down", self)
        self._down_btn.clicked.connect(lambda: self._on_move_entry(1))
        self._remove_btn = QPushButton("Delete", self)
        self._remove_btn.clicked.connect(self._on_remove_entry)

        filter_row.addWidget(QLabel("Category:", self))
        filter_row.addWidget(self._category_combo)
        filter_row.addWidget(self._search_input, stretch=1)
        filter_row.addWidget(self._dups_only_cb)
        filter_row.addWidget(self._add_btn)
        filter_row.addWidget(self._dup_btn)
        filter_row.addWidget(self._up_btn)
        filter_row.addWidget(self._down_btn)
        filter_row.addWidget(self._remove_btn)
        root.addLayout(filter_row)

        # Split workspace: TableView | Entry Inspector.
        splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter.setChildrenCollapsible(False)

        self._table_view = QTableView(splitter)
        self._table_view.setModel(self._proxy_model)
        self._table_view.setAlternatingRowColors(True)
        self._table_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._table_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._table_view.verticalHeader().setVisible(False)
        self._table_view.horizontalHeader().setSectionResizeMode(
            StrColumn.TEXT_PREVIEW,
            QHeaderView.ResizeMode.Stretch,
        )
        self._table_view.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu,
        )
        self._table_view.customContextMenuRequested.connect(self._on_context_menu)
        self._table_view.selectionModel().currentChanged.connect(
            self._on_table_current_changed,
        )

        inspector = QWidget(splitter)
        insp_layout = QVBoxLayout(inspector)
        insp_layout.setContentsMargins(0, 4, 0, 0)
        insp_layout.setSpacing(6)

        form = QFormLayout()
        self._cat_edit = QLineEdit(inspector)
        self._id_edit = QLineEdit(inspector)
        self._text_edit = QPlainTextEdit(inspector)
        self._text_edit.setMaximumHeight(90)
        self._text_edit.textChanged.connect(self._update_rendered_text_preview)
        self._rendered_preview = QLabel(inspector)
        self._rendered_preview.setWordWrap(True)
        self._comment_edit = QLineEdit(inspector)
        self._header_comment_edit = QLineEdit(inspector)
        self._end_token_edit = QLineEdit(inspector)
        self._end_comment_edit = QLineEdit(inspector)

        form.addRow("Category:", self._cat_edit)
        form.addRow("Identifier:", self._id_edit)
        form.addRow("Text (use \\n):", self._text_edit)
        form.addRow("Rendered Preview:", self._rendered_preview)
        form.addRow("Comment:", self._comment_edit)
        form.addRow("Header Comment:", self._header_comment_edit)
        form.addRow("End Token:", self._end_token_edit)
        form.addRow("End Comment:", self._end_comment_edit)

        self._apply_btn = QPushButton("Apply Entry", inspector)
        self._apply_btn.setEnabled(False)
        self._apply_btn.clicked.connect(self._on_apply_entry)

        insp_layout.addLayout(form)
        insp_layout.addWidget(self._apply_btn)

        splitter.addWidget(self._table_view)
        splitter.addWidget(inspector)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, stretch=1)

    def _refresh_encoding_label(self) -> None:
        """Update toolbar encoding and line-ending badge."""
        eol = "CRLF" if self._session.line_ending == "\r\n" else "LF"
        self._encoding_label.setText(f"{self._session.source_encoding}  |  {eol}")

    def _refresh_banners_and_categories(self) -> None:
        """Refresh duplicate badge, parse-error banner, and category dropdown."""
        dup_count = self._model.duplicate_key_count
        if dup_count > 0:
            noun = "duplicate key" if dup_count == 1 else "duplicate keys"
            self._duplicate_badge.setText(
                f"{dup_count} {noun} (later overrides earlier)",
            )
            self._duplicate_badge.setVisible(True)
        else:
            self._duplicate_badge.setVisible(False)

        if self._session.errors:
            self._errors_label.setText(
                f"{len(self._session.errors)} STR parse warning(s): "
                + "; ".join(self._session.errors[:3]),
            )
            self._errors_banner.setVisible(True)
        else:
            self._errors_banner.setVisible(False)

        self._updating_combos = True
        try:
            current_cat = self._proxy_model.category_filter
            self._category_combo.clear()
            self._category_combo.addItem("All Categories", "")
            for cat in self._model.categories:
                self._category_combo.addItem(cat, cat)
            match_idx = self._category_combo.findData(current_cat)
            self._category_combo.setCurrentIndex(match_idx if match_idx >= 0 else 0)
        finally:
            self._updating_combos = False

    def _sync_preset_combo(self) -> None:
        """Sync toolbar format preset dropdown with active `StrFormatOptionsSpec`."""
        self._updating_combos = True
        try:
            if self._format_options == StrFormatOptionsSpec(
                indent=self._format_options.indent,
            ):
                self._preset_combo.setCurrentIndex(0)
            elif self._format_options == StrFormatOptionsSpec.canonical(
                indent=self._format_options.indent,
            ):
                self._preset_combo.setCurrentIndex(1)
            else:
                self._preset_combo.setCurrentIndex(2)
        finally:
            self._updating_combos = False

    def _populate_inspector(self, row: int) -> None:
        """Load the STR entry at `row` into the inspector form."""
        self._selected_row = row
        if row < 0 or row >= self._model.rowCount():
            self._selected_row = -1
            self._cat_edit.clear()
            self._id_edit.clear()
            self._text_edit.clear()
            self._rendered_preview.clear()
            self._comment_edit.clear()
            self._header_comment_edit.clear()
            self._end_token_edit.clear()
            self._end_comment_edit.clear()
            self._apply_btn.setEnabled(False)
            return
        entry = self._model.entry_at(row)
        self._cat_edit.setText(entry.category)
        self._id_edit.setText(entry.identifier)
        self._text_edit.setPlainText(entry.text)
        self._comment_edit.setText(entry.comment)
        self._header_comment_edit.setText(entry.header_comment)
        self._end_token_edit.setText(entry.end_token)
        self._end_comment_edit.setText(entry.end_comment)
        self._apply_btn.setEnabled(True)
        self._update_rendered_text_preview()

    def _refresh_selected_inspector(self) -> None:
        """Refresh the inspector if the selected row is still in range."""
        if 0 <= self._selected_row < self._model.rowCount():
            self._populate_inspector(self._selected_row)
        else:
            self._populate_inspector(-1)
        self._update_row_action_states()

    def _update_row_action_states(self) -> None:
        """Enable or disable row controls based on selection and filter state."""
        has_sel = 0 <= self._selected_row < self._model.rowCount()
        can_reorder = (
            has_sel
            and not self._proxy_model.search_query
            and not self._proxy_model.category_filter
            and not self._proxy_model.duplicates_only
        )
        self._dup_btn.setEnabled(has_sel)
        self._remove_btn.setEnabled(has_sel)
        self._up_btn.setEnabled(can_reorder and self._selected_row > 0)
        self._down_btn.setEnabled(
            can_reorder and self._selected_row + 1 < self._model.rowCount(),
        )

    @Slot()
    def _update_rendered_text_preview(self) -> None:
        """Render literal ``\\n`` sequences as actual line breaks for previewing."""
        raw = self._text_edit.toPlainText()
        self._rendered_preview.setText(raw.replace("\\n", "\n"))

    @Slot(int)
    def _on_undo_index_changed(self, _index: int) -> None:
        """Increment edit revision and refresh banners/inspector on undo changes."""
        if self._reverting:
            return
        self._revision += 1
        if self._undo_stack.count() > 0:
            self._reverted_to_original = False
        self._refresh_encoding_label()
        self._refresh_banners_and_categories()
        self._refresh_selected_inspector()

    @Slot(bool)
    def _on_clean_changed(self, clean: bool) -> None:
        """Emit dirty and tab title updates when clean state changes."""
        self.dirty_changed.emit(not clean)
        self.title_changed.emit(self.tab_title)

    @Slot(int)
    def _on_preset_changed(self, index: int) -> None:
        """Switch between Preserve and Canonical STR formatting presets."""
        if self._updating_combos:
            return
        val = self._preset_combo.itemData(index)
        if val == FormatPreset.PRESERVE.value:
            self.set_format_options(
                StrFormatOptionsSpec(indent=self._format_options.indent),
            )
        elif val == FormatPreset.CANONICAL.value:
            self.set_format_options(
                StrFormatOptionsSpec.canonical(indent=self._format_options.indent),
            )

    @Slot(int)
    def _on_category_changed(self, index: int) -> None:
        """Apply selected category dropdown filter."""
        if self._updating_combos:
            return
        cat = self._category_combo.itemData(index)
        self._proxy_model.set_category_filter(cat if isinstance(cat, str) else "")
        self._update_row_action_states()

    @Slot(str)
    def _on_search_changed(self, query: str) -> None:
        """Update search filter and refresh reorder action enablement."""
        self._proxy_model.set_search_query(query)
        self._update_row_action_states()

    @Slot(bool)
    def _on_duplicates_only_toggled(self, enabled: bool) -> None:
        """Toggle duplicates-only filter and refresh reorder action enablement."""
        self._proxy_model.set_duplicates_only(enabled)
        self._update_row_action_states()

    @Slot(QPoint)
    def _on_context_menu(self, position: QPoint) -> None:
        """Display row context menu at the requested viewport coordinates."""
        proxy_idx = self._table_view.indexAt(position)
        source_row = self._proxy_model.source_row_from_proxy_index(proxy_idx)
        menu = self.build_context_menu(source_row)
        if menu.actions():
            menu.exec(self._table_view.viewport().mapToGlobal(position))

    @Slot(QModelIndex, QModelIndex)
    def _on_table_current_changed(
        self,
        current: QModelIndex,
        _previous: QModelIndex,
    ) -> None:
        """Populate inspector when the selected table row changes."""
        row = self._proxy_model.source_row_from_proxy_index(current)
        self._populate_inspector(row)
        self._update_row_action_states()

    @Slot()
    def _on_apply_entry(self) -> None:
        """Push `EditStrEntryCommand` from inspector fields."""
        if self._selected_row < 0 or self._selected_row >= self._model.rowCount():
            return
        raw_text = (
            self._text_edit.toPlainText().replace("\r\n", "\\n").replace("\n", "\\n")
        )
        before = self._model.entry_at(self._selected_row)
        after = StrEntrySnapshot(
            category=self._cat_edit.text().strip() or before.category,
            identifier=self._id_edit.text().strip() or before.identifier,
            text=raw_text,
            comment=self._comment_edit.text(),
            header_comment=self._header_comment_edit.text(),
            end_token=self._end_token_edit.text().strip() or "END",
            end_comment=self._end_comment_edit.text(),
        )
        try:
            self._undo_stack.push(
                EditStrEntryCommand(self._model, self._selected_row, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)

    @Slot()
    def _on_add_entry(self) -> None:
        """Insert a new localization entry at the end or below current selection."""
        row = (
            self._selected_row + 1
            if 0 <= self._selected_row < self._model.rowCount()
            else self._model.rowCount()
        )
        snap = StrEntrySnapshot(
            category="MISC",
            identifier=f"NewString_{row + 1}",
            text="New localization text",
        )
        cmd = InsertStrEntryCommand(self._model, row, snap)
        self._undo_stack.push(cmd)
        self.select_source_row(cmd.inserted_row)

    @Slot()
    def _on_duplicate_entry(self) -> None:
        """Duplicate the currently selected STR entry immediately below itself."""
        if self._selected_row < 0 or self._selected_row >= self._model.rowCount():
            return
        entry = self._model.entry_at(self._selected_row)
        copy = StrEntrySnapshot(
            category=entry.category,
            identifier=f"{entry.identifier}_Copy",
            text=entry.text,
            comment=entry.comment,
            header_comment=entry.header_comment,
            end_token=entry.end_token,
            end_comment=entry.end_comment,
        )
        cmd = InsertStrEntryCommand(
            self._model,
            self._selected_row + 1,
            copy,
            "Duplicate String Entry",
        )
        self._undo_stack.push(cmd)
        self.select_source_row(cmd.inserted_row)

    def _on_move_entry(self, delta: int) -> None:
        """Move selected entry up (`delta=-1`) or down (`delta=1`)."""
        if self._selected_row < 0:
            return
        target = self._selected_row + delta
        if target < 0 or target >= self._model.rowCount():
            return
        self._undo_stack.push(
            MoveStrEntryCommand(self._model, self._selected_row, target),
        )
        self.select_source_row(target)

    @Slot()
    def _on_remove_entry(self) -> None:
        """Remove the currently selected STR entry via `RemoveStrEntryCommand`."""
        if self._selected_row < 0 or self._selected_row >= self._model.rowCount():
            return
        self._undo_stack.push(RemoveStrEntryCommand(self._model, self._selected_row))

    @Slot(str, object)
    def _on_explicit_format_succeeded(self, job_id: str, result: object) -> None:
        """Push `FormatDocumentCommand` if revision still matches."""
        if job_id != self._active_format_job_id:
            return
        before_bytes = self._pending_format_before_bytes
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None
        if (
            not isinstance(result, FormatStrResult)
            or before_bytes is None
            or result.revision != self._revision
        ):
            return
        if result.formatted_bytes != before_bytes:
            self._undo_stack.push(
                FormatDocumentCommand(
                    self._model,
                    before_bytes,
                    result.formatted_bytes,
                ),
            )
            if result.encoding_warning:
                self.status_message.emit(
                    f"Formatted STR document ({result.encoding_warning}).",
                )
            else:
                self.status_message.emit("Formatted STR document.")
        else:
            self.status_message.emit("STR document is already formatted.")

    @Slot(str, object)
    def _on_explicit_format_failed(self, job_id: str, error: object) -> None:
        """Report formatting error on the status bar."""
        if job_id != self._active_format_job_id:
            return
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None
        msg = error.user_message if isinstance(error, ForgeError) else str(error)
        self.status_message.emit(f"Format failed: {msg}")

    @Slot(str, str)
    def _on_explicit_format_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear tracking state if explicit format job was cancelled."""
        if job_id != self._active_format_job_id:
            return
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None


__all__ = ["StrEditorTab"]
