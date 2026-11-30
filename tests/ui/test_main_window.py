"""
@file tests/ui/test_main_window.py
@brief pytest-qt tests for MainWindow shell, tabs, recent files, and drops.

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
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from pytestqt.qtbot import QtBot

import lotm_forge.ui.controllers.archive_controller as controller_module
import lotm_forge.ui.main_window as main_window_module
from lotm_forge import APP_NAME
from lotm_forge.core.errors import ArchiveNotFoundError, SettingsError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings, SettingsStore
from lotm_forge.core.tree_builder import build_archive_tree
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.main_window import MainWindow, _extract_big_urls
from lotm_forge.ui.views.previews import create_default_preview_registry
from lotm_forge.workers.archive_jobs import OpenArchiveResult
from lotm_forge.workers.job_manager import BaseJob, JobManager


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

    def extract(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
        create_directories: bool = True,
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
        session: _FakeWindowSession,
        started: threading.Event,
        release: threading.Event,
    ) -> None:
        super().__init__("blocking read", session=session)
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

    shown_errors: ClassVar[list[tuple[str, str, str]]] = []
    shown_abouts: ClassVar[list[tuple[str, str]]] = []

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


def test_main_window_defaults_and_layout_persistence(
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
    assert default_win.status_strip.is_busy is False
    assert default_win.write_guard is default_win.controller.write_guard
    assert default_win.controller is not None
    assert default_win.file_menu.title() == "&File"
    assert default_win.recent_files_menu.title() == "Open &Recent"
    assert default_win.main_toolbar.windowTitle() == "Main Toolbar"
    assert default_win.preview_registry is not None
    assert default_win.job_manager is not None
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
        window._closing_leases.append((extra_lease, still_open_session))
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

        # Missing tab lease on close_tab_at still closes tab cleanly.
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
        monkeypatch.setattr(
            window.controller,
            "prompt_and_pack_directory",
            lambda: pack_prompted.append(True) or None,
        )
        window.welcome_view.pack_button.click()
        assert pack_prompted == [True]

        # Open Archive file dialog wiring via WelcomeView Open button.
        monkeypatch.setattr(
            controller_module.QFileDialog,
            "getOpenFileNames",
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
