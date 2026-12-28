"""
@file tests/ui/test_main_window.py
@brief pytest-qt tests for MainWindow shell, tabs, preferences, and close safety.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import ClassVar

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import QDialog, QMessageBox
from pytestqt.qtbot import QtBot

import lotm_forge.app as app_module
import lotm_forge.ui.controllers.archive_controller as controller_module
import lotm_forge.ui.main_window as main_window_module
from lotm_forge import APP_NAME
from lotm_forge.core.diff import DiffEntryInfo, DiffStatus, DiffSummary
from lotm_forge.core.errors import ArchiveNotFoundError, SettingsError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings, SettingsStore
from lotm_forge.core.tree_builder import build_archive_tree
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.preferences_dialog import PreferencesResult
from lotm_forge.ui.main_window import (
    MainWindow,
    _directory_has_big_files,
    _extract_big_urls,
    _extract_drop_targets,
)
from lotm_forge.ui.views.preview_registry import PreviewRegistration, PreviewRegistry
from lotm_forge.ui.views.previews import (
    HexPreviewWidget,
    TextPreviewWidget,
    create_default_preview_registry,
)
from lotm_forge.workers.archive_jobs import OpenArchiveResult
from lotm_forge.workers.diff_jobs import CompareArchivesResult
from lotm_forge.workers.job_manager import BaseJob, JobCategory, JobManager
from lotm_forge.workers.overlay_jobs import OpenOverlayResult, OverlaySource


class _FakeWindowSession:
    """Controllable ExtractableArchiveSession stand-in for MainWindow tests."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._closed = False
        self.close_calls = 0

    @property
    def source_path(self) -> Path:
        return self._path

    @property
    def source_label(self) -> str:
        return self._path.name

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self.close_calls += 1
        self._closed = True

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        return [
            ArchiveEntryInfo("data\\ini\\weapon.ini", 32, 64),
            ArchiveEntryInfo("readme.txt", 12, 96),
        ]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"preview", total_size=7, truncated=False)

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        return []

    def extract(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
        create_directories: bool = True,
        safe_mode: bool = False,
    ) -> None:
        return None

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        return 0


class _BlockingSessionJob(BaseJob):
    """Worker job holding a session lease until released or cancelled."""

    def __init__(
        self,
        session: _FakeWindowSession | None,
        started: threading.Event,
        release: threading.Event,
        *,
        category: JobCategory = JobCategory.USER,
    ) -> None:
        super().__init__("blocking read", session=session, category=category)
        self._started = started
        self._release = release

    def execute(self) -> str:
        self._started.set()
        while not self._release.is_set() and not self.cancel_token.is_cancelled:
            self._release.wait(timeout=0.01)
        self.cancel_token.raise_if_cancelled("Cancelled blocking read.")
        return "done"


class _StubMessageBox:
    """Non-blocking QMessageBox replacement capturing dialog text and details."""

    class Icon:
        Critical = 3

    StandardButton = QMessageBox.StandardButton

    shown_errors: ClassVar[list[tuple[str, str, str]]] = []
    shown_abouts: ClassVar[list[tuple[str, str]]] = []
    shown_questions: ClassVar[list[tuple[str, str]]] = []
    question_answers: ClassVar[list[QMessageBox.StandardButton]] = []

    def __init__(self, _parent: object = None) -> None:
        self._title = ""
        self._text = ""
        self._detail = ""

    def setIcon(self, _icon: object) -> None:
        return None

    def setWindowTitle(self, title: str) -> None:
        self._title = title

    def setText(self, text: str) -> None:
        self._text = text

    def setDetailedText(self, detail: str) -> None:
        self._detail = detail

    def exec(self) -> int:
        _StubMessageBox.shown_errors.append((self._title, self._text, self._detail))
        return 0

    @staticmethod
    def about(_parent: object, title: str, text: str) -> None:
        _StubMessageBox.shown_abouts.append((title, text))

    @staticmethod
    def question(
        _parent: object,
        title: str,
        text: str,
        *_args: object,
    ) -> QMessageBox.StandardButton:
        _StubMessageBox.shown_questions.append((title, text))
        if _StubMessageBox.question_answers:
            return _StubMessageBox.question_answers.pop(0)
        return QMessageBox.StandardButton.Yes


def test_extract_big_urls_filters_local_big_files(tmp_path: Path) -> None:
    empty_mime = QMimeData()
    assert _extract_big_urls(empty_mime) == []

    big_a = tmp_path / "a.big"
    big_b = tmp_path / "B.BIG"
    txt_file = tmp_path / "notes.txt"
    mime = QMimeData()
    mime.setUrls(
        [
            QUrl("https://example.com/remote.big"),
            QUrl.fromLocalFile(str(txt_file)),
            QUrl.fromLocalFile(str(big_a)),
            QUrl.fromLocalFile(str(big_b)),
        ],
    )
    assert _extract_big_urls(mime) == [big_a, big_b]


def test_main_window_defaults_shortcuts_tasks_dock_and_layout_persistence(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))

    # Default construction owns its SettingsStore, JobManager, and subwidgets.
    default_win = MainWindow()
    qtbot.addWidget(default_win)
    assert default_win.windowTitle() == APP_NAME
    assert default_win.current_tab is None
    assert default_win.tab_widget.count() == 0
    assert default_win.welcome_view is not None
    assert default_win.log_dock.windowTitle() == "Output Log"
    assert default_win.tasks_dock.windowTitle() == "Background Tasks"
    assert default_win.tasks_dock.isHidden() is True
    assert default_win.status_strip.is_busy is False
    assert default_win.write_guard is default_win.controller.write_guard
    assert default_win.controller is not None
    assert default_win.file_menu.title() == "&File"
    assert default_win.edit_menu.title() == "&Edit"
    assert default_win.recent_files_menu.title() == "Open &Recent"
    assert default_win.main_toolbar.windowTitle() == "Main Toolbar"
    assert default_win.preview_registry is not None
    assert default_win.job_manager is not None

    # Verify standard Windows closing and preferences keyboard shortcuts.
    assert default_win._close_tab_action.shortcuts() == [
        QKeySequence("Ctrl+W"),
        QKeySequence("Ctrl+F4"),
    ]
    assert default_win._exit_action.shortcut() == QKeySequence("Ctrl+Q")
    assert default_win.preferences_action.shortcut() == QKeySequence("Ctrl+,")

    # Toggling TasksDock via the status strip button shows and hides it cleanly.
    default_win.status_strip.tasks_button.click()
    assert default_win.tasks_dock.isHidden() is False
    default_win.status_strip.tasks_button.click()
    assert default_win.tasks_dock.isHidden() is True
    default_win.close()

    # Persisted geometry and dock state are restored on next launch.
    store = SettingsStore(tmp_path / "lotm-forge" / "settings.json")
    saved = store.load()
    assert saved.window_geometry_b64 != ""
    assert saved.window_state_b64 != ""

    custom_registry = create_default_preview_registry(max_text_bytes=128)
    custom_guard = WritePathGuard()
    restored_win = MainWindow(
        settings_store=store,
        preview_registry=custom_registry,
        write_guard=custom_guard,
    )
    qtbot.addWidget(restored_win)
    assert restored_win.preview_registry is custom_registry
    assert restored_win.write_guard is custom_guard
    restored_win.close()

    # Invalid base64 strings producing empty QByteArray are ignored safely.
    store.save(
        AppSettings(window_geometry_b64="!!!", window_state_b64="!!!"),
    )
    fallback_win = MainWindow(settings_store=store)
    qtbot.addWidget(fallback_win)
    fallback_win.close()


def test_main_window_preferences_live_updates_and_default_theme_applier(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    applied_themes: list[str] = []

    window = MainWindow(
        settings_store=store,
        theme_applier=applied_themes.append,
    )
    qtbot.addWidget(window)

    outcomes: list[tuple[int, PreferencesResult]] = [
        (
            int(QDialog.DialogCode.Rejected),
            PreferencesResult("light", 65_536, 1_024, False),
        ),
        (
            int(QDialog.DialogCode.Accepted),
            PreferencesResult("light", 131_072, 8_192, False),
        ),
        (
            int(QDialog.DialogCode.Accepted),
            PreferencesResult("light", 131_072, 8_192, True),
        ),
    ]

    class _StubPrefsDialog:
        def __init__(self, _settings: AppSettings, parent: object = None) -> None:
            self._code, self._result = outcomes.pop(0)

        def exec(self) -> int:
            return self._code

        def preferences_result(self) -> PreferencesResult:
            return self._result

    monkeypatch.setattr(main_window_module, "PreferencesDialog", _StubPrefsDialog)

    # Rejected Preferences dialog leaves settings untouched.
    window.preferences_action.trigger()
    assert window.settings.theme == "dark"
    assert applied_themes == []

    # Accepted Preferences updates theme, preview registry caps, and persists.
    window.preferences_action.trigger()
    assert window.settings.theme == "light"
    assert window.settings.preview_max_text_bytes == 131_072
    assert window.settings.preview_max_hex_bytes == 8_192
    assert window.settings.confirm_exit_with_active_jobs is False
    assert applied_themes == ["light"]
    assert window.preview_registry.resolve(".ini").max_bytes == 131_072
    assert window.preview_registry.resolve(".w3d").max_bytes == 8_192
    assert store.load().theme == "light"
    assert "Updated preferences." in window.log_text

    # Re-accepting with identical theme and limits skips redundant theme apply.
    window.preferences_action.trigger()
    assert applied_themes == ["light"]
    assert window.settings.confirm_exit_with_active_jobs is True
    window.close()

    # Non-fallback registered hex viewer and default _apply_theme code path.
    custom_fallback = PreviewRegistration(
        viewer_id="raw",
        display_name="Raw Viewer",
        extensions=frozenset(),
        max_bytes=512,
        factory=HexPreviewWidget,
    )
    alt_registry = PreviewRegistry(fallback=custom_fallback)
    alt_registry.register(
        PreviewRegistration(
            viewer_id="text",
            display_name="Text",
            extensions=frozenset({".ini"}),
            max_bytes=4096,
            factory=TextPreviewWidget,
        ),
    )
    alt_registry.register(
        PreviewRegistration(
            viewer_id="hex",
            display_name="Hex",
            extensions=frozenset({".bin"}),
            max_bytes=1024,
            factory=HexPreviewWidget,
        ),
    )

    style_calls: list[str] = []
    title_calls: list[str] = []
    monkeypatch.setattr(
        app_module,
        "apply_application_style",
        lambda _app, theme: style_calls.append(theme),
    )
    monkeypatch.setattr(
        app_module,
        "apply_window_title_bar_theme",
        lambda _win, theme: title_calls.append(theme),
    )

    default_theme_win = MainWindow(
        settings_store=SettingsStore(tmp_path / "alt_settings.json"),
        preview_registry=alt_registry,
    )
    qtbot.addWidget(default_theme_win)
    default_theme_win._apply_theme("dark")
    assert style_calls == ["dark"]
    assert title_calls == ["dark"]

    default_theme_win._update_preview_limits(16_384, 2_048)
    assert alt_registry.resolve(".ini").max_bytes == 16_384
    assert alt_registry.resolve(".bin").max_bytes == 2_048
    default_theme_win.close()


def test_main_window_close_confirmation_with_active_jobs(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubMessageBox.shown_questions.clear()
    _StubMessageBox.question_answers.clear()
    monkeypatch.setattr(main_window_module, "QMessageBox", _StubMessageBox)

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=3)
    window = MainWindow(settings_store=store, job_manager=manager)
    qtbot.addWidget(window)

    started_1 = threading.Event()
    release_1 = threading.Event()
    started_2 = threading.Event()
    release_2 = threading.Event()
    bg_started = threading.Event()
    bg_release = threading.Event()

    try:
        # 1 active USER job -> singular prompt; declining ignores close.
        manager.submit(_BlockingSessionJob(None, started_1, release_1))
        assert started_1.wait(timeout=5.0)
        _StubMessageBox.question_answers.append(QMessageBox.StandardButton.No)

        assert window.close() is False
        assert window._is_closing is False
        assert len(_StubMessageBox.shown_questions) == 1
        assert (
            "1 background operation is still running."
            in (_StubMessageBox.shown_questions[0][1])
        )

        # 2 active USER jobs -> plural prompt; confirming closes the window.
        manager.submit(_BlockingSessionJob(None, started_2, release_2))
        assert started_2.wait(timeout=5.0)
        _StubMessageBox.question_answers.append(QMessageBox.StandardButton.Yes)

        assert window.close() is True
        assert window._is_closing is True
        assert (
            "2 background operations are still running."
            in (_StubMessageBox.shown_questions[1][1])
        )

        release_1.set()
        release_2.set()
        qtbot.waitUntil(lambda: not manager.has_active_jobs(), timeout=5_000)

        # BACKGROUND-only job does not trigger exit confirmation prompt.
        bg_win = MainWindow(settings_store=store, job_manager=manager)
        qtbot.addWidget(bg_win)
        manager.submit(
            _BlockingSessionJob(
                None,
                bg_started,
                bg_release,
                category=JobCategory.BACKGROUND,
            ),
        )
        assert bg_started.wait(timeout=5.0)
        prior_prompts = len(_StubMessageBox.shown_questions)
        assert bg_win.close() is True
        assert len(_StubMessageBox.shown_questions) == prior_prompts
        bg_release.set()
        qtbot.waitUntil(lambda: not manager.has_active_jobs(), timeout=5_000)

        # Disabled confirmation setting skips prompt even with active USER job.
        no_prompt_store = SettingsStore(tmp_path / "no_prompt.json")
        no_prompt_store.save(AppSettings(confirm_exit_with_active_jobs=False))
        no_prompt_win = MainWindow(
            settings_store=no_prompt_store,
            job_manager=manager,
        )
        qtbot.addWidget(no_prompt_win)
        s3 = threading.Event()
        r3 = threading.Event()
        manager.submit(_BlockingSessionJob(None, s3, r3))
        assert s3.wait(timeout=5.0)
        assert no_prompt_win.close() is True
        assert len(_StubMessageBox.shown_questions) == prior_prompts
        r3.set()
        qtbot.waitUntil(lambda: not manager.has_active_jobs(), timeout=5_000)
    finally:
        release_1.set()
        release_2.set()
        bg_release.set()
        manager.shutdown()


def test_main_window_open_focus_dedup_and_close_tabs(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubMessageBox.shown_errors.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubMessageBox)

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=2)
    sessions: dict[Path, _FakeWindowSession] = {}

    def make_session(path: Path) -> _FakeWindowSession:
        sess = _FakeWindowSession(path)
        sessions[path] = sess
        return sess

    def fake_pack(
        _src: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        return Path(out).resolve()

    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=make_session,
        pack_fn=fake_pack,
    )
    qtbot.addWidget(window)

    first = tmp_path / "first.big"
    second = tmp_path / "second.big"
    pack_src = tmp_path / "src"
    pack_src.mkdir()

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            handle1 = window.open_archive(first)
            assert handle1 is not None
            # Submitting the same path while already loading returns None.
            assert window.open_archive(first) is None

        assert window.tab_widget.count() == 1
        assert window.current_tab is not None
        assert window.write_guard.is_archive_open(first) is True
        assert window.windowTitle() == f"first.big — {APP_NAME}"
        assert str(first) in window.settings.recent_files
        assert window.settings.last_open_dir == str(tmp_path)
        assert "Loaded 'first.big'" in window.log_text

        # Packing over an open archive tab is blocked until the tab closes.
        assert window.pack_directory(pack_src, first) is None
        assert _StubMessageBox.shown_errors[-1][0] == "Pack Directory Failed"
        assert "currently open" in _StubMessageBox.shown_errors[-1][1]

        # Forwarded tab status message updates MainWindow status bar.
        window.current_tab.status_message.emit("Copied path: data\\ini\\weapon.ini")
        assert (
            "Copied path: data\\ini\\weapon.ini" in window.statusBar().currentMessage()
        )

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            handle2 = window.open_archive(second)
            assert handle2 is not None

        assert window.tab_widget.count() == 2
        assert window.windowTitle() == f"second.big — {APP_NAME}"

        # Re-opening an already-open archive focuses its existing tab.
        assert window.open_archive(first) is None
        assert window.windowTitle() == f"first.big — {APP_NAME}"

        # Close active tab via slot, verify guard release, then pack succeeds.
        window._on_close_current_tab()
        assert sessions[first].closed is True
        assert window.write_guard.is_archive_open(first) is False
        assert window.tab_widget.count() == 1
        assert window.close_tab_at(99) is False

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert window.pack_directory(pack_src, first) is not None

        window.close_all_tabs()
        assert sessions[second].closed is True
        assert window.write_guard.open_archive_count == 0
        assert window.tab_widget.count() == 0
        assert window.current_tab is None
        assert window.windowTitle() == APP_NAME

        # Closing current tab when none exist is a safe no-op.
        window._on_close_current_tab()
        window.close()
    finally:
        manager.shutdown()


def test_main_window_deferred_close_with_active_job(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubMessageBox.shown_errors.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubMessageBox)

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=2)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakeWindowSession,
    )
    qtbot.addWidget(window)

    archive_path = tmp_path / "busy.big"
    started = threading.Event()
    release = threading.Event()

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.open_archive(archive_path)

        tab = window.current_tab
        assert tab is not None
        session = tab.session
        assert isinstance(session, _FakeWindowSession)

        manager.submit(_BlockingSessionJob(session, started, release))
        assert started.wait(timeout=5.0)

        # Closing tab while worker holds a lease defers session close and retains guard.
        assert window.close_tab_at(0) is True
        assert "after active jobs finish" in window.log_text
        assert window.write_guard.is_archive_open(archive_path) is True

        # Pending closing lease remains retained while session is still open.
        still_open_session = _FakeWindowSession(tmp_path / "still_open.big")
        extra_lease = window.write_guard.acquire_open_archive(
            still_open_session.source_path,
        )
        window._closing_leases.append(((extra_lease,), (still_open_session,)))
        window._release_closed_session_leases()
        assert window.write_guard.is_archive_open(still_open_session.source_path)

        qtbot.waitUntil(
            lambda: (
                session.closed and not window.write_guard.is_archive_open(archive_path)
            ),
            timeout=5_000,
        )

        still_open_session.close()
        window._release_closed_session_leases()
        assert window.write_guard.open_archive_count == 0
        window.close()
    finally:
        release.set()
        manager.shutdown()


def test_main_window_recent_files_menu_and_clear(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakeWindowSession,
    )
    qtbot.addWidget(window)

    archive_path = tmp_path / "recent.big"
    try:
        initial_actions = window.recent_files_menu.actions()
        assert len(initial_actions) == 1
        assert initial_actions[0].isEnabled() is False

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.open_archive(archive_path)
        window.close_all_tabs()

        recent_actions = [
            a for a in window.recent_files_menu.actions() if not a.isSeparator()
        ]
        assert recent_actions[0].text() == str(archive_path)
        assert recent_actions[-1].text() == "Clear Recent Files"

        # Triggering the recent file entry reopens the archive.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            recent_actions[0].trigger()
        assert window.tab_widget.count() == 1

        # Triggering Clear Recent Files empties MRU and disables menu.
        clear_action = [
            a for a in window.recent_files_menu.actions() if not a.isSeparator()
        ][-1]
        clear_action.trigger()
        assert window.settings.recent_files == []
        assert window.recent_files_menu.actions()[0].isEnabled() is False
        window.close()
    finally:
        manager.shutdown()


def test_main_window_errors_about_and_defensive_slots(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubMessageBox.shown_errors.clear()
    _StubMessageBox.shown_abouts.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubMessageBox)
    monkeypatch.setattr(main_window_module, "QMessageBox", _StubMessageBox)

    store = SettingsStore(tmp_path / "settings.json")
    missing_path = tmp_path / "missing.big"
    pre_settings = AppSettings(recent_files=[str(missing_path)])
    store.save(pre_settings)

    def fail_open(path: Path) -> _FakeWindowSession:
        raise ArchiveNotFoundError(f"Archive not found: '{path}'.", "ENOENT")

    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=fail_open,
    )
    qtbot.addWidget(window)

    try:
        # Missing archive removes stale recent entry and displays error dialog.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.open_archive(missing_path)

        assert window.settings.recent_files == []
        assert len(_StubMessageBox.shown_errors) == 1
        title, text, detail = _StubMessageBox.shown_errors[0]
        assert title == "Open Archive Failed"
        assert "missing.big" in text
        assert detail == "ENOENT"

        # About dialog action.
        window._about_action.trigger()
        assert len(_StubMessageBox.shown_abouts) == 1
        assert APP_NAME in _StubMessageBox.shown_abouts[0][0]

        # Open Logs Folder action (success, openUrl False warning, mkdir OSError).
        monkeypatch.setenv("APPDATA", str(tmp_path))
        opened_urls: list[QUrl] = []
        open_url_result = True

        def fake_open_url(url: QUrl) -> bool:
            opened_urls.append(url)
            return open_url_result

        monkeypatch.setattr(
            "lotm_forge.ui.main_window.QDesktopServices.openUrl",
            staticmethod(fake_open_url),
        )
        window.open_logs_action.trigger()
        expected_logs = tmp_path / "lotm-forge" / "logs"
        assert expected_logs.is_dir()
        assert opened_urls == [QUrl.fromLocalFile(str(expected_logs))]

        open_url_result = False
        window.open_logs_action.trigger()
        assert "Could not open logs folder:" in window.log_text

        def fail_mkdir(
            _self: Path,
            mode: int = 0o777,
            parents: bool = False,
            exist_ok: bool = False,
        ) -> None:
            raise OSError("logs permission denied")

        with monkeypatch.context() as mp:
            mp.setattr(Path, "mkdir", fail_mkdir)
            window.open_logs_action.trigger()
            assert _StubMessageBox.shown_errors[-1][0] == "Open Logs Folder Failed"
            assert "logs permission denied" in _StubMessageBox.shown_errors[-1][2]

        # Unresolvable paths in open_archive and _on_archive_opened fail safely.
        def fail_resolve(self: Path, strict: bool = False) -> Path:
            raise OSError("unresolvable volume")

        with monkeypatch.context() as mp:
            mp.setattr(Path, "resolve", fail_resolve)
            assert window.open_archive(tmp_path / "bad.big") is None
            assert "Unable to resolve path" in _StubMessageBox.shown_errors[-1][1]

            bad_session = _FakeWindowSession(tmp_path / "bad_open.big")
            bad_result = OpenArchiveResult(
                session=bad_session,
                entries=[],
                tree_root=build_archive_tree([]),
            )
            window._on_archive_opened(bad_result)
            assert bad_session.closed is True

        # Defensive _on_archive_opened branches: invalid, write-blocked, dup, closing.
        window._on_archive_opened("not-a-result")

        blocked_path = tmp_path / "blocked.big"
        write_lease = window.write_guard.acquire_write(blocked_path, kind="file")
        blocked_session = _FakeWindowSession(blocked_path)
        blocked_result = OpenArchiveResult(
            session=blocked_session,
            entries=[],
            tree_root=build_archive_tree([]),
        )
        window._on_archive_opened(blocked_result)
        assert blocked_session.closed is True
        assert window.tab_widget.count() == 0
        window.write_guard.release_write(write_lease)

        ok_path = tmp_path / "ok.big"
        ok_session = _FakeWindowSession(ok_path)
        ok_result = OpenArchiveResult(
            session=ok_session,
            entries=ok_session.get_entries(),
            tree_root=build_archive_tree(ok_session.get_entries()),
        )
        window._on_archive_opened(ok_result)
        assert window.tab_widget.count() == 1

        # Duplicate arrival closes the redundant session and keeps existing tab.
        dup_session = _FakeWindowSession(ok_path)
        dup_result = OpenArchiveResult(
            session=dup_session,
            entries=[],
            tree_root=build_archive_tree([]),
        )
        window._on_archive_opened(dup_result)
        assert dup_session.closed is True
        assert window.tab_widget.count() == 1

        # Arrival after window starts closing releases session without adding tab.
        closing_session = _FakeWindowSession(tmp_path / "late.big")
        closing_result = OpenArchiveResult(
            session=closing_session,
            entries=[],
            tree_root=build_archive_tree([]),
        )
        window._is_closing = True
        window._on_archive_opened(closing_result)
        assert closing_session.closed is True
        # Non-Path or closing _on_open_path_requested calls are ignored.
        window._on_open_path_requested("not-a-path")
        window._on_open_path_requested(tmp_path / "ignored.big")
        window._is_closing = False

        # Untracked tab key still closes cleanly via close_tab_at.
        window._tabs_by_key.clear()
        window._tab_leases.clear()
        assert window.close_tab_at(0) is True

        # Settings save failure logs cleanly as WARNING.
        def fail_save(_settings: AppSettings) -> None:
            raise SettingsError("Settings disk full")

        monkeypatch.setattr(store, "save", fail_save)
        window._save_settings()
        assert "Settings disk full" in window.log_text
        window.close()
    finally:
        manager.shutdown()


def test_main_window_file_dialog_welcome_buttons_and_drag_drop(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakeWindowSession,
    )
    qtbot.addWidget(window)

    dialog_big = tmp_path / "picked.big"
    dropped_big = tmp_path / "dropped.big"
    ignored_txt = tmp_path / "readme.txt"

    try:
        # WelcomeView Pack Directory button routes to controller pack prompt.
        pack_prompted: list[bool] = []

        def record_pack_prompt() -> None:
            pack_prompted.append(True)

        monkeypatch.setattr(
            window.controller,
            "prompt_and_pack_directory",
            record_pack_prompt,
        )
        window.welcome_view.pack_button.click()
        assert pack_prompted == [True]

        # Open Archive file dialog wiring via WelcomeView Open button.
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getOpenFileNames",
            staticmethod(lambda *_args, **_kwargs: ([str(dialog_big)], "BIG")),
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.welcome_view.open_button.click()
        assert window.tab_widget.count() == 1

        # Drag & drop ignores non-.big files.
        bad_mime = QMimeData()
        bad_mime.setUrls([QUrl.fromLocalFile(str(ignored_txt))])
        bad_drag = QDragEnterEvent(
            QPointF(10.0, 10.0),
            Qt.DropAction.CopyAction,
            bad_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dragEnterEvent(bad_drag)
        assert bad_drag.isAccepted() is False

        bad_drop = QDropEvent(
            QPointF(10.0, 10.0),
            Qt.DropAction.CopyAction,
            bad_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dropEvent(bad_drop)
        assert bad_drop.isAccepted() is False

        # Drag & drop accepts and opens local .big files.
        good_mime = QMimeData()
        good_mime.setUrls([QUrl.fromLocalFile(str(dropped_big))])
        good_drag = QDragEnterEvent(
            QPointF(10.0, 10.0),
            Qt.DropAction.CopyAction,
            good_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dragEnterEvent(good_drag)
        assert good_drag.isAccepted() is True

        good_drop = QDropEvent(
            QPointF(10.0, 10.0),
            Qt.DropAction.CopyAction,
            good_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.dropEvent(good_drop)
        assert good_drop.isAccepted() is True
        assert window.tab_widget.count() == 2
        window.close()
    finally:
        manager.shutdown()


class _FakeWindowOverlaySession(_FakeWindowSession):
    """OverlaySessionProtocol stand-in for MainWindow multi-tab integration tests."""

    def __init__(
        self,
        mounted: tuple[Path, ...],
        *,
        source_dir: Path | None = None,
    ) -> None:
        super().__init__(source_dir if source_dir is not None else mounted[0].parent)
        self._mounted = mounted
        self._source_dir = source_dir

    @property
    def source_dir(self) -> Path | None:
        return self._source_dir

    @property
    def mounted_archives(self) -> tuple[Path, ...]:
        return self._mounted

    @property
    def source_label(self) -> str:
        return f"Overlay ({len(self._mounted)} archives)"

    def resolve_override_chain(
        self,
        entry_name: str,
    ) -> tuple[ArchiveEntryInfo, ...]:
        return ()


def test_main_window_overlay_and_diff_multi_tab_integration(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubMessageBox.shown_errors.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubMessageBox)

    a = tmp_path / "01_base.big"
    b = tmp_path / "02_patch.big"
    c = tmp_path / "03_extra.big"
    for p in (a, b, c):
        p.write_bytes(b"BIG4")

    summary = DiffSummary(
        base_path=a.resolve(),
        target_path=b.resolve(),
        filter_pattern="",
        entries=(
            DiffEntryInfo(
                "data\\ini\\weapon.ini",
                DiffStatus.MODIFIED,
                10,
                20,
                64,
                64,
            ),
        ),
        added_count=0,
        modified_count=1,
        removed_count=0,
        unchanged_count=0,
    )

    def make_overlay(source: OverlaySource) -> _FakeWindowOverlaySession:
        if isinstance(source, Path):
            return _FakeWindowOverlaySession((a, b), source_dir=source)
        return _FakeWindowOverlaySession(source)

    def fake_compare(
        _b: str | os.PathLike[str],
        _t: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[DiffSummary, _FakeWindowSession, _FakeWindowSession]:
        return summary, _FakeWindowSession(a), _FakeWindowSession(b)

    def fake_patch(
        _b: str | os.PathLike[str],
        _t: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        return Path(out).resolve()

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=2)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakeWindowSession,
        overlay_factory=make_overlay,
        compare_fn=fake_compare,
        patch_fn=fake_patch,
    )
    qtbot.addWidget(window)

    try:
        assert window.overlay_controller is not None
        assert window.diff_controller is not None
        assert window.current_overlay_tab is None
        assert window.current_diff_tab is None
        assert window.edit_load_order_action.isEnabled() is False
        assert window.export_patch_action.isEnabled() is False

        # Safe no-ops when no overlay or diff tab is active.
        window._on_edit_load_order_action()
        window._on_export_patch_action()
        window._on_diff_extract_version_requested(None, "data\\a.ini")

        # Action delegates for overlay directory, custom overlay, and compare dialogs.
        dir_prompted: list[bool] = []
        custom_prompted: list[bool] = []
        cmp_prompted: list[list[Path]] = []

        def fake_prompt_dir() -> None:
            dir_prompted.append(True)

        def fake_prompt_custom() -> None:
            custom_prompted.append(True)

        def fake_prompt_compare(
            *,
            open_archives: list[Path] | tuple[Path, ...] = (),
        ) -> None:
            cmp_prompted.append(list(open_archives))

        monkeypatch.setattr(
            window.overlay_controller,
            "prompt_and_open_overlay_directory",
            fake_prompt_dir,
        )
        monkeypatch.setattr(
            window.overlay_controller,
            "prompt_and_open_custom_overlay",
            fake_prompt_custom,
        )
        monkeypatch.setattr(
            window.diff_controller,
            "prompt_and_compare_archives",
            fake_prompt_compare,
        )
        window.open_overlay_dir_action.trigger()
        window.open_custom_overlay_action.trigger()
        window.compare_archives_action.trigger()
        assert dir_prompted == [True]
        assert custom_prompted == [True]
        assert cmp_prompted == [[]]

        # Open an overlay tab -> holds multi-archive WritePathGuard leases.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.overlay_controller.open_overlay_directory(tmp_path)
        overlay_tab = window.current_overlay_tab
        assert overlay_tab is not None
        assert window.edit_load_order_action.isEnabled() is True
        assert window.write_guard.is_archive_open(a) is True
        assert window.write_guard.is_archive_open(b) is True

        # Reload overlay tab in-place -> swaps leases cleanly and closes old session.
        old_overlay_session = overlay_tab.overlay_session
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.overlay_controller.open_overlay_archives(
                (b, c),
                reload_target=overlay_tab,
            )
        assert old_overlay_session.closed is True
        assert window.write_guard.is_archive_open(a) is False
        assert window.write_guard.is_archive_open(b) is True
        assert window.write_guard.is_archive_open(c) is True

        # Deferred close on reload when old overlay session has an active job.
        busy_old_session = overlay_tab.overlay_session
        started = threading.Event()
        release = threading.Event()
        manager.submit(_BlockingSessionJob(busy_old_session, started, release))
        assert started.wait(timeout=5.0)
        reloaded_sess = _FakeWindowOverlaySession((a,))
        window._on_overlay_reloaded(
            overlay_tab,
            OpenOverlayResult(reloaded_sess, [], build_archive_tree([])),
        )
        assert busy_old_session.closed is False
        release.set()
        qtbot.waitUntil(lambda: busy_old_session.closed, timeout=5_000)

        # Open a DiffTab -> holds leases on both base and target archives.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.diff_controller.compare_archives(a, b)
        diff_tab = window.current_diff_tab
        assert diff_tab is not None
        assert window.export_patch_action.isEnabled() is True
        assert window.write_guard.is_archive_open(a) is True
        assert window.write_guard.is_archive_open(b) is True

        # Triggering export_patch_action delegates to DiffController.
        export_called: list[DiffSummary] = []

        def fake_export(s: DiffSummary) -> None:
            export_called.append(s)

        monkeypatch.setattr(
            window.diff_controller,
            "prompt_and_export_patch",
            fake_export,
        )
        window.export_patch_action.trigger()
        assert export_called == [summary]

        # Extracting one side of a diff entry prompts and runs ExtractEntryJob.
        extract_dest = tmp_path / "weapon_extracted.ini"
        monkeypatch.setattr(
            window.controller,
            "prompt_extract_file",
            lambda _name: None,
        )
        window._on_diff_extract_version_requested(
            diff_tab.base_session,
            "data\\ini\\weapon.ini",
        )
        monkeypatch.setattr(
            window.controller,
            "prompt_extract_file",
            lambda _name: extract_dest,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window._on_diff_extract_version_requested(
                diff_tab.target_session,
                "data\\ini\\weapon.ini",
            )

        # Defensive branches: invalid payloads, write-blocked opens, closing window.
        window._on_overlay_opened("invalid")
        window._on_overlay_reloaded("not-a-tab", "invalid")
        window._on_diff_opened("invalid")

        block_path = tmp_path / "blocked_multi.big"
        w_lease = window.write_guard.acquire_write(block_path, kind="file")
        ov_blocked = _FakeWindowOverlaySession((block_path,))
        window._on_overlay_opened(
            OpenOverlayResult(ov_blocked, [], build_archive_tree([])),
        )
        assert ov_blocked.closed is True

        ov_reload_blocked = _FakeWindowOverlaySession((block_path,))
        window._on_overlay_reloaded(
            overlay_tab,
            OpenOverlayResult(ov_reload_blocked, [], build_archive_tree([])),
        )
        assert ov_reload_blocked.closed is True

        diff_b = _FakeWindowSession(block_path)
        diff_t = _FakeWindowSession(b)
        blocked_summary = DiffSummary(block_path, b, "", (), 0, 0, 0, 0)
        window._on_diff_opened(CompareArchivesResult(blocked_summary, diff_b, diff_t))
        assert diff_b.closed is True
        assert diff_t.closed is True
        window.write_guard.release_write(w_lease)

        # Close all mixed tabs -> releases every multi-archive lease.
        window.close_all_tabs()
        assert window.write_guard.open_archive_count == 0

        # Late signals arriving while window is closing close sessions immediately.
        window._is_closing = True
        late_ov = _FakeWindowOverlaySession((a,))
        window._on_overlay_opened(
            OpenOverlayResult(late_ov, [], build_archive_tree([])),
        )
        assert late_ov.closed is True

        late_ov2 = _FakeWindowOverlaySession((a,))
        window._on_overlay_reloaded(
            overlay_tab,
            OpenOverlayResult(late_ov2, [], build_archive_tree([])),
        )
        assert late_ov2.closed is True

        late_db = _FakeWindowSession(a)
        late_dt = _FakeWindowSession(b)
        window._on_diff_opened(CompareArchivesResult(summary, late_db, late_dt))
        assert late_db.closed is True
        assert late_dt.closed is True
        window._is_closing = False
        window.close()
    finally:
        manager.shutdown()


def test_main_window_recent_overlays_menu_and_folder_drag_drop(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    overlay_dir = tmp_path / "mod_folder"
    overlay_dir.mkdir()
    big_in_dir = overlay_dir / "01_base.big"
    big_in_dir.write_bytes(b"BIG4")
    empty_dir = tmp_path / "empty_folder"
    empty_dir.mkdir()

    # Verify helper checks unreadable directory safely via OSError guard.
    assert _directory_has_big_files(overlay_dir) is True
    assert _directory_has_big_files(empty_dir) is False
    assert _directory_has_big_files(tmp_path / "missing") is False

    def fail_iterdir(_self: Path) -> object:
        raise OSError("access denied")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "iterdir", fail_iterdir)
        assert _directory_has_big_files(overlay_dir) is False

    def fake_overlay_factory(source: OverlaySource) -> _FakeWindowOverlaySession:
        return _FakeWindowOverlaySession((big_in_dir,))

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        overlay_factory=fake_overlay_factory,
    )
    qtbot.addWidget(window)

    try:
        # Empty recent overlays menu starts with disabled placeholder action.
        initial_actions = window.recent_overlays_menu.actions()
        assert len(initial_actions) == 1
        assert initial_actions[0].isEnabled() is False

        # Empty directory drop is ignored; folder with .big files is accepted.
        empty_mime = QMimeData()
        empty_mime.setUrls([QUrl.fromLocalFile(str(empty_dir))])
        assert _extract_drop_targets(empty_mime) == ([], [], [], [])
        empty_drag = QDragEnterEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            empty_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dragEnterEvent(empty_drag)
        assert empty_drag.isAccepted() is False

        dir_mime = QMimeData()
        dir_mime.setUrls([QUrl.fromLocalFile(str(overlay_dir))])
        assert _extract_drop_targets(dir_mime) == ([], [overlay_dir], [], [])
        dir_drag = QDragEnterEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            dir_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dragEnterEvent(dir_drag)
        assert dir_drag.isAccepted() is True

        dir_drop = QDropEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            dir_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.dropEvent(dir_drop)
        assert dir_drop.isAccepted() is True
        assert window.current_overlay_tab is not None
        assert window.settings.recent_overlays == [str(overlay_dir)]

        # Triggering the recent overlay entry opens a tab; Clear empties the menu.
        recent_actions = [
            a for a in window.recent_overlays_menu.actions() if not a.isSeparator()
        ]
        assert recent_actions[0].text() == str(overlay_dir)
        assert recent_actions[-1].text() == "Clear Recent Overlays"
        window.close_all_tabs()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            recent_actions[0].trigger()
        assert window.current_overlay_tab is not None

        clear_action = [
            a for a in window.recent_overlays_menu.actions() if not a.isSeparator()
        ][-1]
        clear_action.trigger()
        assert window.settings.recent_overlays == []
        assert window.recent_overlays_menu.actions()[0].isEnabled() is False
        window.close()
    finally:
        manager.shutdown()
