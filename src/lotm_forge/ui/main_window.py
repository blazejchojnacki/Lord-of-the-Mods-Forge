"""
@file src/lotm_forge/ui/main_window.py
@brief Thin desktop window shell composing archive tabs, chrome widgets, and
       workflow controllers.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QByteArray, QMimeData, Qt, QUrl, Slot
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QWidget,
)

from lotm_forge import APP_NAME, __version__
from lotm_forge.core import LOTM_VERSION
from lotm_forge.core.errors import ForgeError, SettingsError
from lotm_forge.core.paths import normalize_path_key
from lotm_forge.core.session import ArchiveSessionProtocol
from lotm_forge.core.settings import AppSettings, SettingsStore, get_logs_dir
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.workers.archive_jobs import (
    OpenArchiveResult,
    PackCallable,
    SessionFactory,
)
from lotm_forge.workers.diff_jobs import (
    CompareArchivesResult,
    CompareCallable,
    PatchCallable,
)
from lotm_forge.workers.job_manager import JobCategory, JobHandle, JobManager
from lotm_forge.workers.overlay_jobs import OpenOverlayResult, OverlayFactory

from .controllers.archive_controller import ArchiveController
from .controllers.diff_controller import DiffController
from .controllers.overlay_controller import OverlayController
from .dialogs.preferences_dialog import PreferencesDialog, PreferencesResult
from .views.archive_tab import ArchiveTab
from .views.diff_tab import DiffTab
from .views.overlay_tab import OverlayTab
from .views.preview_registry import PreviewRegistry
from .views.previews import create_default_preview_registry
from .widgets.job_status_strip import JobStatusStrip
from .widgets.output_log_dock import OutputLogDock
from .widgets.tasks_dock import TasksDock
from .widgets.welcome_view import WelcomeView

logger = logging.getLogger("lotm_forge.ui.main_window")

_DEFAULT_WINDOW_WIDTH = 1280
_DEFAULT_WINDOW_HEIGHT = 800


def _directory_has_big_files(folder: Path) -> bool:
    """Return whether `folder` is a readable directory containing a `.big` file."""
    try:
        if not folder.is_dir():
            return False
        return any(
            child.is_file() and child.suffix.lower() == ".big"
            for child in folder.iterdir()
        )
    except OSError:
        return False


def _extract_drop_targets(mime_data: QMimeData) -> tuple[list[Path], list[Path]]:
    """Return ``(big_files, overlay_dirs)`` from a local drag-and-drop payload."""
    if not mime_data.hasUrls():
        return [], []
    big_files: list[Path] = []
    overlay_dirs: list[Path] = []
    for url in mime_data.urls():
        if not url.isLocalFile():
            continue
        candidate = Path(url.toLocalFile())
        if _directory_has_big_files(candidate):
            overlay_dirs.append(candidate)
        elif candidate.suffix.lower() == ".big" and not candidate.is_dir():
            big_files.append(candidate)
    return big_files, overlay_dirs


def _extract_big_urls(mime_data: QMimeData) -> list[Path]:
    """Return local `.big` file paths present in a drag-and-drop payload."""
    big_files, _overlay_dirs = _extract_drop_targets(mime_data)
    return big_files


class MainWindow(QMainWindow):
    """
    Dockable main desktop shell managing multi-tab BIG archive workspaces.

    Parameters
    ----------
    settings_store : SettingsStore | None, default=None
        Persistence store for user settings (defaults to `%APPDATA%\\lotm-forge`).
    job_manager : JobManager | None, default=None
        Shared background worker manager; created and owned internally if ``None``.
    preview_registry : PreviewRegistry | None, default=None
        Extension-based preview viewer registry; defaults to the built-in
        text and hex registry configured from user settings.
    write_guard : WritePathGuard | None, default=None
        Optional filesystem conflict guard shared with `ArchiveController`.
    session_factory : SessionFactory | None, default=None
        Optional archive session factory forwarded to `ArchiveController`.
    pack_fn : PackCallable | None, default=None
        Optional packer function forwarded to `ArchiveController`.
    overlay_factory : OverlayFactory | None, default=None
        Optional overlay factory forwarded to `OverlayController`.
    compare_fn : CompareCallable | None, default=None
        Optional comparison callable forwarded to `DiffController`.
    patch_fn : PatchCallable | None, default=None
        Optional patch export callable forwarded to `DiffController`.
    theme_applier : Callable[[str], None] | None, default=None
        Optional callback applying live theme updates; defaults to updating the
        running `QApplication` style and Win32 title bar.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        *,
        settings_store: SettingsStore | None = None,
        job_manager: JobManager | None = None,
        preview_registry: PreviewRegistry | None = None,
        write_guard: WritePathGuard | None = None,
        session_factory: SessionFactory | None = None,
        pack_fn: PackCallable | None = None,
        overlay_factory: OverlayFactory | None = None,
        compare_fn: CompareCallable | None = None,
        patch_fn: PatchCallable | None = None,
        theme_applier: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings_store = (
            settings_store if settings_store is not None else SettingsStore()
        )
        self._settings: AppSettings = self._settings_store.load()
        self._owns_job_manager = job_manager is None
        self._job_manager = (
            job_manager if job_manager is not None else JobManager(parent=self)
        )
        self._preview_registry = (
            preview_registry
            if preview_registry is not None
            else create_default_preview_registry(
                max_text_bytes=self._settings.preview_max_text_bytes,
                max_hex_bytes=self._settings.preview_max_hex_bytes,
            )
        )
        self._write_guard = write_guard if write_guard is not None else WritePathGuard()
        self._theme_applier = theme_applier
        self._controller = ArchiveController(
            self._job_manager,
            self._settings,
            write_guard=self._write_guard,
            dialog_parent=self,
            session_factory=session_factory,
            pack_fn=pack_fn,
            parent=self,
        )
        self._overlay_controller = OverlayController(
            self._job_manager,
            self._settings,
            write_guard=self._write_guard,
            dialog_parent=self,
            overlay_factory=overlay_factory,
            parent=self,
        )
        self._diff_controller = DiffController(
            self._job_manager,
            self._settings,
            write_guard=self._write_guard,
            dialog_parent=self,
            compare_fn=compare_fn,
            patch_fn=patch_fn,
            parent=self,
        )
        self._tabs_by_key: dict[str, ArchiveTab] = {}
        self._tab_leases: dict[int, tuple[str, ...]] = {}
        self._closing_leases: list[
            tuple[tuple[str, ...], tuple[ArchiveSessionProtocol, ...]]
        ] = []
        self._is_closing = False

        self.setWindowTitle(APP_NAME)
        self.resize(_DEFAULT_WINDOW_WIDTH, _DEFAULT_WINDOW_HEIGHT)
        self.setAcceptDrops(True)

        self._build_central_widget()
        self._build_docks_and_status()
        self._build_actions_and_menus()
        self._connect_components()
        self._restore_window_layout()
        self._update_tab_actions()

    @property
    def settings(self) -> AppSettings:
        """Loaded application settings instance."""
        return self._settings

    @property
    def job_manager(self) -> JobManager:
        """Background `JobManager` used by this window."""
        return self._job_manager

    @property
    def preview_registry(self) -> PreviewRegistry:
        """Active extension-based preview registry shared across tabs."""
        return self._preview_registry

    @property
    def write_guard(self) -> WritePathGuard:
        """Shared filesystem conflict guard tracking open tabs and writes."""
        return self._write_guard

    @property
    def controller(self) -> ArchiveController:
        """Workflow controller orchestrating archive jobs and dialogs."""
        return self._controller

    @property
    def overlay_controller(self) -> OverlayController:
        """Workflow controller orchestrating `BigOverlay` load-order workflows."""
        return self._overlay_controller

    @property
    def diff_controller(self) -> DiffController:
        """Workflow controller orchestrating `BigDiff` comparison and patches."""
        return self._diff_controller

    @property
    def tab_widget(self) -> QTabWidget:
        """Central multi-archive `QTabWidget`."""
        return self._tab_widget

    @property
    def current_tab(self) -> ArchiveTab | None:
        """Currently active `ArchiveTab` (including `OverlayTab`), or ``None``."""
        widget = self._tab_widget.currentWidget()
        return widget if isinstance(widget, ArchiveTab) else None

    @property
    def current_overlay_tab(self) -> OverlayTab | None:
        """Currently active `OverlayTab`, or ``None`` if another tab is active."""
        widget = self._tab_widget.currentWidget()
        return widget if isinstance(widget, OverlayTab) else None

    @property
    def current_diff_tab(self) -> DiffTab | None:
        """Currently active `DiffTab`, or ``None`` if another tab is active."""
        widget = self._tab_widget.currentWidget()
        return widget if isinstance(widget, DiffTab) else None

    @property
    def welcome_view(self) -> WelcomeView:
        """Empty-workspace landing view widget."""
        return self._welcome_view

    @property
    def log_dock(self) -> OutputLogDock:
        """Collapsible bottom Output/Log dock widget."""
        return self._log_dock

    @property
    def tasks_dock(self) -> TasksDock:
        """Collapsible Background Tasks dock widget."""
        return self._tasks_dock

    @property
    def status_strip(self) -> JobStatusStrip:
        """Status-bar background progress and cancellation strip."""
        return self._status_strip

    @property
    def log_text(self) -> str:
        """Current contents of the Output/Log console."""
        return self._log_dock.log_text

    @property
    def file_menu(self) -> QMenu:
        """Top-level File `QMenu`."""
        return self._file_menu

    @property
    def edit_menu(self) -> QMenu:
        """Top-level Edit `QMenu`."""
        return self._edit_menu

    @property
    def archive_menu(self) -> QMenu:
        """Top-level Archive `QMenu`."""
        return self._archive_menu

    @property
    def recent_files_menu(self) -> QMenu:
        """File -> Recent Files submenu."""
        return self._recent_menu

    @property
    def recent_overlays_menu(self) -> QMenu:
        """File -> Open Recent Overlay submenu."""
        return self._recent_overlays_menu

    @property
    def main_toolbar(self) -> QToolBar:
        """Primary application `QToolBar`."""
        return self._main_toolbar

    @property
    def preferences_action(self) -> QAction:
        """Action opening the application Preferences dialog."""
        return self._preferences_action

    @property
    def extract_selected_action(self) -> QAction:
        """Action triggering extraction of the selected file or virtual folder."""
        return self._extract_selected_action

    @property
    def extract_all_action(self) -> QAction:
        """Action triggering extraction of the entire active archive."""
        return self._extract_all_action

    @property
    def pack_directory_action(self) -> QAction:
        """Action opening the Pack Directory into BIG Archive dialog."""
        return self._pack_action

    @property
    def open_overlay_dir_action(self) -> QAction:
        """Action opening a directory of `.big` files as a SAGE overlay."""
        return self._open_overlay_dir_action

    @property
    def open_custom_overlay_action(self) -> QAction:
        """Action opening the custom overlay load-order builder dialog."""
        return self._open_custom_overlay_action

    @property
    def compare_archives_action(self) -> QAction:
        """Action opening the Compare BIG4 Archives dialog."""
        return self._compare_action

    @property
    def edit_load_order_action(self) -> QAction:
        """Action editing the load order of the active `OverlayTab`."""
        return self._edit_load_order_action

    @property
    def export_patch_action(self) -> QAction:
        """Action exporting a delta patch `.big` from the active `DiffTab`."""
        return self._export_patch_action

    @property
    def open_logs_action(self) -> QAction:
        """Action opening the runtime and crash logs directory."""
        return self._open_logs_action

    def append_log(self, message: str, level: str = "INFO") -> None:
        """Append a timestamped message line to the Output/Log dock."""
        self._log_dock.append_log(message, level=level)

    def open_archive(self, file_path: str | os.PathLike[str]) -> JobHandle | None:
        """
        Open a `.big` archive on a background worker, or focus it if already open.

        Parameters
        ----------
        file_path : str | os.PathLike[str]
            Path to the `.big` archive to open.

        Returns
        -------
        JobHandle | None
            Submitted `OpenArchiveJob` handle, or ``None`` if already open/loading.
        """
        path = Path(file_path)
        try:
            key = normalize_path_key(path)
        except ForgeError:
            return self._controller.open_archive(path)

        existing = self._tabs_by_key.get(key)
        if existing is not None:
            self._tab_widget.setCurrentWidget(existing)
            self._central_stack.setCurrentWidget(self._tab_widget)
            self.statusBar().showMessage(
                f"Focused open archive: {existing.session.source_label}",
                3_000,
            )
            return None
        return self._controller.open_archive(path)

    def extract_all(
        self,
        tab: ArchiveTab,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        check_overwrites: bool = True,
    ) -> JobHandle | None:
        """Delegate full or filtered archive extraction to `ArchiveController`."""
        return self._controller.extract_all(
            tab.session,
            output_dir,
            filter_pattern=filter_pattern,
            check_overwrites=check_overwrites,
        )

    def extract_entry(
        self,
        tab: ArchiveTab,
        entry_name: str,
        destination_file: str | os.PathLike[str],
    ) -> JobHandle | None:
        """Delegate single-entry atomic extraction to `ArchiveController`."""
        return self._controller.extract_entry(
            tab.session,
            entry_name,
            destination_file,
        )

    def extract_node(self, tab: ArchiveTab, node: TreeNode) -> JobHandle | None:
        """Delegate file or virtual-folder extraction to `ArchiveController`."""
        return self._controller.extract_node(tab.session, node)

    def pack_directory(
        self,
        source_dir: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        *,
        open_after_pack: bool = False,
    ) -> JobHandle | None:
        """Delegate directory packing to `ArchiveController`."""
        return self._controller.pack_directory(
            source_dir,
            output_file,
            open_after_pack=open_after_pack,
        )

    def close_tab_at(self, index: int) -> bool:
        """
        Close the workspace tab at `index` and safely release all session handles.

        Parameters
        ----------
        index : int
            Zero-based tab index inside `tab_widget`.

        Returns
        -------
        bool
            ``True`` if a tab was closed, ``False`` if `index` is out of range.
        """
        widget = self._tab_widget.widget(index)
        if not isinstance(widget, (ArchiveTab, DiffTab)):
            return False

        widget.cancel_pending_work()
        if isinstance(widget, ArchiveTab) and not isinstance(widget, OverlayTab):
            key = self._lookup_tab_key(widget)
            if key is not None:
                self._tabs_by_key.pop(key, None)

        lease_ids = self._tab_leases.pop(id(widget), ())
        sessions = widget.owned_sessions()
        label = widget.tab_title

        self._tab_widget.removeTab(index)
        widget.setParent(None)
        widget.deleteLater()

        all_closed_now = True
        for session in sessions:
            if not self._job_manager.request_close_session(
                session,
                cancel_active=True,
            ):
                all_closed_now = False

        if all_closed_now:
            if lease_ids:
                self._write_guard.release_open_archives(lease_ids)
            self.append_log(f"Closed workspace: {label}")
        else:
            if lease_ids:
                self._closing_leases.append((lease_ids, sessions))
            self.append_log(
                f"Closing '{label}' after active jobs finish...",
            )

        if self._tab_widget.count() == 0:
            self._central_stack.setCurrentWidget(self._welcome_view)
        self._update_tab_actions()
        return True

    def close_all_tabs(self) -> None:
        """Close every open archive tab safely."""
        while self._tab_widget.count() > 0:
            self.close_tab_at(self._tab_widget.count() - 1)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        """Accept drag gestures carrying local `.big` files or overlay folders."""
        big_files, overlay_dirs = _extract_drop_targets(event.mimeData())
        if big_files or overlay_dirs:
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        """Open dropped `.big` archives and overlay folders containing `.big` files."""
        big_files, overlay_dirs = _extract_drop_targets(event.mimeData())
        if not big_files and not overlay_dirs:
            event.ignore()
            return
        event.acceptProposedAction()
        for path in big_files:
            self.open_archive(path)
        for folder in overlay_dirs:
            self._overlay_controller.open_overlay_directory(folder)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Confirm active-job exit if enabled, persist layout, and stop workers."""
        active_user_jobs = self._job_manager.active_job_count(
            category=JobCategory.USER,
        )
        if (
            self._settings.confirm_exit_with_active_jobs
            and active_user_jobs > 0
            and not self._confirm_exit_with_active_jobs(active_user_jobs)
        ):
            event.ignore()
            return

        self._is_closing = True
        self._controller.mark_closing()
        self._overlay_controller.mark_closing()
        self._diff_controller.mark_closing()
        self._capture_window_layout()
        self._save_settings()
        self.close_all_tabs()
        if self._owns_job_manager:
            self._job_manager.shutdown()
        self._release_closed_session_leases()
        super().closeEvent(event)

    def _lookup_tab_key(self, tab: ArchiveTab) -> str | None:
        """Find the normalized path key registered for `tab`."""
        for key, candidate in self._tabs_by_key.items():
            if candidate is tab:
                return key
        return None

    def _confirm_exit_with_active_jobs(self, active_count: int) -> bool:
        """Prompt before cancelling active user operations and closing the app."""
        noun = "operation is" if active_count == 1 else "operations are"
        choice = QMessageBox.question(
            self,
            "Cancel Active Operations and Exit?",
            f"{active_count} background {noun} still running.\n\n"
            "Do you want to cancel active operations and exit?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    def _prompt_preferences(self) -> PreferencesResult | None:
        """Display `PreferencesDialog` and return updated values if accepted."""
        dialog = PreferencesDialog(self._settings, parent=self)
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.preferences_result()
        return None

    def _apply_theme(self, theme: str) -> None:
        """Apply a light or dark theme live to the application, title bar, and tabs."""
        if self._theme_applier is not None:
            self._theme_applier(theme)
        else:
            from lotm_forge.app import (
                apply_application_style,
                apply_window_title_bar_theme,
            )

            app = QApplication.instance()
            if isinstance(app, QApplication):
                apply_application_style(app, theme)
            apply_window_title_bar_theme(self, theme)

        for idx in range(self._tab_widget.count()):
            widget = self._tab_widget.widget(idx)
            if isinstance(widget, (ArchiveTab, DiffTab)):
                widget.set_theme(theme)

    def _update_preview_limits(
        self,
        max_text_bytes: int,
        max_hex_bytes: int,
    ) -> None:
        """Update built-in text-limited and hex viewer memory caps on the registry."""
        for reg in self._preview_registry.registered_viewers():
            if reg.uses_text_limit or reg.viewer_id == "text":
                self._preview_registry.register(
                    replace(reg, max_bytes=max_text_bytes),
                )
            elif reg.viewer_id == "hex":
                updated_hex = replace(reg, max_bytes=max_hex_bytes)
                if self._preview_registry.fallback.viewer_id == "hex":
                    self._preview_registry.set_fallback(updated_hex)
                else:
                    self._preview_registry.register(updated_hex)

    def _build_central_widget(self) -> None:
        """Build the stacked Welcome view and multi-tab archive workspace."""
        self._central_stack = QStackedWidget(self)
        self._welcome_view = WelcomeView(self._central_stack)

        self._tab_widget = QTabWidget(self._central_stack)
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.setMovable(True)
        self._tab_widget.setDocumentMode(True)
        self._tab_widget.tabCloseRequested.connect(self.close_tab_at)
        self._tab_widget.currentChanged.connect(self._on_current_tab_changed)

        self._central_stack.addWidget(self._welcome_view)
        self._central_stack.addWidget(self._tab_widget)
        self._central_stack.setCurrentWidget(self._welcome_view)
        self.setCentralWidget(self._central_stack)

    def _build_docks_and_status(self) -> None:
        """Attach Output Log, Background Tasks dock, and status-bar strip."""
        self._log_dock = OutputLogDock(self)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._log_dock)

        self._tasks_dock = TasksDock(self._job_manager, self)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._tasks_dock)
        self._tasks_dock.hide()

        self._status_strip = JobStatusStrip(self._job_manager, self)
        bar = self.statusBar()
        bar.addPermanentWidget(self._status_strip)
        bar.showMessage("Ready")

    def _build_actions_and_menus(self) -> None:
        """Create menu bar actions, Recent Files submenu, and primary toolbar."""
        self._open_action = QAction("&Open Archive...", self)
        self._open_action.setShortcut(QKeySequence.StandardKey.Open)
        self._open_action.triggered.connect(self._on_open_archive_dialog)

        self._open_overlay_dir_action = QAction("Open Overlay &Folder...", self)
        self._open_overlay_dir_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self._open_overlay_dir_action.setToolTip(
            "Mount all .big files in a folder in alphabetical SAGE load order",
        )
        self._open_overlay_dir_action.triggered.connect(
            self._on_open_overlay_dir_action,
        )

        self._open_custom_overlay_action = QAction("Open C&ustom Overlay...", self)
        self._open_custom_overlay_action.setToolTip(
            "Build a custom ordered stack of .big archives",
        )
        self._open_custom_overlay_action.triggered.connect(
            self._on_open_custom_overlay_action,
        )

        self._compare_action = QAction("Co&mpare Archives...", self)
        self._compare_action.setShortcut(QKeySequence("Ctrl+D"))
        self._compare_action.setToolTip(
            "Compare two .big archives and inspect added, modified, and removed files",
        )
        self._compare_action.triggered.connect(self._on_compare_archives_action)

        self._edit_load_order_action = QAction("Overlay &Load Order...", self)
        self._edit_load_order_action.setToolTip(
            "Inspect or reorder the mounted archives in the active overlay tab",
        )
        self._edit_load_order_action.triggered.connect(self._on_edit_load_order_action)

        self._export_patch_action = QAction("Export &Delta Patch (.big)...", self)
        self._export_patch_action.setToolTip(
            "Export added and modified entries from the active diff tab as a patch",
        )
        self._export_patch_action.triggered.connect(self._on_export_patch_action)

        self._preferences_action = QAction("&Preferences...", self)
        self._preferences_action.setShortcut(QKeySequence("Ctrl+,"))
        self._preferences_action.setToolTip(
            "Configure theme, preview memory limits, and exit safety",
        )
        self._preferences_action.triggered.connect(self._on_preferences_action)

        self._extract_selected_action = QAction("Extract &Selected...", self)
        self._extract_selected_action.setShortcut(QKeySequence("Ctrl+E"))
        self._extract_selected_action.setToolTip(
            "Extract the selected file or virtual folder from the active archive",
        )
        self._extract_selected_action.triggered.connect(
            self._on_extract_selected_action,
        )

        self._extract_all_action = QAction("Extract &All...", self)
        self._extract_all_action.setShortcut(QKeySequence("Ctrl+Shift+E"))
        self._extract_all_action.setToolTip(
            "Extract all entries from the active archive",
        )
        self._extract_all_action.triggered.connect(self._on_extract_all_action)

        self._pack_action = QAction("&Pack Directory...", self)
        self._pack_action.setShortcut(QKeySequence("Ctrl+P"))
        self._pack_action.setToolTip(
            "Pack a directory on disk into an EA BIG4 (.big) archive",
        )
        self._pack_action.triggered.connect(self._on_pack_directory_action)

        self._close_tab_action = QAction("&Close Tab", self)
        self._close_tab_action.setShortcuts(
            [QKeySequence("Ctrl+W"), QKeySequence("Ctrl+F4")],
        )
        self._close_tab_action.triggered.connect(self._on_close_current_tab)

        self._close_all_action = QAction("Close &All Tabs", self)
        self._close_all_action.triggered.connect(self.close_all_tabs)

        self._exit_action = QAction("E&xit", self)
        self._exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        self._exit_action.triggered.connect(self.close)

        self._open_logs_action = QAction("Open &Logs Folder", self)
        self._open_logs_action.setToolTip(
            "Open the runtime and crash logs folder in Explorer",
        )
        self._open_logs_action.triggered.connect(self._on_open_logs_folder)

        self._about_action = QAction(f"&About {APP_NAME}", self)
        self._about_action.triggered.connect(self._show_about_dialog)

        menu_bar = self.menuBar()
        self._file_menu = menu_bar.addMenu("&File")
        self._file_menu.addAction(self._open_action)
        self._file_menu.addAction(self._open_overlay_dir_action)
        self._file_menu.addAction(self._open_custom_overlay_action)
        self._recent_menu = self._file_menu.addMenu("Open &Recent")
        self._rebuild_recent_menu()
        self._recent_overlays_menu = self._file_menu.addMenu("Open Recent O&verlay")
        self._rebuild_recent_overlays_menu()
        self._file_menu.addSeparator()
        self._file_menu.addAction(self._close_tab_action)
        self._file_menu.addAction(self._close_all_action)
        self._file_menu.addSeparator()
        self._file_menu.addAction(self._exit_action)

        self._edit_menu = menu_bar.addMenu("&Edit")
        self._edit_menu.addAction(self._preferences_action)

        self._archive_menu = menu_bar.addMenu("&Archive")
        self._archive_menu.addAction(self._extract_selected_action)
        self._archive_menu.addAction(self._extract_all_action)
        self._archive_menu.addSeparator()
        self._archive_menu.addAction(self._pack_action)
        self._archive_menu.addSeparator()
        self._archive_menu.addAction(self._compare_action)
        self._archive_menu.addAction(self._export_patch_action)
        self._archive_menu.addSeparator()
        self._archive_menu.addAction(self._edit_load_order_action)

        self._view_menu = menu_bar.addMenu("&View")
        self._view_menu.addAction(self._log_dock.toggleViewAction())
        self._view_menu.addAction(self._tasks_dock.toggleViewAction())

        self._help_menu = menu_bar.addMenu("&Help")
        self._help_menu.addAction(self._open_logs_action)
        self._help_menu.addSeparator()
        self._help_menu.addAction(self._about_action)

        self._main_toolbar = QToolBar("Main Toolbar", self)
        self._main_toolbar.setObjectName("mainToolbar")
        self._main_toolbar.setMovable(False)
        self._main_toolbar.addAction(self._open_action)
        self._main_toolbar.addAction(self._open_overlay_dir_action)
        self._main_toolbar.addAction(self._compare_action)
        self._main_toolbar.addSeparator()
        self._main_toolbar.addAction(self._extract_selected_action)
        self._main_toolbar.addAction(self._extract_all_action)
        self._main_toolbar.addSeparator()
        self._main_toolbar.addAction(self._pack_action)
        self._main_toolbar.addSeparator()
        self._main_toolbar.addAction(self._close_tab_action)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self._main_toolbar)

    def _connect_components(self) -> None:
        """Connect child chrome widgets and workflow controller signals."""
        self._welcome_view.open_archive_requested.connect(
            self._on_open_archive_dialog,
        )
        self._welcome_view.open_overlay_requested.connect(
            self._on_open_custom_overlay_action,
        )
        self._welcome_view.compare_archives_requested.connect(
            self._on_compare_archives_action,
        )
        self._welcome_view.pack_directory_requested.connect(
            self._on_pack_directory_action,
        )

        self._status_strip.log_message.connect(self._log_dock.append_log)
        self._status_strip.status_message.connect(self._on_status_message)
        self._status_strip.tasks_toggle_requested.connect(
            self._on_toggle_tasks_dock,
        )

        self._tasks_dock.log_message.connect(self._log_dock.append_log)
        self._tasks_dock.status_message.connect(self._on_status_message)

        self._job_manager.session_closed.connect(
            self._release_closed_session_leases,
        )

        self._controller.archive_opened.connect(self._on_archive_opened)
        self._controller.open_path_requested.connect(self._on_open_path_requested)
        self._controller.recent_files_changed.connect(self._rebuild_recent_menu)
        self._controller.settings_changed.connect(self._save_settings)
        self._controller.log_message.connect(self._log_dock.append_log)
        self._controller.status_message.connect(self._on_status_message)

        self._overlay_controller.overlay_opened.connect(self._on_overlay_opened)
        self._overlay_controller.overlay_reloaded.connect(self._on_overlay_reloaded)
        self._overlay_controller.recent_overlays_changed.connect(
            self._rebuild_recent_overlays_menu,
        )
        self._overlay_controller.settings_changed.connect(self._save_settings)
        self._overlay_controller.log_message.connect(self._log_dock.append_log)
        self._overlay_controller.status_message.connect(self._on_status_message)

        self._diff_controller.diff_opened.connect(self._on_diff_opened)
        self._diff_controller.open_path_requested.connect(self._on_open_path_requested)
        self._diff_controller.settings_changed.connect(self._save_settings)
        self._diff_controller.log_message.connect(self._log_dock.append_log)
        self._diff_controller.status_message.connect(self._on_status_message)

    @Slot()
    def _on_toggle_tasks_dock(self) -> None:
        """Toggle visibility of the Background Tasks dock panel."""
        should_show = self._tasks_dock.isHidden()
        self._tasks_dock.setVisible(should_show)
        if should_show:
            self._tasks_dock.raise_()

    @Slot()
    def _on_preferences_action(self) -> None:
        """Open Preferences, apply changed settings live, and persist to disk."""
        result = self._prompt_preferences()
        if result is None:
            return

        theme_changed = result.theme != self._settings.theme
        limits_changed = (
            result.preview_max_text_bytes != self._settings.preview_max_text_bytes
            or result.preview_max_hex_bytes != self._settings.preview_max_hex_bytes
        )

        self._settings.theme = result.theme
        self._settings.preview_max_text_bytes = result.preview_max_text_bytes
        self._settings.preview_max_hex_bytes = result.preview_max_hex_bytes
        self._settings.confirm_exit_with_active_jobs = (
            result.confirm_exit_with_active_jobs
        )
        self._settings.safe_extraction = result.safe_extraction

        if theme_changed:
            self._apply_theme(result.theme)
        if limits_changed:
            self._update_preview_limits(
                result.preview_max_text_bytes,
                result.preview_max_hex_bytes,
            )

        self._save_settings()
        self.append_log("Updated preferences.")
        self.statusBar().showMessage("Preferences saved.", 3_000)

    @Slot()
    def _release_closed_session_leases(self) -> None:
        """Release open-archive guard leases whose deferred sessions have closed."""
        remaining: list[tuple[tuple[str, ...], tuple[ArchiveSessionProtocol, ...]]] = []
        for lease_ids, sessions in self._closing_leases:
            if all(session.closed for session in sessions):
                self._write_guard.release_open_archives(lease_ids)
            else:
                remaining.append((lease_ids, sessions))
        self._closing_leases = remaining

    @Slot()
    def _rebuild_recent_menu(self) -> None:
        """Populate File -> Open Recent from the current settings MRU list."""
        self._recent_menu.clear()
        if not self._settings.recent_files:
            empty_action = self._recent_menu.addAction("(No recent archives)")
            empty_action.setEnabled(False)
            return

        for path_str in self._settings.recent_files:
            action = self._recent_menu.addAction(path_str)
            action.triggered.connect(
                lambda _checked=False, target=path_str: self.open_archive(target),
            )

        self._recent_menu.addSeparator()
        clear_action = self._recent_menu.addAction("Clear Recent Files")
        clear_action.triggered.connect(self._on_clear_recent_files)

    @Slot()
    def _rebuild_recent_overlays_menu(self) -> None:
        """Populate File -> Open Recent Overlay from the settings MRU list."""
        self._recent_overlays_menu.clear()
        if not self._settings.recent_overlays:
            empty_action = self._recent_overlays_menu.addAction("(No recent overlays)")
            empty_action.setEnabled(False)
            return

        for dir_str in self._settings.recent_overlays:
            action = self._recent_overlays_menu.addAction(dir_str)
            action.triggered.connect(
                lambda _checked=False, target=dir_str: (
                    self._overlay_controller.open_overlay_directory(target)
                ),
            )

        self._recent_overlays_menu.addSeparator()
        clear_action = self._recent_overlays_menu.addAction("Clear Recent Overlays")
        clear_action.triggered.connect(self._on_clear_recent_overlays)

    def _restore_window_layout(self) -> None:
        """Restore saved main window geometry and dock state when present."""
        if self._settings.window_geometry_b64:
            raw_geom = QByteArray.fromBase64(
                self._settings.window_geometry_b64.encode("ascii"),
            )
            if not raw_geom.isEmpty():
                self.restoreGeometry(raw_geom)

        if self._settings.window_state_b64:
            raw_state = QByteArray.fromBase64(
                self._settings.window_state_b64.encode("ascii"),
            )
            if not raw_state.isEmpty():
                self.restoreState(raw_state)

    def _capture_window_layout(self) -> None:
        """Snapshot current main window geometry and dock state into settings."""
        geom_bytes = bytes(self.saveGeometry().toBase64().data())
        state_bytes = bytes(self.saveState().toBase64().data())
        self._settings.window_geometry_b64 = geom_bytes.decode("ascii")
        self._settings.window_state_b64 = state_bytes.decode("ascii")

    @Slot()
    def _save_settings(self) -> None:
        """Persist settings to disk, logging cleanly if writing fails."""
        try:
            self._settings_store.save(self._settings)
        except SettingsError as exc:
            logger.warning("Could not persist settings: %s", exc)
            self.append_log(exc.user_message, level="WARNING")

    def _update_tab_actions(self) -> None:
        """Sync tab-dependent actions and window title with the active workspace tab."""
        widget = self._tab_widget.currentWidget()
        archive_tab = widget if isinstance(widget, ArchiveTab) else None
        overlay_tab = widget if isinstance(widget, OverlayTab) else None
        diff_tab = widget if isinstance(widget, DiffTab) else None
        has_tabs = self._tab_widget.count() > 0

        self._close_tab_action.setEnabled(
            isinstance(widget, (ArchiveTab, DiffTab)),
        )
        self._close_all_action.setEnabled(has_tabs)
        self._extract_all_action.setEnabled(archive_tab is not None)
        self._extract_selected_action.setEnabled(
            archive_tab is not None and archive_tab.selected_node is not None,
        )
        self._edit_load_order_action.setEnabled(overlay_tab is not None)
        self._export_patch_action.setEnabled(
            diff_tab is not None and diff_tab.summary.has_patchable_entries,
        )

        if isinstance(widget, (ArchiveTab, DiffTab)):
            self.setWindowTitle(f"{widget.tab_title} — {APP_NAME}")
        else:
            self.setWindowTitle(APP_NAME)

    @Slot(str, int)
    def _on_status_message(self, message: str, timeout_ms: int) -> None:
        """Display a transient message in the main window status bar."""
        self.statusBar().showMessage(message, timeout_ms)

    @Slot(str)
    def _on_tab_status_message(self, message: str) -> None:
        """Display a transient status message emitted by an archive tab."""
        self.statusBar().showMessage(message, 4_000)

    @Slot(object)
    def _on_tab_selection_changed(self, _node: object) -> None:
        """Refresh selection-dependent toolbar and menu actions."""
        self._update_tab_actions()

    @Slot(object)
    def _on_tab_extract_requested(self, node: object) -> None:
        """Handle Extract Selected requests emitted from an `ArchiveTab` menu."""
        tab = self.current_tab
        if tab is None or not isinstance(node, TreeNode):
            return
        self.extract_node(tab, node)

    @Slot(object)
    def _on_archive_opened(self, result: object) -> None:
        """Attach a newly opened archive as a workspace tab."""
        if not isinstance(result, OpenArchiveResult):
            return

        if self._is_closing:
            self._job_manager.request_close_session(result.session)
            return

        try:
            key = normalize_path_key(result.session.source_path)
        except ForgeError as exc:
            self._job_manager.request_close_session(result.session)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            return

        existing = self._tabs_by_key.get(key)
        if existing is not None:
            self._job_manager.request_close_session(result.session)
            self._tab_widget.setCurrentWidget(existing)
            return

        try:
            lease_id = self._write_guard.acquire_open_archive(
                result.session.source_path,
            )
        except ForgeError as exc:
            self._job_manager.request_close_session(result.session)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            return

        tab = ArchiveTab(
            result.session,
            result.tree_root,
            self._job_manager,
            preview_registry=self._preview_registry,
            parent=self._tab_widget,
        )
        tab.set_theme(self._settings.theme)
        tab.status_message.connect(self._on_tab_status_message)
        tab.selection_changed.connect(self._on_tab_selection_changed)
        tab.extract_requested.connect(self._on_tab_extract_requested)
        tab.extract_all_requested.connect(self._on_extract_all_action)

        tab_index = self._tab_widget.addTab(tab, tab.tab_title)
        self._tab_widget.setTabToolTip(tab_index, tab.tab_tooltip)
        self._tabs_by_key[key] = tab
        self._tab_leases[id(tab)] = (lease_id,)
        self._central_stack.setCurrentWidget(self._tab_widget)
        self._tab_widget.setCurrentIndex(tab_index)
        self._update_tab_actions()

    @Slot(object)
    def _on_overlay_opened(self, result: object) -> None:
        """Attach a newly opened `BigOverlay` session as an `OverlayTab`."""
        if not isinstance(result, OpenOverlayResult):
            return
        if self._is_closing:
            self._job_manager.request_close_session(result.session)
            return

        try:
            lease_ids = self._write_guard.acquire_open_archives(
                result.session.mounted_archives,
            )
        except ForgeError as exc:
            self._job_manager.request_close_session(result.session)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            return

        tab = OverlayTab(
            result.session,
            result.tree_root,
            self._job_manager,
            preview_registry=self._preview_registry,
            parent=self._tab_widget,
        )
        tab.set_theme(self._settings.theme)
        tab.status_message.connect(self._on_tab_status_message)
        tab.selection_changed.connect(self._on_tab_selection_changed)
        tab.extract_requested.connect(self._on_tab_extract_requested)
        tab.extract_all_requested.connect(self._on_extract_all_action)
        tab.load_order_requested.connect(self._on_edit_load_order_action)
        tab.open_source_archive_requested.connect(self._on_open_path_requested)

        tab_index = self._tab_widget.addTab(tab, tab.tab_title)
        self._tab_widget.setTabToolTip(tab_index, tab.tab_tooltip)
        self._tab_leases[id(tab)] = lease_ids
        self._central_stack.setCurrentWidget(self._tab_widget)
        self._tab_widget.setCurrentIndex(tab_index)
        self._update_tab_actions()

    @Slot(object, object)
    def _on_overlay_reloaded(self, target_tab: object, result: object) -> None:
        """Swap an existing `OverlayTab`'s session and leases in-place."""
        if not isinstance(target_tab, OverlayTab) or not isinstance(
            result,
            OpenOverlayResult,
        ):
            return

        tab_index = self._tab_widget.indexOf(target_tab)
        if self._is_closing or tab_index < 0:
            self._job_manager.request_close_session(result.session)
            return

        try:
            new_leases = self._write_guard.acquire_open_archives(
                result.session.mounted_archives,
            )
        except ForgeError as exc:
            self._job_manager.request_close_session(result.session)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            return

        old_session = target_tab.overlay_session
        old_leases = self._tab_leases.get(id(target_tab), ())
        target_tab.replace_overlay_session(result.session, result.tree_root)
        self._tab_leases[id(target_tab)] = new_leases
        self._tab_widget.setTabText(tab_index, target_tab.tab_title)
        self._tab_widget.setTabToolTip(tab_index, target_tab.tab_tooltip)

        closed_now = self._job_manager.request_close_session(
            old_session,
            cancel_active=True,
        )
        if closed_now:
            if old_leases:
                self._write_guard.release_open_archives(old_leases)
        elif old_leases:
            self._closing_leases.append((old_leases, (old_session,)))
        self._update_tab_actions()

    @Slot(object)
    def _on_diff_opened(self, result: object) -> None:
        """Attach a completed `BigDiff` comparison as a `DiffTab`."""
        if not isinstance(result, CompareArchivesResult):
            return
        if self._is_closing:
            self._job_manager.request_close_session(result.base_session)
            self._job_manager.request_close_session(result.target_session)
            return

        try:
            lease_ids = self._write_guard.acquire_open_archives(
                (result.summary.base_path, result.summary.target_path),
            )
        except ForgeError as exc:
            self._job_manager.request_close_session(result.base_session)
            self._job_manager.request_close_session(result.target_session)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            return

        tab = DiffTab(
            result.summary,
            result.base_session,
            result.target_session,
            self._job_manager,
            preview_registry=self._preview_registry,
            parent=self._tab_widget,
        )
        tab.set_theme(self._settings.theme)
        tab.status_message.connect(self._on_tab_status_message)
        tab.export_patch_requested.connect(self._on_export_patch_action)
        tab.extract_version_requested.connect(self._on_diff_extract_version_requested)

        tab_index = self._tab_widget.addTab(tab, tab.tab_title)
        self._tab_widget.setTabToolTip(tab_index, tab.tab_tooltip)
        self._tab_leases[id(tab)] = lease_ids
        self._central_stack.setCurrentWidget(self._tab_widget)
        self._tab_widget.setCurrentIndex(tab_index)
        self._update_tab_actions()

    @Slot(object, str)
    def _on_diff_extract_version_requested(
        self,
        session: object,
        entry_name: str,
    ) -> None:
        """Prompt for a file path and extract one side of a compared entry."""
        diff_tab = self.current_diff_tab
        if diff_tab is None or session not in (
            diff_tab.base_session,
            diff_tab.target_session,
        ):
            return
        typed_session = (
            diff_tab.base_session
            if session is diff_tab.base_session
            else diff_tab.target_session
        )
        default_name = entry_name.replace("\\", "/").rsplit("/", maxsplit=1)[-1]
        dest_file = self._controller.prompt_extract_file(default_name)
        if dest_file is None:
            return
        self._controller.extract_entry(typed_session, entry_name, dest_file)

    @Slot(object)
    def _on_open_path_requested(self, path: object) -> None:
        """Open an archive path requested by a completed workflow (e.g., packing)."""
        if isinstance(path, Path) and not self._is_closing:
            self.open_archive(path)

    @Slot()
    def _on_extract_selected_action(self) -> None:
        """Extract the currently selected file or folder in the active tab."""
        tab = self.current_tab
        if tab is None or tab.selected_node is None:
            return
        self.extract_node(tab, tab.selected_node)

    @Slot()
    def _on_extract_all_action(self) -> None:
        """Prompt for a destination directory and extract the active archive."""
        tab = self.current_tab
        if tab is None:
            return
        self._controller.prompt_and_extract_all(tab.session)

    @Slot()
    def _on_pack_directory_action(self) -> None:
        """Prompt for source/output paths and start a background directory pack."""
        self._controller.prompt_and_pack_directory()

    @Slot()
    def _on_open_overlay_dir_action(self) -> None:
        """Prompt for a directory of `.big` files and open it as a SAGE overlay."""
        self._overlay_controller.prompt_and_open_overlay_directory()

    @Slot()
    def _on_open_custom_overlay_action(self) -> None:
        """Open the custom overlay builder dialog and mount the selected stack."""
        self._overlay_controller.prompt_and_open_custom_overlay()

    @Slot()
    def _on_edit_load_order_action(self) -> None:
        """Open the load-order dialog for the currently active `OverlayTab`."""
        tab = self.current_overlay_tab
        if tab is None:
            return
        self._overlay_controller.prompt_and_edit_load_order(tab)

    @Slot()
    def _on_compare_archives_action(self) -> None:
        """Open `CompareArchivesDialog` pre-filled with currently open archives."""
        open_paths = [tab.session.source_path for tab in self._tabs_by_key.values()]
        self._diff_controller.prompt_and_compare_archives(open_archives=open_paths)

    @Slot()
    def _on_export_patch_action(self) -> None:
        """Prompt for a destination `.big` and export a patch for the active diff."""
        tab = self.current_diff_tab
        if tab is None:
            return
        self._diff_controller.prompt_and_export_patch(tab.summary)

    @Slot()
    def _on_open_logs_folder(self) -> None:
        """Create if needed and open the `%APPDATA%\\lotm-forge\\logs` directory."""
        logs_dir = get_logs_dir()
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            err = ForgeError(f"Could not open logs folder '{logs_dir}'.", str(exc))
            self.append_log(str(err), level="ERROR")
            self._controller.show_error_dialog("Open Logs Folder Failed", err)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs_dir))):
            self.append_log(f"Could not open logs folder: {logs_dir}", level="WARNING")

    @Slot()
    def _show_about_dialog(self) -> None:
        """Display version and license information for Lord of the Mods Forge."""
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b> v{__version__}<br>"
            f"Powered by <b>lotm</b> v{LOTM_VERSION}<br><br>"
            "BFME modding workbench for EA BIG4 archives.<br>"
            "Licensed under GNU GPL v3.0 or later.",
        )

    @Slot()
    def _on_open_archive_dialog(self) -> None:
        """Prompt for `.big` archive files and open each selected archive."""
        for path in self._controller.prompt_open_archive_paths():
            self.open_archive(path)

    @Slot()
    def _on_close_current_tab(self) -> None:
        """Close whichever archive tab is currently active."""
        index = self._tab_widget.currentIndex()
        if index >= 0:
            self.close_tab_at(index)

    @Slot()
    def _on_clear_recent_files(self) -> None:
        """Clear the recent archives MRU list and persist settings."""
        self._settings.recent_files.clear()
        self._rebuild_recent_menu()
        self._save_settings()

    @Slot()
    def _on_clear_recent_overlays(self) -> None:
        """Clear the recent overlay directories MRU list and persist settings."""
        self._settings.recent_overlays.clear()
        self._rebuild_recent_overlays_menu()
        self._save_settings()

    @Slot(int)
    def _on_current_tab_changed(self, _index: int) -> None:
        """Update window title and action states when switching tabs."""
        self._update_tab_actions()


__all__ = ["MainWindow"]
