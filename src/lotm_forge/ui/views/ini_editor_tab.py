"""
@file src/lotm_forge/ui/views/ini_editor_tab.py
@brief Structured 3-pane INI/INC AST editor tab with live formatted preview.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import (
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QFontDatabase, QTextCursor, QUndoStack
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.format_options import FormatPreset, IniFormatOptionsSpec
from lotm_forge.core.ini_document import (
    IniDiagnosticInfo,
    IniDocumentSession,
    IniNodeKind,
    IniNodeSnapshot,
    IniTreeItem,
)
from lotm_forge.core.ini_schema import AllowedDelimiterSpec, NodePath
from lotm_forge.core.pipeline import DiskOrigin, DocumentOrigin
from lotm_forge.core.session import ArchiveSessionProtocol
from lotm_forge.ui.commands.ini_commands import (
    EditBlockHeaderCommand,
    EditLeafNodeCommand,
    EditStatementCommand,
    FormatDocumentCommand,
    InsertNodeCommand,
    MoveNodeCommand,
    RemoveNodeCommand,
    RepairDocumentCommand,
)
from lotm_forge.ui.models.ini_ast_model import (
    IniAstColumn,
    IniAstFilterProxyModel,
    IniAstModel,
)
from lotm_forge.workers.ini_jobs import FormatIniJob, FormatIniResult
from lotm_forge.workers.job_manager import JobCategory, JobHandle, JobManager

from .previews.sage_highlighter import SageIniHighlighter

_PREVIEW_DEBOUNCE_MS = 150
_INSPECTOR_EMPTY = 0
_INSPECTOR_BLOCK = 1
_INSPECTOR_STATEMENT = 2
_INSPECTOR_INCLUDE = 3
_INSPECTOR_DEFINE = 4
_INSPECTOR_COMMENT = 5
_INSPECTOR_SCRIPT = 6


def _classify_statement_ref_kind(token: str) -> str:
    """Classify a statement token as `'str'` (`CATEGORY:Id`) or `'construct'`."""
    lowered = token.casefold()
    if ":" in token and not lowered.startswith(("http:", "https:")):
        cat, _, ident = token.partition(":")
        if cat and ident:
            return "str"
    return "construct"


def _origin_display_name(origin: DocumentOrigin) -> str:
    """Return short display filename for either disk or archive origins."""
    if isinstance(origin, DiskOrigin):
        return origin.file_path.name
    return origin.entry_name.rsplit("\\", 1)[-1]


def _origin_tooltip(origin: DocumentOrigin, *, detached: bool) -> str:
    """Format a descriptive tooltip for the editor tab."""
    if isinstance(origin, DiskOrigin):
        return str(origin.file_path)
    base = f"{origin.source_label} :: {origin.entry_name}"
    if detached:
        return f"{base} (Detached — use Save Copy As...)"
    return base


class IniEditorTab(QWidget):
    """
    Structured 3-pane INI/INC AST editor tab implementing `WorkspaceTabProtocol`.

    Parameters
    ----------
    session : IniDocumentSession
        Parsed INI/INC session backing this editor tab.
    origin : DocumentOrigin
        Disk or archive/overlay origin descriptor.
    job_manager : JobManager
        Shared background worker manager used for off-thread `FormatIniJob` runs.
    format_options : IniFormatOptionsSpec | None, default=None
        Initial formatting specification (defaults to lossless `PRESERVE`).
    initial_preview_text : str | None, default=None
        Optional worker-rendered initial preview text to avoid duplicate UI-thread
        formatting when opening a document.
    initial_diagnostics : tuple[IniDiagnosticInfo, ...] | None, default=None
        Optional worker-computed initial diagnostics to avoid duplicate UI-thread
        validation when opening a document.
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
    find_references_requested : Signal(str, str, str)
        Emitted with ``(kind, query, qualifier)`` to trace symbol references.
    go_to_definition_requested : Signal(str, str, str)
        Emitted with ``(kind, query, qualifier)`` to jump to a definition.
    """

    dirty_changed = Signal(bool)
    title_changed = Signal(str)
    status_message = Signal(str)
    format_options_requested = Signal()
    find_references_requested = Signal(str, str, str)
    go_to_definition_requested = Signal(str, str, str)

    def __init__(
        self,
        session: IniDocumentSession,
        origin: DocumentOrigin,
        job_manager: JobManager,
        *,
        format_options: IniFormatOptionsSpec | None = None,
        initial_preview_text: str | None = None,
        initial_diagnostics: tuple[IniDiagnosticInfo, ...] | None = None,
        theme: str = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._origin: DocumentOrigin = origin
        self._job_manager = job_manager
        self._format_options = (
            format_options if format_options is not None else IniFormatOptionsSpec()
        )
        self._initial_preview_text = initial_preview_text
        self._theme = "light" if theme == "light" else "dark"
        self._detached = False
        self._reverted_to_original = False
        self._reverting = False
        self._revision = 0
        self._selected_path: NodePath | None = None
        self._updating_preset_combo = False
        self._diagnostics: tuple[IniDiagnosticInfo, ...] = ()

        self._active_preview_job_id: str | None = None
        self._active_preview_handle: JobHandle | None = None
        self._active_format_job_id: str | None = None
        self._active_format_handle: JobHandle | None = None
        self._pending_format_before_bytes: bytes | None = None

        self._undo_stack = QUndoStack(self)
        self._undo_stack.indexChanged.connect(self._on_undo_index_changed)
        self._undo_stack.cleanChanged.connect(self._on_clean_changed)

        self._model = IniAstModel(session, parent=self)
        self._model.move_requested.connect(self._on_model_move_requested)
        self._proxy_model = IniAstFilterProxyModel(parent=self)
        self._proxy_model.setSourceModel(self._model)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(_PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._start_preview_format_job)

        self._build_ui()
        self._refresh_encoding_label()
        if initial_diagnostics is not None:
            self._apply_diagnostics(initial_diagnostics)
        else:
            self._refresh_diagnostics()
        self._sync_preset_combo()

    @property
    def session(self) -> IniDocumentSession:
        """Underlying pure-Python `IniDocumentSession`."""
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
    def model(self) -> IniAstModel:
        """Qt AST tree model bound to this editor."""
        return self._model

    @property
    def proxy_model(self) -> IniAstFilterProxyModel:
        """Recursive filter proxy model bound to the outline tree view."""
        return self._proxy_model

    @property
    def tree_view(self) -> QTreeView:
        """Outline `QTreeView` widget."""
        return self._tree_view

    @property
    def preview_editor(self) -> QPlainTextEdit:
        """Live syntax-highlighted formatted preview widget."""
        return self._preview_editor

    @property
    def format_options(self) -> IniFormatOptionsSpec:
        """Active formatting specification used for preview and Format Document."""
        return self._format_options

    @property
    def selected_path(self) -> NodePath | None:
        """Currently selected AST `NodePath`, or ``None``."""
        return self._selected_path

    @property
    def diagnostics(self) -> tuple[IniDiagnosticInfo, ...]:
        """Most recently computed document diagnostics."""
        return self._diagnostics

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
        Update syntax highlighter colors for `theme`.

        Parameters
        ----------
        theme : str
            Active application theme (``"dark"`` or ``"light"``).
        """
        self._theme = "light" if theme == "light" else "dark"
        self._highlighter.set_theme(self._theme)

    def set_format_options(self, options: IniFormatOptionsSpec) -> None:
        """
        Update active formatting options and schedule a live preview refresh.

        Parameters
        ----------
        options : IniFormatOptionsSpec
            New formatting specification to apply.
        """
        self._format_options = options
        self._sync_preset_combo()
        self._schedule_preview_refresh()

    def cancel_pending_work(self) -> None:
        """Stop debounce timers and cancel any active background format jobs."""
        self._preview_timer.stop()
        if self._active_preview_handle is not None:
            self._active_preview_handle.cancel()
        self._active_preview_job_id = None
        self._active_preview_handle = None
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
        options: IniFormatOptionsSpec | None = None,
    ) -> tuple[bytes, str | None]:
        """
        Serialize current AST bytes preserving source encoding and line endings.

        Parameters
        ----------
        options : IniFormatOptionsSpec | None, default=None
            Optional formatting override; defaults to lossless preservation (`None`).

        Returns
        -------
        tuple[bytes, str | None]
            Pair of `(encoded_bytes, encoding_warning)`.
        """
        return self._session.serialize_bytes(options=options)

    def apply_saved_session(
        self,
        fresh_session: IniDocumentSession,
        *,
        expected_revision: int,
    ) -> bool:
        """
        Swap in a freshly parsed post-save session if no newer edits occurred.

        Parameters
        ----------
        fresh_session : IniDocumentSession
            Re-parsed session returned by `SaveDocumentJob` for `StableVector` cleanup.
        expected_revision : int
            Document revision captured when `SaveDocumentJob` was submitted.

        Returns
        -------
        bool
            ``True`` if revisions matched and clean state was updated.
        """
        if expected_revision != self._revision:
            return False
        self._session = fresh_session
        self._reverted_to_original = False
        self._model.reset_from_session(fresh_session)
        self._undo_stack.setClean()
        self._refresh_encoding_label()
        self._refresh_diagnostics()
        self._reselect_or_clear()
        self._preview_editor.setPlainText(self._session.render(self._format_options))
        return True

    def mark_staged(
        self,
        staged_bytes: bytes | None = None,
        *,
        expected_revision: int,
    ) -> bool:
        """
        Mark archive-backed changes clean after staging into `StagedPatchStore`.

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
        self._refresh_diagnostics()
        self._reselect_or_clear()
        self._preview_editor.setPlainText(self._session.render(self._format_options))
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
        self._preview_timer.stop()
        self._reverted_to_original = True
        self._revision += 1
        self._refresh_encoding_label()
        self._refresh_diagnostics()
        self._selected_path = None
        self._inspector_stack.setCurrentIndex(_INSPECTOR_EMPTY)
        self._preview_editor.setPlainText(self._session.render(self._format_options))
        self.dirty_changed.emit(False)
        self.title_changed.emit(self.tab_title)
        self.status_message.emit(f"Reverted '{_origin_display_name(self._origin)}'.")

    def detach_to_save_copy_mode(self, reason: str) -> None:
        """
        Detach an archive-backed editor when its parent archive/overlay tab closes.

        Parameters
        ----------
        reason : str
            Human-readable explanation shown in the editor notice bar.
        """
        self._detached = True
        self._detached_label.setText(reason)
        self._detached_label.setVisible(True)
        self.title_changed.emit(self.tab_title)

    def request_format_document(
        self,
        options: IniFormatOptionsSpec | None = None,
    ) -> None:
        """
        Run `FormatIniJob` off-thread and push `FormatDocumentCommand` on completion.

        Parameters
        ----------
        options : IniFormatOptionsSpec | None, default=None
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
        job = FormatIniJob(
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

    def apply_repair(self, *, unsafe: bool = False) -> tuple[IniDiagnosticInfo, ...]:
        """
        Apply `ConstructFile.repair(unsafe=unsafe)` as a synchronous undo command.

        Parameters
        ----------
        unsafe : bool, default=False
            Whether potentially lossy structural repairs are enabled.

        Returns
        -------
        tuple[IniDiagnosticInfo, ...]
            Diagnostics describing repairs performed by `lotm.ini`.
        """
        try:
            before_bytes, after_bytes, repairs = self._session.preview_repair(
                unsafe=unsafe,
            )
        except ForgeError as exc:
            self.status_message.emit(f"Repair failed: {exc.user_message}")
            return ()
        if after_bytes != before_bytes:
            self._undo_stack.push(
                RepairDocumentCommand(self._model, before_bytes, after_bytes),
            )
            self.status_message.emit(
                f"Applied repair ({len(repairs)} diagnostic fix(es)).",
            )
        else:
            self.status_message.emit("No structural repairs were necessary.")
        return repairs

    def select_path(self, path: NodePath) -> None:
        """Select `path` in the outline tree view and populate the inspector."""
        proxy_idx = self._proxy_model.proxy_index_for_path(path)
        if not proxy_idx.isValid():
            return
        parent = proxy_idx.parent()
        while parent.isValid():
            self._tree_view.expand(parent)
            parent = parent.parent()
        flags = (
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows
        )
        self._tree_view.selectionModel().setCurrentIndex(proxy_idx, flags)
        self._tree_view.scrollTo(proxy_idx)

    def navigate_to_target(
        self,
        *,
        node_path: tuple[int, ...] | None = None,
        block_path: tuple[str, ...] = (),
        line: int | None = None,
        property_key: str | None = None,
    ) -> bool:
        """
        Navigate the outline tree and preview editor to an indexed target.

        Parameters
        ----------
        node_path : tuple[int, ...] | None, default=None
            Exact AST node path preferred when still valid.
        block_path : tuple[str, ...], default=()
            Fallback delimiter/argument chain when `node_path` shifted after edits.
        line : int | None, default=None
            Optional 1-based source line used to scroll the formatted preview pane.
        property_key : str | None, default=None
            Optional child statement key matched beneath a resolved `block_path`.

        Returns
        -------
        bool
            ``True`` if a matching node was selected or preview line was scrolled.
        """
        resolved_path: NodePath | None = None
        if node_path is not None:
            try:
                self._model.item_for_path(node_path)
                resolved_path = node_path
            except ForgeError:
                resolved_path = None

        if resolved_path is None and block_path:
            resolved_path = self._find_path_by_block_path(
                block_path,
                property_key=property_key,
            )

        if resolved_path is None and line is not None and line > 0:
            resolved_path = self._find_path_by_line(line)

        if resolved_path is not None:
            proxy_idx = self._proxy_model.proxy_index_for_path(resolved_path)
            if not proxy_idx.isValid() and self._search_input.text():
                self._search_input.clear()
            self.select_path(resolved_path)

        scrolled = False
        if line is not None and line > 0:
            doc = self._preview_editor.document()
            if doc is not None:
                block = doc.findBlockByLineNumber(max(0, line - 1))
                if block.isValid():
                    cursor = QTextCursor(block)
                    self._preview_editor.setTextCursor(cursor)
                    self._preview_editor.centerCursor()
                    scrolled = True

        return resolved_path is not None or scrolled

    def _find_path_by_block_path(
        self,
        block_path: tuple[str, ...],
        *,
        property_key: str | None = None,
    ) -> NodePath | None:
        """Locate a node matching a case-insensitive block delimiter/args chain."""
        tokens = tuple(part.strip().casefold() for part in block_path if part.strip())
        if not tokens:
            return None

        def _matches_block(item: IniTreeItem, token: str) -> bool:
            if item.kind != IniNodeKind.BLOCK:
                return False
            header = " ".join(part for part in (item.delimiter, *item.args) if part)
            return (
                item.delimiter.casefold() == token
                or header.casefold() == token
                or (bool(item.args) and " ".join(item.args).casefold() == token)
            )

        def _walk(parent_path: NodePath, remaining: tuple[str, ...]) -> NodePath | None:
            parent_item = self._model.item_for_path(parent_path)
            for row, child in enumerate(parent_item.children):
                child_path = (*parent_path, row)
                if child.kind != IniNodeKind.BLOCK:
                    continue
                if _matches_block(child, remaining[0]):
                    next_remaining = remaining[1:]
                    args_key = " ".join(child.args).casefold()
                    if (
                        len(remaining) >= 2
                        and child.delimiter.casefold() == remaining[0]
                        and args_key
                        and args_key == remaining[1]
                    ):
                        next_remaining = remaining[2:]
                    if not next_remaining:
                        if property_key:
                            key_cf = property_key.casefold()
                            for c_row, sub in enumerate(child.children):
                                if sub.kind != IniNodeKind.STATEMENT:
                                    continue
                                try:
                                    stmt_key = self._session.snapshot_at(
                                        (*child_path, c_row),
                                    ).key
                                except ForgeError:
                                    continue
                                if stmt_key.casefold() == key_cf:
                                    return (*child_path, c_row)
                        return child_path
                    nested = _walk(child_path, next_remaining)
                    if nested is not None:
                        return nested
                nested_any = _walk(child_path, remaining)
                if nested_any is not None:
                    return nested_any
            return None

        try:
            return _walk((), tokens)
        except ForgeError:
            return None

    def _find_path_by_line(self, line: int) -> NodePath | None:
        """Locate the deepest node whose recorded line range covers `line`."""
        best: tuple[int, NodePath] | None = None

        def _walk(parent_path: NodePath) -> None:
            nonlocal best
            parent_item = self._model.item_for_path(parent_path)
            for row, child in enumerate(parent_item.children):
                child_path = (*parent_path, row)
                start = getattr(child, "source_line", 0) or 0
                if start == line:
                    best = (0, child_path)
                    return
                if start > 0:
                    dist = abs(start - line)
                    if best is None or dist < best[0]:
                        best = (dist, child_path)
                if child.kind == IniNodeKind.BLOCK:
                    _walk(child_path)

        try:
            _walk(())
        except ForgeError:
            return None
        return best[1] if best is not None else None

    def build_context_menu(self, path: NodePath | None) -> QMenu:
        """
        Build the schema-aware AST tree context menu for `path`.

        Parameters
        ----------
        path : NodePath | None
            Selected node path, or ``None`` for document-root actions.

        Returns
        -------
        QMenu
            Populated context menu ready to execute or inspect in tests.
        """
        menu = QMenu(self)
        target_parent: NodePath = ()
        is_block_selected = False
        if path is not None:
            item = self._model.item_for_path(path)
            is_block_selected = item.kind == IniNodeKind.BLOCK
            target_parent = path if is_block_selected else path[:-1]

        insert_row = len(self._model.item_for_path(target_parent).children)

        add_block_menu = menu.addMenu("Add Child Block")
        allowed_specs = self._model.validator.allowed_child_specs(
            self._session.delimiters,
            self._session.active_group,
            target_parent,
            self._session.tree_root,
            start_level=self._session.start_level,
        )
        for spec in allowed_specs[:25]:
            act = add_block_menu.addAction(spec.raw_token)
            act.triggered.connect(
                lambda _chk=False, sp=spec, pp=target_parent, r=insert_row: (
                    self._insert_block_from_spec(pp, r, sp)
                ),
            )
        if allowed_specs:
            add_block_menu.addSeparator()
        custom_act = add_block_menu.addAction("Custom Block...")
        custom_act.triggered.connect(
            lambda _chk=False, pp=target_parent, r=insert_row: (
                self._prompt_and_insert_custom_block(pp, r)
            ),
        )

        add_prop = menu.addAction("Add Property")
        add_prop.triggered.connect(
            lambda _chk=False, pp=target_parent, r=insert_row: self._insert_quick_node(
                pp,
                r,
                IniNodeSnapshot(IniNodeKind.STATEMENT, key="NewProperty", value="0"),
                "Add Property",
            ),
        )
        add_inc = menu.addAction("Add #include")
        add_inc.triggered.connect(
            lambda _chk=False, pp=target_parent, r=insert_row: self._insert_quick_node(
                pp,
                r,
                IniNodeSnapshot(IniNodeKind.INCLUDE, raw_path='"common.inc"'),
                "Add #include",
            ),
        )
        add_def = menu.addAction("Add #define")
        add_def.triggered.connect(
            lambda _chk=False, pp=target_parent, r=insert_row: self._insert_quick_node(
                pp,
                r,
                IniNodeSnapshot(IniNodeKind.DEFINE, text="#define NEW_MACRO 1"),
                "Add #define",
            ),
        )
        add_cmt = menu.addAction("Add Comment")
        add_cmt.triggered.connect(
            lambda _chk=False, pp=target_parent, r=insert_row: self._insert_quick_node(
                pp,
                r,
                IniNodeSnapshot(IniNodeKind.COMMENT, text="; Comment"),
                "Add Comment",
            ),
        )

        if path is not None:
            menu.addSeparator()
            dup_act = menu.addAction("Duplicate")
            dup_act.triggered.connect(
                lambda _chk=False, p=path: self._duplicate_node(p),
            )
            parent_children = len(self._model.item_for_path(path[:-1]).children)
            row = path[-1]
            move_up = menu.addAction("Move Up")
            move_up.setEnabled(row > 0)
            move_up.triggered.connect(
                lambda _chk=False, p=path: self._move_sibling(p, -1),
            )
            move_down = menu.addAction("Move Down")
            move_down.setEnabled(row + 1 < parent_children)
            move_down.triggered.connect(
                lambda _chk=False, p=path: self._move_sibling(p, 1),
            )
            menu.addSeparator()
            del_act = menu.addAction("Delete")
            del_act.triggered.connect(
                lambda _chk=False, p=path: self._delete_node(p),
            )
            self._append_workspace_nav_actions(menu, path)
        return menu

    def _append_workspace_nav_actions(self, menu: QMenu, path: NodePath) -> None:
        """Append context-sensitive workspace navigation actions for `path`."""
        try:
            snap = self._session.snapshot_at(path)
        except ForgeError:
            return

        if snap.kind == IniNodeKind.BLOCK:
            target = " ".join(snap.args) or snap.delimiter
            qualifier = snap.delimiter
            if target:
                menu.addSeparator()
                act = menu.addAction("Find All References")
                act.triggered.connect(
                    lambda _chk=False, q=target, qual=qualifier: (
                        self.find_references_requested.emit("construct", q, qual)
                    ),
                )
        elif snap.kind == IniNodeKind.DEFINE:
            parts = snap.text.strip().split()
            macro = (
                parts[1]
                if len(parts) >= 2 and parts[0].lower() == "#define"
                else (parts[0] if parts else "")
            )
            if macro:
                menu.addSeparator()
                act = menu.addAction("Find All References")
                act.triggered.connect(
                    lambda _chk=False, m=macro: self.find_references_requested.emit(
                        "define",
                        m,
                        "",
                    ),
                )
        elif snap.kind == IniNodeKind.INCLUDE:
            raw_inc = snap.raw_path.strip().strip('"').strip("'")
            if raw_inc:
                menu.addSeparator()
                open_act = menu.addAction("Open Included File")
                open_act.triggered.connect(
                    lambda _chk=False, p=raw_inc: self.go_to_definition_requested.emit(
                        "include",
                        p,
                        "",
                    ),
                )
                refs_act = menu.addAction("Find All References")
                refs_act.triggered.connect(
                    lambda _chk=False, p=raw_inc: self.find_references_requested.emit(
                        "include",
                        p,
                        "",
                    ),
                )
        elif snap.kind == IniNodeKind.STATEMENT:
            tokens = [
                tok.strip(",;\"'") for tok in snap.value.split() if tok.strip(",;\"'")
            ]
            # Pick the most likely construct reference token (skip slot keywords).
            candidate = next(
                (
                    tok
                    for tok in tokens
                    if tok.upper() not in {"PRIMARY", "SECONDARY", "TERTIARY"}
                ),
                "",
            )
            if candidate:
                ref_kind = _classify_statement_ref_kind(candidate)
                menu.addSeparator()
                def_act = menu.addAction("Go to Definition")
                def_act.triggered.connect(
                    lambda _chk=False, k=ref_kind, c=candidate: (
                        self.go_to_definition_requested.emit(k, c, "")
                    ),
                )
                refs_act = menu.addAction("Find All References")
                refs_act.triggered.connect(
                    lambda _chk=False, k=ref_kind, c=candidate: (
                        self.find_references_requested.emit(k, c, "")
                    ),
                )

    def _build_ui(self) -> None:
        """Construct the toolbar, diagnostics banner, and 3-pane AST splitter."""
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Editor toolbar bar.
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

        self._repair_btn = QPushButton("Repair...", toolbar_frame)
        self._repair_btn.clicked.connect(lambda: self.apply_repair(unsafe=False))

        self._encoding_label = QLabel(toolbar_frame)
        self._encoding_label.setObjectName("editorEncodingLabel")

        tb_layout.addWidget(self._preset_combo)
        tb_layout.addWidget(self._format_opts_btn)
        tb_layout.addWidget(self._format_doc_btn)
        tb_layout.addWidget(self._repair_btn)
        tb_layout.addStretch(1)
        tb_layout.addWidget(self._encoding_label)
        root.addWidget(toolbar_frame)

        # Detached parent notice (only shown when archive/overlay tab closes).
        self._detached_label = QLabel(self)
        self._detached_label.setObjectName("previewTruncationBanner")
        self._detached_label.setWordWrap(True)
        self._detached_label.setVisible(False)
        root.addWidget(self._detached_label)

        # Collapsible diagnostics banner.
        self._diag_banner = QFrame(self)
        self._diag_banner.setObjectName("iniDiagnosticsBanner")
        diag_layout = QVBoxLayout(self._diag_banner)
        diag_layout.setContentsMargins(8, 4, 8, 4)
        diag_layout.setSpacing(4)
        diag_header = QHBoxLayout()
        self._diag_summary_label = QLabel(self._diag_banner)
        self._diag_details = QPlainTextEdit(self._diag_banner)
        self._diag_details.setReadOnly(True)
        self._diag_details.setMaximumHeight(90)
        self._diag_details.setVisible(False)
        self._diag_toggle_btn = QPushButton("Details", self._diag_banner)
        self._diag_toggle_btn.setCheckable(True)
        self._diag_toggle_btn.toggled.connect(self._diag_details.setVisible)
        diag_header.addWidget(self._diag_summary_label, stretch=1)
        diag_header.addWidget(self._diag_toggle_btn)
        diag_layout.addLayout(diag_header)
        diag_layout.addWidget(self._diag_details)
        self._diag_banner.setVisible(False)
        root.addWidget(self._diag_banner)

        # Main 3-pane splitter: AST Tree | Inspector | Live Highlighted Preview.
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # Pane 1: Outline tree.
        tree_pane = QWidget(splitter)
        tree_layout = QVBoxLayout(tree_pane)
        tree_layout.setContentsMargins(0, 0, 0, 0)
        tree_layout.setSpacing(4)

        self._search_input = QLineEdit(tree_pane)
        self._search_input.setPlaceholderText("Search blocks, properties, comments...")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._proxy_model.set_search_query)

        self._tree_view = QTreeView(tree_pane)
        self._tree_view.setModel(self._proxy_model)
        self._tree_view.setAlternatingRowColors(True)
        self._tree_view.setUniformRowHeights(True)
        self._tree_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection,
        )
        self._tree_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._tree_view.setDragEnabled(True)
        self._tree_view.setAcceptDrops(True)
        self._tree_view.setDropIndicatorShown(True)
        self._tree_view.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove,
        )
        self._tree_view.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu,
        )
        self._tree_view.customContextMenuRequested.connect(self._on_context_menu)
        self._tree_view.header().setSectionResizeMode(
            IniAstColumn.NAME,
            QHeaderView.ResizeMode.Stretch,
        )
        self._tree_view.selectionModel().currentChanged.connect(
            self._on_tree_current_changed,
        )
        tree_layout.addWidget(self._search_input)
        tree_layout.addWidget(self._tree_view, stretch=1)

        # Pane 2: Context-sensitive inspector.
        self._inspector_stack = QStackedWidget(splitter)
        self._build_inspector_pages()

        # Pane 3: Live formatted preview.
        self._preview_editor = QPlainTextEdit(splitter)
        self._preview_editor.setReadOnly(True)
        self._preview_editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._preview_editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )
        self._highlighter = SageIniHighlighter(
            self._preview_editor.document(),
            theme=self._theme,
        )

        splitter.addWidget(tree_pane)
        splitter.addWidget(self._inspector_stack)
        splitter.addWidget(self._preview_editor)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 4)
        root.addWidget(splitter, stretch=1)
        initial_text = (
            self._initial_preview_text
            if self._initial_preview_text is not None
            else self._session.render(self._format_options)
        )
        self._preview_editor.setPlainText(initial_text)
        self._tree_view.expandToDepth(1)

    def _build_inspector_pages(self) -> None:
        """Create all 7 stacked inspector forms for INI AST node kinds."""
        empty = QLabel("Select a node in the outline tree to inspect or edit it.")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setWordWrap(True)
        self._inspector_stack.addWidget(empty)

        # Block header inspector + direct properties table.
        block_page = QWidget(self._inspector_stack)
        blk_vbox = QVBoxLayout(block_page)
        blk_form = QFormLayout()
        self._blk_property = QLineEdit(block_page)
        self._blk_delimiter = QLineEdit(block_page)
        self._blk_has_equals = QCheckBox("Use '=' in header", block_page)
        self._blk_args = QLineEdit(block_page)
        self._blk_end_token = QLineEdit(block_page)
        self._blk_comment = QLineEdit(block_page)
        self._blk_header_comment = QLineEdit(block_page)
        self._blk_end_comment = QLineEdit(block_page)
        blk_form.addRow("Property:", self._blk_property)
        blk_form.addRow("Delimiter:", self._blk_delimiter)
        blk_form.addRow("", self._blk_has_equals)
        blk_form.addRow("Arguments:", self._blk_args)
        blk_form.addRow("End Token:", self._blk_end_token)
        blk_form.addRow("Comment:", self._blk_comment)
        blk_form.addRow("Header Comment:", self._blk_header_comment)
        blk_form.addRow("End Comment:", self._blk_end_comment)
        self._apply_block_btn = QPushButton("Apply Block Header", block_page)
        self._apply_block_btn.clicked.connect(self._apply_block_inspector)
        self._block_props_table = QTableWidget(0, 2, block_page)
        self._block_props_table.setHorizontalHeaderLabels(["Property", "Value"])
        self._block_props_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers,
        )
        self._block_props_table.verticalHeader().setVisible(False)
        self._block_props_table.horizontalHeader().setSectionResizeMode(
            1,
            QHeaderView.ResizeMode.Stretch,
        )
        blk_vbox.addLayout(blk_form)
        blk_vbox.addWidget(self._apply_block_btn)
        blk_vbox.addWidget(QLabel("Direct Properties:", block_page))
        blk_vbox.addWidget(self._block_props_table, stretch=1)
        self._inspector_stack.addWidget(block_page)

        # Statement inspector.
        stmt_page = QWidget(self._inspector_stack)
        stmt_vbox = QVBoxLayout(stmt_page)
        stmt_form = QFormLayout()
        self._stmt_key = QLineEdit(stmt_page)
        self._stmt_has_equals = QCheckBox("Use '='", stmt_page)
        self._stmt_value = QLineEdit(stmt_page)
        self._stmt_comment = QLineEdit(stmt_page)
        stmt_form.addRow("Key:", self._stmt_key)
        stmt_form.addRow("", self._stmt_has_equals)
        stmt_form.addRow("Value:", self._stmt_value)
        stmt_form.addRow("Comment:", self._stmt_comment)
        self._apply_stmt_btn = QPushButton("Apply Property", stmt_page)
        self._apply_stmt_btn.clicked.connect(self._apply_statement_inspector)
        stmt_vbox.addLayout(stmt_form)
        stmt_vbox.addWidget(self._apply_stmt_btn)
        stmt_vbox.addStretch(1)
        self._inspector_stack.addWidget(stmt_page)

        # Include inspector.
        inc_page = QWidget(self._inspector_stack)
        inc_vbox = QVBoxLayout(inc_page)
        inc_form = QFormLayout()
        self._inc_raw_path = QLineEdit(inc_page)
        self._inc_comment = QLineEdit(inc_page)
        inc_form.addRow("#include Path:", self._inc_raw_path)
        inc_form.addRow("Comment:", self._inc_comment)
        self._apply_inc_btn = QPushButton("Apply #include", inc_page)
        self._apply_inc_btn.clicked.connect(self._apply_include_inspector)
        inc_vbox.addLayout(inc_form)
        inc_vbox.addWidget(self._apply_inc_btn)
        inc_vbox.addStretch(1)
        self._inspector_stack.addWidget(inc_page)

        # Define inspector.
        def_page = QWidget(self._inspector_stack)
        def_vbox = QVBoxLayout(def_page)
        def_form = QFormLayout()
        self._def_text = QLineEdit(def_page)
        self._def_comment = QLineEdit(def_page)
        def_form.addRow("#define Text:", self._def_text)
        def_form.addRow("Comment:", self._def_comment)
        self._apply_def_btn = QPushButton("Apply #define", def_page)
        self._apply_def_btn.clicked.connect(self._apply_define_inspector)
        def_vbox.addLayout(def_form)
        def_vbox.addWidget(self._apply_def_btn)
        def_vbox.addStretch(1)
        self._inspector_stack.addWidget(def_page)

        # Comment inspector.
        cmt_page = QWidget(self._inspector_stack)
        cmt_vbox = QVBoxLayout(cmt_page)
        self._cmt_text = QPlainTextEdit(cmt_page)
        self._apply_cmt_btn = QPushButton("Apply Comment", cmt_page)
        self._apply_cmt_btn.clicked.connect(self._apply_comment_inspector)
        cmt_vbox.addWidget(QLabel("Comment Text:", cmt_page))
        cmt_vbox.addWidget(self._cmt_text, stretch=1)
        cmt_vbox.addWidget(self._apply_cmt_btn)
        self._inspector_stack.addWidget(cmt_page)

        # Script inspector.
        scr_page = QWidget(self._inspector_stack)
        scr_vbox = QVBoxLayout(scr_page)
        scr_form = QFormLayout()
        self._scr_name = QLineEdit(scr_page)
        self._scr_identifier = QLineEdit(scr_page)
        self._scr_end_token = QLineEdit(scr_page)
        scr_form.addRow("Start Token:", self._scr_name)
        scr_form.addRow("Identifier:", self._scr_identifier)
        scr_form.addRow("End Token:", self._scr_end_token)
        self._scr_content = QPlainTextEdit(scr_page)
        self._scr_content.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )
        self._apply_scr_btn = QPushButton("Apply Script", scr_page)
        self._apply_scr_btn.clicked.connect(self._apply_script_inspector)
        scr_vbox.addLayout(scr_form)
        scr_vbox.addWidget(QLabel("Script Body:", scr_page))
        scr_vbox.addWidget(self._scr_content, stretch=1)
        scr_vbox.addWidget(self._apply_scr_btn)
        self._inspector_stack.addWidget(scr_page)

    def _refresh_encoding_label(self) -> None:
        """Update the toolbar encoding and line-ending badge."""
        eol = "CRLF" if self._session.line_ending == "\r\n" else "LF"
        self._encoding_label.setText(f"{self._session.source_encoding}  |  {eol}")

    def _refresh_diagnostics(self) -> None:
        """Recompute diagnostics and toggle the collapsible diagnostics banner."""
        self._apply_diagnostics(self._session.diagnostics())

    def _apply_diagnostics(self, diagnostics: tuple[IniDiagnosticInfo, ...]) -> None:
        """Render pre-computed diagnostics into the collapsible diagnostics banner."""
        self._diagnostics = diagnostics
        if not self._diagnostics:
            self._diag_banner.setVisible(False)
            self._diag_details.clear()
            return
        count = len(self._diagnostics)
        noun = "diagnostic" if count == 1 else "diagnostics"
        self._diag_summary_label.setText(
            f"{count} INI {noun}: {self._diagnostics[0].message}",
        )
        lines = [
            f"Line {d.line}: [{d.severity}] {d.message}"
            if d.line > 0
            else f"[{d.severity}] {d.message}"
            for d in self._diagnostics
        ]
        self._diag_details.setPlainText("\n".join(lines))
        self._diag_banner.setVisible(True)

    def _sync_preset_combo(self) -> None:
        """Synchronize the toolbar preset dropdown with `self._format_options`."""
        self._updating_preset_combo = True
        try:
            if self._format_options == IniFormatOptionsSpec(
                indent=self._format_options.indent,
            ):
                self._preset_combo.setCurrentIndex(0)
            elif self._format_options == IniFormatOptionsSpec.canonical(
                indent=self._format_options.indent,
            ):
                self._preset_combo.setCurrentIndex(1)
            else:
                self._preset_combo.setCurrentIndex(2)
        finally:
            self._updating_preset_combo = False

    def _populate_inspector(self, path: NodePath | None) -> None:
        """Load `IniNodeSnapshot` fields into the matching inspector page."""
        self._selected_path = path
        if path is None:
            self._inspector_stack.setCurrentIndex(_INSPECTOR_EMPTY)
            return
        try:
            snap = self._session.snapshot_at(path)
        except ForgeError:
            self._selected_path = None
            self._inspector_stack.setCurrentIndex(_INSPECTOR_EMPTY)
            return

        if snap.kind == IniNodeKind.BLOCK:
            self._blk_property.setText(snap.property)
            self._blk_delimiter.setText(snap.delimiter)
            self._blk_has_equals.setChecked(snap.has_equals)
            self._blk_args.setText(" ".join(snap.args))
            self._blk_end_token.setText(snap.end_token)
            self._blk_comment.setText(snap.comment)
            self._blk_header_comment.setText(snap.header_comment)
            self._blk_end_comment.setText(snap.end_comment)
            stmts = [c for c in snap.children if c.kind == IniNodeKind.STATEMENT]
            self._block_props_table.setRowCount(len(stmts))
            for r, st in enumerate(stmts):
                self._block_props_table.setItem(r, 0, QTableWidgetItem(st.key))
                self._block_props_table.setItem(r, 1, QTableWidgetItem(st.value))
            self._inspector_stack.setCurrentIndex(_INSPECTOR_BLOCK)
        elif snap.kind == IniNodeKind.STATEMENT:
            self._stmt_key.setText(snap.key)
            self._stmt_has_equals.setChecked(snap.has_equals)
            self._stmt_value.setText(snap.value)
            self._stmt_comment.setText(snap.comment)
            self._inspector_stack.setCurrentIndex(_INSPECTOR_STATEMENT)
        elif snap.kind == IniNodeKind.INCLUDE:
            self._inc_raw_path.setText(snap.raw_path)
            self._inc_comment.setText(snap.comment)
            self._inspector_stack.setCurrentIndex(_INSPECTOR_INCLUDE)
        elif snap.kind == IniNodeKind.DEFINE:
            self._def_text.setText(snap.text)
            self._def_comment.setText(snap.comment)
            self._inspector_stack.setCurrentIndex(_INSPECTOR_DEFINE)
        elif snap.kind == IniNodeKind.COMMENT:
            self._cmt_text.setPlainText(snap.text)
            self._inspector_stack.setCurrentIndex(_INSPECTOR_COMMENT)
        else:
            self._scr_name.setText(snap.name)
            self._scr_identifier.setText(snap.identifier)
            self._scr_end_token.setText(snap.end_token)
            self._scr_content.setPlainText("\n".join(snap.content))
            self._inspector_stack.setCurrentIndex(_INSPECTOR_SCRIPT)

    def _reselect_or_clear(self) -> None:
        """Refresh the inspector for the previously selected path if still valid."""
        if self._selected_path is not None:
            try:
                self._model.item_for_path(self._selected_path)
                self._populate_inspector(self._selected_path)
                return
            except ForgeError:
                pass
        self._populate_inspector(None)

    def _schedule_preview_refresh(self) -> None:
        """Restart the 150 ms debounced live formatted preview timer."""
        self._preview_timer.start()

    @Slot()
    def _start_preview_format_job(self) -> None:
        """Submit a background `FormatIniJob` for the debounced preview pane."""
        if self._active_preview_handle is not None:
            self._active_preview_handle.cancel()
        try:
            raw_bytes, _warn = self._session.serialize_bytes()
        except ForgeError:
            return
        job = FormatIniJob(
            self._session.name,
            raw_bytes,
            self._format_options,
            self._revision,
            encoding=self._session.source_encoding,
            line_ending=self._session.line_ending,
            original_bytes=self._session.original_bytes,
            category=JobCategory.BACKGROUND,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_preview_format_succeeded, queued)
        job.signals.failed.connect(self._on_preview_format_failed, queued)
        job.signals.cancelled.connect(self._on_preview_format_cancelled, queued)
        self._active_preview_job_id = job.job_id
        try:
            self._active_preview_handle = self._job_manager.submit(job)
        except ForgeError:
            self._active_preview_job_id = None
            self._active_preview_handle = None

    @Slot(str, object)
    def _on_preview_format_succeeded(self, job_id: str, result: object) -> None:
        """Update the live preview buffer if the revision still matches."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None
        if isinstance(result, FormatIniResult) and result.revision == self._revision:
            self._preview_editor.setPlainText(result.formatted_text)

    @Slot(str, object)
    def _on_preview_format_failed(self, job_id: str, _error: object) -> None:
        """Clear preview job tracking if a background preview format fails."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None

    @Slot(str, str)
    def _on_preview_format_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear preview job tracking if a background preview format is cancelled."""
        if job_id != self._active_preview_job_id:
            return
        self._active_preview_job_id = None
        self._active_preview_handle = None

    @Slot(str, object)
    def _on_explicit_format_succeeded(self, job_id: str, result: object) -> None:
        """Push `FormatDocumentCommand` when an explicit format finishes cleanly."""
        if job_id != self._active_format_job_id:
            return
        before_bytes = self._pending_format_before_bytes
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None
        if (
            not isinstance(result, FormatIniResult)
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
                    f"Formatted INI document ({result.encoding_warning}).",
                )
            else:
                self.status_message.emit("Formatted INI document.")
        else:
            self.status_message.emit("Document is already formatted.")

    @Slot(str, object)
    def _on_explicit_format_failed(self, job_id: str, error: object) -> None:
        """Surface explicit formatting errors cleanly on the status bar."""
        if job_id != self._active_format_job_id:
            return
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None
        msg = error.user_message if isinstance(error, ForgeError) else str(error)
        self.status_message.emit(f"Format failed: {msg}")

    @Slot(str, str)
    def _on_explicit_format_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear tracking state if an explicit format job was cancelled."""
        if job_id != self._active_format_job_id:
            return
        self._active_format_job_id = None
        self._active_format_handle = None
        self._pending_format_before_bytes = None

    @Slot(int)
    def _on_undo_index_changed(self, _index: int) -> None:
        """Bump edit revision on every forward edit, undo, or redo."""
        if self._reverting:
            return
        self._revision += 1
        if self._undo_stack.count() > 0:
            self._reverted_to_original = False
        self._refresh_encoding_label()
        self._refresh_diagnostics()
        self._reselect_or_clear()
        self._schedule_preview_refresh()

    @Slot(bool)
    def _on_clean_changed(self, clean: bool) -> None:
        """Emit dirty and tab title updates when clean state changes."""
        self.dirty_changed.emit(not clean)
        self.title_changed.emit(self.tab_title)

    @Slot(int)
    def _on_preset_changed(self, index: int) -> None:
        """Switch between Preserve and Canonical formatting presets."""
        if self._updating_preset_combo:
            return
        preset_val = self._preset_combo.itemData(index)
        if preset_val == FormatPreset.PRESERVE.value:
            self.set_format_options(
                IniFormatOptionsSpec(indent=self._format_options.indent),
            )
        elif preset_val == FormatPreset.CANONICAL.value:
            self.set_format_options(
                IniFormatOptionsSpec.canonical(indent=self._format_options.indent),
            )

    @Slot(QModelIndex, QModelIndex)
    def _on_tree_current_changed(
        self,
        current: QModelIndex,
        _previous: QModelIndex,
    ) -> None:
        """Sync inspector page with newly selected tree node."""
        path = self._proxy_model.node_path_from_proxy_index(current)
        self._populate_inspector(path)

    @Slot(QPoint)
    def _on_context_menu(self, position: QPoint) -> None:
        """Show schema-aware AST actions at the clicked tree position."""
        idx = self._tree_view.indexAt(position)
        path = self._proxy_model.node_path_from_proxy_index(idx)
        menu = self.build_context_menu(path)
        menu.exec(self._tree_view.viewport().mapToGlobal(position))

    @Slot(object, object, int)
    def _on_model_move_requested(
        self,
        source_path: object,
        target_parent_path: object,
        target_row: int,
    ) -> None:
        """Execute drag-and-drop moves strictly through `QUndoStack`."""
        if not isinstance(source_path, tuple) or not isinstance(
            target_parent_path, tuple
        ):
            return
        reason = self._session.validate_move(
            source_path,
            target_parent_path,
            target_row,
        )
        if reason is None:
            reason = self._model.validator.validate_move(
                self._session.delimiters,
                self._session.active_group,
                self._session.tree_root,
                source_path,
                target_parent_path,
                target_row,
                start_level=self._session.start_level,
            )
        if reason is not None:
            self.status_message.emit(f"Cannot move node: {reason}")
            return
        cmd = MoveNodeCommand(
            self._model,
            source_path,
            target_parent_path,
            target_row,
        )
        self._undo_stack.push(cmd)
        self.select_path(cmd.moved_path)

    def _insert_block_from_spec(
        self,
        parent_path: NodePath,
        row: int,
        spec: AllowedDelimiterSpec,
    ) -> None:
        """Insert a new schema-permitted child block onto the undo stack."""
        snap = IniNodeSnapshot(
            IniNodeKind.BLOCK,
            property="NewProperty" if spec.is_structured_value else "",
            delimiter=spec.delimiter,
            has_equals=spec.expects_equals,
            expects_equals=spec.expects_equals,
            args=("NewBlock",) if not spec.is_structured_value else (),
            end_token="End",
        )
        self._insert_quick_node(parent_path, row, snap, f"Add {spec.delimiter}")

    def _prompt_and_insert_custom_block(
        self,
        parent_path: NodePath,
        row: int,
    ) -> None:
        """Prompt for a custom block keyword and insert it onto the undo stack."""
        delimiter, ok = QInputDialog.getText(
            self,
            "Add Custom Block",
            "Block delimiter keyword:",
        )
        cleaned = delimiter.strip()
        if not ok or not cleaned:
            return
        snap = IniNodeSnapshot(
            IniNodeKind.BLOCK,
            delimiter=cleaned,
            has_equals=False,
            end_token="End",
        )
        self._insert_quick_node(parent_path, row, snap, f"Add {cleaned}")

    def _insert_quick_node(
        self,
        parent_path: NodePath,
        row: int,
        snapshot: IniNodeSnapshot,
        label: str,
    ) -> None:
        """Push an `InsertNodeCommand` and select the inserted node."""
        cmd = InsertNodeCommand(self._model, parent_path, row, snapshot, label)
        self._undo_stack.push(cmd)
        self.select_path(cmd.inserted_path)

    def _duplicate_node(self, path: NodePath) -> None:
        """Duplicate the node subtree at `path` immediately below itself."""
        snap = self._session.snapshot_at(path)
        self._insert_quick_node(path[:-1], path[-1] + 1, snap, "Duplicate Node")

    def _move_sibling(self, path: NodePath, delta: int) -> None:
        """Move `path` up (`delta=-1`) or down (`delta=1`) within its parent."""
        parent_path = path[:-1]
        row = path[-1]
        target_row = row - 1 if delta < 0 else row + 2
        parent_count = len(self._model.item_for_path(parent_path).children)
        if target_row < 0 or target_row > parent_count:
            return
        cmd = MoveNodeCommand(self._model, path, parent_path, target_row)
        self._undo_stack.push(cmd)
        self.select_path(cmd.moved_path)

    def _delete_node(self, path: NodePath) -> None:
        """Push a `RemoveNodeCommand` deleting `path`."""
        self._undo_stack.push(RemoveNodeCommand(self._model, path))

    @Slot()
    def _apply_block_inspector(self) -> None:
        """Push `EditBlockHeaderCommand` from the block inspector fields."""
        if self._selected_path is None:
            return
        before = self._session.snapshot_at(self._selected_path)
        args = tuple(tok for tok in self._blk_args.text().split() if tok)
        after = IniNodeSnapshot(
            IniNodeKind.BLOCK,
            property=self._blk_property.text().strip(),
            delimiter=self._blk_delimiter.text().strip(),
            has_equals=self._blk_has_equals.isChecked(),
            args=args,
            comment=self._blk_comment.text(),
            header_comment=self._blk_header_comment.text(),
            end_token=self._blk_end_token.text().strip() or "End",
            end_comment=self._blk_end_comment.text(),
        )
        try:
            self._undo_stack.push(
                EditBlockHeaderCommand(self._model, self._selected_path, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)

    @Slot()
    def _apply_statement_inspector(self) -> None:
        """Push `EditStatementCommand` from the statement inspector fields."""
        if self._selected_path is None:
            return
        before = self._session.snapshot_at(self._selected_path)
        after = IniNodeSnapshot(
            IniNodeKind.STATEMENT,
            key=self._stmt_key.text().strip(),
            value=self._stmt_value.text().strip(),
            has_equals=self._stmt_has_equals.isChecked(),
            comment=self._stmt_comment.text(),
        )
        try:
            self._undo_stack.push(
                EditStatementCommand(self._model, self._selected_path, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)

    @Slot()
    def _apply_include_inspector(self) -> None:
        """Push `EditLeafNodeCommand` for an `#include` node."""
        if self._selected_path is None:
            return
        before = self._session.snapshot_at(self._selected_path)
        after = IniNodeSnapshot(
            IniNodeKind.INCLUDE,
            raw_path=self._inc_raw_path.text().strip(),
            comment=self._inc_comment.text(),
        )
        try:
            self._undo_stack.push(
                EditLeafNodeCommand(self._model, self._selected_path, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)

    @Slot()
    def _apply_define_inspector(self) -> None:
        """Push `EditLeafNodeCommand` for a `#define` node."""
        if self._selected_path is None:
            return
        before = self._session.snapshot_at(self._selected_path)
        after = IniNodeSnapshot(
            IniNodeKind.DEFINE,
            text=self._def_text.text().strip(),
            comment=self._def_comment.text(),
        )
        try:
            self._undo_stack.push(
                EditLeafNodeCommand(self._model, self._selected_path, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)

    @Slot()
    def _apply_comment_inspector(self) -> None:
        """Push `EditLeafNodeCommand` for a `CommentNode`."""
        if self._selected_path is None:
            return
        before = self._session.snapshot_at(self._selected_path)
        after = IniNodeSnapshot(
            IniNodeKind.COMMENT,
            text=self._cmt_text.toPlainText(),
        )
        try:
            self._undo_stack.push(
                EditLeafNodeCommand(self._model, self._selected_path, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)

    @Slot()
    def _apply_script_inspector(self) -> None:
        """Push `EditLeafNodeCommand` for a `ScriptNode`."""
        if self._selected_path is None:
            return
        before = self._session.snapshot_at(self._selected_path)
        content = tuple(self._scr_content.toPlainText().splitlines())
        after = IniNodeSnapshot(
            IniNodeKind.SCRIPT,
            name=self._scr_name.text().strip() or "BeginScript",
            identifier=self._scr_identifier.text().strip(),
            end_token=self._scr_end_token.text().strip() or "EndScript",
            content=content,
        )
        try:
            self._undo_stack.push(
                EditLeafNodeCommand(self._model, self._selected_path, before, after),
            )
        except ForgeError as exc:
            self.status_message.emit(exc.user_message)


__all__ = ["IniEditorTab"]
