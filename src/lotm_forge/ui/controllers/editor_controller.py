"""
@file src/lotm_forge/ui/controllers/editor_controller.py
@brief Controller managing INI/INC/STR editor tabs, staging stores, saves, and exports.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget
from shiboken6 import isValid as is_qt_object_valid

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.ini_document import IniDocumentSession
from lotm_forge.core.paths import normalize_path_key
from lotm_forge.core.pipeline import (
    ArchiveOrigin,
    DiskOrigin,
    DocumentOrigin,
    StagedPatchStore,
)
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
)
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.str_document import StrDocumentSession
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.export_staged_patch_dialog import ExportStagedPatchDialog
from lotm_forge.ui.views.ini_editor_tab import IniEditorTab
from lotm_forge.ui.views.str_editor_tab import StrEditorTab
from lotm_forge.workers.ini_jobs import (
    ArchiveExportSource,
    ExportStagedPatchCallable,
    ExportStagedPatchJob,
    ExportStagedPatchResult,
    OpenIniDocumentJob,
    OpenIniResult,
    OpenStrDocumentJob,
    OpenStrResult,
    SaveDocumentJob,
    SaveDocumentResult,
)
from lotm_forge.workers.job_manager import JobHandle, JobManager

type EditorTab = IniEditorTab | StrEditorTab
type CloseCallback = Callable[[bool], None]

CONFIG_FILE_FILTER = (
    "BFME Config & Localization (*.ini *.inc *.str);;"
    "INI / INC Files (*.ini *.inc);;"
    "STR Localization Files (*.str);;"
    "All Files (*)"
)
EDITABLE_CONFIG_EXTENSIONS: frozenset[str] = frozenset({".ini", ".inc", ".str"})


def build_origin_key(origin: DocumentOrigin) -> str:
    """
    Build a normalized deduplication key for a disk or archive/overlay origin.

    Parameters
    ----------
    origin : DocumentOrigin
        Disk or archive/overlay document origin descriptor.

    Returns
    -------
    str
        Case-folded unique key used to prevent duplicate open editor tabs.
    """
    if isinstance(origin, DiskOrigin):
        return f"disk:{normalize_path_key(origin.file_path)}"
    return f"archive:{origin.workspace_id}:{origin.entry_name.lower()}"


@dataclass(frozen=True, slots=True)
class _PendingOpen:
    """Metadata retained while an `OpenIniDocumentJob` or `OpenStrDocumentJob` runs."""

    key: str
    origin: DocumentOrigin


@dataclass(frozen=True, slots=True)
class _PendingSave:
    """Metadata retained while a `SaveDocumentJob` runs."""

    tab: EditorTab
    lease_id: str
    is_copy: bool
    serialized: bytes
    on_complete: CloseCallback | None


@dataclass(frozen=True, slots=True)
class _PendingExport:
    """Metadata retained while an `ExportStagedPatchJob` runs."""

    workspace_id: str
    lease_id: str
    open_after_export: bool


class EditorController(QObject):
    """
    Coordinates opening, deduplicating, saving, staging, and exporting INI/STR files.

    Parameters
    ----------
    settings : AppSettings
        Shared application settings storing recent config files and format options.
    job_manager : JobManager
        Shared background worker manager executing INI/STR/export jobs.
    write_guard : WritePathGuard
        Shared filesystem lease guard blocking overlapping writes and open `.big`
        overwrites.
    parent_widget : QWidget | None, default=None
        Parent widget for modal file dialogs and error prompts.
    export_fn : ExportStagedPatchCallable | None, default=None
        Optional export callable override for deterministic tests.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Attributes
    ----------
    editor_opened : Signal(object)
        Emitted with the newly instantiated editor tab after async open finishes.
    editor_open_failed : Signal(str)
        Emitted with the origin key when an async open fails or is cancelled.
    focus_editor_requested : Signal(object)
        Emitted with an existing editor tab when reopened.
    document_saved : Signal(object, bytes)
        Emitted with ``(file_path, serialized_bytes)`` after a disk save succeeds.
    staged_store_changed : Signal(str, int, int)
        Emitted with `(workspace_id, count, total_bytes)` whenever staging mutates.
    staged_entry_changed : Signal(str, str, object)
        Emitted with ``(workspace_id, entry_name, bytes_or_none)`` on stage,
        unstage, or bulk discard (empty `entry_name`).
    open_archive_requested : Signal(object)
        Emitted with `pathlib.Path` when an exported `.big` should open in a new tab.
    recent_configs_changed : Signal()
        Emitted whenever `settings.recent_config_files` changes.
    settings_changed : Signal()
        Emitted whenever persisted settings should be saved.
    log_message : Signal(str, str)
        Emitted with `(message, level)` for the Output Log dock.
    status_message : Signal(str, int)
        Emitted with `(message, timeout_ms)` for the status bar.
    """

    editor_opened = Signal(object)
    editor_open_failed = Signal(str)
    focus_editor_requested = Signal(object)
    document_saved = Signal(object, bytes)
    staged_store_changed = Signal(str, int, int)
    staged_entry_changed = Signal(str, str, object)
    open_archive_requested = Signal(object)
    recent_configs_changed = Signal()
    settings_changed = Signal()
    log_message = Signal(str, str)
    status_message = Signal(str, int)

    def __init__(
        self,
        settings: AppSettings,
        job_manager: JobManager,
        write_guard: WritePathGuard,
        *,
        parent_widget: QWidget | None = None,
        export_fn: ExportStagedPatchCallable | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._job_manager = job_manager
        self._write_guard = write_guard
        self._parent_widget = parent_widget
        self._export_fn = export_fn
        self._is_closing = False

        self._open_editors: dict[str, EditorTab] = {}
        self._closed_editor_ids: set[int] = set()
        self._pending_opens: dict[str, _PendingOpen] = {}
        self._pending_saves: dict[str, _PendingSave] = {}
        self._pending_exports: dict[str, _PendingExport] = {}
        self._staged_stores: dict[str, StagedPatchStore] = {}

    def mark_closing(self) -> None:
        """Suppress late UI callbacks while the main window is shutting down."""
        self._is_closing = True

    def get_open_editor(self, key: str) -> EditorTab | None:
        """Return an already-open editor tab matching `key`, or ``None``."""
        return self._open_editors.get(key)

    def get_store(self, workspace_id: str) -> StagedPatchStore | None:
        """Return the `StagedPatchStore` for `workspace_id`, or ``None``."""
        return self._staged_stores.get(workspace_id)

    def get_or_create_store(self, workspace_id: str) -> StagedPatchStore:
        """Return or initialize the `StagedPatchStore` for `workspace_id`."""
        store = self._staged_stores.get(workspace_id)
        if store is None:
            store = StagedPatchStore()
            self._staged_stores[workspace_id] = store
        return store

    def staged_count(self, workspace_id: str) -> int:
        """Return the number of currently staged entries for `workspace_id`."""
        store = self._staged_stores.get(workspace_id)
        return store.count if store is not None else 0

    def discard_staged(self, workspace_id: str) -> int:
        """
        Clear all staged entries for `workspace_id` and emit store update.

        Parameters
        ----------
        workspace_id : str
            Identifier of the owning archive or overlay workspace tab.

        Returns
        -------
        int
            Number of staged entries removed.
        """
        store = self._staged_stores.get(workspace_id)
        if store is None:
            return 0
        removed = store.clear()
        self.staged_store_changed.emit(workspace_id, 0, 0)
        if removed:
            # Empty entry_name denotes bulk discard so workspace indexes re-index.
            self.staged_entry_changed.emit(workspace_id, "", None)
            self.log_message.emit(
                f"Discarded {removed} staged change(s).",
                "INFO",
            )
            self.status_message.emit(
                f"Discarded {removed} staged change(s).",
                3_000,
            )
        return removed

    def unstage_entry(self, workspace_id: str, virtual_path: str) -> bool:
        """
        Remove a single entry from `workspace_id`'s staging store.

        Parameters
        ----------
        workspace_id : str
            Identifier of the owning archive or overlay workspace tab.
        virtual_path : str
            Archive-internal virtual path of the staged entry to remove.

        Returns
        -------
        bool
            ``True`` if an entry existed and was removed.
        """
        store = self._staged_stores.get(workspace_id)
        if store is None:
            return False
        removed = store.unstage(virtual_path)
        if removed:
            self.staged_store_changed.emit(workspace_id, store.count, store.total_bytes)
            self.staged_entry_changed.emit(workspace_id, virtual_path, None)
        return removed

    def remove_workspace_store(self, workspace_id: str) -> None:
        """
        Drop the staging store associated with a closed workspace tab.

        Parameters
        ----------
        workspace_id : str
            Identifier of the closing workspace tab.
        """
        self._staged_stores.pop(workspace_id, None)

    def editors_for_workspace(self, workspace_id: str) -> list[EditorTab]:
        """
        Return all open non-detached editor tabs originating from `workspace_id`.

        Parameters
        ----------
        workspace_id : str
            Identifier of the owning archive or overlay workspace tab.

        Returns
        -------
        list[EditorTab]
            Active non-detached editor tabs referencing `workspace_id`.
        """
        return [
            tab
            for tab in self._open_editors.values()
            if isinstance(tab.origin, ArchiveOrigin)
            and tab.origin.workspace_id == workspace_id
            and not tab.is_detached
        ]

    def detach_workspace_editors(
        self,
        workspace_id: str,
        workspace_label: str,
    ) -> int:
        """
        Detach open archive-backed editors when their parent workspace tab closes.

        Parameters
        ----------
        workspace_id : str
            Identifier of the closing workspace tab.
        workspace_label : str
            Human-readable archive or overlay label displayed in the notice bar.

        Returns
        -------
        int
            Number of open editor tabs switched to Save Copy As mode.
        """
        editors = self.editors_for_workspace(workspace_id)
        for tab in editors:
            tab.detach_to_save_copy_mode(
                f"Source workspace '{workspace_label}' was closed. "
                "Use Save Copy As (Ctrl+Shift+S) to export edits to disk.",
            )
        return len(editors)

    def unregister_editor(self, tab: EditorTab) -> None:
        """
        Remove a closed editor tab from the open-origin deduplication registry.

        Parameters
        ----------
        tab : EditorTab
            Closing `IniEditorTab` or `StrEditorTab` instance.
        """
        self._closed_editor_ids.add(id(tab))
        to_remove = [key for key, item in self._open_editors.items() if item is tab]
        for key in to_remove:
            self._open_editors.pop(key, None)

    def prompt_open_config_paths(self) -> list[Path]:
        """Display a multi-file open dialog for `.ini`, `.inc`, and `.str` files."""
        start_dir = self._settings.last_config_open_dir or self._settings.last_open_dir
        paths, _selected = QFileDialog.getOpenFileNames(
            self._parent_widget,
            "Open Config or Localization File",
            start_dir,
            CONFIG_FILE_FILTER,
        )
        return [Path(p) for p in paths if p]

    def open_disk_file(self, file_path: str | os.PathLike[str]) -> JobHandle | None:
        """
        Open a `.ini`, `.inc`, or `.str` file from disk in an editor tab.

        Deduplicates already-open disk origins by focusing the existing tab.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to the `.ini`, `.inc`, or `.str` file on disk.

        Returns
        -------
        JobHandle | None
            Submitted open job handle, or ``None`` if unsupported or already open.
        """
        path = Path(file_path)
        ext = path.suffix.lower()
        if ext not in EDITABLE_CONFIG_EXTENSIONS:
            self.status_message.emit(
                f"Unsupported config file extension '{path.suffix or '<none>'}'.",
                4_000,
            )
            return None

        origin: DocumentOrigin = DiskOrigin(file_path=path)
        try:
            key = build_origin_key(origin)
        except ForgeError as exc:
            self._show_error("Open Config File Failed", exc)
            return None
        existing = self._open_editors.get(key)
        if existing is not None:
            self.focus_editor_requested.emit(existing)
            return None
        if any(pending.key == key for pending in self._pending_opens.values()):
            return None

        self._settings.last_config_open_dir = str(path.parent)
        self.settings_changed.emit()

        job: OpenIniDocumentJob | OpenStrDocumentJob
        if ext == ".str":
            job = OpenStrDocumentJob(
                path,
                format_options=self._settings.str_format_options,
            )
        else:
            job = OpenIniDocumentJob(
                path,
                format_options=self._settings.ini_format_options,
            )
        return self._submit_open_job(job, key=key, origin=origin)

    def open_archive_entry(
        self,
        workspace_id: str,
        session: ArchiveSessionProtocol,
        entry: ArchiveEntryInfo,
        *,
        source_archives: tuple[Path, ...],
        source_label: str,
        is_overlay: bool,
    ) -> JobHandle | None:
        """
        Open an archive or overlay `.ini`/`.inc`/`.str` entry in an editor tab.

        Loads previously staged bytes when present while retaining archive
        `original_bytes` for Revert to Original.

        Parameters
        ----------
        workspace_id : str
            Owning archive or overlay workspace tab identifier.
        session : ArchiveSessionProtocol
            Open archive or overlay session leased for the read job.
        entry : ArchiveEntryInfo
            Target archive entry metadata.
        source_archives : tuple[pathlib.Path, ...]
            Backing `.big` file paths for origin metadata.
        source_label : str
            Human-readable source archive or overlay label.
        is_overlay : bool
            Whether the entry originates from a `BigOverlaySession`.

        Returns
        -------
        JobHandle | None
            Submitted open job handle, or ``None`` if unsupported or already open.
        """
        ext = entry.extension.lower()
        if ext not in EDITABLE_CONFIG_EXTENSIONS:
            self.status_message.emit(
                f"Entry '{entry.name}' cannot be opened in the config editor.",
                4_000,
            )
            return None

        origin: DocumentOrigin = ArchiveOrigin(
            workspace_id=workspace_id,
            source_archives=source_archives,
            source_label=source_label,
            entry_name=entry.name,
            is_overlay=is_overlay,
        )
        key = build_origin_key(origin)
        existing = self._open_editors.get(key)
        if existing is not None:
            self.focus_editor_requested.emit(existing)
            return None
        if any(pending.key == key for pending in self._pending_opens.values()):
            return None

        store = self._staged_stores.get(workspace_id)
        staged = store.get(entry.name) if store is not None else None
        staged_bytes = staged.data if staged is not None else None

        job: OpenIniDocumentJob | OpenStrDocumentJob
        if ext == ".str":
            job = OpenStrDocumentJob(
                session=session,
                entry_name=entry.name,
                staged_bytes=staged_bytes,
                format_options=self._settings.str_format_options,
            )
        else:
            job = OpenIniDocumentJob(
                session=session,
                entry_name=entry.name,
                staged_bytes=staged_bytes,
                format_options=self._settings.ini_format_options,
            )
        return self._submit_open_job(job, key=key, origin=origin)

    def save_or_stage(
        self,
        tab: EditorTab,
        *,
        on_complete: CloseCallback | None = None,
    ) -> bool:
        """
        Route `Ctrl+S` to disk atomic save or per-workspace staging.

        Parameters
        ----------
        tab : EditorTab
            Active `IniEditorTab` or `StrEditorTab`.
        on_complete : CloseCallback | None, default=None
            Optional callback receiving ``True`` on save/stage success or ``False``
            on cancel/error (used for deferred close flows).

        Returns
        -------
        bool
            ``True`` when staging completed synchronously or a disk save job was
            submitted; ``False`` if cancelled or blocked before submission.
        """
        if tab.is_detached:
            return self.save_copy_as(tab, on_complete=on_complete)

        try:
            serialized, warning = tab.serialize_current_bytes()
        except ForgeError as exc:
            self._show_error("Save Failed", exc)
            if on_complete is not None:
                on_complete(False)
            return False

        if warning is not None and not self._confirm_encoding_fallback(warning):
            if on_complete is not None:
                on_complete(False)
            return False

        origin = tab.origin
        if isinstance(origin, ArchiveOrigin):
            store = self.get_or_create_store(origin.workspace_id)
            if serialized == tab.session.original_bytes or tab.is_reverted_to_original:
                store.unstage(origin.entry_name)
                tab.mark_staged(
                    tab.session.original_bytes,
                    expected_revision=tab.revision,
                )
                self.staged_store_changed.emit(
                    origin.workspace_id,
                    store.count,
                    store.total_bytes,
                )
                self.staged_entry_changed.emit(
                    origin.workspace_id,
                    origin.entry_name,
                    None,
                )
                self.status_message.emit(
                    f"Unstaged unchanged entry '{origin.entry_name}'.",
                    3_000,
                )
            else:
                effective_enc = (
                    "utf-8" if warning is not None else tab.session.source_encoding
                )
                store.stage(origin.entry_name, serialized, effective_enc)
                tab.mark_staged(
                    serialized if warning is not None else None,
                    expected_revision=tab.revision,
                )
                self.staged_store_changed.emit(
                    origin.workspace_id,
                    store.count,
                    store.total_bytes,
                )
                self.staged_entry_changed.emit(
                    origin.workspace_id,
                    origin.entry_name,
                    serialized,
                )
                self.log_message.emit(
                    f"Staged '{origin.entry_name}' ({len(serialized):,} bytes).",
                    "INFO",
                )
                self.status_message.emit(
                    f"Staged '{origin.entry_name}' for patch export.",
                    3_000,
                )
            if on_complete is not None:
                on_complete(True)
            return True

        return self._submit_disk_save(
            tab,
            origin.file_path,
            serialized,
            is_copy=False,
            on_complete=on_complete,
        )

    def save_copy_as(
        self,
        tab: EditorTab,
        *,
        on_complete: CloseCallback | None = None,
    ) -> bool:
        """
        Prompt for a disk destination and save a copy atomically.

        Parameters
        ----------
        tab : EditorTab
            Active `IniEditorTab` or `StrEditorTab` to export.
        on_complete : CloseCallback | None, default=None
            Optional callback receiving ``True`` on success or ``False`` on
            cancel/error.

        Returns
        -------
        bool
            ``True`` when `SaveDocumentJob` was submitted, ``False`` otherwise.
        """
        default_name = (
            tab.origin.file_path.name
            if isinstance(tab.origin, DiskOrigin)
            else tab.origin.entry_name.rsplit("\\", 1)[-1]
        )
        base_dir = (
            self._settings.last_config_save_dir
            or self._settings.last_config_open_dir
            or ""
        )
        initial = str(Path(base_dir) / default_name) if base_dir else default_name
        chosen, _filter = QFileDialog.getSaveFileName(
            self._parent_widget,
            "Save Copy As",
            initial,
            CONFIG_FILE_FILTER,
        )
        if not chosen:
            if on_complete is not None:
                on_complete(False)
            return False

        target_path = Path(chosen)
        if not target_path.suffix:
            target_path = target_path.with_suffix(
                ".str" if isinstance(tab, StrEditorTab) else ".ini",
            )
        self._settings.last_config_save_dir = str(target_path.parent)
        self.settings_changed.emit()

        try:
            serialized, warning = tab.serialize_current_bytes()
        except ForgeError as exc:
            self._show_error("Save Copy Failed", exc)
            if on_complete is not None:
                on_complete(False)
            return False

        if warning is not None and not self._confirm_encoding_fallback(warning):
            if on_complete is not None:
                on_complete(False)
            return False

        return self._submit_disk_save(
            tab,
            target_path,
            serialized,
            is_copy=not tab.is_detached,
            on_complete=on_complete,
        )

    def prompt_and_export_staged(
        self,
        workspace_id: str,
        source: ArchiveExportSource,
        source_label: str,
    ) -> JobHandle | None:
        """
        Open `ExportStagedPatchDialog` and start `ExportStagedPatchJob`.

        Parameters
        ----------
        workspace_id : str
            Owning archive or overlay workspace tab identifier.
        source : ArchiveExportSource
            Backing `.big` path or active archive/overlay session.
        source_label : str
            Human-readable archive or overlay label for the dialog title.

        Returns
        -------
        JobHandle | None
            Submitted `ExportStagedPatchJob` handle, or ``None`` if cancelled/empty.
        """
        store = self._staged_stores.get(workspace_id)
        if store is None or store.count == 0:
            self.status_message.emit("No staged changes to export.", 3_000)
            return None

        dialog = ExportStagedPatchDialog(
            source_label,
            store.entries(),
            default_output_dir=self._settings.last_patch_output_dir
            or self._settings.last_open_dir,
            parent=self._parent_widget,
        )
        dialog.entry_unstaged.connect(
            lambda vpath: self.unstage_entry(workspace_id, vpath),
        )
        if dialog.exec() != int(ExportStagedPatchDialog.DialogCode.Accepted):
            return None
        request = dialog.export_request()
        if request is None or store.count == 0:
            return None

        self._settings.last_patch_output_dir = str(request.output_file.parent)
        self.settings_changed.emit()

        return self.export_staged_patch(
            workspace_id,
            source,
            request.output_file,
            patch_only=request.patch_only,
            open_after_export=request.open_after_export,
        )

    def export_staged_patch(
        self,
        workspace_id: str,
        source: ArchiveExportSource,
        output_file: str | os.PathLike[str],
        *,
        patch_only: bool,
        open_after_export: bool = False,
    ) -> JobHandle | None:
        """
        Guard `output_file` via `WritePathGuard` and run `ExportStagedPatchJob`.

        Parameters
        ----------
        workspace_id : str
            Owning workspace tab identifier whose staged entries are exported.
        source : ArchiveExportSource
            Backing `.big` path or active archive/overlay session.
        output_file : str | os.PathLike[str]
            Destination `.big` archive path.
        patch_only : bool
            ``True`` to emit a minimal delta patch; ``False`` to rebuild the archive.
        open_after_export : bool, default=False
            Whether to request opening `output_file` upon successful export.

        Returns
        -------
        JobHandle | None
            Submitted `ExportStagedPatchJob` handle, or ``None`` if blocked/empty.
        """
        store = self._staged_stores.get(workspace_id)
        if store is None or store.count == 0:
            self.status_message.emit("No staged changes to export.", 3_000)
            return None

        out_path = Path(output_file)
        try:
            lease_id = self._write_guard.acquire_write(
                out_path,
                kind="file",
                description=f"export staged patch '{out_path.name}'",
            )
        except ForgeError as exc:
            self._show_error("Export Staged Patch Failed", exc)
            return None

        job = ExportStagedPatchJob(
            source,
            store.entries(),
            out_path,
            patch_only=patch_only,
            export_fn=self._export_fn,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_export_succeeded, queued)
        job.signals.failed.connect(self._on_export_failed, queued)
        job.signals.cancelled.connect(self._on_export_cancelled, queued)

        self._pending_exports[job.job_id] = _PendingExport(
            workspace_id=workspace_id,
            lease_id=lease_id,
            open_after_export=open_after_export,
        )
        try:
            return self._job_manager.submit(job)
        except ForgeError as exc:
            self._pending_exports.pop(job.job_id, None)
            self._write_guard.release_write(lease_id)
            self._show_error("Export Staged Patch Failed", exc)
            return None

    def _submit_open_job(
        self,
        job: OpenIniDocumentJob | OpenStrDocumentJob,
        *,
        key: str,
        origin: DocumentOrigin,
    ) -> JobHandle | None:
        """Wire signals and submit an INI/STR open job."""
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_open_succeeded, queued)
        job.signals.failed.connect(self._on_open_failed, queued)
        job.signals.cancelled.connect(self._on_open_cancelled, queued)
        self._pending_opens[job.job_id] = _PendingOpen(key=key, origin=origin)
        try:
            return self._job_manager.submit(job)
        except ForgeError as exc:
            self._pending_opens.pop(job.job_id, None)
            self.editor_open_failed.emit(key)
            self._show_error("Open Config File Failed", exc)
            return None

    def _submit_disk_save(
        self,
        tab: EditorTab,
        target_path: Path,
        serialized: bytes,
        *,
        is_copy: bool,
        on_complete: CloseCallback | None,
    ) -> bool:
        """Acquire a `WritePathGuard` file lease and submit `SaveDocumentJob`."""
        try:
            lease_id = self._write_guard.acquire_write(
                target_path,
                kind="file",
                description=f"save '{target_path.name}'",
            )
        except ForgeError as exc:
            self._show_error("Save Failed", exc)
            if on_complete is not None:
                on_complete(False)
            return False

        doc_kind: Literal["ini", "str"] = (
            "str" if isinstance(tab, StrEditorTab) else "ini"
        )
        job = SaveDocumentJob(
            target_path,
            serialized,
            tab.revision,
            doc_kind=doc_kind,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_save_succeeded, queued)
        job.signals.failed.connect(self._on_save_failed, queued)
        job.signals.cancelled.connect(self._on_save_cancelled, queued)

        self._pending_saves[job.job_id] = _PendingSave(
            tab=tab,
            lease_id=lease_id,
            is_copy=is_copy,
            serialized=serialized,
            on_complete=on_complete,
        )
        try:
            self._job_manager.submit(job)
        except ForgeError as exc:
            self._pending_saves.pop(job.job_id, None)
            self._write_guard.release_write(lease_id)
            self._show_error("Save Failed", exc)
            if on_complete is not None:
                on_complete(False)
            return False
        return True

    def _confirm_encoding_fallback(self, warning: str) -> bool:
        """Warn explicitly before falling back from a legacy codec to UTF-8."""
        choice = QMessageBox.question(
            self._parent_widget,
            "Encoding Fallback Warning",
            f"{warning}\n\nProceed and encode using UTF-8?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    def _show_error(self, title: str, exc: ForgeError) -> None:
        """Log and display a modal error box for a translated `ForgeError`."""
        self.log_message.emit(str(exc), "ERROR")
        self.status_message.emit(exc.user_message, 5_000)
        box = QMessageBox(self._parent_widget)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(exc.user_message)
        if exc.detail:
            box.setDetailedText(exc.detail)
        box.exec()

    @Slot(str, object)
    def _on_open_succeeded(self, job_id: str, result: object) -> None:
        """Instantiate an `IniEditorTab` or `StrEditorTab` and emit `editor_opened`."""
        pending = self._pending_opens.pop(job_id, None)
        if pending is None or self._is_closing:
            return
        if pending.key in self._open_editors:
            self.focus_editor_requested.emit(self._open_editors[pending.key])
            return

        tab: EditorTab
        if isinstance(result, OpenIniResult):
            tab = IniEditorTab(
                result.session,
                pending.origin,
                self._job_manager,
                format_options=self._settings.ini_format_options,
                initial_preview_text=result.formatted_text,
                initial_diagnostics=result.diagnostics,
                theme=self._settings.theme,
            )
        elif isinstance(result, OpenStrResult):
            tab = StrEditorTab(
                result.session,
                pending.origin,
                self._job_manager,
                format_options=self._settings.str_format_options,
                theme=self._settings.theme,
            )
        else:
            return

        if isinstance(pending.origin, DiskOrigin):
            self._settings.add_recent_config_file(pending.origin.file_path)
            self.recent_configs_changed.emit()
            self.settings_changed.emit()

        self._closed_editor_ids.discard(id(tab))
        self._open_editors[pending.key] = tab
        self.editor_opened.emit(tab)
        self.log_message.emit(f"Opened editor: {tab.tab_title}", "INFO")

    @Slot(str, object)
    def _on_open_failed(self, job_id: str, error: object) -> None:
        """Report failed config open job and prune missing files from MRU."""
        pending = self._pending_opens.pop(job_id, None)
        if pending is None or self._is_closing:
            return
        if (
            isinstance(pending.origin, DiskOrigin)
            and not pending.origin.file_path.exists()
        ):
            self._settings.remove_recent_config_file(pending.origin.file_path)
            self.recent_configs_changed.emit()
            self.settings_changed.emit()
        exc = error if isinstance(error, ForgeError) else ForgeError(str(error))
        self.editor_open_failed.emit(pending.key)
        self._show_error("Open Config File Failed", exc)

    @Slot(str, str)
    def _on_open_cancelled(self, job_id: str, _reason: str) -> None:
        """Clean up pending state when an open job is cancelled."""
        pending = self._pending_opens.pop(job_id, None)
        if pending is not None:
            self.editor_open_failed.emit(pending.key)

    @Slot(str, object)
    def _on_save_succeeded(self, job_id: str, result: object) -> None:
        """Release write lease, apply reclaimed session, and invoke close callback."""
        pending = self._pending_saves.pop(job_id, None)
        if pending is None:
            return
        self._write_guard.release_write(pending.lease_id)
        if self._is_closing:
            if pending.on_complete is not None:
                pending.on_complete(False)
            return
        if not isinstance(result, SaveDocumentResult):
            if pending.on_complete is not None:
                pending.on_complete(False)
            return

        tab = pending.tab
        tab_alive = id(tab) not in self._closed_editor_ids and is_qt_object_valid(tab)
        applied_clean = tab_alive
        if not pending.is_copy and tab_alive:
            new_session = result.session
            if isinstance(tab, IniEditorTab):
                if isinstance(new_session, IniDocumentSession):
                    applied_clean = tab.apply_saved_session(
                        new_session,
                        expected_revision=result.revision,
                    )
            elif isinstance(new_session, StrDocumentSession):
                applied_clean = tab.apply_saved_session(
                    new_session,
                    expected_revision=result.revision,
                )

        self._settings.add_recent_config_file(result.file_path)
        self.recent_configs_changed.emit()
        self.settings_changed.emit()
        self.document_saved.emit(result.file_path, pending.serialized)
        self.log_message.emit(
            f"Saved '{result.file_path.name}' ({result.bytes_written:,} bytes).",
            "INFO",
        )
        self.status_message.emit(f"Saved '{result.file_path.name}'.", 3_000)

        if pending.on_complete is not None:
            pending.on_complete(applied_clean)

    @Slot(str, object)
    def _on_save_failed(self, job_id: str, error: object) -> None:
        """Release write lease, report failure, and abort any deferred close."""
        pending = self._pending_saves.pop(job_id, None)
        if pending is None:
            return
        self._write_guard.release_write(pending.lease_id)
        if not self._is_closing:
            exc = error if isinstance(error, ForgeError) else ForgeError(str(error))
            self._show_error("Save Failed", exc)
        if pending.on_complete is not None:
            pending.on_complete(False)

    @Slot(str, str)
    def _on_save_cancelled(self, job_id: str, _reason: str) -> None:
        """Release write lease and abort any deferred close on cancel."""
        pending = self._pending_saves.pop(job_id, None)
        if pending is None:
            return
        self._write_guard.release_write(pending.lease_id)
        if pending.on_complete is not None:
            pending.on_complete(False)

    @Slot(str, object)
    def _on_export_succeeded(self, job_id: str, result: object) -> None:
        """Release write lease and optionally open the exported `.big` archive."""
        pending = self._pending_exports.pop(job_id, None)
        if pending is None:
            return
        self._write_guard.release_write(pending.lease_id)
        if not isinstance(result, ExportStagedPatchResult) or self._is_closing:
            return
        mode = "delta patch" if result.patch_only else "rebuilt archive"
        self.log_message.emit(
            f"Exported {mode} '{result.output_file.name}' "
            f"({result.entry_count} staged entry/entries).",
            "INFO",
        )
        self.status_message.emit(
            f"Exported '{result.output_file.name}'.",
            4_000,
        )
        if pending.open_after_export:
            self.open_archive_requested.emit(result.output_file)

    @Slot(str, object)
    def _on_export_failed(self, job_id: str, error: object) -> None:
        """Release write lease and show export failure dialog."""
        pending = self._pending_exports.pop(job_id, None)
        if pending is None:
            return
        self._write_guard.release_write(pending.lease_id)
        if not self._is_closing:
            exc = error if isinstance(error, ForgeError) else ForgeError(str(error))
            self._show_error("Export Staged Patch Failed", exc)

    @Slot(str, str)
    def _on_export_cancelled(self, job_id: str, _reason: str) -> None:
        """Release write lease when staged export is cancelled."""
        pending = self._pending_exports.pop(job_id, None)
        if pending is None:
            return
        self._write_guard.release_write(pending.lease_id)


__all__ = [
    "CONFIG_FILE_FILTER",
    "EDITABLE_CONFIG_EXTENSIONS",
    "CloseCallback",
    "EditorController",
    "EditorTab",
    "build_origin_key",
]
