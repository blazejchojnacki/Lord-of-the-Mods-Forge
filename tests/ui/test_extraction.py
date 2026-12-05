"""
@file tests/ui/test_extraction.py
@brief pytest-qt tests for MainWindow file, folder, and full-archive extraction.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import ClassVar

import pytest
from PySide6.QtCore import QItemSelectionModel, QModelIndex
from pytestqt.qtbot import QtBot

import lotm_forge.ui.controllers.archive_controller as controller_module
from lotm_forge.core.errors import ArchiveIOError, ArchiveSecurityError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
)
from lotm_forge.core.settings import SettingsStore
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.ui.dialogs.overwrite_conflict_dialog import OverwriteConflictDialog
from lotm_forge.ui.main_window import MainWindow
from lotm_forge.ui.models.archive_tree_model import ArchiveColumn
from lotm_forge.ui.views.archive_tab import ArchiveTab
from lotm_forge.workers.job_manager import JobManager


class _FakeExtractSession:
    """Controllable archive session recording extract and extract_entry calls."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._closed = False
        self.extract_calls: list[tuple[Path, str]] = []
        self.extract_entry_calls: list[tuple[str, Path]] = []
        self.extract_error: Exception | None = None
        self.extract_entry_error: Exception | None = None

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
            ArchiveEntryInfo("data\\ini\\weapon.ini", 256, 64),
            ArchiveEntryInfo("data\\ini\\armor.ini", 128, 320),
            ArchiveEntryInfo("readme.txt", 32, 448),
        ]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"Weapon Sword", total_size=12, truncated=False)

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
        self.extract_calls.append((Path(output_dir), filter_pattern))
        if self.extract_error is not None:
            raise self.extract_error
        if progress_callback is not None:
            progress_callback(
                ProgressInfo("data\\ini\\weapon.ini", 256, 256, 256, 256),
            )

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        self.extract_entry_calls.append((entry_name, Path(destination_file)))
        if self.extract_entry_error is not None:
            raise self.extract_entry_error
        if progress_callback is not None:
            progress_callback(ProgressInfo(entry_name, 256, 256, 256, 256))
        return 256


class _StubErrorDialog:
    """Non-blocking QMessageBox stand-in recording critical error popups."""

    class Icon:
        Critical = 3

    shown: ClassVar[list[tuple[str, str, str]]] = []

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
        _StubErrorDialog.shown.append((self._title, self._text, self._detail))
        return 0


def _find_proxy_index(tab: ArchiveTab, target_name: str) -> QModelIndex:
    """Locate the first proxy index whose Name column equals `target_name`."""
    stack: list[QModelIndex] = [QModelIndex()]
    while stack:
        parent = stack.pop()
        for row in range(tab.proxy_model.rowCount(parent)):
            idx = tab.proxy_model.index(row, ArchiveColumn.NAME, parent)
            if idx.data() == target_name:
                return idx
            if tab.proxy_model.hasChildren(idx):
                stack.append(idx)
    raise AssertionError(f"Proxy index not found for '{target_name}'")


def _select_node(tab: ArchiveTab, target_name: str) -> TreeNode:
    """Select `target_name` in `tab.tree_view` and return its TreeNode."""
    idx = _find_proxy_index(tab, target_name)
    flags = (
        QItemSelectionModel.SelectionFlag.ClearAndSelect
        | QItemSelectionModel.SelectionFlag.Rows
    )
    tab.tree_view.selectionModel().setCurrentIndex(idx, flags)
    assert tab.selected_node is not None
    return tab.selected_node


def test_extraction_actions_state_and_file_folder_all_flows(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    created: list[_FakeExtractSession] = []

    def make_session(path: Path) -> _FakeExtractSession:
        sess = _FakeExtractSession(path)
        created.append(sess)
        return sess

    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=make_session,
    )
    qtbot.addWidget(window)

    try:
        assert window.archive_menu.title() == "&Archive"
        assert window.extract_all_action.isEnabled() is False
        assert window.extract_selected_action.isEnabled() is False

        # Triggering extraction slots with no open tab is a safe no-op.
        window._on_extract_all_action()
        window._on_extract_selected_action()
        window._on_tab_extract_requested(None)

        archive_path = tmp_path / "bfme.big"
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.open_archive(archive_path)

        tab = window.current_tab
        assert tab is not None
        session = created[0]
        assert window.extract_all_action.isEnabled() is True
        assert window.extract_selected_action.isEnabled() is False
        window._on_extract_selected_action()

        # Extract single file via toolbar/menu action (last_extract_dir empty first).
        file_dest = tmp_path / "single_out" / "weapon.ini"
        file_dest.parent.mkdir()
        save_prompts: list[str] = []

        def fake_save_name(
            _parent: object,
            _title: str,
            initial: str,
            _filter: str,
        ) -> tuple[str, str]:
            save_prompts.append(initial)
            return str(file_dest), "All Files (*.*)"

        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getSaveFileName",
            staticmethod(fake_save_name),
        )

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_node(tab, "weapon.ini")
        assert window.extract_selected_action.isEnabled() is True

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.extract_selected_action.trigger()

        assert save_prompts == ["weapon.ini"]
        assert session.extract_entry_calls == [("data\\ini\\weapon.ini", file_dest)]
        assert window.settings.last_extract_dir == str(file_dest.parent)
        assert "Extracted 'data\\ini\\weapon.ini' (256 B)" in window.log_text

        # Second single-file prompt uses persisted last_extract_dir.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.extract_selected_action.trigger()
        assert save_prompts[-1] == str(file_dest.parent / "weapon.ini")

        # Extract virtual folder via ArchiveTab context signal.
        folder_dest = tmp_path / "folder_out"
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getExistingDirectory",
            staticmethod(lambda *_args, **_kwargs: str(folder_dest)),
        )
        data_node = _select_node(tab, "data")
        tab.extract_requested.emit(data_node)
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not window.write_guard.has_active_writes()
                and len(session.extract_calls) == 1
            ),
            timeout=5_000,
        )

        assert session.extract_calls[-1] == (folder_dest, "data\\*")
        assert "Extracted 'data\\*'" in window.log_text

        # Extract All via ArchiveTab signal / action.
        all_dest = tmp_path / "all_out"
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getExistingDirectory",
            staticmethod(lambda *_args, **_kwargs: str(all_dest)),
        )
        window.extract_all_action.trigger()
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not window.write_guard.has_active_writes()
                and len(session.extract_calls) == 2
            ),
            timeout=5_000,
        )

        assert session.extract_calls[-1] == (all_dest, "")
        assert "Extracted 'bfme.big'" in window.log_text
        assert window.settings.last_extract_dir == str(all_dest)
        window.close()
    finally:
        manager.shutdown()


def test_extraction_dialog_cancellations_and_orphan_node(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=_FakeExtractSession,
    )
    qtbot.addWidget(window)

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.open_archive(tmp_path / "cancel_dialogs.big")

        tab = window.current_tab
        assert tab is not None

        # User cancels folder picker and file picker.
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getExistingDirectory",
            staticmethod(lambda *_args, **_kwargs: ""),
        )
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getSaveFileName",
            staticmethod(lambda *_args, **_kwargs: ("", "")),
        )

        window._on_extract_all_action()

        folder_node = _select_node(tab, "data")
        assert window.extract_node(tab, folder_node) is None

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            file_node = _select_node(tab, "readme.txt")
        assert window.extract_node(tab, file_node) is None

        # File leaf missing an ArchiveEntryInfo returns None safely.
        orphan_node = TreeNode(name="ghost.ini", virtual_path="ghost.ini", is_dir=False)
        assert window.extract_node(tab, orphan_node) is None

        # Non-TreeNode payload to _on_tab_extract_requested is ignored.
        window._on_tab_extract_requested("not-a-node")
        window.close()
    finally:
        manager.shutdown()


def test_extraction_error_handling_and_closed_session_rejection(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubErrorDialog.shown.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubErrorDialog)

    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    created: list[_FakeExtractSession] = []

    def make_session(path: Path) -> _FakeExtractSession:
        sess = _FakeExtractSession(path)
        created.append(sess)
        return sess

    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        session_factory=make_session,
    )
    qtbot.addWidget(window)

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.open_archive(tmp_path / "errors.big")

        tab = window.current_tab
        assert tab is not None
        session = created[0]

        # Worker raises ArchiveSecurityError during directory extraction.
        session.extract_error = ArchiveSecurityError(
            "Security check blocked extract.",
            "zip-slip detected",
        )
        window.extract_all(tab, tmp_path / "blocked")
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not window.write_guard.has_active_writes()
                and len(_StubErrorDialog.shown) == 1
            ),
            timeout=5_000,
        )

        assert len(_StubErrorDialog.shown) == 1
        title, text, detail = _StubErrorDialog.shown[0]
        assert title == "Extraction Failed"
        assert "Security check blocked extract." in text
        assert detail == "zip-slip detected"

        # Worker raises ArchiveIOError during single-entry extraction.
        session.extract_entry_error = ArchiveIOError("Write failed", "disk full")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            window.extract_entry(tab, "readme.txt", tmp_path / "readme.txt")

        assert len(_StubErrorDialog.shown) == 2
        assert _StubErrorDialog.shown[1][1] == "Write failed"

        # Submitting extraction against a closed session shows dialog and returns None.
        session.close()
        assert window.extract_all(tab, tmp_path / "after_close") is None
        assert window.extract_entry(tab, "readme.txt", tmp_path / "after.txt") is None
        assert len(_StubErrorDialog.shown) == 4
        window.close()
    finally:
        manager.shutdown()


def test_overwrite_conflict_dialog_rendering_details_and_directory_warning(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "dest"
    file_conflict = OverwriteEntryInfo(
        name="data\\ini\\weapon.ini",
        size=256,
        offset=64,
        target_path=out_dir / "data" / "ini" / "weapon.ini",
        existing_size=128,
        is_directory=False,
    )
    dir_conflict = OverwriteEntryInfo(
        name="readme.txt",
        size=32,
        offset=320,
        target_path=out_dir / "readme.txt",
        existing_size=0,
        is_directory=True,
    )

    single_dlg = OverwriteConflictDialog(out_dir, [file_conflict])
    qtbot.addWidget(single_dlg)
    assert "1 existing item" in single_dlg.summary_text
    assert single_dlg.has_directory_collisions is False
    assert single_dlg.overwrite_button.isEnabled() is True
    assert single_dlg.details_visible is False
    assert single_dlg.conflict_tree.topLevelItemCount() == 1
    single_dlg.toggle_details_button.click()
    assert single_dlg.details_visible is True
    assert single_dlg.toggle_details_button.text() == "Hide Conflicts"
    single_dlg.toggle_details_button.click()
    assert single_dlg.details_visible is False
    assert single_dlg.toggle_details_button.text() == "Show Conflicts (1)"
    single_dlg.overwrite_button.click()
    assert single_dlg.result() == 1

    multi_dlg = OverwriteConflictDialog(out_dir, [file_conflict, dir_conflict])
    qtbot.addWidget(multi_dlg)
    assert "2 existing items" in multi_dlg.summary_text
    assert multi_dlg.has_directory_collisions is True
    assert multi_dlg.overwrite_button.isEnabled() is False
    assert "Remove or rename" in multi_dlg.overwrite_button.toolTip()
    assert multi_dlg.conflict_tree.topLevelItem(1).text(2) == "[Directory]"

    two_dir_dlg = OverwriteConflictDialog(out_dir, [dir_conflict, dir_conflict])
    qtbot.addWidget(two_dir_dlg)
    assert two_dir_dlg.has_directory_collisions is True
    assert two_dir_dlg.overwrite_button.isEnabled() is False
    # Programmatic accept is also blocked while directory collisions exist.
    two_dir_dlg.accept()
    assert two_dir_dlg.result() == 0
