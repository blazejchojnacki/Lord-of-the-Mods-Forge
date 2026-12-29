"""
@file src/lotm_forge/ui/controllers/overlay_controller.py
@brief Controller orchestrating BigOverlay load, custom stack, and reload jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QWidget

from lotm_forge.core.errors import (
    ArchiveNotFoundError,
    ArchiveValidationError,
    ForgeError,
)
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.overlay_dialog import OverlayConfigDialog, OverlayRequest
from lotm_forge.ui.views.overlay_tab import OverlayTab
from lotm_forge.workers.job_manager import JobHandle, JobManager
from lotm_forge.workers.overlay_jobs import (
    OpenOverlayJob,
    OpenOverlayResult,
    OverlayFactory,
)


class OverlayController(QObject):
    """
    Orchestrates `BigOverlay` directory, custom load-order, and reload workflows.

    Parameters
    ----------
    job_manager : JobManager
        Shared background thread-pool manager used to schedule overlay jobs.
    settings : AppSettings
        Mutable application settings tracking last-used overlay directories.
    write_guard : WritePathGuard | None, default=None
        Shared filesystem conflict guard; created internally if ``None``.
    dialog_parent : QWidget | None, default=None
        Parent widget for native pickers, load-order dialogs, and error boxes.
    overlay_factory : OverlayFactory | None, default=None
        Optional overlay factory override for headless tests.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Attributes
    ----------
    overlay_opened : Signal(object)
        Emitted with `OpenOverlayResult` when a new overlay finishes loading.
    overlay_reloaded : Signal(object, object)
        Emitted with ``(OverlayTab, OpenOverlayResult)`` when an existing
        overlay tab finishes reloading with an updated load order.
    recent_overlays_changed : Signal()
        Emitted whenever `settings.recent_overlays` is modified.
    settings_changed : Signal()
        Emitted whenever persisted settings fields are updated.
    log_message : Signal(str, str)
        Emitted with ``(message, level)`` for the output console.
    status_message : Signal(str, int)
        Emitted with ``(message, timeout_ms)`` for the main window status bar.
    """

    overlay_opened = Signal(object)
    overlay_reloaded = Signal(object, object)
    recent_overlays_changed = Signal()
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
        overlay_factory: OverlayFactory | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._job_manager = job_manager
        self._settings = settings
        self._write_guard = write_guard if write_guard is not None else WritePathGuard()
        self._dialog_parent = dialog_parent
        self._overlay_factory = overlay_factory

        self._open_leases: dict[str, tuple[str, ...]] = {}
        self._reload_targets: dict[str, OverlayTab] = {}
        self._directory_jobs: dict[str, Path] = {}
        self._job_labels: dict[str, str] = {}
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
        """Mark the controller as shutting down so late open results close safely."""
        self._is_closing = True

    def open_overlay_directory(
        self,
        dir_path: str | os.PathLike[str],
    ) -> JobHandle | None:
        """
        Submit a background `OpenOverlayJob` mounting all `.big` files in `dir_path`.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Directory containing `.big` archives mounted in alphabetical order.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if submission failed.
        """
        folder = Path(dir_path)
        opening_leases: tuple[str, ...] = ()
        try:
            candidates = (
                tuple(
                    sorted(
                        p
                        for p in folder.iterdir()
                        if p.is_file() and p.suffix.lower() == ".big"
                    ),
                )
                if folder.is_dir()
                else ()
            )
        except OSError:
            candidates = ()
        if candidates:
            try:
                opening_leases = self._write_guard.acquire_open_archives(candidates)
            except ForgeError as exc:
                self.log_message.emit(str(exc), "ERROR")
                self.status_message.emit(exc.user_message, 5_000)
                self.show_error_dialog("Open Overlay Failed", exc)
                return None

        job = OpenOverlayJob(folder, overlay_factory=self._overlay_factory)
        return self._submit_overlay_job(
            job,
            label=f"overlay directory '{folder.name}'",
            opening_leases=opening_leases,
            reload_target=None,
            remember_dir=folder,
            recent_directory=folder,
        )

    def open_overlay_archives(
        self,
        archive_paths: Sequence[str | os.PathLike[str]],
        *,
        reload_target: OverlayTab | None = None,
    ) -> JobHandle | None:
        """
        Submit a background `OpenOverlayJob` for an explicit archive load order.

        Parameters
        ----------
        archive_paths : Sequence[str | os.PathLike[str]]
            Ordered `.big` archive paths (last wins).
        reload_target : OverlayTab | None, default=None
            Existing overlay tab to update in-place instead of opening a new tab.

        Returns
        -------
        JobHandle | None
            Submitted job handle, or ``None`` if blocked or invalid.
        """
        paths = tuple(Path(item) for item in archive_paths)
        if not paths:
            err = ArchiveValidationError(
                "Select at least one .big archive to open an overlay.",
            )
            self.log_message.emit(str(err), "ERROR")
            self.status_message.emit(err.user_message, 5_000)
            self.show_error_dialog("Open Overlay Failed", err)
            return None

        try:
            opening_leases = self._write_guard.acquire_open_archives(paths)
        except ForgeError as exc:
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Open Overlay Failed", exc)
            return None

        job = OpenOverlayJob(paths, overlay_factory=self._overlay_factory)
        return self._submit_overlay_job(
            job,
            label=f"overlay ({len(paths)} archives)",
            opening_leases=opening_leases,
            reload_target=reload_target,
            remember_dir=paths[0].parent,
        )

    def prompt_and_open_overlay_directory(self) -> JobHandle | None:
        """Prompt for a directory containing `.big` files and open it as an overlay."""
        folder = self.prompt_overlay_directory()
        if folder is None:
            return None
        return self.open_overlay_directory(folder)

    def prompt_and_open_custom_overlay(self) -> JobHandle | None:
        """Open `OverlayConfigDialog` to assemble and open a custom overlay stack."""
        request = self.prompt_overlay_request()
        if request is None:
            return None
        return self.open_overlay_archives(request.archive_paths)

    def prompt_and_edit_load_order(self, tab: OverlayTab) -> JobHandle | None:
        """
        Open `OverlayConfigDialog` pre-populated with `tab`'s stack and reload it.

        Parameters
        ----------
        tab : OverlayTab
            Active overlay tab whose load order should be inspected or modified.

        Returns
        -------
        JobHandle | None
            Submitted reload job handle, or ``None`` if cancelled or unchanged.
        """
        request = self.prompt_overlay_request(
            initial_paths=tab.overlay_session.mounted_archives,
            title="Edit Overlay Load Order",
            accept_label="Apply",
        )
        if request is None:
            return None
        return self.open_overlay_archives(
            request.archive_paths,
            reload_target=tab,
        )

    def prompt_overlay_directory(self) -> Path | None:
        """Display a native folder chooser for opening an overlay directory."""
        start_dir = self._settings.last_overlay_dir or self._settings.last_open_dir
        selected = QFileDialog.getExistingDirectory(
            self._dialog_parent,
            "Open BIG Overlay Directory",
            start_dir,
        )
        return Path(selected) if selected else None

    def prompt_overlay_request(
        self,
        *,
        initial_paths: Sequence[Path] = (),
        title: str = "Configure BIG Overlay Load Order",
        accept_label: str = "Open Overlay",
    ) -> OverlayRequest | None:
        """Display `OverlayConfigDialog` and return validated load-order paths."""
        start_dir = self._settings.last_overlay_dir or self._settings.last_open_dir
        dialog = OverlayConfigDialog(
            initial_paths=initial_paths,
            initial_dir=start_dir,
            title=title,
            accept_label=accept_label,
            parent=self._dialog_parent,
        )
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.overlay_request()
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

    def _submit_overlay_job(
        self,
        job: OpenOverlayJob,
        *,
        label: str,
        opening_leases: tuple[str, ...],
        reload_target: OverlayTab | None,
        remember_dir: Path,
        recent_directory: Path | None = None,
    ) -> JobHandle | None:
        """Wire signals, track opening leases, and submit `job` to `JobManager`."""
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_open_succeeded, queued)
        job.signals.failed.connect(self._on_open_failed, queued)
        job.signals.cancelled.connect(self._on_open_cancelled, queued)
        job.signals.finished.connect(self._on_open_finished, queued)

        self._job_labels[job.job_id] = label
        if opening_leases:
            self._open_leases[job.job_id] = opening_leases
        if reload_target is not None:
            self._reload_targets[job.job_id] = reload_target
        if recent_directory is not None:
            self._directory_jobs[job.job_id] = recent_directory

        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._job_labels.pop(job.job_id, None)
            self._reload_targets.pop(job.job_id, None)
            self._directory_jobs.pop(job.job_id, None)
            leases = self._open_leases.pop(job.job_id, ())
            if leases:
                self._write_guard.release_open_archives(leases)
            self.log_message.emit(str(exc), "ERROR")
            self.status_message.emit(exc.user_message, 5_000)
            self.show_error_dialog("Open Overlay Failed", exc)
            return None

        self._settings.last_overlay_dir = str(remember_dir)
        self.settings_changed.emit()
        self.log_message.emit(f"Opening {label}...", "INFO")
        return handle

    @Slot(str, object)
    def _on_open_succeeded(self, job_id: str, result: object) -> None:
        """Emit overlay opened/reloaded signal or close handle when shutting down."""
        if not isinstance(result, OpenOverlayResult):
            return

        if self._is_closing:
            self._job_manager.request_close_session(result.session)
            return

        recent_dir = self._directory_jobs.get(job_id)
        if recent_dir is not None:
            self._settings.add_recent_overlay(recent_dir)
            self.recent_overlays_changed.emit()
            self.settings_changed.emit()

        reload_target = self._reload_targets.get(job_id)
        summary = (
            f"Loaded '{result.session.source_label}' "
            f"({len(result.entries):,} effective entries)."
        )
        self.log_message.emit(summary, "INFO")
        self.status_message.emit(summary, 5_000)
        if reload_target is not None:
            self.overlay_reloaded.emit(reload_target, result)
        else:
            self.overlay_opened.emit(result)

    @Slot(str, object)
    def _on_open_failed(self, job_id: str, error: object) -> None:
        """Log and display critical feedback when an overlay open job fails."""
        if self._is_closing:
            return
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to open overlay.", str(error))
        )
        recent_dir = self._directory_jobs.get(job_id)
        if recent_dir is not None and isinstance(forge_err, ArchiveNotFoundError):
            self._settings.remove_recent_overlay(recent_dir)
            self.recent_overlays_changed.emit()
            self.settings_changed.emit()

        self.log_message.emit(str(forge_err), "ERROR")
        self.status_message.emit(forge_err.user_message, 5_000)
        self.show_error_dialog("Open Overlay Failed", forge_err)

    @Slot(str, str)
    def _on_open_cancelled(self, job_id: str, reason: str) -> None:
        """Record cancellation of an in-flight overlay mount job."""
        label = self._job_labels.get(job_id, "overlay")
        self.log_message.emit(f"Cancelled opening {label}: {reason}", "INFO")

    @Slot(str)
    def _on_open_finished(self, job_id: str) -> None:
        """Clean up overlay job tracking state and opening path leases."""
        self._job_labels.pop(job_id, None)
        self._reload_targets.pop(job_id, None)
        self._directory_jobs.pop(job_id, None)
        leases = self._open_leases.pop(job_id, ())
        if leases:
            self._write_guard.release_open_archives(leases)


__all__ = ["OverlayController"]
