"""
@file src/lotm_forge/ui/main_window.py
@brief Main desktop window shell for Lord of the Mods Forge.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

from lotm import __version__ as lotm_version
from PySide6.QtCore import QByteArray, QMimeData, Qt, Slot
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QFontDatabase,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QDialog,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from lotm_forge import APP_NAME, __version__
from lotm_forge.core.errors import (
    ArchiveNotFoundError,
    ForgeError,
    SettingsError,
)
from lotm_forge.core.session import ProgressInfo
from lotm_forge.core.settings import AppSettings, SettingsStore
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.workers.archive_jobs import (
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

from .dialogs.pack_dialog import PackDirectoryDialog, PackRequest
from .models.archive_tree_model import format_byte_size
from .views.archive_tab import ArchiveTab
from .views.preview_registry import PreviewRegistry
from .views.previews import create_default_preview_registry

logger = logging.getLogger("lotm_forge.ui.main_window")

_DEFAULT_WINDOW_WIDTH = 1280
_DEFAULT_WINDOW_HEIGHT = 800
_MAX_LOG_LINES = 1000


def _path_key(path: Path) -> str:
    """Return a normalized case-insensitive key for deduplicating open tabs."""
    return os.path.normcase(str(path.resolve()))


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
    session_factory : SessionFactory | None, default=None
        Optional archive session factory forwarded to `OpenArchiveJob`.
    pack_fn : PackCallable | None, default=None
        Optional packer function forwarded to `PackDirectoryJob`.
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        *,
        settings_store: SettingsStore | None = None,
        job_manager: JobManager | None = None,
        preview_registry: PreviewRegistry | None = None,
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
        self._session_factory = session_factory
        self._pack_fn = pack_fn

        self._tabs_by_key: dict[str, ArchiveTab] = {}
        self._open_jobs: dict[str, Path] = {}
        self._opening_keys: set[str] = set()
        self._extract_jobs: dict[str, str] = {}
        self._pack_jobs: dict[str, bool] = {}
        self._is_closing = False

        self.setWindowTitle(APP_NAME)
        self.resize(_DEFAULT_WINDOW_WIDTH, _DEFAULT_WINDOW_HEIGHT)
        self.setAcceptDrops(True)

        self._build_central_widget()
        self._build_log_dock()
        self._build_status_bar()
        self._build_actions_and_menus()
        self._connect_job_manager()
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
    def tab_widget(self) -> QTabWidget:
        """Central multi-archive `QTabWidget`."""
        return self._tab_widget

    @property
    def current_tab(self) -> ArchiveTab | None:
        """Currently active `ArchiveTab`, or ``None`` if no archive is open."""
        widget = self._tab_widget.currentWidget()
        return widget if isinstance(widget, ArchiveTab) else None

    @property
    def log_dock(self) -> QDockWidget:
        """Collapsible bottom Output/Log `QDockWidget`."""
        return self._log_dock

    @property
    def log_text(self) -> str:
        """Current contents of the Output/Log console."""
        return self._log_edit.toPlainText()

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
        """
        Append a timestamped message line to the Output/Log dock.

        Parameters
        ----------
        message : str
            Log text to display.
        level : str, default="INFO"
            Short severity tag (e.g., ``"INFO"``, ``"WARNING"``, ``"ERROR"``).
        """
        timestamp = datetime.now().strftime("%H:%M:%S")
        self._log_edit.appendPlainText(f"[{timestamp}] [{level.upper()}] {message}")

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
            Submitted `OpenArchiveJob` handle, or ``None`` if the archive is
            already open or already loading.
        """
        path = Path(file_path)
        key = _path_key(path)

        existing = self._tabs_by_key.get(key)
        if existing is not None:
            self._tab_widget.setCurrentWidget(existing)
            self._central_stack.setCurrentWidget(self._tab_widget)
            self.statusBar().showMessage(
                f"Focused open archive: {existing.session.source_label}",
                3_000,
            )
            return None

        if key in self._opening_keys:
            return None

        job = OpenArchiveJob(path, session_factory=self._session_factory)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_open_succeeded, queued)
        job.signals.failed.connect(self._on_open_failed, queued)
        job.signals.cancelled.connect(self._on_open_cancelled, queued)
        job.signals.finished.connect(self._on_open_finished, queued)

        self._open_jobs[job.job_id] = path
        self._opening_keys.add(key)
        self.append_log(f"Opening archive: {path}")
        return self._job_manager.submit(job)

    def extract_all(
        self,
        tab: ArchiveTab,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> JobHandle | None:
        """
        Submit a background extraction job for all or filtered archive entries.

        Parameters
        ----------
        tab : ArchiveTab
            Open archive tab supplying the leased session.
        output_dir : str | os.PathLike[str]
            Target directory on disk.
        filter_pattern : str, default=""
            Optional glob filter restricting extracted entries (e.g., folder subtree).

        Returns
        -------
        JobHandle | None
            Submitted `ExtractArchiveJob` handle, or ``None`` if submission failed.
        """
        dest_dir = Path(output_dir)
        job = ExtractArchiveJob(
            tab.session,
            dest_dir,
            filter_pattern=filter_pattern,
        )
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_extract_succeeded, queued)
        job.signals.failed.connect(self._on_extract_failed, queued)
        job.signals.finished.connect(self._on_extract_finished, queued)

        label = filter_pattern if filter_pattern else tab.session.source_label
        self._extract_jobs[job.job_id] = label
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._extract_jobs.pop(job.job_id, None)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            self._show_error_dialog("Extraction Failed", exc)
            return None

        self._settings.last_extract_dir = str(dest_dir)
        self._save_settings()
        self.append_log(f"Extracting '{label}' to: {dest_dir}")
        return handle

    def extract_entry(
        self,
        tab: ArchiveTab,
        entry_name: str,
        destination_file: str | os.PathLike[str],
    ) -> JobHandle | None:
        """
        Submit a background job streaming a single virtual entry atomically to disk.

        Parameters
        ----------
        tab : ArchiveTab
            Open archive tab supplying the leased session.
        entry_name : str
            Virtual archive path of the entry to extract.
        destination_file : str | os.PathLike[str]
            Target file path on disk.

        Returns
        -------
        JobHandle | None
            Submitted `ExtractEntryJob` handle, or ``None`` if submission failed.
        """
        dest_file = Path(destination_file)
        job = ExtractEntryJob(tab.session, entry_name, dest_file)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_extract_succeeded, queued)
        job.signals.failed.connect(self._on_extract_failed, queued)
        job.signals.finished.connect(self._on_extract_finished, queued)

        self._extract_jobs[job.job_id] = entry_name
        try:
            handle = self._job_manager.submit(job)
        except ForgeError as exc:
            self._extract_jobs.pop(job.job_id, None)
            self.append_log(str(exc), level="ERROR")
            self.statusBar().showMessage(exc.user_message, 5_000)
            self._show_error_dialog("Extraction Failed", exc)
            return None

        self._settings.last_extract_dir = str(dest_file.parent)
        self._save_settings()
        self.append_log(f"Extracting '{entry_name}' to: {dest_file}")
        return handle

    def extract_node(self, tab: ArchiveTab, node: TreeNode) -> JobHandle | None:
        """
        Prompt for a destination and extract a selected file or virtual folder.

        Parameters
        ----------
        tab : ArchiveTab
            Archive tab owning `node`.
        node : TreeNode
            Selected file leaf or virtual directory node.

        Returns
        -------
        JobHandle | None
            Submitted extraction job handle, or ``None`` if cancelled or invalid.
        """
        if node.is_dir:
            dest_dir = self._prompt_extract_directory(
                f"Extract Folder '{node.name}' To",
            )
            if dest_dir is None:
                return None
            return self.extract_all(
                tab,
                dest_dir,
                filter_pattern=node.extract_filter_pattern(),
            )

        if node.entry is None:
            return None

        dest_file = self._prompt_extract_file(node.name)
        if dest_file is None:
            return None
        return self.extract_entry(tab, node.entry.name, dest_file)

    def pack_directory(
        self,
        source_dir: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        *,
        open_after_pack: bool = False,
    ) -> JobHandle:
        """
        Submit a background job packing `source_dir` into an EA BIG4 archive.

        Parameters
        ----------
        source_dir : str | os.PathLike[str]
            Directory whose contents will be archived.
        output_file : str | os.PathLike[str]
            Destination ``.big`` file path.
        open_after_pack : bool, default=False
            If ``True``, automatically opens the created archive on success.

        Returns
        -------
        JobHandle
            Handle tracking the submitted `PackDirectoryJob`.
        """
        src_path = Path(source_dir)
        out_path = Path(output_file)
        job = PackDirectoryJob(src_path, out_path, pack_fn=self._pack_fn)
        queued = Qt.ConnectionType.QueuedConnection
        job.signals.succeeded.connect(self._on_pack_succeeded, queued)
        job.signals.failed.connect(self._on_pack_failed, queued)
        job.signals.finished.connect(self._on_pack_finished, queued)

        self._pack_jobs[job.job_id] = open_after_pack
        self._settings.last_pack_source_dir = str(src_path)
        self._settings.last_pack_output_dir = str(out_path.parent)
        self._save_settings()
        self.append_log(f"Packing '{src_path}' into: {out_path}")
        return self._job_manager.submit(job)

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
        key = _path_key(widget.session.source_path)
        self._tabs_by_key.pop(key, None)
        self._tab_widget.removeTab(index)
        widget.setParent(None)
        widget.deleteLater()

        closed_now = self._job_manager.request_close_session(
            widget.session,
            cancel_active=True,
        )
        if closed_now:
            self.append_log(f"Closed archive: {widget.session.source_label}")
        else:
            self.append_log(
                f"Closing '{widget.session.source_label}' after active jobs finish...",
            )

        if self._tab_widget.count() == 0:
            self._central_stack.setCurrentWidget(self._welcome_widget)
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
        self._capture_window_layout()
        self._save_settings()
        self.close_all_tabs()
        if self._owns_job_manager:
            self._job_manager.shutdown()
        super().closeEvent(event)

    def _build_central_widget(self) -> None:
        """Build the stacked Welcome view and multi-tab archive workspace."""
        self._central_stack = QStackedWidget(self)

        self._welcome_widget = QWidget(self._central_stack)
        self._welcome_widget.setObjectName("welcomeWidget")
        welcome_layout = QVBoxLayout(self._welcome_widget)
        welcome_layout.addStretch(1)

        title = QLabel(APP_NAME, self._welcome_widget)
        title.setObjectName("welcomeTitleLabel")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        subtitle = QLabel(
            "Open an EA BIG4 (.big) archive, pack a mod directory, "
            "or drag and drop .big files onto this window.",
            self._welcome_widget,
        )
        subtitle.setObjectName("welcomeSubtitleLabel")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)

        open_btn = QPushButton("Open Archive...", self._welcome_widget)
        open_btn.clicked.connect(self._on_open_archive_dialog)

        pack_btn = QPushButton("Pack Directory...", self._welcome_widget)
        pack_btn.clicked.connect(self._on_pack_directory_action)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        btn_row.addWidget(open_btn)
        btn_row.addWidget(pack_btn)
        btn_row.addStretch(1)

        welcome_layout.addWidget(title)
        welcome_layout.addSpacing(6)
        welcome_layout.addWidget(subtitle)
        welcome_layout.addSpacing(16)
        welcome_layout.addLayout(btn_row)
        welcome_layout.addStretch(1)

        self._tab_widget = QTabWidget(self._central_stack)
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.setMovable(True)
        self._tab_widget.setDocumentMode(True)
        self._tab_widget.tabCloseRequested.connect(self.close_tab_at)
        self._tab_widget.currentChanged.connect(self._on_current_tab_changed)

        self._central_stack.addWidget(self._welcome_widget)
        self._central_stack.addWidget(self._tab_widget)
        self._central_stack.setCurrentWidget(self._welcome_widget)
        self.setCentralWidget(self._central_stack)

    def _build_log_dock(self) -> None:
        """Build the collapsible bottom Output/Log console dock."""
        self._log_dock = QDockWidget("Output Log", self)
        self._log_dock.setObjectName("outputLogDock")
        self._log_dock.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.TopDockWidgetArea,
        )

        container = QWidget(self._log_dock)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self._log_edit = QPlainTextEdit(container)
        self._log_edit.setObjectName("logTextEdit")
        self._log_edit.setReadOnly(True)
        self._log_edit.setMaximumBlockCount(_MAX_LOG_LINES)
        self._log_edit.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addStretch(1)
        clear_btn = QPushButton("Clear Log", container)
        clear_btn.clicked.connect(self._log_edit.clear)
        controls.addWidget(clear_btn)

        layout.addWidget(self._log_edit, stretch=1)
        layout.addLayout(controls)
        self._log_dock.setWidget(container)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._log_dock)

    def _build_status_bar(self) -> None:
        """Build the status bar with an on-demand background progress strip."""
        bar = self.statusBar()
        self._job_label = QLabel(self)
        self._job_label.setVisible(False)

        self._progress_bar = QProgressBar(self)
        self._progress_bar.setFixedWidth(180)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setVisible(False)

        self._cancel_button = QPushButton("Cancel", self)
        self._cancel_button.setToolTip("Cancel active background operations")
        self._cancel_button.setVisible(False)
        self._cancel_button.clicked.connect(self._on_cancel_active_jobs)

        bar.addPermanentWidget(self._job_label)
        bar.addPermanentWidget(self._progress_bar)
        bar.addPermanentWidget(self._cancel_button)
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

    def _connect_job_manager(self) -> None:
        """Bind JobManager lifecycle signals to the status strip and log dock."""
        self._job_manager.active_count_changed.connect(self._on_active_count_changed)
        self._job_manager.job_started.connect(self._on_job_started)
        self._job_manager.job_progress.connect(self._on_job_progress)
        self._job_manager.job_cancelled.connect(self._on_job_cancelled)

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

    def _prompt_open_archive_paths(self) -> list[Path]:
        """Display the native file chooser for selecting one or more `.big` files."""
        start_dir = self._settings.last_open_dir
        selected, _filter = QFileDialog.getOpenFileNames(
            self,
            "Open EA BIG4 Archive",
            start_dir,
            "BIG Archives (*.big);;All Files (*.*)",
        )
        return [Path(item) for item in selected]

    def _prompt_extract_directory(self, title: str) -> Path | None:
        """Display a native folder picker for archive or subtree extraction."""
        selected = QFileDialog.getExistingDirectory(
            self,
            title,
            self._settings.last_extract_dir,
        )
        return Path(selected) if selected else None

    def _prompt_extract_file(self, default_filename: str) -> Path | None:
        """Display a native Save File dialog for extracting a single archive entry."""
        initial_path = (
            str(Path(self._settings.last_extract_dir) / default_filename)
            if self._settings.last_extract_dir
            else default_filename
        )
        selected, _filter = QFileDialog.getSaveFileName(
            self,
            f"Extract '{default_filename}' As",
            initial_path,
            "All Files (*.*)",
        )
        return Path(selected) if selected else None

    def _prompt_pack_request(self) -> PackRequest | None:
        """Display `PackDirectoryDialog` and return validated pack parameters."""
        dialog = PackDirectoryDialog(
            initial_source_dir=self._settings.last_pack_source_dir,
            initial_output_dir=self._settings.last_pack_output_dir,
            parent=self,
        )
        if dialog.exec() == int(QDialog.DialogCode.Accepted):
            return dialog.pack_request()
        return None

    def _show_error_dialog(self, title: str, error: ForgeError) -> None:
        """Display a structured error dialog with expandable technical detail."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(error.user_message)
        if error.detail:
            box.setDetailedText(error.detail)
        box.exec()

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
        """Handle Extract Selected requests emitted from an ArchiveTab menu."""
        tab = self.current_tab
        if tab is None or not isinstance(node, TreeNode):
            return
        self.extract_node(tab, node)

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
        dest_dir = self._prompt_extract_directory(
            f"Extract All From '{tab.session.source_label}' To",
        )
        if dest_dir is None:
            return
        self.extract_all(tab, dest_dir)

    @Slot()
    def _on_pack_directory_action(self) -> None:
        """Prompt for source/output paths and start a background directory pack."""
        request = self._prompt_pack_request()
        if request is None:
            return
        self.pack_directory(
            request.source_dir,
            request.output_file,
            open_after_pack=request.open_after_pack,
        )

    @Slot()
    def _show_about_dialog(self) -> None:
        """Display version and license information for Lord of the Mods Forge."""
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b> v{__version__}<br>"
            f"Powered by <b>lotm</b> v{lotm_version}<br><br>"
            "BFME modding workbench for EA BIG4 archives.<br>"
            "Licensed under GNU GPL v3.0 or later.",
        )

    @Slot()
    def _on_open_archive_dialog(self) -> None:
        """Prompt for `.big` archive files and open each selected archive."""
        for path in self._prompt_open_archive_paths():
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

    @Slot()
    def _on_cancel_active_jobs(self) -> None:
        """Cooperatively cancel all active background jobs."""
        count = self._job_manager.cancel_all()
        if count > 0:
            self.append_log(
                f"Cancellation requested for {count} active operation(s).",
                level="WARNING",
            )
            self.statusBar().showMessage("Cancelling...", 3_000)

    @Slot(int)
    def _on_active_count_changed(self, count: int) -> None:
        """Show or hide the status bar progress controls based on worker load."""
        busy = count > 0
        self._job_label.setVisible(busy)
        self._progress_bar.setVisible(busy)
        self._cancel_button.setVisible(busy)
        if not busy:
            self._job_label.clear()
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(0)

    @Slot(str, str)
    def _on_job_started(self, _job_id: str, description: str) -> None:
        """Display the active operation description on the status strip."""
        label = f"Working: {description}" if description else "Working..."
        self._job_label.setText(label)
        self._progress_bar.setRange(0, 0)

    @Slot(str, object)
    def _on_job_progress(self, _job_id: str, info: object) -> None:
        """Update the status progress bar from throttled `ProgressInfo` events."""
        if not isinstance(info, ProgressInfo):
            return
        if info.total_archive_size > 0:
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(round(info.percent))
        else:
            self._progress_bar.setRange(0, 0)
        if info.entry_name:
            self._job_label.setText(info.entry_name)

    @Slot(str, str)
    def _on_job_cancelled(self, _job_id: str, reason: str) -> None:
        """Log cooperative job cancellations."""
        self.append_log(reason, level="WARNING")
        self.statusBar().showMessage(reason, 4_000)

    @Slot(str, object)
    def _on_open_succeeded(self, job_id: str, result: object) -> None:
        """Attach a newly opened archive as a workspace tab."""
        path = self._open_jobs.get(job_id)
        if not isinstance(result, OpenArchiveResult):
            return

        if self._is_closing:
            self._job_manager.request_close_session(result.session)
            return

        key = _path_key(result.session.source_path)
        existing = self._tabs_by_key.get(key)
        if existing is not None:
            self._job_manager.request_close_session(result.session)
            self._tab_widget.setCurrentWidget(existing)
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
        self._central_stack.setCurrentWidget(self._tab_widget)
        self._tab_widget.setCurrentIndex(tab_index)

        source_path = path if path is not None else result.session.source_path
        self._settings.add_recent_file(source_path)
        self._settings.last_open_dir = str(source_path.parent)
        self._rebuild_recent_menu()
        self._save_settings()
        self._update_tab_actions()

        summary = (
            f"Loaded '{result.session.source_label}' ({len(result.entries):,} entries)."
        )
        self.append_log(summary)
        self.statusBar().showMessage(summary, 5_000)

    @Slot(str, object)
    def _on_open_failed(self, job_id: str, error: object) -> None:
        """Handle failed archive open jobs with logging and a user dialog."""
        path = self._open_jobs.get(job_id)
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to open archive.", str(error))
        )
        if path is not None and isinstance(forge_err, ArchiveNotFoundError):
            self._settings.remove_recent_file(path)
            self._rebuild_recent_menu()
            self._save_settings()

        self.append_log(str(forge_err), level="ERROR")
        self.statusBar().showMessage(forge_err.user_message, 5_000)
        self._show_error_dialog("Open Archive Failed", forge_err)

    @Slot(str, str)
    def _on_open_cancelled(self, job_id: str, reason: str) -> None:
        """Record cancellation of an in-flight archive open."""
        path = self._open_jobs.get(job_id)
        if path is not None:
            self.append_log(f"Cancelled opening '{path.name}': {reason}", level="INFO")

    @Slot(str)
    def _on_open_finished(self, job_id: str) -> None:
        """Clean up open-job tracking entries once execution completes."""
        path = self._open_jobs.pop(job_id, None)
        if path is not None:
            self._opening_keys.discard(_path_key(path))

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

        self.append_log(summary)
        self.statusBar().showMessage(summary, 5_000)

    @Slot(str, object)
    def _on_extract_failed(self, _job_id: str, error: object) -> None:
        """Display error feedback when an extraction worker fails."""
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to extract archive content.", str(error))
        )
        self.append_log(str(forge_err), level="ERROR")
        self.statusBar().showMessage(forge_err.user_message, 5_000)
        self._show_error_dialog("Extraction Failed", forge_err)

    @Slot(str)
    def _on_extract_finished(self, job_id: str) -> None:
        """Clean up extract-job tracking metadata once execution finishes."""
        self._extract_jobs.pop(job_id, None)

    @Slot(str, object)
    def _on_pack_succeeded(self, job_id: str, result: object) -> None:
        """Log successful archive creation and optionally open the new archive."""
        open_after_pack = self._pack_jobs.get(job_id, False)
        if not isinstance(result, PackDirectoryResult):
            return

        summary = f"Packed '{result.source_dir.name}' into: {result.output_file}"
        self.append_log(summary)
        self.statusBar().showMessage(summary, 5_000)
        if open_after_pack and not self._is_closing:
            self.open_archive(result.output_file)

    @Slot(str, object)
    def _on_pack_failed(self, _job_id: str, error: object) -> None:
        """Display error feedback when a directory packing worker fails."""
        forge_err = (
            error
            if isinstance(error, ForgeError)
            else ForgeError("Failed to pack directory.", str(error))
        )
        self.append_log(str(forge_err), level="ERROR")
        self.statusBar().showMessage(forge_err.user_message, 5_000)
        self._show_error_dialog("Pack Directory Failed", forge_err)

    @Slot(str)
    def _on_pack_finished(self, job_id: str) -> None:
        """Clean up pack-job tracking metadata once execution finishes."""
        self._pack_jobs.pop(job_id, None)


__all__ = ["MainWindow"]
