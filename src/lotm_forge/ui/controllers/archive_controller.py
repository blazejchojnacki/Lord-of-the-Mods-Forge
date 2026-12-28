"""
@file src/lotm_forge/ui/controllers/archive_controller.py
@brief Controller orchestrating BIG4 open, extract, and pack background jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QWidget

from lotm_forge.core.errors import ArchiveNotFoundError, ForgeError
from lotm_forge.core.paths import normalize_path_key
from lotm_forge.core.session import OverwriteEntryInfo
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.overwrite_conflict_dialog import OverwriteConflictDialog
from lotm_forge.ui.dialogs.pack_dialog import PackDirectoryDialog, PackRequest
from lotm_forge.ui.models.archive_tree_model import format_byte_size
from lotm_forge.workers.archive_jobs import (
    CheckOverwritesJob,
    CheckOverwritesResult,
    ExtractableArchiveSession,
    ExtractArchiveJob,
    ExtractArchiveResult,
    ExtractEntryJob,
    ExtractEntryResult,
    OpenArchiveJob,
    OpenArchiveResult,
    PackCallable,
    PackDirectoryJob,
    PackDirectoryResult,
    SessionFactory,
)
from lotm_forge.workers.job_manager import JobHandle, JobManager


@dataclass(frozen=True, slots=True)
class _PendingExtract:
    """Extraction parameters awaiting overwrite-preflight completion."""

    session: ExtractableArchiveSession
    output_dir: Path
    filter_pattern: str
    label: str
    write_lease_id: str


class ArchiveController(QObject):
    """
    Orchestrates BIG4 archive open, extraction, and directory packing workflows.

    Parameters
    ----------
    job_manager : JobManager
        Shared background thread-pool manager used to schedule archive jobs.
    settings : AppSettings
        Mutable application settings updated with recent paths and directories.
    write_guard : WritePathGuard | None, default=None
        Shared filesystem conflict guard; created internally if ``None``.
    dialog_parent : QWidget | None, default=None
        Parent widget for native file pickers, error dialogs, and pack dialog.
    session_factory : SessionFactory | None, default=None
        Optional archive session factory forwarded to `OpenArchiveJob`.
    pack_fn : PackCallable | None, default=None
        Optional packer callable forwarded to `PackDirectoryJob`.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Attributes
    ----------
    archive_opened : Signal(object)
        Emitted with `OpenArchiveResult` when an archive finishes loading.
    open_path_requested : Signal(object)
        Emitted with `pathlib.Path` when a newly packed archive should be opened.
    recent_files_changed : Signal()
        Emitted whenever `settings.recent_files` is modified.
    settings_changed : Signal()
        Emitted whenever persisted settings fields are updated.
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` for the output console.
    status_message : Signal(str, int)
        Emitted with ``(message, timeout_ms)`` for the main window status bar.
    """

    archive_opened = Signal(object)
    open_path_requested = Signal(object)
    recent_files_changed = Signal()
    settings_changed = Signal()
    log_message = Signal(str, str)
    status_message = Signal(str, int)

    def __init__(
        self,
        job_manager: JobManager,
        settings: AppSettings,
        *,
        write_guard: WritePathGuard | None = None,
        dialog_parent: QWidget | None = None,
        session_factory: SessionFactory | None = None,
        pack_fn: PackCallable | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._job_manager = job_manager
        self._settings = settings
        self._write_guard = write_guard if write_guard is not None else WritePathGuard()
        self._dialog_parent = dialog_parent
        self._session_factory = session_factory
        self._pack_fn = pack_fn

        self._open_jobs: dict[str, Path] = {}
        self._open_keys: dict[str, str] = {}
        self._open_leases: dict[str, str] = {}
        self._opening_keys: set[str] = set()
        self._extract_jobs: dict[str, str] = {}
        self._pending_preflights: dict[str, _PendingExtract] = {}
        self._pack_jobs: dict[str, bool] = {}
        self._write_leases: dict[str, str] = {}
        self._is_closing = False

    @property
    def write_guard(self) -> WritePathGuard:
        """Active filesystem write-path conflict guard."""
        return self._write_guard

    @property
    def is_closing(self) -> bool:
        """Whether the owning window has started shutting down."""
        return self._is_closing

    def mark_closing(self) -> None:
        """Mark the controller as shutting down so late open results close safely."""
        self._is_closing = True

    def is_opening(self, file_path: str | os.PathLike[str]) -> bool:
        """
        Return whether `file_path` currently has an in-flight `OpenArchiveJob`.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Archive path to check.

        Returns
        -------
        bool
            ``True`` if an open job is already running for this resolved path.
        """
        try:
            key = normalize_path_key(file_path)
        except ForgeError:
            return False
        return key in self._opening_keys

    def open_archive(self, file_path: str | os.PathLike[str]) -> JobHandle | None:
        """
        Submit a background `OpenArchiveJob` if `file_path` is not already loading.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to the `.big` archive to open.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if already loading or blocked.
        """
        path = Path(file_path)
        try:
            key = normalize_path_key(path)
            if key in self._opening_keys:
                return None
            open_lease_id = self._write_guard.acquire_open_archive(path)
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Open Archive Failed", exc)
            return None

        job = OpenArchiveJob(path, session_factory=self._session_factory)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_open_succeeded, queued)
        job.signals.failed.connect(self._on_open_failed, queued)
        job.signals.cancelled.connect(self._on_open_cancelled, queued)
        job.signals.finished.connect(self._on_open_finished, queued)

        self._open_jobs[job.job_id] = path
        self._open_keys[job.job_id] = key
        self._open_leases[job.job_id] = open_lease_id
        self._opening_keys.add(key)
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._open_jobs.pop(job.job_id, None)
            self._open_keys.pop(job.job_id, None)
            self._open_leases.pop(job.job_id, None)
            self._opening_keys.discard(key)
            self._write_guard.release_open_archive(open_lease_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Open Archive Failed", exc)
            return None

        self.log_message.emit(f"Opening archive: {path}", "INFO")
        return handle

    def extract_all(
        self,
        session: ExtractableArchiveSession,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        check_overwrites: bool = True,
    ) -> JobHandle | None:
        """
        Submit a background extraction job (with optional overwrite preflight).

        Parameters
        ----------
        session : ExtractableArchiveSession
            Open archive or overlay session to lease during extraction.
        output_dir : str | os.PathLike[str]
            Target directory on disk.
        filter_pattern : str, default=""
            Optional glob filter restricting extracted entries.
        check_overwrites : bool, default=True
            When ``True``, scans `output_dir` asynchronously via
            `CheckOverwritesJob` and prompts via `OverwriteConflictDialog`
            before writing if existing paths would be overwritten.

        Returns
        -------
        JobHandle | None
            Submitted `CheckOverwritesJob` or `ExtractArchiveJob` handle, or
            ``None`` if blocked or submission failed.
        """
        dest_dir = Path(output_dir)
        label = filter_pattern if filter_pattern else session.source_label
        try:
            write_lease_id = self._write_guard.acquire_write(
                dest_dir,
                kind="directory",
                description=f"extracting '{label}'",
            )
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Extraction Failed", exc)
            return None

        if not check_overwrites:
            return self._submit_extract_archive_job(
                session,
                dest_dir,
                filter_pattern=filter_pattern,
                label=label,
                write_lease_id=write_lease_id,
            )

        preflight_job = CheckOverwritesJob(
            session,
            dest_dir,
            filter_pattern=filter_pattern,
        )
        queued = Qt.ConnectionType.QueuedConnection
        preflight_job.signals.succeeded.connect(self._on_preflight_succeeded, queued)
        preflight_job.signals.failed.connect(self._on_preflight_failed, queued)
        preflight_job.signals.finished.connect(self._on_preflight_finished, queued)

        self._pending_preflights[preflight_job.job_id] = _PendingExtract(
            session=session,
            output_dir=dest_dir,
            filter_pattern=filter_pattern,
            label=label,
            write_lease_id=write_lease_id,
        )
        try:
            return self._job_manager.submit(preflight_job)
        except ForgeError as exc:
            self._pending_preflights.pop(preflight_job.job_id, None)
            self._write_guard.release_write(write_lease_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Extraction Failed", exc)
            return None

    def _submit_extract_archive_job(
        self,
        session: ExtractableArchiveSession,
        dest_dir: Path,
        *,
        filter_pattern: str,
        label: str,
        write_lease_id: str,
    ) -> JobHandle | None:
        """Submit `ExtractArchiveJob` taking ownership of `write_lease_id`."""
        job = ExtractArchiveJob(
            session,
            dest_dir,
            filter_pattern=filter_pattern,
            safe_mode=self._settings.safe_extraction,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_extract_succeeded, queued)
        job.signals.failed.connect(self._on_extract_failed, queued)
        job.signals.finished.connect(self._on_extract_finished, queued)

        self._extract_jobs[job.job_id] = label
        self._write_leases[job.job_id] = write_lease_id
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._extract_jobs.pop(job.job_id, None)
            self._release_write_lease(job.job_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Extraction Failed", exc)
            return None

        self._settings.last_extract_dir = str(dest_dir)
        self.settings_changed.emit()
        self.log_message.emit(f"Extracting '{label}' to: {dest_dir}", "INFO")
        return handle

    def extract_entry(
        self,
        session: ExtractableArchiveSession,
        entry_name: str,
        destination_file: str | os.PathLike[str],
    ) -> JobHandle | None:
        """
        Submit a background job streaming a single virtual entry atomically to disk.

        Parameters
        ----------
        session : ExtractableArchiveSession
            Open archive session to lease during extraction.
        entry_name : str
            Virtual archive path of the entry to extract.
        destination_file : str | os.PathLike[str]
            Target file path on disk.

        Returns
        -------
        JobHandle | None
            Submitted `ExtractEntryJob` handle, or ``None`` if blocked or failed.
        """
        dest_file = Path(destination_file)
        try:
            write_lease_id = self._write_guard.acquire_write(
                dest_file,
                kind="file",
                description=f"extracting '{entry_name}'",
            )
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Extraction Failed", exc)
            return None

        job = ExtractEntryJob(session, entry_name, dest_file)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_extract_succeeded, queued)
        job.signals.failed.connect(self._on_extract_failed, queued)
        job.signals.finished.connect(self._on_extract_finished, queued)

        self._extract_jobs[job.job_id] = entry_name
        self._write_leases[job.job_id] = write_lease_id
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._extract_jobs.pop(job.job_id, None)
            self._release_write_lease(job.job_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Extraction Failed", exc)
            return None

        self._settings.last_extract_dir = str(dest_file.parent)
        self.settings_changed.emit()
        self.log_message.emit(f"Extracting '{entry_name}' to: {dest_file}", "INFO")
        return handle

    def extract_node(
        self,
        session: ExtractableArchiveSession,
        node: TreeNode,
    ) -> JobHandle | None:
        """
        Prompt for a destination and extract a selected file or virtual folder.

        Parameters
        ----------
        session : ExtractableArchiveSession
            Open archive session owning `node`.
        node : TreeNode
            Selected file leaf or virtual directory node.

        Returns
        -------
        JobHandle | None
            Submitted extraction job handle, or ``None`` if cancelled or invalid.
        """
        if node.is_dir:
            dest_dir = self.prompt_extract_directory(
                f"Extract Folder '{node.name}' To",
            )
            if dest_dir is None:
                return None
            return self.extract_all(
                session,
                dest_dir,
                filter_pattern=node.extract_filter_pattern(),
            )

        if node.entry is None:
            return None

        dest_file = self.prompt_extract_file(node.name)
        if dest_file is None:
            return None
        return self.extract_entry(session, node.entry.name, dest_file)

    def prompt_and_extract_all(
        self,
        session: ExtractableArchiveSession,
    ) -> JobHandle | None:
        """
        Prompt for a target folder and extract all entries from `session`.

        Parameters
        ----------
        session : ExtractableArchiveSession
            Open archive session to extract completely.

        Returns
        -------
        JobHandle | None
            Submitted extraction handle, or ``None`` if user cancelled the picker.
        """
        dest_dir = self.prompt_extract_directory(
            f"Extract All From '{session.source_label}' To",
        )
        if dest_dir is None:
            return None
        return self.extract_all(session, dest_dir)

    def pack_directory(
        self,
        source_dir: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        *,
        open_after_pack: bool = False,
    ) -> JobHandle | None:
        """
        Submit a background job packing `source_dir` into an EA BIG4 archive.

        Parameters
        ----------
        source_dir : str | os.PathLike[str]
            Directory whose contents will be archived.
        output_file : str | os.PathLike[str]
            Destination ``.big`` file path.
        open_after_pack : bool, default=False
            If ``True``, requests opening the created archive upon completion.

        Returns
        -------
        JobHandle | None
            Handle tracking the submitted `PackDirectoryJob`, or ``None`` if
            blocked by an active path conflict or submission failure.
        """
        src_path = Path(source_dir)
        out_path = Path(output_file)
        try:
            write_lease_id = self._write_guard.acquire_write(
                out_path,
                kind="file",
                description=f"packing '{src_path.name}'",
            )
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Pack Directory Failed", exc)
            return None

        job = PackDirectoryJob(src_path, out_path, pack_fn=self._pack_fn)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_pack_succeeded, queued)
        job.signals.failed.connect(self._on_pack_failed, queued)
        job.signals.finished.connect(self._on_pack_finished, queued)

        self._pack_jobs[job.job_id] = open_after_pack
        self._write_leases[job.job_id] = write_lease_id
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._pack_jobs.pop(job.job_id, None)
            self._release_write_lease(job.job_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Pack Directory Failed", exc)
            return None

        self._settings.last_pack_source_dir = str(src_path)
        self._settings.last_pack_output_dir = str(out_path.parent)
        self.settings_changed.emit()
        self.log_message.emit(f"Packing '{src_path}' into: {out_path}", "INFO")
        return handle

    def prompt_and_pack_directory(
        self,
        *,
        initial_source_dir: str | os.PathLike[str] | None = None,
    ) -> JobHandle | None:
        """
        Open `PackDirectoryDialog` and submit a packing job if accepted.

        Parameters
        ----------
        initial_source_dir : str | os.PathLike[str] | None, default=None
            Optional directory path pre-filling the source field.

        Returns
        -------
        JobHandle | None
            Submitted `PackDirectoryJob` handle, or ``None`` if cancelled.
        """
        request = self.prompt_pack_request(initial_source_dir=initial_source_dir)
        if request is None:
            return None
        return self.pack_directory(
            request.source_dir,
            request.output_file,
            open_after_pack=request.open_after_pack,
        )

    def prompt_open_archive_paths(self) -> list[Path]:
        """Display the native file chooser for selecting one or more `.big` files."""
        selected, _filter = QFileDialog.getOpenFileNames(
            self._dialog_parent,
            "Open EA BIG4 Archive",
            self._settings.last_open_dir,
            "BIG Archives (*.big);;All Files (*.*)",
        )
        return [Path(item) for item in selected]

    def prompt_extract_directory(self, title: str) -> Path | None:
        """Display a native folder picker for archive or subtree extraction."""
        selected = QFileDialog.getExistingDirectory(
            self._dialog_parent,
            title,
            self._settings.last_extract_dir,
        )
        return Path(selected) if selected else None

    def prompt_extract_file(self, default_filename: str) -> Path | None:
        """Display a native Save File dialog for extracting a single entry."""
        initial_path = (
            str(Path(self._settings.last_extract_dir) / default_filename)
            if self._settings.last_extract_dir
            else default_filename
        )
        selected, _filter = QFileDialog.getSaveFileName(
            self._dialog_parent,
            f"Extract '{default_filename}' As",
            initial_path,
            "All Files (*.*)",
        )
        return Path(selected) if selected else None

    def prompt_pack_request(
        self,
        *,
        initial_source_dir: str | os.PathLike[str] | None = None,
    ) -> PackRequest | None:
        """Display `PackDirectoryDialog` and return validated pack parameters."""
        source_dir = (
            str(initial_source_dir)
            if initial_source_dir is not None
            else self._settings.last_pack_source_dir
        )
        dialog = PackDirectoryDialog(
            initial_source_dir=source_dir,
            initial_output_dir=self._settings.last_pack_output_dir,
            parent=self._dialog_parent,
        )
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.pack_request()
        return None

    def confirm_overwrite_conflicts(
        self,
        output_dir: Path,
        conflicts: Sequence[OverwriteEntryInfo],
    ) -> bool:
        """Display `OverwriteConflictDialog` and return whether the user confirmed."""
        dialog = OverwriteConflictDialog(
            output_dir,
            conflicts,
            parent=self._dialog_parent,
        )
        return dialog.exec() == int(QDialog.DialogCode.Accepted)

    def show_error_dialog(self, title: str, error: ForgeError) -> None:
        """Display a structured critical error dialog with expandable details."""
        box = QMessageBox(self._dialog_parent)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(error.user_message)
        if error.detail:
            box.setDetailedText(error.detail)
        box.exec()

    def _release_write_lease(self, job_id: str) -> None:
        """Release any active write-path guard lease bound to `job_id`."""
        lease_id = self._write_leases.pop(job_id, None)
        if lease_id is not None:
            self._write_guard.release_write(lease_id)

    @Slot(str, object)
    def _on_open_succeeded(self, job_id: str, result: object) -> None:
        """Update settings and emit `archive_opened` when an open job finishes."""
        path = self._open_jobs.get(job_id)
        if not isinstance(result, OpenArchiveResult):
            return

        if self._is_closing:
            self._job_manager.request_close_session(result.session)
            return

        source_path = path if path is not None else result.session.source_path
        self._settings.add_recent_file(source_path)
        self._settings.last_open_dir = str(source_path.parent)
        self.recent_files_changed.emit()
        self.settings_changed.emit()

        summary = (
            f"Loaded '{result.session.source_label}' ({len(result.entries):,} entries)."
        )
        self.log_message.emit(summary, "INFO")
        self.status_message.emit(summary, 5_000)
        self.archive_opened.emit(result)

    @Slot(str, object)
    def _on_open_failed(self, job_id: str, error: object) -> None:
        """Handle failed archive open jobs with logging and a user dialog."""
        if self._is_closing:
            return
        path = self._open_jobs.get(job_id)
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to open archive.", str(error))
        )
        if path is not None and isinstance(forge_err, ArchiveNotFoundError):
            self._settings.remove_recent_file(path)
            self.recent_files_changed.emit()
            self.settings_changed.emit()

        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Open Archive Failed", forge_err)

    @Slot(str, str)
    def _on_open_cancelled(self, job_id: str, reason: str) -> None:
        """Record cancellation of an in-flight archive open."""
        path = self._open_jobs.get(job_id)
        if path is not None:
            self.log_message.emit(
                f"Cancelled opening '{path.name}': {reason}",
                "INFO",
            )

    @Slot(str)
    def _on_open_finished(self, job_id: str) -> None:
        """Clean up open-job tracking entries and opening path lease."""
        path = self._open_jobs.pop(job_id, None)
        key = self._open_keys.pop(job_id, None)
        if key is not None:
            self._opening_keys.discard(key)
        elif path is not None:
            with contextlib.suppress(ForgeError):
                self._opening_keys.discard(normalize_path_key(path))
        lease_id = self._open_leases.pop(job_id, None)
        if lease_id is not None:
            self._write_guard.release_open_archive(lease_id)

    @Slot(str, object)
    def _on_preflight_succeeded(self, job_id: str, result: object) -> None:
        """Confirm any overwrite collisions and start the actual extraction job."""
        pending = self._pending_preflights.pop(job_id, None)
        if pending is None or not isinstance(result, CheckOverwritesResult):
            if pending is not None:
                self._write_guard.release_write(pending.write_lease_id)
            return

        if self._is_closing:
            self._write_guard.release_write(pending.write_lease_id)
            return

        if result.conflicts and not self.confirm_overwrite_conflicts(
            pending.output_dir,
            result.conflicts,
        ):
            self._write_guard.release_write(pending.write_lease_id)
            summary = f"Cancelled extracting '{pending.label}' (overwrite declined)."
            self.log_message.emit(summary, "INFO")
            self.status_message.emit(summary, 4_000)
            return

        self._submit_extract_archive_job(
            pending.session,
            pending.output_dir,
            filter_pattern=pending.filter_pattern,
            label=pending.label,
            write_lease_id=pending.write_lease_id,
        )

    @Slot(str, object)
    def _on_preflight_failed(self, job_id: str, error: object) -> None:
        """Release write lease and report overwrite-preflight failures."""
        pending = self._pending_preflights.pop(job_id, None)
        if pending is not None:
            self._write_guard.release_write(pending.write_lease_id)
        if self._is_closing:
            return
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to inspect extraction destination.", str(error))
        )
        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Extraction Failed", forge_err)

    @Slot(str)
    def _on_preflight_finished(self, job_id: str) -> None:
        """Release any remaining write lease if preflight ended via cancellation."""
        pending = self._pending_preflights.pop(job_id, None)
        if pending is not None:
            self._write_guard.release_write(pending.write_lease_id)

    @Slot(str, object)
    def _on_extract_succeeded(self, job_id: str, result: object) -> None:
        """Log and report successful archive, folder, or single-entry extraction."""
        label = self._extract_jobs.get(job_id, "archive")
        if isinstance(result, ExtractArchiveResult):
            if result.filter_pattern:
                summary = f"Extracted '{result.filter_pattern}' to: {result.output_dir}"
            else:
                summary = f"Extracted '{label}' to: {result.output_dir}"
        elif isinstance(result, ExtractEntryResult):
            size_text = format_byte_size(result.bytes_written)
            summary = (
                f"Extracted '{result.entry_name}' ({size_text}) "
                f"to: {result.destination_file}"
            )
        else:
            return

        self.log_message.emit(summary, "INFO")
        self.status_message.emit(summary, 5_000)

    @Slot(str, object)
    def _on_extract_failed(self, _job_id: str, error: object) -> None:
        """Display error feedback when an extraction worker fails."""
        if self._is_closing:
            return
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to extract archive content.", str(error))
        )
        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Extraction Failed", forge_err)

    @Slot(str)
    def _on_extract_finished(self, job_id: str) -> None:
        """Clean up extract-job tracking metadata and write lease."""
        self._extract_jobs.pop(job_id, None)
        self._release_write_lease(job_id)

    @Slot(str, object)
    def _on_pack_succeeded(self, job_id: str, result: object) -> None:
        """Log successful archive creation and optionally request opening it."""
        open_after_pack = self._pack_jobs.get(job_id, False)
        if not isinstance(result, PackDirectoryResult):
            return

        # Release the write lease before triggering auto-open so opening succeeds.
        self._release_write_lease(job_id)
        summary = f"Packed '{result.source_dir.name}' into: {result.output_file}"
        self.log_message.emit(summary, "INFO")
        self.status_message.emit(summary, 5_000)
        if open_after_pack and not self._is_closing:
            self.open_path_requested.emit(result.output_file)

    @Slot(str, object)
    def _on_pack_failed(self, _job_id: str, error: object) -> None:
        """Display error feedback when a directory packing worker fails."""
        if self._is_closing:
            return
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to pack directory.", str(error))
        )
        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Pack Directory Failed", forge_err)

    @Slot(str)
    def _on_pack_finished(self, job_id: str) -> None:
        """Clean up pack-job tracking metadata and write lease."""
        self._pack_jobs.pop(job_id, None)
        self._release_write_lease(job_id)


__all__ = [
    "ArchiveController",
]
