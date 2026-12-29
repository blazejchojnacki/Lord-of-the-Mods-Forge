"""
@file src/lotm_forge/ui/controllers/workspace_controller.py
@brief Controller orchestrating workspace indexing, diagnostics, tracing, and jumps.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QFileDialog, QWidget
from shiboken6 import isValid as is_qt_object_valid

from lotm_forge.core.errors import ForgeError, WorkspaceError
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.paths import (
    is_same_or_nested_path,
    normalize_path_key,
    normalize_virtual_path,
    normalized_path_parts,
    resolve_path,
)
from lotm_forge.core.pipeline import ArchiveOrigin, DiskOrigin
from lotm_forge.core.session import ArchiveEntryInfo, BigArchiveSession
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.tree_builder import iter_node_files
from lotm_forge.core.workspace import (
    ConstructDeclarationInfo,
    ReferenceHit,
    SymbolKind,
    TraceReport,
    WorkspaceAnalysisSnapshot,
    WorkspaceIndexHandle,
    WorkspaceIndexService,
    WorkspaceProblem,
    WorkspaceScopeOptions,
    WorkspaceSymbolItem,
)
from lotm_forge.ui.dialogs.find_symbol_dialog import FindSymbolDialog, SymbolAction
from lotm_forge.ui.dialogs.resolve_load_order_dialog import (
    LoadOrderAction,
    ResolveLoadOrderDialog,
)
from lotm_forge.ui.dialogs.workspace_analysis_dialog import WorkspaceAnalysisDialog
from lotm_forge.ui.views.archive_tab import ArchiveTab
from lotm_forge.ui.views.ini_editor_tab import IniEditorTab
from lotm_forge.ui.views.overlay_tab import OverlayTab
from lotm_forge.ui.views.str_editor_tab import StrEditorTab
from lotm_forge.ui.views.workspace_folder_tab import WorkspaceFolderTab
from lotm_forge.ui.widgets.problems_dock import ProblemsDock
from lotm_forge.ui.widgets.references_dock import ReferencesDock
from lotm_forge.workers.job_manager import JobHandle, JobManager
from lotm_forge.workers.workspace_jobs import (
    AnalyzeWorkspaceJob,
    AnalyzeWorkspaceResult,
    IndexWorkspaceJob,
    IndexWorkspaceResult,
    ScanWorkspaceFolderJob,
    ScanWorkspaceFolderResult,
    TraceKind,
    TraceUsageJob,
    TraceUsageResult,
    UpdateWorkspaceEntryJob,
    UpdateWorkspaceEntryResult,
    WorkspaceJobSource,
)

from .editor_controller import (
    EDITABLE_CONFIG_EXTENSIONS,
    EditorController,
    build_origin_key,
)

type WorkspaceTab = ArchiveTab | WorkspaceFolderTab
_VALID_TRACE_KINDS: frozenset[str] = frozenset(
    {"construct", "str", "include", "define"},
)


@dataclass(frozen=True, slots=True)
class _TraceRequest:
    """Parameters describing a pending or most recent symbol trace."""

    kind: TraceKind
    query: str
    block_class: str | None = None
    transitive: bool = True


@dataclass(frozen=True, slots=True)
class _QueuedUpdate:
    """Single-entry incremental update waiting behind an in-flight job."""

    entry_name: str
    raw_bytes: bytes | None
    archive_session: BigArchiveSession | BigOverlaySession | None


@dataclass(frozen=True, slots=True)
class _PendingNavigation:
    """Jump target awaiting asynchronous editor opening."""

    workspace_id: str
    file_path: str
    node_path: tuple[int, ...] | None = None
    block_path: tuple[str, ...] = ()
    line: int | None = None
    property_key: str | None = None
    entry_index: int | None = None
    str_key: str | None = None


@dataclass(slots=True)
class _WorkspaceState:
    """Per-workspace cached index, diagnostics, trace report, and job queue."""

    workspace_id: str
    tab: WorkspaceTab
    scope: WorkspaceScopeOptions
    generation: int = 0
    handle: WorkspaceIndexHandle | None = None
    analysis: WorkspaceAnalysisSnapshot | None = None
    last_trace: TraceReport | None = None
    last_trace_request: _TraceRequest | None = None
    is_stale: bool = False
    stale_reason: str = ""
    in_flight_job_id: str | None = None
    in_flight_handle: JobHandle | None = None
    in_flight_kind: Literal["index", "update", "analyze", "trace"] | None = None
    pending_updates: dict[str, _QueuedUpdate] = field(default_factory=dict)
    pending_analyze: bool = False
    pending_reindex: bool = False
    pending_trace: _TraceRequest | None = None


def _normalize_vkey(virtual_path: str) -> str:
    """Return a normalized case-folded backslash-separated virtual path key."""
    return "\\".join(normalize_virtual_path(virtual_path)).casefold()


def _scope_requires_reindex(
    old: WorkspaceScopeOptions,
    new: WorkspaceScopeOptions,
) -> bool:
    """Return whether changing from `old` to `new` requires full re-indexing."""
    return (
        old.virtual_root != new.virtual_root
        or old.include_archives != new.include_archives
        or old.lua_dialect != new.lua_dialect
        or old.filter_pattern != new.filter_pattern
    )


def _find_archive_entry(tab: ArchiveTab, virtual_path: str) -> ArchiveEntryInfo | None:
    """Locate an `ArchiveEntryInfo` inside `tab`'s tree by normalized path."""
    target_key = _normalize_vkey(virtual_path)
    if not target_key:
        return None
    for entry in iter_node_files(tab.tree_model.root_node):
        if _normalize_vkey(entry.name) == target_key:
            return entry
    return None


def _build_default_scope(settings: AppSettings) -> WorkspaceScopeOptions:
    """Build default `WorkspaceScopeOptions` seeded from persisted `AppSettings`."""
    return WorkspaceScopeOptions(
        filter_pattern=settings.workspace_filter_pattern,
        include_scripts=settings.workspace_include_scripts,
        include_archives=True,
        lua_dialect=settings.workspace_lua_dialect,
    )


class WorkspaceController(QObject):
    """
    Coordinates mod workspace folder tabs, indexing, incremental updates, and docks.

    Serializes all mutating and read jobs per `WorkspaceIndexHandle`, enforces
    monotonic generation guards, releases native AST memory on close, and syncs
    unpinned `ProblemsDock` / `ReferencesDock` views with the active editor.

    Parameters
    ----------
    job_manager : JobManager
        Shared background worker manager.
    settings : AppSettings
        Mutable application settings persisted by `MainWindow`.
    editor_controller : EditorController
        Editor lifecycle controller emitting save/staging/open signals.
    problems_dock : ProblemsDock
        Bottom diagnostics dock widget.
    references_dock : ReferencesDock
        Bottom references/tracing dock widget.
    dialog_parent : QWidget | None, default=None
        Optional parent widget for modal dialogs and folder pickers.
    service : WorkspaceIndexService | None, default=None
        Optional workspace service override for tests.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Attributes
    ----------
    workspace_folder_opened : Signal(object, object)
        Emitted with ``(root_dir, tree_root)`` after a folder scan finishes.
    focus_workspace_requested : Signal(str)
        Emitted with `workspace_id` to bring an existing workspace tab to front.
    open_overlay_archives_requested : Signal(object)
        Emitted with ``tuple[Path, ...]`` when opening resolved load-order archives.
    recent_workspaces_changed : Signal()
        Emitted whenever `settings.recent_workspaces` changes.
    settings_changed : Signal()
        Emitted whenever persisted settings should be saved.
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` for the Output Log dock.
    status_message : Signal(str, int)
        Emitted with ``(message, timeout_ms)`` for the status bar.
    """

    workspace_folder_opened = Signal(object, object)
    focus_workspace_requested = Signal(str)
    open_overlay_archives_requested = Signal(object)
    recent_workspaces_changed = Signal()
    settings_changed = Signal()
    log_message = Signal(str, str)
    status_message = Signal(str, int)

    def __init__(
        self,
        job_manager: JobManager,
        settings: AppSettings,
        editor_controller: EditorController,
        problems_dock: ProblemsDock,
        references_dock: ReferencesDock,
        *,
        dialog_parent: QWidget | None = None,
        service: WorkspaceIndexService | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._job_manager = job_manager
        self._settings = settings
        self._editor_controller = editor_controller
        self._problems_dock = problems_dock
        self._references_dock = references_dock
        self._dialog_parent = dialog_parent
        self._service = service if service is not None else WorkspaceIndexService()
        self._is_closing = False

        self._states: dict[str, _WorkspaceState] = {}
        self._folder_key_to_ws_id: dict[str, str] = {}
        self._pending_scans: dict[str, tuple[Path, WorkspaceFolderTab | None]] = {}
        self._pending_scan_handles: dict[str, JobHandle] = {}
        self._pending_nav: dict[str, _PendingNavigation] = {}
        self._handle_active_jobs: dict[int, set[str]] = {}
        self._job_handle_refs: dict[str, WorkspaceIndexHandle] = {}
        self._retiring_handles: dict[int, WorkspaceIndexHandle] = {}

        self._connect_signals()

    @property
    def is_closing(self) -> bool:
        """Whether the owning window has started shutting down."""
        return self._is_closing

    def mark_closing(self) -> None:
        """Cancel all in-flight workspace jobs and retire cached AST handles."""
        self._is_closing = True
        self._pending_nav.clear()
        for handle in list(self._pending_scan_handles.values()):
            handle.cancel()
        self._pending_scans.clear()
        self._pending_scan_handles.clear()
        for state in self._states.values():
            self._cancel_state_job(state)
            self._release_state_handle(state)

    def release_retired_handles(self) -> None:
        """Release all remaining retired handles after worker threads exit."""
        for handle_id in list(self._retiring_handles):
            handle = self._retiring_handles.pop(handle_id)
            self._handle_active_jobs.pop(handle_id, None)
            handle.release_documents()
        self._job_handle_refs.clear()

    def workspace_ids(self) -> tuple[str, ...]:
        """Return currently registered workspace identifiers in insertion order."""
        return tuple(self._states)

    def is_indexed(self, workspace_id: str) -> bool:
        """Return whether `workspace_id` currently owns a cached index handle."""
        state = self._states.get(workspace_id)
        return state is not None and state.handle is not None

    def scope_for_workspace(self, workspace_id: str) -> WorkspaceScopeOptions | None:
        """Return the active `WorkspaceScopeOptions` for `workspace_id`, if any."""
        state = self._states.get(workspace_id)
        return state.scope if state is not None else None

    def snapshot_for_workspace(
        self,
        workspace_id: str,
    ) -> WorkspaceAnalysisSnapshot | None:
        """Return the latest cached `WorkspaceAnalysisSnapshot` for `workspace_id`."""
        state = self._states.get(workspace_id)
        return state.analysis if state is not None else None

    def resolve_workspace_for_widget(self, widget: QWidget | None) -> str | None:
        """
        Resolve the parent `workspace_id` corresponding to `widget`, if any.

        Parameters
        ----------
        widget : QWidget | None
            Currently active tab widget in `MainWindow`.

        Returns
        -------
        str | None
            Owning workspace identifier, or ``None`` for unrelated tabs.
        """
        if widget is None:
            return None
        for ws_id, state in self._states.items():
            if state.tab is widget:
                return ws_id
        if isinstance(widget, (IniEditorTab, StrEditorTab)):
            origin = widget.origin
            if isinstance(origin, ArchiveOrigin):
                return (
                    origin.workspace_id if origin.workspace_id in self._states else None
                )
            if isinstance(origin, DiskOrigin):
                return self._deepest_workspace_for_path(origin.file_path)
        return None

    def register_workspace(self, workspace_id: str, tab: WorkspaceTab) -> None:
        """
        Register an open workspace tab for indexing, diagnostics, and dock sync.

        Parameters
        ----------
        workspace_id : str
            Stable unique workspace identifier.
        tab : ArchiveTab | WorkspaceFolderTab
            Workspace tab widget entering `MainWindow`.
        """
        if workspace_id in self._states:
            return
        state = _WorkspaceState(
            workspace_id=workspace_id,
            tab=tab,
            scope=_build_default_scope(self._settings),
        )
        self._states[workspace_id] = state
        if isinstance(tab, WorkspaceFolderTab):
            with contextlib.suppress(ForgeError):
                self._folder_key_to_ws_id[normalize_path_key(tab.root_dir)] = (
                    workspace_id
                )
        self._sync_dock_workspace_lists(active_id=workspace_id)
        if self._settings.workspace_auto_analyze_on_open and not self._is_closing:
            self.analyze_workspace(workspace_id)

    def unregister_workspace(self, workspace_id: str) -> None:
        """
        Cancel jobs, release native AST documents, and remove `workspace_id`.

        Parameters
        ----------
        workspace_id : str
            Identifier of the closing workspace tab.
        """
        state = self._states.pop(workspace_id, None)
        if state is None:
            return
        self._cancel_state_job(state)
        self._release_state_handle(state)
        if isinstance(state.tab, WorkspaceFolderTab):
            for scan_id, (_folder, refresh_tab) in list(self._pending_scans.items()):
                if refresh_tab is state.tab:
                    self._pending_scans.pop(scan_id, None)
                    scan_handle = self._pending_scan_handles.pop(scan_id, None)
                    if scan_handle is not None:
                        scan_handle.cancel()
            for key, ws_id in list(self._folder_key_to_ws_id.items()):
                if ws_id == workspace_id:
                    self._folder_key_to_ws_id.pop(key, None)
        for origin_key, pending in list(self._pending_nav.items()):
            if pending.workspace_id == workspace_id:
                self._pending_nav.pop(origin_key, None)

        self._sync_dock_workspace_lists()
        if (
            self._problems_dock.current_workspace_id() == workspace_id
            or not self._states
        ):
            self._problems_dock.clear_problems()
        else:
            self._display_problems_for(self._problems_dock.current_workspace_id())
        if (
            self._references_dock.current_workspace_id() == workspace_id
            or not self._states
        ):
            self._references_dock.clear_report()
        else:
            self._display_references_for(self._references_dock.current_workspace_id())

    def prompt_open_workspace_folder(self) -> JobHandle | None:
        """Prompt for a mod workspace directory and scan it off the UI thread."""
        start_dir = self._settings.last_workspace_dir or self._settings.last_open_dir
        chosen = QFileDialog.getExistingDirectory(
            self._dialog_parent,
            "Open Mod Workspace Folder",
            start_dir,
        )
        if not chosen:
            return None
        return self.open_workspace_folder(Path(chosen))

    def open_workspace_folder(
        self,
        dir_path: str | os.PathLike[str],
    ) -> JobHandle | None:
        """
        Scan a mod workspace directory off-thread, or focus it if already open.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Candidate mod workspace directory on disk.

        Returns
        -------
        JobHandle | None
            Submitted `ScanWorkspaceFolderJob` handle, or ``None`` if focused/failed.
        """
        folder = Path(dir_path)
        try:
            key = normalize_path_key(folder)
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            return None

        existing_ws_id = self._folder_key_to_ws_id.get(key)
        if existing_ws_id is not None:
            self.focus_workspace_requested.emit(existing_ws_id)
            return None

        return self._submit_folder_scan(folder, refresh_tab=None)

    def refresh_workspace_folder(self, tab: WorkspaceFolderTab) -> JobHandle | None:
        """
        Re-scan `tab`'s directory tree and flag any cached index as stale.

        Parameters
        ----------
        tab : WorkspaceFolderTab
            Open folder workspace tab to refresh.

        Returns
        -------
        JobHandle | None
            Submitted `ScanWorkspaceFolderJob` handle, or ``None`` on error.
        """
        state = self._state_for_tab(tab)
        if state is not None and state.handle is not None:
            state.is_stale = True
            state.stale_reason = "Folder was refreshed. Re-index to update diagnostics."
            if self._problems_dock.current_workspace_id() == state.workspace_id:
                self._problems_dock.set_stale(True, state.stale_reason)
        return self._submit_folder_scan(tab.root_dir, refresh_tab=tab)

    def handle_workspace_reloaded(
        self,
        workspace_id: str,
        *,
        reason: str = "Overlay load order changed. Re-index to update diagnostics.",
    ) -> None:
        """
        Refresh or flag a workspace index after an in-place overlay reload.

        Parameters
        ----------
        workspace_id : str
            Identifier of the reloaded overlay workspace.
        reason : str, optional
            Banner text displayed if re-indexing is deferred.
        """
        state = self._states.get(workspace_id)
        if state is None or state.handle is None or self._is_closing:
            return
        state.is_stale = True
        state.stale_reason = reason
        if self._problems_dock.current_workspace_id() == workspace_id:
            self._problems_dock.set_stale(True, reason)
        self.analyze_workspace(workspace_id, force_reindex=True)

    def analyze_workspace(
        self,
        workspace_id: str,
        *,
        force_reindex: bool = False,
    ) -> JobHandle | None:
        """
        Index and/or analyze `workspace_id`, serializing access per handle.

        Parameters
        ----------
        workspace_id : str
            Registered workspace identifier.
        force_reindex : bool, default=False
            Force rebuilding `WorkspaceIndexHandle` from scratch even if cached.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if queued behind an active job.
        """
        state = self._states.get(workspace_id)
        if state is None or self._is_closing:
            return None

        if state.handle is None or force_reindex:
            return self._start_reindex(state)

        if state.in_flight_job_id is not None or self._is_handle_busy(state.handle):
            state.pending_analyze = True
            return None
        return self._start_analyze(state)

    def trace_symbol(
        self,
        workspace_id: str,
        kind: TraceKind,
        query: str,
        *,
        block_class: str | None = None,
        show_dock: bool = True,
    ) -> JobHandle | None:
        """
        Trace definitions and references for a symbol across `workspace_id`.

        Parameters
        ----------
        workspace_id : str
            Registered workspace identifier.
        kind : TraceKind
            Trace mode (``"construct"``, ``"str"``, ``"include"``, or ``"define"``).
        query : str
            Symbol identifier, `.str` key, or `.inc` path to trace.
        block_class : str | None, default=None
            Optional construct delimiter filter.
        show_dock : bool, default=True
            Whether to show and raise `ReferencesDock` immediately.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if queued behind indexing/updates.
        """
        state = self._states.get(workspace_id)
        cleaned = query.strip()
        if state is None or not cleaned or self._is_closing:
            return None

        req = _TraceRequest(
            kind=kind,
            query=cleaned,
            block_class=block_class or None,
            transitive=self._references_dock.is_transitive_enabled,
        )
        state.last_trace_request = req
        if show_dock:
            self._references_dock.setVisible(True)
            self._references_dock.raise_()
            if not self._references_dock.is_pinned:
                self._references_dock.set_current_workspace(workspace_id)

        if state.handle is None:
            state.pending_trace = req
            self.status_message.emit(
                "Indexing workspace before tracing references...",
                3_000,
            )
            return self._start_reindex(state)

        if state.in_flight_job_id is not None or self._is_handle_busy(state.handle):
            state.pending_trace = req
            return None
        return self._start_trace(state, req)

    def go_to_definition(
        self,
        workspace_id: str,
        kind: str,
        query: str,
        qualifier: str = "",
        *,
        source_path: str = "",
    ) -> bool:
        """
        Jump to the definition of a symbol or open a referenced `.inc` file.

        Parameters
        ----------
        workspace_id : str
            Registered workspace identifier.
        kind : str
            Symbol kind (``"construct"``, ``"define"``, ``"str"``, or ``"include"``).
        query : str
            Symbol identifier or `#include` relative path.
        qualifier : str, default=""
            Optional delimiter class qualifier.
        source_path : str, default=""
            Optional workspace-relative path of the file containing `#include`.

        Returns
        -------
        bool
            ``True`` if navigation was dispatched, ``False`` if not found.
        """
        state = self._states.get(workspace_id)
        cleaned = query.strip()
        if state is None or not cleaned:
            return False

        if kind == "include":
            target_path = self._resolve_include_target(state, cleaned, source_path)
            if target_path is None:
                self.status_message.emit(
                    f"Refused include path outside workspace root: '{cleaned}'.",
                    4_000,
                )
                return False
            self._navigate_to_location(workspace_id, target_path)
            return True

        if state.analysis is None:
            self.status_message.emit(
                "Analyze the workspace first to resolve definitions.",
                3_000,
            )
            return False

        needle = cleaned.casefold()
        qual_cf = qualifier.strip().casefold()
        expected_kind: SymbolKind | None = {
            "construct": SymbolKind.CONSTRUCT,
            "define": SymbolKind.DEFINE,
            "str": SymbolKind.STR_KEY,
        }.get(kind)

        for sym in state.analysis.symbols:
            if expected_kind is not None and sym.kind != expected_kind:
                continue
            if sym.name.casefold() != needle:
                continue
            if qual_cf and sym.qualifier.casefold() != qual_cf:
                continue
            self.navigate_to_symbol(workspace_id, sym)
            return True

        # Statement tokens cannot syntactically distinguish #define macros from
        # construct names; fall back to DEFINE when no qualifier was supplied.
        if kind == "construct" and not qual_cf:
            for sym in state.analysis.symbols:
                if sym.kind == SymbolKind.DEFINE and sym.name.casefold() == needle:
                    self.navigate_to_symbol(workspace_id, sym)
                    return True

        self.status_message.emit(f"Definition not found for '{cleaned}'.", 3_000)
        return False

    def _resolve_include_target(
        self,
        state: _WorkspaceState,
        raw_include: str,
        source_path: str,
    ) -> str | None:
        """Resolve an `#include` literal using the index or enclosing directory."""
        if (
            source_path
            and state.handle is not None
            and not self._is_handle_busy(state.handle)
        ):
            try:
                edges = self._service.list_includes_for(
                    state.handle,
                    source_path,
                    transitive=False,
                )
            except ForgeError:
                edges = ()
            raw_norm = raw_include.replace("\\", "/").casefold()
            for edge in edges:
                edge_raw = edge.raw_path.strip().strip('"').strip("'")
                if (
                    edge_raw.replace("\\", "/").casefold() == raw_norm
                    and edge.resolved_path
                ):
                    return edge.resolved_path

        inc_posix = raw_include.replace("\\", "/").strip()
        if not inc_posix:
            return None
        if source_path and not inc_posix.startswith("/"):
            src_dir = posixpath.dirname(source_path.replace("\\", "/"))
            joined = posixpath.normpath(
                posixpath.join(src_dir, inc_posix) if src_dir else inc_posix,
            )
            if joined == ".." or joined.startswith("../"):
                return None
            return joined.replace("/", "\\")
        if state.scope.virtual_root and not inc_posix.startswith("/"):
            vroot = state.scope.virtual_root.replace("\\", "/").strip("/")
            joined = posixpath.normpath(posixpath.join(vroot, inc_posix))
            if joined == ".." or joined.startswith("../"):
                return None
            return joined.replace("/", "\\")
        normed = posixpath.normpath(inc_posix.lstrip("/"))
        if normed == ".." or normed.startswith("../"):
            return None
        return normed.replace("/", "\\")

    def prompt_find_symbol(self, workspace_id: str) -> None:
        """Open `FindSymbolDialog` for `workspace_id`, prompting analysis if needed."""
        state = self._states.get(workspace_id)
        if state is None:
            return
        if state.analysis is None:
            self.status_message.emit(
                "Analyzing workspace to build symbol index...",
                3_000,
            )
            self.analyze_workspace(workspace_id)
            return

        dialog = FindSymbolDialog(
            state.analysis.symbols,
            parent=self._dialog_parent,
        )
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return
        result = dialog.selected_result()
        if result is None:
            return
        if result.action == SymbolAction.GO_TO_DEFINITION:
            self.navigate_to_symbol(workspace_id, result.symbol)
            return

        if result.symbol.kind == SymbolKind.CONSTRUCT:
            self.trace_symbol(
                workspace_id,
                "construct",
                result.symbol.name,
                block_class=result.symbol.qualifier or None,
            )
        elif result.symbol.kind == SymbolKind.DEFINE:
            self.trace_symbol(workspace_id, "define", result.symbol.name)
        elif result.symbol.kind == SymbolKind.STR_KEY:
            self.trace_symbol(workspace_id, "str", result.symbol.name)
        else:
            self.trace_symbol(workspace_id, "include", result.symbol.file_path)

    def prompt_scope_options(self, workspace_id: str) -> None:
        """Open `WorkspaceAnalysisDialog` and re-analyze/re-index on acceptance."""
        state = self._states.get(workspace_id)
        if state is None:
            return
        dialog = WorkspaceAnalysisDialog(
            state.scope,
            show_include_archives=isinstance(state.tab, WorkspaceFolderTab),
            parent=self._dialog_parent,
        )
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return
        new_scope = dialog.scope_options()
        needs_reindex = state.handle is None or _scope_requires_reindex(
            state.scope,
            new_scope,
        )
        state.scope = new_scope
        self._settings.workspace_include_scripts = new_scope.include_scripts
        self._settings.workspace_filter_pattern = new_scope.filter_pattern
        self._settings.workspace_lua_dialect = new_scope.lua_dialect
        self.settings_changed.emit()
        self.analyze_workspace(workspace_id, force_reindex=needs_reindex)

    def prompt_resolve_load_order(self) -> None:
        """Open `ResolveLoadOrderDialog` and forward accepted open actions."""
        dialog = ResolveLoadOrderDialog(
            self._job_manager,
            parent=self._dialog_parent,
        )
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return
        result = dialog.dialog_result()
        if result is None:
            return
        if result.action == LoadOrderAction.OPEN_OVERLAY:
            self.open_overlay_archives_requested.emit(result.archive_paths)
        elif result.action == LoadOrderAction.OPEN_WORKSPACE:
            self.open_workspace_folder(result.target_dir)

    def sync_active_tab(self, widget: QWidget | None) -> None:
        """
        Synchronize unpinned docks to the workspace owning `widget`.

        Preserves existing dock selection when `widget` is an unrelated
        standalone file tab.
        """
        ws_id = self.resolve_workspace_for_widget(widget)
        if ws_id is None:
            return
        if not self._problems_dock.is_pinned:
            self._problems_dock.set_current_workspace(ws_id)
            self._display_problems_for(ws_id)
        if not self._references_dock.is_pinned:
            self._references_dock.set_current_workspace(ws_id)
            self._display_references_for(ws_id)

    def navigate_to_problem(
        self,
        workspace_id: str,
        problem: WorkspaceProblem,
    ) -> None:
        """Open or focus the file/location referenced by `problem`."""
        self._navigate_to_location(
            workspace_id,
            problem.file_path,
            node_path=problem.node_path,
            block_path=problem.block_path,
            line=problem.line,
            entry_index=problem.entry_index,
            str_key=problem.symbol_name if problem.entry_index is not None else None,
        )

    def navigate_to_declaration(
        self,
        workspace_id: str,
        decl: ConstructDeclarationInfo,
    ) -> None:
        """Open or focus a duplicate construct patch-chain declaration."""
        self._navigate_to_location(
            workspace_id,
            decl.file_path,
            node_path=decl.node_path,
            block_path=decl.block_path,
            line=decl.line,
        )

    def navigate_to_reference(self, workspace_id: str, hit: ReferenceHit) -> None:
        """Open or focus a definition or usage hit from `ReferencesDock`."""
        self._navigate_to_location(
            workspace_id,
            hit.file_path,
            node_path=hit.node_path,
            block_path=hit.block_path,
            line=hit.line,
            property_key=hit.property_key,
            entry_index=hit.entry_index,
            str_key=hit.symbol_name if hit.entry_index is not None else None,
        )

    def navigate_to_symbol(
        self,
        workspace_id: str,
        symbol: WorkspaceSymbolItem,
    ) -> None:
        """Open or focus the definition site represented by `symbol`."""
        self._navigate_to_location(
            workspace_id,
            symbol.file_path,
            node_path=symbol.node_path,
            block_path=symbol.block_path,
            line=symbol.line,
            entry_index=symbol.entry_index,
            str_key=symbol.name if symbol.kind == SymbolKind.STR_KEY else None,
        )

    @Slot(object, bytes)
    def on_document_saved(self, file_path: object, saved_bytes: bytes) -> None:
        """Schedule incremental updates for indexed folder workspaces owning a file."""
        if not isinstance(file_path, Path) or self._is_closing:
            return
        try:
            resolved_file = resolve_path(file_path)
            file_parts = normalized_path_parts(resolved_file)
        except ForgeError:
            return

        for state in self._states.values():
            if not isinstance(state.tab, WorkspaceFolderTab):
                continue
            if state.handle is None and state.in_flight_kind != "index":
                continue
            root_parts = normalized_path_parts(state.tab.root_dir)
            if not is_same_or_nested_path(file_parts, root_parts):
                continue
            rel_parts = resolved_file.parts[len(root_parts) :]
            if not rel_parts:
                continue
            rel_virtual = "\\".join(rel_parts)
            self._queue_incremental_update(
                state,
                entry_name=rel_virtual,
                raw_bytes=saved_bytes,
                archive_session=None,
            )

    @Slot(str, str, object)
    def on_staged_entry_changed(
        self,
        workspace_id: str,
        entry_name: str,
        raw_bytes: object,
    ) -> None:
        """Apply incremental updates or full re-index when staged entries change."""
        state = self._states.get(workspace_id)
        if state is None or self._is_closing:
            return
        if state.handle is None and state.in_flight_kind != "index":
            return
        if not entry_name:
            # Bulk discard reverts multiple entries at once -> clean re-index.
            if state.handle is None and state.in_flight_kind == "index":
                state.pending_updates.clear()
                state.pending_reindex = True
                return
            self.analyze_workspace(workspace_id, force_reindex=True)
            return

        payload = raw_bytes if isinstance(raw_bytes, bytes) else None
        archive_session: BigArchiveSession | BigOverlaySession | None = None
        if payload is None:
            if isinstance(state.tab, ArchiveTab) and isinstance(
                state.tab.session,
                (BigArchiveSession, BigOverlaySession),
            ):
                archive_session = state.tab.session
            else:
                self.analyze_workspace(workspace_id, force_reindex=True)
                return

        self._queue_incremental_update(
            state,
            entry_name=entry_name,
            raw_bytes=payload,
            archive_session=archive_session,
        )

    def _connect_signals(self) -> None:
        """Bind dock, editor, and controller signals."""
        self._problems_dock.workspace_changed.connect(self._display_problems_for)
        self._problems_dock.analyze_requested.connect(self.analyze_workspace)
        self._problems_dock.reindex_requested.connect(
            lambda ws_id: self.analyze_workspace(ws_id, force_reindex=True),
        )
        self._problems_dock.scope_options_requested.connect(self.prompt_scope_options)
        self._problems_dock.problem_activated.connect(self._on_problem_activated)
        self._problems_dock.declaration_activated.connect(
            self._on_declaration_activated,
        )

        self._references_dock.workspace_changed.connect(self._display_references_for)
        self._references_dock.transitive_toggled.connect(self._on_transitive_toggled)
        self._references_dock.reference_activated.connect(self._on_reference_activated)

        self._editor_controller.document_saved.connect(self.on_document_saved)
        self._editor_controller.staged_entry_changed.connect(
            self.on_staged_entry_changed,
        )
        self._editor_controller.editor_opened.connect(self._on_editor_opened)
        self._editor_controller.editor_open_failed.connect(self._on_editor_open_failed)
        self._editor_controller.focus_editor_requested.connect(
            self._on_focus_editor_requested,
        )
        self._job_manager.job_finished.connect(self._on_job_finished)

    def _submit_folder_scan(
        self,
        folder: Path,
        *,
        refresh_tab: WorkspaceFolderTab | None,
    ) -> JobHandle | None:
        """Submit a `ScanWorkspaceFolderJob` wired with `QueuedConnection`."""
        job = ScanWorkspaceFolderJob(folder)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_scan_succeeded, queued)
        job.signals.failed.connect(self._on_scan_failed, queued)
        job.signals.cancelled.connect(self._on_scan_cancelled, queued)

        self._pending_scans[job.job_id] = (folder, refresh_tab)
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._pending_scans.pop(job.job_id, None)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            return None
        self._pending_scan_handles[job.job_id] = handle
        return handle

    def _start_reindex(self, state: _WorkspaceState) -> JobHandle | None:
        """Cancel any active job on `state`, bump generation, and run full index."""
        self._cancel_state_job(state)
        state.generation += 1
        state.pending_updates.clear()
        state.pending_analyze = False
        state.pending_reindex = False

        source: WorkspaceJobSource
        overrides: dict[str, bytes] | None = None
        if isinstance(state.tab, WorkspaceFolderTab):
            source = state.tab.root_dir
        elif isinstance(state.tab.session, (BigArchiveSession, BigOverlaySession)):
            source = state.tab.session
            store = self._editor_controller.get_store(state.workspace_id)
            if store is not None and store.count > 0:
                overrides = {
                    entry.virtual_path: entry.data for entry in store.entries()
                }
        else:
            source = state.tab.session.source_path

        job = IndexWorkspaceJob(
            state.workspace_id,
            state.generation,
            source,
            scope=state.scope,
            overrides=overrides,
            service=self._service,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_index_succeeded, queued)
        job.signals.failed.connect(self._on_workspace_job_failed, queued)
        job.signals.cancelled.connect(self._on_workspace_job_cancelled, queued)

        return self._track_and_submit(state, job, "index")

    def _start_analyze(self, state: _WorkspaceState) -> JobHandle | None:
        """Submit an `AnalyzeWorkspaceJob` against `state.handle`."""
        if state.handle is None:
            return None
        job = AnalyzeWorkspaceJob(
            state.workspace_id,
            state.generation,
            state.handle,
            scope=state.scope,
            service=self._service,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_analyze_succeeded, queued)
        job.signals.failed.connect(self._on_workspace_job_failed, queued)
        job.signals.cancelled.connect(self._on_workspace_job_cancelled, queued)
        return self._track_and_submit(state, job, "analyze")

    def _start_update(
        self,
        state: _WorkspaceState,
        update: _QueuedUpdate,
    ) -> JobHandle | None:
        """Submit an `UpdateWorkspaceEntryJob` against `state.handle`."""
        if state.handle is None:
            return None
        job = UpdateWorkspaceEntryJob(
            state.workspace_id,
            state.generation,
            state.handle,
            update.entry_name,
            raw_bytes=update.raw_bytes,
            archive_session=update.archive_session,
            scope=state.scope,
            service=self._service,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_update_succeeded, queued)
        job.signals.failed.connect(self._on_workspace_job_failed, queued)
        job.signals.cancelled.connect(self._on_workspace_job_cancelled, queued)
        return self._track_and_submit(state, job, "update")

    def _start_trace(
        self,
        state: _WorkspaceState,
        req: _TraceRequest,
    ) -> JobHandle | None:
        """Submit a `TraceUsageJob` against `state.handle`."""
        if state.handle is None:
            return None
        job = TraceUsageJob(
            state.workspace_id,
            state.generation,
            state.handle,
            req.kind,
            req.query,
            block_class=req.block_class,
            include_scripts=state.scope.include_scripts,
            transitive=req.transitive,
            service=self._service,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_trace_succeeded, queued)
        job.signals.failed.connect(self._on_workspace_job_failed, queued)
        job.signals.cancelled.connect(self._on_workspace_job_cancelled, queued)
        return self._track_and_submit(state, job, "trace")

    def _track_and_submit(
        self,
        state: _WorkspaceState,
        job: (
            IndexWorkspaceJob
            | AnalyzeWorkspaceJob
            | UpdateWorkspaceEntryJob
            | TraceUsageJob
        ),
        kind: Literal["index", "update", "analyze", "trace"],
    ) -> JobHandle | None:
        """Track `job` as the sole active job for `state` and submit it."""
        state.in_flight_job_id = job.job_id
        state.in_flight_kind = kind
        bound_handle = state.handle if kind in {"update", "analyze", "trace"} else None
        if bound_handle is not None:
            self._acquire_handle_ref(bound_handle, job.job_id)
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            if bound_handle is not None:
                self._release_handle_ref(job.job_id)
            state.in_flight_job_id = None
            state.in_flight_handle = None
            state.in_flight_kind = None
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            return None
        state.in_flight_handle = handle
        return handle

    def _acquire_handle_ref(
        self,
        handle: WorkspaceIndexHandle,
        job_id: str,
    ) -> None:
        """Record an active worker job referencing `handle`."""
        self._job_handle_refs[job_id] = handle
        self._handle_active_jobs.setdefault(id(handle), set()).add(job_id)

    def _release_handle_ref(self, job_id: str) -> None:
        """Release a worker job reference and finalize retiring handles when idle."""
        handle = self._job_handle_refs.pop(job_id, None)
        if handle is None:
            return
        handle_id = id(handle)
        active = self._handle_active_jobs.get(handle_id)
        if active is not None:
            active.discard(job_id)
            if not active:
                self._handle_active_jobs.pop(handle_id, None)
        if handle_id not in self._handle_active_jobs:
            retiring = self._retiring_handles.pop(handle_id, None)
            if retiring is not None:
                retiring.release_documents()

    def _is_handle_busy(self, handle: WorkspaceIndexHandle | None) -> bool:
        """Return whether any worker job is still executing against `handle`."""
        return handle is not None and bool(self._handle_active_jobs.get(id(handle)))

    def _queue_incremental_update(
        self,
        state: _WorkspaceState,
        *,
        entry_name: str,
        raw_bytes: bytes | None,
        archive_session: BigArchiveSession | BigOverlaySession | None,
    ) -> None:
        """Dispatch or coalesce an incremental single-entry update on `state`."""
        update = _QueuedUpdate(
            entry_name=entry_name,
            raw_bytes=raw_bytes,
            archive_session=archive_session,
        )
        if (
            state.handle is None
            or state.in_flight_job_id is not None
            or self._is_handle_busy(state.handle)
        ):
            state.pending_updates[_normalize_vkey(entry_name)] = update
            return
        self._start_update(state, update)

    def _dispatch_next(self, state: _WorkspaceState) -> None:
        """Start the highest-priority queued job for `state` if idle."""
        if (
            self._is_closing
            or state.workspace_id not in self._states
            or state.in_flight_job_id is not None
            or state.handle is None
            or self._is_handle_busy(state.handle)
        ):
            return
        if state.pending_reindex:
            state.pending_reindex = False
            state.pending_updates.clear()
            self._start_reindex(state)
            return
        if state.pending_updates:
            first_key = next(iter(state.pending_updates))
            update = state.pending_updates.pop(first_key)
            self._start_update(state, update)
            return
        if state.pending_analyze:
            state.pending_analyze = False
            self._start_analyze(state)
            return
        if state.pending_trace is not None:
            req = state.pending_trace
            state.pending_trace = None
            self._start_trace(state, req)

    def _cancel_state_job(self, state: _WorkspaceState) -> None:
        """Cancel any currently executing job belonging to `state`."""
        if state.in_flight_handle is not None:
            state.in_flight_handle.cancel()
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None

    def _release_state_handle(self, state: _WorkspaceState) -> None:
        """Release retained AST documents now, or defer until active jobs exit."""
        handle = state.handle
        state.handle = None
        if handle is None:
            return
        handle_id = id(handle)
        if self._handle_active_jobs.get(handle_id):
            self._retiring_handles[handle_id] = handle
            return
        handle.release_documents()

    def _state_for_tab(self, tab: WorkspaceTab) -> _WorkspaceState | None:
        """Find the `_WorkspaceState` owning `tab`, if registered."""
        for state in self._states.values():
            if state.tab is tab:
                return state
        return None

    def _deepest_workspace_for_path(self, file_path: Path) -> str | None:
        """Return the deepest open `WorkspaceFolderTab` ID containing `file_path`."""
        try:
            file_parts = normalized_path_parts(resolve_path(file_path))
        except ForgeError:
            return None
        best: tuple[int, str] | None = None
        for ws_id, state in self._states.items():
            if not isinstance(state.tab, WorkspaceFolderTab):
                continue
            root_parts = normalized_path_parts(state.tab.root_dir)
            if is_same_or_nested_path(file_parts, root_parts):
                depth = len(root_parts)
                if best is None or depth > best[0]:
                    best = (depth, ws_id)
        return best[1] if best is not None else None

    def _sync_dock_workspace_lists(self, *, active_id: str | None = None) -> None:
        """Push the current open workspace list to both dock dropdowns."""
        items = [(ws_id, state.tab.tab_title) for ws_id, state in self._states.items()]
        prob_active = (
            active_id
            if active_id is not None and not self._problems_dock.is_pinned
            else self._problems_dock.current_workspace_id()
        )
        ref_active = (
            active_id
            if active_id is not None and not self._references_dock.is_pinned
            else self._references_dock.current_workspace_id()
        )
        self._problems_dock.set_workspaces(items, active_workspace_id=prob_active)
        self._references_dock.set_workspaces(items, active_workspace_id=ref_active)

    def _display_problems_for(self, workspace_id: str | None) -> None:
        """Render cached diagnostics and stale state for `workspace_id`."""
        if not workspace_id:
            self._problems_dock.clear_problems()
            return
        state = self._states.get(workspace_id)
        if state is None:
            self._problems_dock.clear_problems()
            return
        self._problems_dock.set_snapshot(
            state.analysis,
            workspace_id=workspace_id,
        )
        self._problems_dock.set_stale(state.is_stale, state.stale_reason)

    def _display_references_for(self, workspace_id: str | None) -> None:
        """Render the cached `TraceReport` for `workspace_id`."""
        if not workspace_id:
            self._references_dock.clear_report()
            return
        state = self._states.get(workspace_id)
        if state is None:
            self._references_dock.clear_report()
            return
        self._references_dock.set_report(
            state.last_trace,
            workspace_id=workspace_id,
        )

    def _navigate_to_location(
        self,
        workspace_id: str,
        file_path: str,
        *,
        node_path: tuple[int, ...] | None = None,
        block_path: tuple[str, ...] = (),
        line: int | None = None,
        property_key: str | None = None,
        entry_index: int | None = None,
        str_key: str | None = None,
    ) -> None:
        """Open/focus a config editor with pending jump target, or select tree item."""
        state = self._states.get(workspace_id)
        if state is None or not file_path:
            return
        segments = normalize_virtual_path(file_path)
        if not segments:
            return
        ext = Path(segments[-1]).suffix.lower()
        if ext not in EDITABLE_CONFIG_EXTENSIONS:
            self.focus_workspace_requested.emit(workspace_id)
            state.tab.select_virtual_path(file_path)
            return

        pending = _PendingNavigation(
            workspace_id=workspace_id,
            file_path=file_path,
            node_path=node_path,
            block_path=block_path,
            line=line,
            property_key=property_key,
            entry_index=entry_index,
            str_key=str_key,
        )

        if isinstance(state.tab, WorkspaceFolderTab):
            disk_path = state.tab.root_dir.joinpath(*segments)
            try:
                resolved = resolve_path(disk_path)
            except ForgeError as exc:
                self.status_message.emit(exc.user_message, 4_000)
                return
            if not is_same_or_nested_path(
                normalized_path_parts(resolved),
                normalized_path_parts(state.tab.root_dir),
            ):
                self.status_message.emit(
                    f"Refused path outside workspace root: '{file_path}'.",
                    4_000,
                )
                return
            if not resolved.exists():
                archive_source = self._find_nested_archive_source(state, file_path)
                if archive_source is not None:
                    try:
                        resolved_arc = resolve_path(archive_source)
                        root_parts = normalized_path_parts(state.tab.root_dir)
                        arc_parts = normalized_path_parts(resolved_arc)
                        if is_same_or_nested_path(arc_parts, root_parts):
                            rel_arc = "\\".join(resolved_arc.parts[len(root_parts) :])
                            if rel_arc:
                                self.focus_workspace_requested.emit(workspace_id)
                                state.tab.select_virtual_path(rel_arc)
                    except ForgeError:
                        pass
                    self.status_message.emit(
                        f"'{file_path}' is inside archive '{archive_source.name}'. "
                        "Open that .big archive to edit it.",
                        5_000,
                    )
                    return
                self.status_message.emit(
                    f"File '{file_path}' was not found in '{state.tab.tab_title}'.",
                    4_000,
                )
                return
            origin_key = build_origin_key(DiskOrigin(resolved))
            existing = self._editor_controller.get_open_editor(origin_key)
            if existing is not None:
                self._editor_controller.focus_editor_requested.emit(existing)
                self._apply_navigation(existing, pending)
                return
            self._pending_nav[origin_key] = pending
            if self._editor_controller.open_disk_file(resolved) is None:
                self._pending_nav.pop(origin_key, None)
            return

        # Archive or Overlay tab.
        entry = _find_archive_entry(state.tab, file_path)
        if entry is None:
            self.status_message.emit(
                f"Entry '{file_path}' was not found in '{state.tab.tab_title}'.",
                4_000,
            )
            return
        is_overlay = isinstance(state.tab, OverlayTab)
        source_archives = (
            state.tab.overlay_session.mounted_archives
            if isinstance(state.tab, OverlayTab)
            else (state.tab.session.source_path,)
        )
        origin = ArchiveOrigin(
            workspace_id=workspace_id,
            source_archives=source_archives,
            source_label=state.tab.session.source_label,
            entry_name=entry.name,
            is_overlay=is_overlay,
        )
        origin_key = build_origin_key(origin)
        existing = self._editor_controller.get_open_editor(origin_key)
        if existing is not None:
            self._editor_controller.focus_editor_requested.emit(existing)
            self._apply_navigation(existing, pending)
            return
        self._pending_nav[origin_key] = pending
        handle = self._editor_controller.open_archive_entry(
            workspace_id,
            state.tab.session,
            entry,
            source_archives=source_archives,
            source_label=state.tab.session.source_label,
            is_overlay=is_overlay,
        )
        if handle is None:
            self._pending_nav.pop(origin_key, None)

    def _find_nested_archive_source(
        self,
        state: _WorkspaceState,
        virtual_path: str,
    ) -> Path | None:
        """Return the backing `.big` path when `virtual_path` came from an archive."""
        if state.handle is None or self._is_handle_busy(state.handle):
            return None
        target_key = _normalize_vkey(virtual_path)
        if not target_key:
            return None
        try:
            entries = self._service.list_entries(state.handle)
        except ForgeError:
            return None
        for entry in entries:
            if (
                entry.source_archive is not None
                and _normalize_vkey(entry.path) == target_key
            ):
                return entry.source_archive
        return None

    def _apply_navigation(
        self,
        tab: IniEditorTab | StrEditorTab,
        pending: _PendingNavigation,
    ) -> None:
        """Apply a resolved `_PendingNavigation` target to an open editor tab."""
        if isinstance(tab, IniEditorTab):
            tab.navigate_to_target(
                node_path=pending.node_path,
                block_path=pending.block_path,
                line=pending.line,
                property_key=pending.property_key,
            )
        else:
            tab.navigate_to_target(
                entry_index=pending.entry_index,
                str_key=pending.str_key,
            )

    @Slot(str, object)
    def _on_scan_succeeded(self, job_id: str, result: object) -> None:
        """Open a new `WorkspaceFolderTab` or refresh an existing one."""
        self._pending_scan_handles.pop(job_id, None)
        pending = self._pending_scans.pop(job_id, None)
        if pending is None or self._is_closing:
            return
        if not isinstance(result, ScanWorkspaceFolderResult):
            return
        _folder, refresh_tab = pending
        if refresh_tab is not None:
            if (
                not is_qt_object_valid(refresh_tab)
                or self._state_for_tab(refresh_tab) is None
            ):
                return
            refresh_tab.replace_tree(result.tree_root)
            self.status_message.emit(
                f"Refreshed workspace '{refresh_tab.tab_title}'.",
                3_000,
            )
            return

        self._settings.add_recent_workspace(result.root_dir)
        self._settings.last_workspace_dir = str(result.root_dir)
        self.recent_workspaces_changed.emit()
        self.settings_changed.emit()
        self.workspace_folder_opened.emit(result.root_dir, result.tree_root)

    @Slot(str, object)
    def _on_scan_failed(self, job_id: str, error: object) -> None:
        """Report failed folder scans and prune missing recent workspaces."""
        self._pending_scan_handles.pop(job_id, None)
        pending = self._pending_scans.pop(job_id, None)
        if pending is None or self._is_closing:
            return
        folder, refresh_tab = pending
        if refresh_tab is None and not folder.exists():
            self._settings.remove_recent_workspace(folder)
            self.recent_workspaces_changed.emit()
            self.settings_changed.emit()
        exc = error if isinstance(error, ForgeError) else WorkspaceError(str(error))
        self.log_message.emit(str(exc), "ERROR")
        self.status_message.emit(exc.user_message, 5_000)

    @Slot(str, str)
    def _on_scan_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear pending scan tracking on cancellation."""
        self._pending_scan_handles.pop(job_id, None)
        self._pending_scans.pop(job_id, None)

    @Slot(str)
    def _on_job_finished(self, job_id: str) -> None:
        """Release handle refcounts once a worker exits and drain queued jobs."""
        handle = self._job_handle_refs.get(job_id)
        self._release_handle_ref(job_id)
        if handle is None or self._is_closing:
            return
        for state in self._states.values():
            if state.handle is handle and state.in_flight_job_id is None:
                self._dispatch_next(state)
                break

    @Slot(str, object)
    def _on_index_succeeded(self, job_id: str, result: object) -> None:
        """Install a newly built `WorkspaceIndexHandle` or release if stale."""
        if not isinstance(result, IndexWorkspaceResult):
            return
        state = self._states.get(result.workspace_id)
        if (
            self._is_closing
            or state is None
            or job_id != state.in_flight_job_id
            or result.generation != state.generation
        ):
            result.index.release_documents()
            return

        self._release_state_handle(state)
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None
        state.handle = result.index
        state.analysis = result.analysis
        has_queued = bool(state.pending_updates or state.pending_reindex)
        state.is_stale = has_queued
        if not has_queued:
            state.stale_reason = ""

        if self._problems_dock.current_workspace_id() == state.workspace_id:
            self._display_problems_for(state.workspace_id)
        self.log_message.emit(
            f"Indexed '{state.tab.tab_title}': "
            f"{result.index.entry_count:,} entries, "
            f"{len(result.analysis.problems)} diagnostic(s).",
            "INFO",
        )
        self.status_message.emit(
            f"Analyzed '{state.tab.tab_title}' "
            f"({len(result.analysis.problems)} diagnostic(s)).",
            4_000,
        )
        self._dispatch_next(state)

    @Slot(str, object)
    def _on_analyze_succeeded(self, job_id: str, result: object) -> None:
        """Refresh diagnostics snapshot when an `AnalyzeWorkspaceJob` finishes."""
        if not isinstance(result, AnalyzeWorkspaceResult):
            return
        state = self._states.get(result.workspace_id)
        if (
            self._is_closing
            or state is None
            or job_id != state.in_flight_job_id
            or result.generation != state.generation
        ):
            return
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None
        state.analysis = result.analysis
        has_queued = bool(state.pending_updates or state.pending_reindex)
        state.is_stale = has_queued
        if not has_queued:
            state.stale_reason = ""
        if self._problems_dock.current_workspace_id() == state.workspace_id:
            self._display_problems_for(state.workspace_id)
        self._dispatch_next(state)

    @Slot(str, object)
    def _on_update_succeeded(self, job_id: str, result: object) -> None:
        """Apply incremental analysis results or fall back to full re-index."""
        if not isinstance(result, UpdateWorkspaceEntryResult):
            return
        state = self._states.get(result.workspace_id)
        if (
            self._is_closing
            or state is None
            or job_id != state.in_flight_job_id
            or result.generation != state.generation
        ):
            return
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None

        if result.needs_full_reindex:
            self._start_reindex(state)
            return
        if result.analysis is not None:
            state.analysis = result.analysis
            state.is_stale = False
            state.stale_reason = ""
            if self._problems_dock.current_workspace_id() == state.workspace_id:
                self._display_problems_for(state.workspace_id)
        self._dispatch_next(state)

    @Slot(str, object)
    def _on_trace_succeeded(self, job_id: str, result: object) -> None:
        """Display completed symbol trace results inside `ReferencesDock`."""
        if not isinstance(result, TraceUsageResult):
            return
        state = self._states.get(result.workspace_id)
        if (
            self._is_closing
            or state is None
            or job_id != state.in_flight_job_id
            or result.generation != state.generation
        ):
            return
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None
        state.last_trace = result.report
        if self._references_dock.current_workspace_id() == state.workspace_id:
            self._display_references_for(state.workspace_id)
        self.status_message.emit(
            f"Found {len(result.report.hits)} reference(s) for "
            f"'{result.report.query_label}'.",
            4_000,
        )
        self._dispatch_next(state)

    @Slot(str, object)
    def _on_workspace_job_failed(self, job_id: str, error: object) -> None:
        """Clear active job state and report failures without stalling the queue."""
        state = self._find_state_by_job_id(job_id)
        if state is None:
            return
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None
        if not self._is_closing:
            exc = error if isinstance(error, ForgeError) else WorkspaceError(str(error))
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
        self._dispatch_next(state)

    @Slot(str, str)
    def _on_workspace_job_cancelled(self, job_id: str, _reason: str) -> None:
        """Clear active job state on cooperative cancellation and drain next job."""
        state = self._find_state_by_job_id(job_id)
        if state is None:
            return
        state.in_flight_job_id = None
        state.in_flight_handle = None
        state.in_flight_kind = None
        self._dispatch_next(state)

    def _find_state_by_job_id(self, job_id: str) -> _WorkspaceState | None:
        """Locate the `_WorkspaceState` currently executing `job_id`."""
        for state in self._states.values():
            if state.in_flight_job_id == job_id:
                return state
        return None

    @Slot(str, object)
    def _on_problem_activated(self, workspace_id: str, problem: object) -> None:
        """Route `ProblemsDock.problem_activated` into location navigation."""
        if isinstance(problem, WorkspaceProblem):
            self.navigate_to_problem(workspace_id, problem)

    @Slot(str, object)
    def _on_declaration_activated(self, workspace_id: str, decl: object) -> None:
        """Route `ProblemsDock.declaration_activated` into location navigation."""
        if isinstance(decl, ConstructDeclarationInfo):
            self.navigate_to_declaration(workspace_id, decl)

    @Slot(str, object)
    def _on_reference_activated(self, workspace_id: str, hit: object) -> None:
        """Route `ReferencesDock.reference_activated` into location navigation."""
        if isinstance(hit, ReferenceHit):
            self.navigate_to_reference(workspace_id, hit)

    @Slot(bool)
    def _on_transitive_toggled(self, transitive: bool) -> None:
        """Re-run active `#include` traces when the transitive toggle changes."""
        if self._is_closing:
            return
        ws_id = self._references_dock.current_workspace_id()
        if not ws_id:
            return
        state = self._states.get(ws_id)
        if (
            state is None
            or state.last_trace_request is None
            or state.last_trace_request.kind != "include"
        ):
            return
        req = _TraceRequest(
            kind="include",
            query=state.last_trace_request.query,
            transitive=transitive,
        )
        state.last_trace_request = req
        if (
            state.handle is not None
            and state.in_flight_job_id is None
            and not self._is_handle_busy(state.handle)
        ):
            self._start_trace(state, req)
        else:
            state.pending_trace = req

    @Slot(object)
    def _on_editor_opened(self, tab: object) -> None:
        """Apply any queued jump target once an async editor open completes."""
        if not isinstance(tab, (IniEditorTab, StrEditorTab)):
            return
        try:
            origin_key = build_origin_key(tab.origin)
        except ForgeError:
            return
        pending = self._pending_nav.pop(origin_key, None)
        if pending is not None:
            self._apply_navigation(tab, pending)

    @Slot(str)
    def _on_editor_open_failed(self, origin_key: str) -> None:
        """Discard stale pending navigation targets after open failure/cancel."""
        self._pending_nav.pop(origin_key, None)

    @Slot(object)
    def _on_focus_editor_requested(self, tab: object) -> None:
        """Apply/clear any pending navigation target when focusing an open editor."""
        if not isinstance(tab, (IniEditorTab, StrEditorTab)):
            return
        try:
            origin_key = build_origin_key(tab.origin)
        except ForgeError:
            return
        pending = self._pending_nav.pop(origin_key, None)
        if pending is not None:
            self._apply_navigation(tab, pending)


__all__ = ["WorkspaceController", "WorkspaceTab"]
