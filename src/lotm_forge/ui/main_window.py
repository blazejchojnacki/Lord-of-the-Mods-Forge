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
from pathlib import Path

from PySide6.QtCore import QByteArray, QMimeData, Qt, Slot
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QKeySequence,
)
from PySide6.QtWidgets import (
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
from lotm_forge.core.settings import AppSettings, SettingsStore
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.workers.archive_jobs import (
    ExtractableArchiveSession,
    OpenArchiveResult,
    PackCallable,
    SessionFactory,
)
from lotm_forge.workers.job_manager import JobHandle, JobManager

from .controllers.archive_controller import ArchiveController, normalize_path_key
from .views.archive_tab import ArchiveTab
from .views.preview_registry import PreviewRegistry
from .views.previews import create_default_preview_registry
from .widgets.job_status_strip import JobStatusStrip
from .widgets.output_log_dock import OutputLogDock
from .widgets.welcome_view import WelcomeView

logger = logging.getLogger("lotm_forge.ui.main_window")

_DEFAULT_WINDOW_WIDTH = 1280
_DEFAULT_WINDOW_HEIGHT = 800


def _extract_big_urls(mime_data: QMimeData) -> list[Path]:
    """Return local `.big` file paths present in a drag-and-drop payload."""
    if not mime_data.hasUrls():
        return []
    paths: list[Path] = []
    for url in mime_data.urls():
        if not url.isLocalFile():
            continue
        candidate = Path(url.toLocalFile())
        if candidate.suffix.lower() == ".big":
            paths.append(candidate)
    return paths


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
        self._controller = ArchiveController(
            self._job_manager,
            self._settings,
            write_guard=self._write_guard,
            dialog_parent=self,
            session_factory=session_factory,
            pack_fn=pack_fn,
            parent=self,
        )
        self._tabs_by_key: dict[str, ArchiveTab] = {}
        self._tab_leases: dict[str, str] = {}
        self._closing_leases: list[tuple[str, ExtractableArchiveSession]] = []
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
    def tab_widget(self) -> QTabWidget:
        """Central multi-archive `QTabWidget`."""
        return self._tab_widget

    @property
    def current_tab(self) -> ArchiveTab | None:
        """Currently active `ArchiveTab`, or ``None`` if no archive is open."""
        widget = self._tab_widget.currentWidget()
        return widget if isinstance(widget, ArchiveTab) else None

    @property
    def welcome_view(self) -> WelcomeView:
        """Empty-workspace landing view widget."""
        return self._welcome_view

    @property
    def log_dock(self) -> OutputLogDock:
        """Collapsible bottom Output/Log dock widget."""
        return self._log_dock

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
    def archive_menu(self) -> QMenu:
        """Top-level Archive `QMenu`."""
        return self._archive_menu

    @property
    def recent_files_menu(self) -> QMenu:
        """File -> Recent Files submenu."""
        return self._recent_menu

    @property
    def main_toolbar(self) -> QToolBar:
        """Primary application `QToolBar`."""
        return self._main_toolbar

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
        key = normalize_path_key(path)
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
    ) -> JobHandle | None:
        """Delegate full or filtered archive extraction to `ArchiveController`."""
        return self._controller.extract_all(
            tab.session,
            output_dir,
            filter_pattern=filter_pattern,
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
        Close the archive tab at `index` and safely release its session handle.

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
        if not isinstance(widget, ArchiveTab):
            return False

        widget.cancel_pending_preview()
        key = normalize_path_key(widget.session.source_path)
        self._tabs_by_key.pop(key, None)
        lease_id = self._tab_leases.pop(key, None)
        self._tab_widget.removeTab(index)
        widget.setParent(None)
        widget.deleteLater()

        closed_now = self._job_manager.request_close_session(
            widget.session,
            cancel_active=True,
        )
        if closed_now:
            if lease_id is not None:
                self._write_guard.release_open_archive(lease_id)
            self.append_log(f"Closed archive: {widget.session.source_label}")
        else:
            if lease_id is not None:
                self._closing_leases.append((lease_id, widget.session))
            self.append_log(
                f"Closing '{widget.session.source_label}' after active jobs finish...",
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
        """Accept drag gestures carrying at least one local `.big` file URL."""
        if _extract_big_urls(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        """Open all `.big` archives dropped onto the main window."""
        paths = _extract_big_urls(event.mimeData())
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        for path in paths:
            self.open_archive(path)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Persist window layout, release archive sessions, and stop workers."""
        self._is_closing = True
        self._controller.mark_closing()
        self._capture_window_layout()
        self._save_settings()
        self.close_all_tabs()
        if self._owns_job_manager:
            self._job_manager.shutdown()
        self._release_closed_session_leases()
        super().closeEvent(event)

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
        """Attach the Output Log dock and status-bar worker progress strip."""
        self._log_dock = OutputLogDock(self)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._log_dock)

        self._status_strip = JobStatusStrip(self._job_manager, self)
        bar = self.statusBar()
        bar.addPermanentWidget(self._status_strip)
        bar.showMessage("Ready")

    def _build_actions_and_menus(self) -> None:
        """Create menu bar actions, Recent Files submenu, and primary toolbar."""
        self._open_action = QAction("&Open Archive...", self)
        self._open_action.setShortcut(QKeySequence.StandardKey.Open)
        self._open_action.triggered.connect(self._on_open_archive_dialog)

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
        self._close_tab_action.setShortcut(QKeySequence.StandardKey.Close)
        self._close_tab_action.triggered.connect(self._on_close_current_tab)

        self._close_all_action = QAction("Close &All Tabs", self)
        self._close_all_action.triggered.connect(self.close_all_tabs)

        self._exit_action = QAction("E&xit", self)
        self._exit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self._exit_action.triggered.connect(self.close)

        self._about_action = QAction(f"&About {APP_NAME}", self)
        self._about_action.triggered.connect(self._show_about_dialog)

        menu_bar = self.menuBar()
        self._file_menu = menu_bar.addMenu("&File")
        self._file_menu.addAction(self._open_action)
        self._recent_menu = self._file_menu.addMenu("Open &Recent")
        self._rebuild_recent_menu()
        self._file_menu.addSeparator()
        self._file_menu.addAction(self._close_tab_action)
        self._file_menu.addAction(self._close_all_action)
        self._file_menu.addSeparator()
        self._file_menu.addAction(self._exit_action)

        self._archive_menu = menu_bar.addMenu("&Archive")
        self._archive_menu.addAction(self._extract_selected_action)
        self._archive_menu.addAction(self._extract_all_action)
        self._archive_menu.addSeparator()
        self._archive_menu.addAction(self._pack_action)

        self._view_menu = menu_bar.addMenu("&View")
        self._view_menu.addAction(self._log_dock.toggleViewAction())

        self._help_menu = menu_bar.addMenu("&Help")
        self._help_menu.addAction(self._about_action)

        self._main_toolbar = QToolBar("Main Toolbar", self)
        self._main_toolbar.setObjectName("mainToolbar")
        self._main_toolbar.setMovable(False)
        self._main_toolbar.addAction(self._open_action)
        self._main_toolbar.addSeparator()
        self._main_toolbar.addAction(self._extract_selected_action)
        self._main_toolbar.addAction(self._extract_all_action)
        self._main_toolbar.addSeparator()
        self._main_toolbar.addAction(self._pack_action)
        self._main_toolbar.addSeparator()
        self._main_toolbar.addAction(self._close_tab_action)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self._main_toolbar)

    def _connect_components(self) -> None:
        """Connect child chrome widgets and `ArchiveController` signals."""
        self._welcome_view.open_archive_requested.connect(
            self._on_open_archive_dialog,
        )
        self._welcome_view.pack_directory_requested.connect(
            self._on_pack_directory_action,
        )

        self._status_strip.log_message.connect(self._log_dock.append_log)
        self._status_strip.status_message.connect(self._on_status_message)

        self._job_manager.session_closed.connect(
            self._release_closed_session_leases,
        )

        self._controller.archive_opened.connect(self._on_archive_opened)
        self._controller.open_path_requested.connect(self._on_open_path_requested)
        self._controller.recent_files_changed.connect(self._rebuild_recent_menu)
        self._controller.settings_changed.connect(self._save_settings)
        self._controller.log_message.connect(self._log_dock.append_log)
        self._controller.status_message.connect(self._on_status_message)

    @Slot()
    def _release_closed_session_leases(self) -> None:
        """Release open-archive guard leases whose deferred sessions have closed."""
        remaining: list[tuple[str, ExtractableArchiveSession]] = []
        for lease_id, session in self._closing_leases:
            if session.closed:
                self._write_guard.release_open_archive(lease_id)
            else:
                remaining.append((lease_id, session))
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
        """Sync tab-dependent actions and window title with the active tab."""
        tab = self.current_tab
        has_tabs = self._tab_widget.count() > 0
        self._close_tab_action.setEnabled(tab is not None)
        self._close_all_action.setEnabled(has_tabs)
        self._extract_all_action.setEnabled(tab is not None)
        self._extract_selected_action.setEnabled(
            tab is not None and tab.selected_node is not None,
        )
        if tab is not None:
            self.setWindowTitle(f"{tab.session.source_label} — {APP_NAME}")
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

        key = normalize_path_key(result.session.source_path)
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
        tab.status_message.connect(self._on_tab_status_message)
        tab.selection_changed.connect(self._on_tab_selection_changed)
        tab.extract_requested.connect(self._on_tab_extract_requested)
        tab.extract_all_requested.connect(self._on_extract_all_action)

        tab_index = self._tab_widget.addTab(tab, result.session.source_label)
        self._tab_widget.setTabToolTip(tab_index, str(result.session.source_path))
        self._tabs_by_key[key] = tab
        self._tab_leases[key] = lease_id
        self._central_stack.setCurrentWidget(self._tab_widget)
        self._tab_widget.setCurrentIndex(tab_index)
        self._update_tab_actions()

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

    @Slot(int)
    def _on_current_tab_changed(self, _index: int) -> None:
        """Update window title and action states when switching tabs."""
        self._update_tab_actions()


__all__ = ["MainWindow"]
