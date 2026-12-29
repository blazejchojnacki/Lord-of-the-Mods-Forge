"""
@file tests/ui/test_overlay_ui.py
@brief Headless pytest-qt tests for OverlayConfigDialog, OverlayTab, and
       OverlayController.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

import pytest
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QAbstractItemView, QDialog, QFileDialog
from pytestqt.qtbot import QtBot

import lotm_forge.ui.controllers.overlay_controller as overlay_controller_module
from lotm_forge.core.errors import ArchiveIOError, ArchiveNotFoundError, ForgeError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.tree_builder import build_archive_tree
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.overlay_dialog import (
    OverlayConfigDialog,
    OverlayRequest,
    validate_overlay_paths,
)
from lotm_forge.ui.views.overlay_tab import OverlayTab
from lotm_forge.workers.job_manager import JobManager
from lotm_forge.workers.overlay_jobs import OpenOverlayResult, OverlaySource


class _FakeOverlayTabSession:
    """Controllable OverlaySessionProtocol stand-in for UI tests."""

    def __init__(
        self,
        mounted: Sequence[Path],
        *,
        source_dir: Path | None = None,
        entries: list[ArchiveEntryInfo] | None = None,
    ) -> None:
        self._mounted = tuple(mounted)
        self._source_dir = source_dir
        self._source_path = (
            source_dir
            if source_dir is not None
            else (self._mounted[0].parent if self._mounted else Path("."))
        )
        self._closed = False
        self._entries = (
            entries
            if entries is not None
            else [
                ArchiveEntryInfo(
                    "data\\ini\\weapon.ini",
                    64,
                    32,
                    source_archive=self._mounted[-1] if self._mounted else None,
                    override_count=1 if len(self._mounted) > 1 else 0,
                ),
                ArchiveEntryInfo(
                    "data\\ini\\base_only.ini",
                    32,
                    96,
                    source_archive=self._mounted[0] if self._mounted else None,
                    override_count=0,
                ),
            ]
        )

    @property
    def source_path(self) -> Path:
        return self._source_path

    @property
    def source_dir(self) -> Path | None:
        return self._source_dir

    @property
    def source_label(self) -> str:
        return f"Overlay ({len(self._mounted)} archives)"

    @property
    def mounted_archives(self) -> tuple[Path, ...]:
        return self._mounted

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        return list(self._entries)

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"Weapon = 1", total_size=10, truncated=False)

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

    def resolve_override_chain(
        self,
        entry_name: str,
    ) -> tuple[ArchiveEntryInfo, ...]:
        return ()


class _StubErrorBox:
    """Non-blocking QMessageBox stand-in recording critical popups."""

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
        _StubErrorBox.shown.append((self._title, self._text, self._detail))
        return 0


def test_validate_overlay_paths_and_dialog_workflow(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    a = tmp_path / "01_base.big"
    b = tmp_path / "02_patch.big"
    c = tmp_path / "03_fix.big"
    for p in (a, b, c):
        p.write_bytes(b"BIG4")
    (tmp_path / "notes.txt").write_text("ignore", encoding="utf-8")

    assert validate_overlay_paths([]) == (
        "Add at least one .big archive to build an overlay."
    )
    assert validate_overlay_paths([tmp_path / "missing.big"]) is not None
    assert validate_overlay_paths([a, a]) is not None
    assert validate_overlay_paths([a, b]) is None

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("bad drive")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", fail_resolve)
        assert "Unable to resolve" in (validate_overlay_paths([a]) or "")

    dialog = OverlayConfigDialog(initial_dir=str(tmp_path))
    qtbot.addWidget(dialog)
    assert dialog.accept_button.isEnabled() is False
    assert dialog.overlay_request() is None
    assert dialog.move_selected_up() is False
    assert dialog.move_selected_down() is False
    assert dialog.remove_selected() is False

    # Rejects accept while invalid.
    dialog.accept()
    assert dialog.result() == 0

    # Add files via mocked QFileDialog, deduplicating repeats.
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        staticmethod(lambda *_a, **_kw: ([str(a), str(b), str(a)], "BIG")),
    )
    dialog._on_add_files()
    assert dialog.archive_paths() == (a, b)
    assert dialog.accept_button.isEnabled() is True
    assert dialog.validation_message == ""

    # Empty add_files is a safe no-op.
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        staticmethod(lambda *_a, **_kw: ([], "")),
    )
    dialog._on_add_files()
    assert dialog.archive_paths() == (a, b)

    # Add folder appends remaining .big files sorted alphabetically.
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *_a, **_kw: str(tmp_path)),
    )
    dialog._on_add_folder()
    assert dialog.archive_paths() == (a, b, c)

    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *_a, **_kw: ""),
    )
    dialog._on_add_folder()

    # Drag-and-drop internal reordering is enabled and renumbers rows via rowsMoved.
    assert (
        dialog.archive_list.dragDropMode()
        == QAbstractItemView.DragDropMode.InternalMove
    )
    assert dialog.archive_list.defaultDropAction() == Qt.DropAction.MoveAction
    item = dialog.archive_list.takeItem(2)
    dialog.archive_list.insertItem(0, item)
    dialog._on_rows_moved(QModelIndex(), 2, 2, QModelIndex(), 0)
    assert dialog.archive_paths() == (c, a, b)
    assert dialog.archive_list.item(0).text().startswith("1. 03_fix.big")
    # Restore (a, b, c) order before exercising Move Up/Down buttons.
    item_back = dialog.archive_list.takeItem(0)
    dialog.archive_list.insertItem(2, item_back)
    dialog._on_rows_moved(QModelIndex(), 0, 0, QModelIndex(), 2)

    # Reorder up/down and remove.
    dialog.archive_list.setCurrentRow(2)
    assert dialog.move_up_button.isEnabled() is True
    assert dialog.move_down_button.isEnabled() is False
    dialog.move_up_button.click()
    assert dialog.archive_paths() == (a, c, b)

    dialog.move_down_button.click()
    assert dialog.archive_paths() == (a, b, c)

    dialog.remove_button.click()
    assert dialog.archive_paths() == (a, b)

    req = dialog.overlay_request()
    assert req == OverlayRequest(archive_paths=(a, b))
    dialog.accept()
    assert dialog.result() == int(QDialog.DialogCode.Accepted)

    # Clear empties the list and disables accept.
    dialog.clear_button.click()
    assert dialog.archive_paths() == ()
    assert dialog.accept_button.isEnabled() is False

    # Fallback key deduplication when resolve fails during add_archives.
    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", fail_resolve)
        assert dialog.add_archives([a, a]) == 1
        assert dialog.add_archives([b]) == 1


def test_overlay_tab_filters_context_menu_and_reload(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    a = tmp_path / "01_base.big"
    b = tmp_path / "02_patch.big"
    session = _FakeOverlayTabSession([a, b], source_dir=tmp_path)
    tree_root = build_archive_tree(session.get_entries())
    manager = JobManager(max_threads=1)

    tab = OverlayTab(session, tree_root, manager)
    qtbot.addWidget(tab)

    try:
        assert tab.overlay_session is session
        assert tab.tree_model.columnCount() == 6
        assert "2 archives mounted" in tab.overlay_summary_text
        assert "Directory:" in tab.tab_tooltip
        assert "1. 01_base.big" in tab.tab_tooltip
        assert "2. 02_patch.big" in tab.tab_tooltip

        # Overridden-only filter narrows visible files to weapon.ini.
        tab.overridden_only_checkbox.setChecked(True)
        assert tab.proxy_model.overridden_only is True
        tab.overridden_only_checkbox.setChecked(False)

        # Source archive combo filters by winning archive name.
        assert tab.source_filter_combo.count() == 3
        tab.source_filter_combo.setCurrentIndex(1)
        assert tab.proxy_model.source_archive_filter == "01_base.big"
        tab.source_filter_combo.setCurrentIndex(0)
        assert tab.proxy_model.source_archive_filter == ""

        # select_virtual_path clears search, overridden-only, and source filters.
        tab.set_search_query("nonexistent_filter_token")
        tab.overridden_only_checkbox.setChecked(True)
        tab.source_filter_combo.setCurrentIndex(1)
        assert tab.select_virtual_path("data\\ini\\weapon.ini") is True
        assert tab.overridden_only_checkbox.isChecked() is False
        assert tab.source_filter_combo.currentIndex() == 0
        assert tab.selected_node is not None
        assert tab.selected_node.name == "weapon.ini"
        tab._clear_filters()

        # Load Order button emits signal.
        load_order_clicks: list[bool] = []
        tab.load_order_requested.connect(lambda: load_order_clicks.append(True))
        tab.load_order_button.click()
        assert load_order_clicks == [True]

        # Context menu exposes Open Source Archive and Copy Source Archive Path.
        weapon_node = next(
            child
            for child in tree_root.children[0].children[0].children
            if child.name == "weapon.ini"
        )
        menu = tab.build_context_menu(weapon_node)
        opened_sources: list[object] = []
        tab.open_source_archive_requested.connect(opened_sources.append)

        actions_by_text = {action.text(): action for action in menu.actions()}
        assert "Open Source Archive (02_patch.big)" in actions_by_text
        assert "Copy Source Archive Path" in actions_by_text
        actions_by_text["Open Source Archive (02_patch.big)"].trigger()
        assert opened_sources == [b]
        actions_by_text["Copy Source Archive Path"].trigger()
        assert QGuiApplication.clipboard().text() == str(b)

        # Replace session with 1-archive and 0-archive sessions updates bar & tooltip.
        single_session = _FakeOverlayTabSession([a], entries=[])
        tab.replace_overlay_session(single_session, build_archive_tree([]))
        assert "1 archive mounted: 01_base.big" in tab.overlay_summary_text

        empty_session = _FakeOverlayTabSession([], source_dir=tmp_path, entries=[])
        tab.replace_overlay_session(empty_session, build_archive_tree([]))
        assert "Empty overlay" in tab.overlay_summary_text
        assert "No .big archives mounted." in tab.tab_tooltip
        assert tab.proxy_model.rowCount(QModelIndex()) == 0
    finally:
        tab.cancel_pending_work()
        manager.shutdown()


def test_overlay_controller_open_reload_errors_and_closing(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubErrorBox.shown.clear()
    monkeypatch.setattr(overlay_controller_module, "QMessageBox", _StubErrorBox)

    a = tmp_path / "01_base.big"
    b = tmp_path / "02_patch.big"
    a.write_bytes(b"BIG4")
    b.write_bytes(b"BIG4")

    manager = JobManager(max_threads=1)
    settings = AppSettings()
    guard = WritePathGuard()
    created_sessions: list[_FakeOverlayTabSession] = []

    def make_overlay(source: OverlaySource) -> _FakeOverlayTabSession:
        if isinstance(source, Path):
            sess = _FakeOverlayTabSession([a, b], source_dir=source)
        else:
            sess = _FakeOverlayTabSession(source)
        created_sessions.append(sess)
        return sess

    controller = overlay_controller_module.OverlayController(
        manager,
        settings,
        write_guard=guard,
        overlay_factory=make_overlay,
    )
    opened: list[OpenOverlayResult] = []
    reloaded: list[tuple[object, OpenOverlayResult]] = []
    logs: list[tuple[str, str]] = []
    controller.overlay_opened.connect(opened.append)
    controller.overlay_reloaded.connect(lambda t, r: reloaded.append((t, r)))
    controller.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))

    try:
        assert controller.write_guard is guard
        assert controller.is_closing is False

        # Empty archive list fails cleanly.
        assert controller.open_overlay_archives([]) is None
        assert _StubErrorBox.shown[-1][0] == "Open Overlay Failed"

        # Active file write blocks opening overlay list cleanly.
        write_lease = guard.acquire_write(b, kind="file", description="pack")
        assert controller.open_overlay_archives([a, b]) is None
        assert guard.open_archive_count == 0
        # Directory-based overlay open also acquires upfront WritePathGuard leases.
        assert controller.open_overlay_directory(tmp_path) is None
        assert guard.open_archive_count == 0
        # Empty directory and iterdir OSError proceed cleanly with empty leases.
        empty_ov_dir = tmp_path / "empty_ov"
        empty_ov_dir.mkdir()
        assert controller.open_overlay_directory(empty_ov_dir) is not None
        qtbot.waitUntil(lambda: len(opened) >= 1, timeout=5_000)
        with monkeypatch.context() as mp:
            mp.setattr(
                Path,
                "iterdir",
                lambda _self: (_ for _ in ()).throw(OSError("denied")),
            )
            assert controller.open_overlay_directory(tmp_path) is not None
            qtbot.waitUntil(lambda: len(opened) >= 2, timeout=5_000)
        opened.clear()
        guard.release_write(write_lease)

        # Open overlay directory via prompt helper.
        monkeypatch.setattr(
            QFileDialog,
            "getExistingDirectory",
            staticmethod(lambda *_a, **_kw: ""),
        )
        assert controller.prompt_and_open_overlay_directory() is None

        monkeypatch.setattr(
            QFileDialog,
            "getExistingDirectory",
            staticmethod(lambda *_a, **_kw: str(tmp_path)),
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.prompt_and_open_overlay_directory() is not None
        assert len(opened) == 1
        assert settings.last_overlay_dir == str(tmp_path)

        # Custom overlay prompt + reload target flow.
        class _StubOverlayDialog:
            code: ClassVar[int] = int(QDialog.DialogCode.Rejected)
            req: ClassVar[OverlayRequest | None] = None

            def __init__(self, *_a: object, **_kw: object) -> None:
                return None

            def exec(self) -> int:
                return _StubOverlayDialog.code

            def overlay_request(self) -> OverlayRequest | None:
                return _StubOverlayDialog.req

        monkeypatch.setattr(
            overlay_controller_module,
            "OverlayConfigDialog",
            _StubOverlayDialog,
        )
        assert controller.prompt_and_open_custom_overlay() is None

        _StubOverlayDialog.code = int(QDialog.DialogCode.Accepted)
        _StubOverlayDialog.req = OverlayRequest(archive_paths=(b, a))
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.prompt_and_open_custom_overlay() is not None
        assert len(opened) == 2
        assert guard.open_archive_count == 0

        tab = OverlayTab(opened[0].session, opened[0].tree_root, manager)
        qtbot.addWidget(tab)
        _StubOverlayDialog.code = int(QDialog.DialogCode.Rejected)
        assert controller.prompt_and_edit_load_order(tab) is None

        _StubOverlayDialog.code = int(QDialog.DialogCode.Accepted)
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.prompt_and_edit_load_order(tab) is not None
        assert len(reloaded) == 1
        assert reloaded[0][0] is tab

        # Submit failure releases opening leases cleanly.
        def fail_submit(_job: object) -> object:
            raise ArchiveIOError("pool unavailable")

        with monkeypatch.context() as mp:
            mp.setattr(manager, "submit", fail_submit)
            assert controller.open_overlay_archives([a, b]) is None
            assert guard.open_archive_count == 0

        # Worker failure and cancellation slots.
        settings.add_recent_overlay(tmp_path)
        recent_changes: list[bool] = []
        controller.recent_overlays_changed.connect(lambda: recent_changes.append(True))
        controller._directory_jobs["missing_dir"] = tmp_path
        controller._on_open_failed(
            "missing_dir",
            ArchiveNotFoundError("Overlay directory missing", "ENOENT"),
        )
        assert str(tmp_path) not in settings.recent_overlays
        assert recent_changes == [True]

        controller._on_open_succeeded("bad", "not-a-result")
        controller._on_open_failed("j1", ForgeError("Broken overlay", "detail"))
        controller._on_open_failed("j2", RuntimeError("raw boom"))
        controller._job_labels["j3"] = "overlay"
        controller._on_open_cancelled("j3", "user cancelled")
        assert any("Cancelled opening overlay" in msg for msg, _ in logs)

        # Closing state closes late results cleanly and suppresses error dialogs.
        controller.mark_closing()
        assert controller.is_closing is True
        late_session = _FakeOverlayTabSession([a])
        late_result = OpenOverlayResult(
            session=late_session,
            entries=[],
            tree_root=build_archive_tree([]),
        )
        prior_errors = len(_StubErrorBox.shown)
        controller._on_open_succeeded("late", late_result)
        assert late_session.closed is True
        controller._on_open_failed("late", ForgeError("ignored"))
        assert len(_StubErrorBox.shown) == prior_errors
        tab.cancel_pending_work()
    finally:
        manager.shutdown()
        assert Qt.ItemDataRole.UserRole is not None
