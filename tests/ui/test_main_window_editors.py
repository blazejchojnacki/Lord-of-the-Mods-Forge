"""
@file tests/ui/test_main_window_editors.py
@brief Headless pytest-qt tests for MainWindow editor workbench integration,
       QUndoGroup sync, drag-drop configs, staging bar, and close deferral.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import SettingsStore
from lotm_forge.core.tree_builder import build_archive_tree
from lotm_forge.ui.dialogs.format_options_dialog import FormatOptionsResult
from lotm_forge.ui.main_window import MainWindow, _extract_drop_targets
from lotm_forge.ui.views.archive_tab import ArchiveTab
from lotm_forge.ui.views.ini_editor_tab import IniEditorTab
from lotm_forge.ui.views.overlay_tab import OverlayTab
from lotm_forge.ui.views.str_editor_tab import StrEditorTab
from lotm_forge.workers.archive_jobs import OpenArchiveResult
from lotm_forge.workers.job_manager import BaseJob, JobCategory, JobManager
from lotm_forge.workers.overlay_jobs import OpenOverlayResult


class _FakeWorkspaceSession:
    """Minimal ExtractableArchiveSession for MainWindow workbench tests."""

    def __init__(self, path: Path, payloads: dict[str, bytes]) -> None:
        self._path = path
        self._payloads = payloads
        self._closed = False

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
        self._closed = True

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        return [
            ArchiveEntryInfo(name, len(data), 0)
            for name, data in self._payloads.items()
        ]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        data = self._payloads[entry_name]
        return PreviewPayload(
            data=data[:max_bytes],
            total_size=len(data),
            truncated=len(data) > max_bytes,
        )

    def find_overwrites(
        self,
        output_dir: object,
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        return []

    def extract(
        self,
        output_dir: object,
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
        destination_file: object,
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        return 0


class _FakeOverlaySession(_FakeWorkspaceSession):
    """Minimal overlay session exposing mounted_archives for OverlayTab."""

    def __init__(self, archives: tuple[Path, ...], payloads: dict[str, bytes]) -> None:
        super().__init__(archives[0].parent, payloads)
        self._mounted = archives

    @property
    def source_dir(self) -> Path | None:
        return self._mounted[0].parent

    @property
    def mounted_archives(self) -> tuple[Path, ...]:
        return self._mounted

    @property
    def archive_count(self) -> int:
        return len(self._mounted)

    @property
    def source_label(self) -> str:
        return f"Overlay ({len(self._mounted)} archives)"

    def resolve_override_chain(
        self,
        entry_name: str,
    ) -> tuple[ArchiveEntryInfo, ...]:
        data = self._payloads.get(entry_name)
        if data is None:
            return ()
        return (ArchiveEntryInfo(entry_name, len(data), 0, self._mounted[0]),)


class _BlockingUserJob(BaseJob):
    """USER job held open by an Event for closeEvent ordering tests."""

    def __init__(self, release: threading.Event, started: threading.Event) -> None:
        super().__init__("Blocking User Job", category=JobCategory.USER)
        self._release = release
        self._started = started

    def execute(self) -> object:
        self._started.set()
        while not self._release.wait(timeout=0.05):
            if self.cancel_token.is_cancelled:
                return None
        return "done"


def test_main_window_shortcuts_recent_configs_drop_undo_group_and_theme(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_file = tmp_path / "hero.ini"
    ini_file.write_bytes(b"Object Hero\n    MaxHealth = 100\nEnd\n")
    str_file = tmp_path / "lotr.str"
    str_file.write_bytes(b'OBJECT:Hero\n"Hero"\nEND\n')

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)

    try:
        # Verify required shortcuts exist on MainWindow actions.
        assert window.open_config_action.shortcut() == QKeySequence("Ctrl+Alt+O")
        assert window.save_action.shortcut() == QKeySequence.StandardKey.Save
        assert window.save_copy_as_action.shortcut() == QKeySequence("Ctrl+Shift+S")
        assert window.undo_action.shortcut() == QKeySequence.StandardKey.Undo
        assert QKeySequence("Ctrl+Y") in window.redo_action.shortcuts()
        assert QKeySequence("Ctrl+Shift+Z") in window.redo_action.shortcuts()
        assert window.revert_action.shortcut() == QKeySequence("Ctrl+Shift+R")
        assert window.format_document_action.shortcut() == QKeySequence("Ctrl+Shift+F")

        # Empty recent config menu shows disabled placeholder.
        init_recent = window.recent_configs_menu.actions()
        assert len(init_recent) == 1
        assert init_recent[0].isEnabled() is False

        # Drag-and-drop accepts .ini and .str files and opens editor tabs.
        mime = QMimeData()
        mime.setUrls(
            [QUrl.fromLocalFile(str(ini_file)), QUrl.fromLocalFile(str(str_file))]
        )
        assert _extract_drop_targets(mime) == ([], [], [], [ini_file, str_file])
        drag = QDragEnterEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dragEnterEvent(drag)
        assert drag.isAccepted() is True

        drop = QDropEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dropEvent(drop)
        assert drop.isAccepted() is True
        qtbot.waitUntil(lambda: window.tab_widget.count() == 2, timeout=5_000)

        ini_tab = window.tab_widget.widget(0)
        str_tab = window.tab_widget.widget(1)
        assert isinstance(ini_tab, IniEditorTab)
        assert isinstance(str_tab, StrEditorTab)

        # Recent config menu populated and Clear empties it.
        recent_texts = [
            a.text()
            for a in window.recent_configs_menu.actions()
            if not a.isSeparator()
        ]
        assert str(ini_file) in recent_texts
        assert str(str_file) in recent_texts
        window._on_clear_recent_configs()
        assert window.settings.recent_config_files == []

        # QUndoGroup syncs Undo/Redo with the currently focused editor tab.
        window.tab_widget.setCurrentWidget(ini_tab)
        assert window.undo_action.isEnabled() is False
        ini_tab.select_path((0, 0))
        ini_tab._stmt_value.setText("500")
        ini_tab._apply_statement_inspector()
        assert window.undo_action.isEnabled() is True
        assert window.tab_widget.tabText(0) == "*hero.ini"

        # Switching to clean STR tab disables Undo; switching back re-enables it.
        window.tab_widget.setCurrentWidget(str_tab)
        assert window.undo_action.isEnabled() is False
        window.tab_widget.setCurrentWidget(ini_tab)
        assert window.undo_action.isEnabled() is True

        window.undo_action.trigger()
        assert ini_tab.is_dirty is False
        assert window.redo_action.isEnabled() is True
        window.redo_action.trigger()
        assert ini_tab.is_dirty is True

        # Live theme switch propagates to open editor tabs.
        window._apply_theme("light")
        assert ini_tab._highlighter.theme == "light"

        # Format options dialog updates settings & open editor tabs.
        monkeypatch.setattr(
            window,
            "_prompt_format_options",
            lambda *, initial_tab=0: FormatOptionsResult(
                preset=FormatPreset.CANONICAL.value,
                ini_options=IniFormatOptionsSpec.canonical(indent="  "),
                str_options=StrFormatOptionsSpec.canonical(indent="  "),
            ),
        )
        window._on_format_options_requested(0)
        assert window.settings.ini_format_preset == FormatPreset.CANONICAL.value
        assert ini_tab.format_options.indent == "  "
        assert str_tab.format_options.indent == "  "

        # Revert action prompts and restores original bytes.
        monkeypatch.setattr(
            QMessageBox,
            "question",
            staticmethod(lambda *_args, **_kw: QMessageBox.StandardButton.Yes),
        )
        window._on_revert_action()
        assert ini_tab.is_dirty is False

        # Re-opening same file focuses existing tab; WelcomeView exposes config button.
        assert window.welcome_view.config_button.text() == "Open Config File..."
        window.tab_widget.setCurrentWidget(str_tab)
        window.open_config_file(ini_file)
        assert window.current_editor_tab is ini_tab

        # Format Document menu action submits FormatIniJob cleanly.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window._on_format_document_action()

        # Open Config dialog & Save Copy As actions delegate cleanly to controller.
        monkeypatch.setattr(
            window.editor_controller,
            "prompt_open_config_paths",
            lambda: [ini_file],
        )
        window._on_open_config_dialog()
        save_copy_calls: list[object] = []
        monkeypatch.setattr(
            window.editor_controller,
            "save_copy_as",
            lambda tab: save_copy_calls.append(tab) or False,
        )
        window._on_save_copy_as_action()
        assert save_copy_calls == [ini_tab]
    finally:
        window.close_all_tabs(force=True)
        window.close()
        manager.shutdown()


def test_main_window_async_disk_save_close_deferral_and_abort(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_file = tmp_path / "unit.ini"
    ini_file.write_bytes(b"Object Unit\n    MaxHealth = 50\nEnd\n")

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)

    try:
        with qtbot.waitSignal(window.editor_controller.editor_opened, timeout=5_000):
            window.open_config_file(ini_file)
        tab = window.current_editor_tab
        assert isinstance(tab, IniEditorTab)

        # Make tab dirty.
        tab.select_path((0, 0))
        tab._stmt_value.setText("999")
        tab._apply_statement_inspector()
        assert tab.is_dirty is True

        # Choosing Save on a blocked file lease aborts close (tab stays open).
        monkeypatch.setattr(
            window,
            "_prompt_unsaved_editor",
            lambda _t: QMessageBox.StandardButton.Save,
        )
        monkeypatch.setattr(
            window.editor_controller,
            "_show_error",
            lambda _title, _exc: None,
        )
        blocker = window.write_guard.acquire_write(
            ini_file,
            kind="file",
            description="blocker",
        )
        try:
            assert window.close_tab_at(0) is False
            assert window.tab_widget.count() == 1
        finally:
            window.write_guard.release_write(blocker)

        # Choosing Save with unblocked file defers close until SaveDocumentJob finishes.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            closed_sync = window.close_tab_at(0)
            assert closed_sync is False
        qtbot.waitUntil(lambda: window.tab_widget.count() == 0, timeout=5_000)
        assert b"999" in ini_file.read_bytes()

        # Now test MainWindow.closeEvent Step-1 save failure aborts deferred close,
        # and unblocked save finishes deferred close cleanly!
        with qtbot.waitSignal(window.editor_controller.editor_opened, timeout=5_000):
            window.open_config_file(ini_file)
        tab2 = window.current_editor_tab
        assert isinstance(tab2, IniEditorTab)
        tab2.select_path((0, 0))
        tab2._stmt_value.setText("1234")
        tab2._apply_statement_inspector()

        blocker2 = window.write_guard.acquire_write(
            ini_file,
            kind="file",
            description="blocker2",
        )
        try:
            ev_blocked = QCloseEvent()
            window.closeEvent(ev_blocked)
            assert ev_blocked.isAccepted() is False
            assert window._pending_window_close is False
            assert window._is_closing is False
        finally:
            window.write_guard.release_write(blocker2)

        ev = QCloseEvent()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.closeEvent(ev)
            assert ev.isAccepted() is False  # Deferred until save succeeds!
        qtbot.waitUntil(lambda: window._is_closing is True, timeout=5_000)
        assert b"1234" in ini_file.read_bytes()
    finally:
        manager.shutdown()


def test_main_window_staged_export_abort_parent_detach_and_close_order(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    big_path = tmp_path / "mod.big"
    big_path.write_bytes(b"BIGF")
    orig_ini = b"Object Knight\n    Speed = 40\nEnd\n"
    sess = _FakeWorkspaceSession(big_path, {r"data\ini\knight.ini": orig_ini})

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)

    release_job = threading.Event()
    started_job = threading.Event()

    try:
        entries = sess.get_entries()
        window._on_archive_opened(
            OpenArchiveResult(
                session=sess,
                entries=entries,
                tree_root=build_archive_tree(entries),
            ),
        )
        archive_tab = window.current_tab
        assert isinstance(archive_tab, ArchiveTab)

        # Open archive entry in editor and check Save action label says Stage.
        with qtbot.waitSignal(window.editor_controller.editor_opened, timeout=5_000):
            archive_tab.open_in_editor_requested.emit(entries[0])
        editor_tab = window.current_editor_tab
        assert isinstance(editor_tab, IniEditorTab)
        assert window.save_action.text() == "&Stage Changes"

        editor_tab.select_path((0, 0))
        editor_tab._stmt_value.setText("80")
        editor_tab._apply_statement_inspector()
        assert editor_tab.is_dirty is True

        # Stage via Ctrl+S action -> #stagedChangesBar becomes visible on ArchiveTab.
        window._on_save_action()
        assert editor_tab.is_dirty is False
        assert archive_tab.staged_bar_visible is True
        assert "Staged Changes (1)" in archive_tab.staged_summary_text

        # Choosing Export Patch... when closing ArchiveTab aborts close.
        export_opened: list[ArchiveTab] = []
        monkeypatch.setattr(
            window,
            "_prompt_unexported_staged_workspace",
            lambda _label, _count: QMessageBox.StandardButton.Save,
        )
        monkeypatch.setattr(
            window,
            "_export_staged_for_tab",
            lambda tab: export_opened.append(tab) or None,
        )
        assert window.close_tab_at(window.tab_widget.indexOf(archive_tab)) is False
        assert export_opened == [archive_tab]
        assert window.tab_widget.indexOf(archive_tab) >= 0

        # Choosing Export Patch... in MainWindow.closeEvent Step 2 also aborts
        # window close and opens the export dialog.
        export_opened.clear()
        ev_export = QCloseEvent()
        window.closeEvent(ev_export)
        assert ev_export.isAccepted() is False
        assert window._is_closing is False
        assert export_opened == [archive_tab]

        # Verify exact 4-step closeEvent ordering:
        # (1) Dirty editor -> Stage, (2) Staged -> Discard, (3) Active job -> No.
        editor_tab.select_path((0, 0))
        editor_tab._stmt_value.setText("95")
        editor_tab._apply_statement_inspector()

        manager.submit(_BlockingUserJob(release_job, started_job))
        assert started_job.wait(timeout=3.0)

        call_order: list[str] = []

        def fake_editor_prompt(_tab: object) -> QMessageBox.StandardButton:
            call_order.append("1_dirty_editor")
            return QMessageBox.StandardButton.Save  # Stage synchronously

        def fake_staged_prompt(
            _label: str,
            _count: int,
        ) -> QMessageBox.StandardButton:
            call_order.append("2_staged_workspace")
            return QMessageBox.StandardButton.Discard

        def fake_active_jobs_prompt(_count: int) -> bool:
            call_order.append("3_active_jobs")
            return False  # Cancel close at step 3

        monkeypatch.setattr(window, "_prompt_unsaved_editor", fake_editor_prompt)
        monkeypatch.setattr(
            window,
            "_prompt_unexported_staged_workspace",
            fake_staged_prompt,
        )
        monkeypatch.setattr(
            window,
            "_confirm_exit_with_active_jobs",
            fake_active_jobs_prompt,
        )

        ev = QCloseEvent()
        window.closeEvent(ev)
        assert ev.isAccepted() is False
        assert window._is_closing is False
        assert call_order == ["1_dirty_editor", "2_staged_workspace", "3_active_jobs"]

        # Release job, then close ArchiveTab with Discard -> detaches editor!
        release_job.set()
        qtbot.waitUntil(lambda: manager.active_job_count() == 0, timeout=5_000)

        # Cancel close_tab_at on staged ArchiveTab keeps both tabs open.
        monkeypatch.setattr(
            window,
            "_prompt_unexported_staged_workspace",
            lambda _label, _count: QMessageBox.StandardButton.Cancel,
        )
        assert window.close_tab_at(window.tab_widget.indexOf(archive_tab)) is False
        assert window.tab_widget.indexOf(archive_tab) >= 0

        # Discard staged via bar helper when Yes is chosen.
        monkeypatch.setattr(
            QMessageBox,
            "question",
            staticmethod(lambda *_args, **_kw: QMessageBox.StandardButton.Yes),
        )
        window._discard_staged_for_tab(archive_tab)
        assert archive_tab.staged_bar_visible is False

        assert window.close_tab_at(window.tab_widget.indexOf(archive_tab)) is True
        assert editor_tab.is_detached is True
        window.tab_widget.setCurrentWidget(editor_tab)
        assert window.save_action.text() == "&Save Copy As..."

        # close_all_tabs(force=False) stops cleanly when a dirty editor cancels.
        editor_tab.select_path((0, 0))
        editor_tab._stmt_value.setText("111")
        editor_tab._apply_statement_inspector()
        monkeypatch.setattr(
            window,
            "_prompt_unsaved_editor",
            lambda _tab: QMessageBox.StandardButton.Cancel,
        )
        assert window.close_all_tabs(force=False) is False
        assert window.tab_widget.count() == 1

        # Exercise prompt builders directly with non-blocking stubbed QMessageBox.exec.
        monkeypatch.setattr(
            QMessageBox,
            "exec",
            lambda _self: int(QMessageBox.StandardButton.Cancel),
        )
        assert (
            window._prompt_unsaved_editor(editor_tab)
            == QMessageBox.StandardButton.Cancel
        )
        assert (
            window._prompt_unexported_staged_workspace("mod.big", 2)
            == QMessageBox.StandardButton.Cancel
        )
        assert (
            window._prompt_overlay_reload_staged("Overlay", 1)
            == QMessageBox.StandardButton.Cancel
        )
    finally:
        release_job.set()
        window.close_all_tabs(force=True)
        window.close()
        manager.shutdown()


def test_main_window_overlay_reload_staged_prompt(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_big = tmp_path / "a.big"
    a_big.write_bytes(b"BIGF")
    ov_sess = _FakeOverlaySession((a_big,), {r"data\ini\hero.ini": b"Object H\nEnd\n"})

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)

    try:
        entries = ov_sess.get_entries()
        window._on_overlay_opened(
            OpenOverlayResult(
                session=ov_sess,
                entries=entries,
                tree_root=build_archive_tree(entries),
            ),
        )
        ov_tab = window.current_overlay_tab
        assert isinstance(ov_tab, OverlayTab)
        ws_id = window.workspace_id_for_tab(ov_tab)
        assert ws_id is not None
        window.editor_controller.get_or_create_store(ws_id).stage(
            r"data\ini\hero.ini",
            b"Object H2\nEnd\n",
            "utf-8",
        )

        reload_calls: list[OverlayTab] = []
        monkeypatch.setattr(
            window.overlay_controller,
            "prompt_and_edit_load_order",
            reload_calls.append,
        )

        # Cancel aborts overlay reload.
        monkeypatch.setattr(
            window,
            "_prompt_overlay_reload_staged",
            lambda _lbl, _cnt: QMessageBox.StandardButton.Cancel,
        )
        window._on_edit_load_order_action()
        assert reload_calls == []
        assert window.editor_controller.staged_count(ws_id) == 1

        # Keep retains staged changes and invokes reload dialog.
        monkeypatch.setattr(
            window,
            "_prompt_overlay_reload_staged",
            lambda _lbl, _cnt: QMessageBox.StandardButton.Yes,
        )
        window._on_edit_load_order_action()
        assert reload_calls == [ov_tab]
        assert window.editor_controller.staged_count(ws_id) == 1

        # Discard clears staged changes before invoking reload dialog.
        monkeypatch.setattr(
            window,
            "_prompt_overlay_reload_staged",
            lambda _lbl, _cnt: QMessageBox.StandardButton.Discard,
        )
        window._on_edit_load_order_action()
        assert len(reload_calls) == 2
        assert window.editor_controller.staged_count(ws_id) == 0
    finally:
        window.close_all_tabs(force=True)
        window.close()
        manager.shutdown()


def test_main_window_close_event_releases_editor_resources(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_keep = tmp_path / "keep.ini"
    ini_keep.write_bytes(b"Object KeepHero\n    MaxHealth = 100\nEnd\n")
    ini_single = tmp_path / "single.ini"
    ini_single.write_bytes(b"Object SingleHero\n    MaxHealth = 50\nEnd\n")
    str_keep = tmp_path / "keep.str"
    str_keep.write_bytes(b'OBJECT:KeepHero\n"Keep Hero"\nEND\n')

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)

    try:
        for path in (ini_keep, ini_single, str_keep):
            with qtbot.waitSignal(
                window.editor_controller.editor_opened, timeout=5_000
            ):
                window.open_config_file(path)
        assert window.tab_widget.count() == 3

        ini_keep_tab = window.tab_widget.widget(0)
        ini_single_tab = window.tab_widget.widget(1)
        str_keep_tab = window.tab_widget.widget(2)
        assert isinstance(ini_keep_tab, IniEditorTab)
        assert isinstance(ini_single_tab, IniEditorTab)
        assert isinstance(str_keep_tab, StrEditorTab)

        # Make non-dirty-free undo history or keep clean after push?
        # Keep tabs clean (after staging/clean or verify AST/model populated)
        # so closeEvent reaches Step 4 without blocking modal prompts.
        released_tabs: list[object] = []

        def wrap_release(tab: IniEditorTab | StrEditorTab) -> None:
            original_release = tab.release_resources

            def _spy() -> None:
                released_tabs.append(tab)
                original_release()

            monkeypatch.setattr(tab, "release_resources", _spy)

        wrap_release(ini_keep_tab)
        wrap_release(ini_single_tab)
        wrap_release(str_keep_tab)

        # Closing a single tab while the window stays open skips release_resources().
        assert window.close_tab_at(1) is True
        assert ini_single_tab not in released_tabs
        assert window.tab_widget.count() == 2

        # MainWindow.closeEvent marks _is_closing=True and releases both remaining tabs.
        ev = QCloseEvent()
        window.closeEvent(ev)
        assert ev.isAccepted() is True
        assert window._is_closing is True
        assert set(released_tabs) == {ini_keep_tab, str_keep_tab}
        assert ini_keep_tab.session.tree_root.children == []
        assert ini_keep_tab.model.rowCount() == 0
        assert str_keep_tab.session.entries == ()
        assert str_keep_tab.model.rowCount() == 0
        ini_stack = ini_keep_tab.undo_stack()
        str_stack = str_keep_tab.undo_stack()
        assert ini_stack is not None and ini_stack.count() == 0
        assert str_stack is not None and str_stack.count() == 0
    finally:
        window.close_all_tabs(force=True)
        window.close()
        manager.shutdown()
