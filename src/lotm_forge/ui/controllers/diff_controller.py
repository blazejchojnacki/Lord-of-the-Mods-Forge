"""
@file src/lotm_forge/ui/controllers/diff_controller.py
@brief Controller orchestrating BigDiff comparison and delta patch export jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

from lotm_forge.core.diff import DiffSummary
from lotm_forge.core.errors import ArchiveValidationError, ForgeError
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.compare_dialog import CompareArchivesDialog, CompareRequest
from lotm_forge.ui.dialogs.export_patch_dialog import (
    ExportPatchDialog,
    ExportPatchRequest,
)
from lotm_forge.workers.diff_jobs import (
    CompareArchivesJob,
    CompareArchivesResult,
    CompareCallable,
    CreatePatchJob,
    CreatePatchResult,
    PatchCallable,
)
from lotm_forge.workers.job_manager import JobHandle, JobManager


class DiffController(QObject):
    """
    Orchestrates `BigDiff` archive comparisons and standalone delta patch export.

    Parameters
    ----------
    job_manager : JobManager
        Shared background thread-pool manager used to schedule diff/patch jobs.
    settings : AppSettings
        Mutable application settings tracking last-used diff and patch folders.
    write_guard : WritePathGuard | None, default=None
        Shared filesystem conflict guard; created internally if ``None``.
    dialog_parent : QWidget | None, default=None
        Parent widget for dialogs and native file pickers.
    compare_fn : CompareCallable | None, default=None
        Optional comparison callable override for headless tests.
    patch_fn : PatchCallable | None, default=None
        Optional patch creation callable override for headless tests.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Attributes
    ----------
    diff_opened : Signal(object)
        Emitted with `CompareArchivesResult` when a comparison finishes.
    open_path_requested : Signal(object)
        Emitted with `pathlib.Path` when an exported delta patch should be opened.
    settings_changed : Signal()
        Emitted whenever persisted settings fields are updated.
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` for the output console.
    status_message : Signal(str, int)
        Emitted with ``(message, timeout_ms)`` for the main window status bar.
    """

    diff_opened = Signal(object)
    open_path_requested = Signal(object)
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
        compare_fn: CompareCallable | None = None,
        patch_fn: PatchCallable | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._job_manager = job_manager
        self._settings = settings
        self._write_guard = write_guard if write_guard is not None else WritePathGuard()
        self._dialog_parent = dialog_parent
        self._compare_fn = compare_fn
        self._patch_fn = patch_fn

        self._compare_leases: dict[str, tuple[str, ...]] = {}
        self._compare_labels: dict[str, str] = {}
        self._patch_leases: dict[str, str] = {}
        self._patch_open_after: dict[str, bool] = {}
        self._is_closing = False

    @property
    def write_guard(self) -> WritePathGuard:
        """Shared filesystem write-path conflict guard."""
        return self._write_guard

    @property
    def is_closing(self) -> bool:
        """Whether the owning window has started shutting down."""
        return self._is_closing

    def mark_closing(self) -> None:
        """Mark the controller as shutting down so late diff sessions close safely."""
        self._is_closing = True

    def compare_archives(
        self,
        base_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> JobHandle | None:
        """
        Submit a background `CompareArchivesJob` guarded by open-archive leases.

        Parameters
        ----------
        base_path : str | os.PathLike[str]
            Baseline `.big` archive path.
        target_path : str | os.PathLike[str]
            Target `.big` archive path.
        filter_pattern : str, default=""
            Optional glob filter restricting compared entries.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if blocked or failed.
        """
        base = Path(base_path)
        target = Path(target_path)
        try:
            leases = self._write_guard.acquire_open_archives((base, target))
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Compare Archives Failed", exc)
            return None

        job = CompareArchivesJob(
            base,
            target,
            filter_pattern=filter_pattern,
            compare_fn=self._compare_fn,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_compare_succeeded, queued)
        job.signals.failed.connect(self._on_compare_failed, queued)
        job.signals.cancelled.connect(self._on_compare_cancelled, queued)
        job.signals.finished.connect(self._on_compare_finished, queued)

        label = f"'{base.name}' vs '{target.name}'"
        self._compare_leases[job.job_id] = leases
        self._compare_labels[job.job_id] = label
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._compare_labels.pop(job.job_id, None)
            self._release_compare_leases(job.job_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Compare Archives Failed", exc)
            return None

        self._settings.last_diff_dir = str(target.parent)
        self.settings_changed.emit()
        self.log_message.emit(f"Comparing {label}...", "INFO")
        return handle

    def export_delta_patch(
        self,
        summary: DiffSummary,
        output_file: str | os.PathLike[str],
        *,
        open_after_export: bool = False,
    ) -> JobHandle | None:
        """
        Submit a background `CreatePatchJob` writing added/modified entries to disk.

        Parameters
        ----------
        summary : DiffSummary
            Comparison summary identifying base, target, and filter pattern.
        output_file : str | os.PathLike[str]
            Destination delta patch `.big` path.
        open_after_export : bool, default=False
            Whether to request opening the exported patch archive upon success.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if no patchable entries or blocked.
        """
        if not summary.has_patchable_entries:
            err = ArchiveValidationError(
                "There are no added or modified entries to export into a delta patch.",
            )
            self.log_message.emit(str(err), "WARNING")
            self.status_message.emit(err.user_message, 5_000)
            self.show_error_dialog("Export Delta Patch", err)
            return None

        out_path = Path(output_file)
        try:
            write_lease = self._write_guard.acquire_write(
                out_path,
                kind="file",
                description=f"creating delta patch '{out_path.name}'",
            )
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Export Delta Patch Failed", exc)
            return None

        job = CreatePatchJob(
            summary.base_path,
            summary.target_path,
            out_path,
            filter_pattern=summary.filter_pattern,
            patch_fn=self._patch_fn,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_patch_succeeded, queued)
        job.signals.failed.connect(self._on_patch_failed, queued)
        job.signals.finished.connect(self._on_patch_finished, queued)

        self._patch_leases[job.job_id] = write_lease
        self._patch_open_after[job.job_id] = open_after_export
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._patch_open_after.pop(job.job_id, None)
            self._release_patch_lease(job.job_id)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Export Delta Patch Failed", exc)
            return None

        self._settings.last_patch_output_dir = str(out_path.parent)
        self.settings_changed.emit()
        self.log_message.emit(f"Exporting delta patch to: {out_path}", "INFO")
        return handle

    def prompt_and_compare_archives(
        self,
        *,
        open_archives: Sequence[Path] = (),
    ) -> JobHandle | None:
        """Open `CompareArchivesDialog` and submit a comparison job if accepted."""
        request = self.prompt_compare_request(open_archives=open_archives)
        if request is None:
            return None
        return self.compare_archives(
            request.base_archive,
            request.target_archive,
            filter_pattern=request.filter_pattern,
        )

    def prompt_and_export_patch(self, summary: DiffSummary) -> JobHandle | None:
        """Open `ExportPatchDialog` and export a delta patch if accepted."""
        if not summary.has_patchable_entries:
            return self.export_delta_patch(summary, Path("unused.big"))

        request = self.prompt_patch_request(summary)
        if request is None:
            return None
        return self.export_delta_patch(
            summary,
            request.output_file,
            open_after_export=request.open_after_export,
        )

    def prompt_compare_request(
        self,
        *,
        open_archives: Sequence[Path] = (),
    ) -> CompareRequest | None:
        """Display `CompareArchivesDialog` and return validated parameters."""
        start_dir = self._settings.last_diff_dir or self._settings.last_open_dir
        dialog = CompareArchivesDialog(
            initial_dir=start_dir,
            open_archives=open_archives,
            parent=self._dialog_parent,
        )
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.compare_request()
        return None

    def prompt_patch_request(self, summary: DiffSummary) -> ExportPatchRequest | None:
        """Display `ExportPatchDialog` and return validated export parameters."""
        base_dir = (
            self._settings.last_patch_output_dir
            or self._settings.last_pack_output_dir
            or str(summary.target_path.parent)
        )
        dialog = ExportPatchDialog(
            summary,
            initial_output_dir=base_dir,
            parent=self._dialog_parent,
        )
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.export_request()
        return None

    def show_error_dialog(self, title: str, error: ForgeError) -> None:
        """Display a structured critical error dialog with expandable details."""
        box = QMessageBox(self._dialog_parent)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(error.user_message)
        if error.detail:
            box.setDetailedText(error.detail)
        box.exec()

    def _release_compare_leases(self, job_id: str) -> None:
        """Release upfront open-archive leases for a finished comparison job."""
        leases = self._compare_leases.pop(job_id, ())
        if leases:
            self._write_guard.release_open_archives(leases)

    def _release_patch_lease(self, job_id: str) -> None:
        """Release the destination write lease for a finished patch export job."""
        lease = self._patch_leases.pop(job_id, None)
        if lease is not None:
            self._write_guard.release_write(lease)

    @Slot(str, object)
    def _on_compare_succeeded(self, _job_id: str, result: object) -> None:
        """Emit `diff_opened` or close both sessions cleanly if shutting down."""
        if not isinstance(result, CompareArchivesResult):
            return

        if self._is_closing:
            self._job_manager.request_close_session(result.base_session)
            self._job_manager.request_close_session(result.target_session)
            return

        summary = result.summary
        text = (
            f"Compared '{summary.base_path.name}' vs '{summary.target_path.name}': "
            f"{summary.added_count:,} added, {summary.modified_count:,} modified, "
            f"{summary.removed_count:,} removed, {summary.unchanged_count:,} unchanged."
        )
        self.log_message.emit(text, "INFO")
        self.status_message.emit(text, 5_000)
        self.diff_opened.emit(result)

    @Slot(str, object)
    def _on_compare_failed(self, _job_id: str, error: object) -> None:
        """Log and report failed archive comparison jobs."""
        if self._is_closing:
            return
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to compare archives.", str(error))
        )
        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Compare Archives Failed", forge_err)

    @Slot(str, str)
    def _on_compare_cancelled(self, job_id: str, reason: str) -> None:
        """Record cancellation of an in-flight archive comparison."""
        label = self._compare_labels.get(job_id, "archives")
        self.log_message.emit(f"Cancelled comparing {label}: {reason}", "INFO")

    @Slot(str)
    def _on_compare_finished(self, job_id: str) -> None:
        """Clean up comparison tracking state and opening archive leases."""
        self._compare_labels.pop(job_id, None)
        self._release_compare_leases(job_id)

    @Slot(str, object)
    def _on_patch_succeeded(self, job_id: str, result: object) -> None:
        """Log delta patch creation and optionally request opening the patch."""
        open_after = self._patch_open_after.get(job_id, False)
        if not isinstance(result, CreatePatchResult):
            return
        self._release_patch_lease(job_id)
        summary = f"Exported delta patch to: {result.output_file}"
        self.log_message.emit(summary, "INFO")
        self.status_message.emit(summary, 5_000)
        if open_after and not self._is_closing:
            self.open_path_requested.emit(result.output_file)

    @Slot(str, object)
    def _on_patch_failed(self, _job_id: str, error: object) -> None:
        """Log and report failed delta patch export jobs."""
        if self._is_closing:
            return
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to export delta patch.", str(error))
        )
        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Export Delta Patch Failed", forge_err)

    @Slot(str)
    def _on_patch_finished(self, job_id: str) -> None:
        """Clean up patch job tracking state and write lease."""
        self._patch_open_after.pop(job_id, None)
        self._release_patch_lease(job_id)


__all__ = ["DiffController"]
