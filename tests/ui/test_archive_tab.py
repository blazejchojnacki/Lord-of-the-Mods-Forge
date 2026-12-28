"""
@file tests/ui/test_archive_tab.py
@brief pytest-qt tests for ArchiveTab selection, async previews, and menus.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel, QModelIndex, QPoint
from PySide6.QtGui import QGuiApplication
from pytestqt.qtbot import QtBot

import lotm_forge.ui.views.archive_tab as archive_tab_module
from lotm_forge.core.errors import ArchiveIOError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.tree_builder import TreeNode, build_archive_tree
from lotm_forge.ui.models.archive_tree_model import ArchiveColumn
from lotm_forge.ui.views.archive_tab import ArchiveTab
from lotm_forge.ui.views.previews import (
    HexPreviewWidget,
    IniPreviewWidget,
    create_default_preview_registry,
)
from lotm_forge.workers.archive_jobs import ReadPreviewResult
from lotm_forge.workers.job_manager import JobManager


class _FakeTabSession:
    """Controllable ExtractableArchiveSession stand-in for ArchiveTab tests."""

    def __init__(self, label: str = "sample.big") -> None:
        self._path = Path(label)
        self._closed = False
        self.payloads: dict[str, bytes] = {
            "data\\ini\\weapon.ini": b"Weapon Sword\n  Damage = 50\nEnd\n",
            "data\\ini\\armor.ini": b"Armor Plate\nEnd\n",
            "data\\art\\hero.w3d": b"\x00\x01W3D\xff",
            "solo\\only.txt": b"only one file",
        }
        self.on_read: Callable[[str, int], PreviewPayload] | None = None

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
            ArchiveEntryInfo(name, len(data), idx * 64)
            for idx, (name, data) in enumerate(self.payloads.items())
        ]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        if self.on_read is not None:
            return self.on_read(entry_name, max_bytes)
        data = self.payloads[entry_name]
        truncated = len(data) > max_bytes
        return PreviewPayload(
            data=data[:max_bytes],
            total_size=len(data),
            truncated=truncated,
        )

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


def _select_index(tab: ArchiveTab, index: QModelIndex) -> None:
    """Select `index` in `tab.tree_view` and emit currentChanged."""
    flags = (
        QItemSelectionModel.SelectionFlag.ClearAndSelect
        | QItemSelectionModel.SelectionFlag.Rows
    )
    tab.tree_view.selectionModel().setCurrentIndex(index, flags)


def test_archive_tab_initial_state_and_preview_switching(qtbot: QtBot) -> None:
    session = _FakeTabSession("bfme.big")
    tree_root = build_archive_tree(session.get_entries())
    manager = JobManager(max_threads=1)
    tab = ArchiveTab(session, tree_root, manager)
    qtbot.addWidget(tab)

    try:
        assert tab.session is session
        assert tab.tree_model.root_node is tree_root
        assert tab.selected_node is None
        assert "bfme.big" in tab.placeholder_text
        assert "4 files" in tab.placeholder_text

        # Select multi-file folder ("data").
        selected_nodes: list[TreeNode | None] = []
        tab.selection_changed.connect(selected_nodes.append)
        data_idx = _find_proxy_index(tab, "data")
        _select_index(tab, data_idx)
        assert tab.selected_node is not None
        assert tab.selected_node.name == "data"
        assert "3 files" in tab.placeholder_text

        # Select single-file folder ("solo") to verify singular grammar.
        solo_idx = _find_proxy_index(tab, "solo")
        _select_index(tab, solo_idx)
        assert "1 file —" in tab.placeholder_text

        # Select an INI file -> IniPreviewWidget loads asynchronously.
        weapon_idx = _find_proxy_index(tab, "weapon.ini")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_index(tab, weapon_idx)

        viewer = tab.active_preview_widget
        assert isinstance(viewer, IniPreviewWidget)
        assert "Damage = 50" in viewer.preview_text

        # Selecting a second .ini reuses the cached IniPreviewWidget instance.
        armor_idx = _find_proxy_index(tab, "armor.ini")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_index(tab, armor_idx)
        assert tab.active_preview_widget is viewer
        assert "Armor Plate" in viewer.preview_text

        # Selecting a binary .w3d switches to HexPreviewWidget.
        hero_idx = _find_proxy_index(tab, "hero.w3d")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_index(tab, hero_idx)
        hex_viewer = tab.active_preview_widget
        assert isinstance(hex_viewer, HexPreviewWidget)
        assert "|..W3D.|" in hex_viewer.preview_text

        # Clearing selection back to invalid index restores placeholder.
        tab._on_current_changed(QModelIndex(), QModelIndex())
        assert tab.selected_node is None
        assert "Select a file" in tab.placeholder_text
        assert selected_nodes[-1] is None
    finally:
        manager.shutdown()


def test_archive_tab_preview_errors_cancellation_and_stale_guards(
    qtbot: QtBot,
) -> None:
    session = _FakeTabSession("errors.big")
    tree_root = build_archive_tree(session.get_entries())
    registry = create_default_preview_registry(max_text_bytes=64, max_hex_bytes=32)
    manager = JobManager(max_threads=1)
    tab = ArchiveTab(session, tree_root, manager, preview_registry=registry)
    qtbot.addWidget(tab)

    try:
        # 1) Worker raises ForgeError -> clean preview failure banner.
        def fail_read(_name: str, _cap: int) -> PreviewPayload:
            raise ArchiveIOError("Read blocked", "locked")

        session.on_read = fail_read
        weapon_idx = _find_proxy_index(tab, "weapon.ini")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_index(tab, weapon_idx)
        assert "Preview failed: Read blocked" in tab.placeholder_text

        # 2) Cancel an in-flight preview cleanly.
        started = threading.Event()
        release = threading.Event()

        def slow_read(name: str, cap: int) -> PreviewPayload:
            started.set()
            release.wait(timeout=5.0)
            return PreviewPayload(b"late", 4, False)

        session.on_read = slow_read
        armor_idx = _find_proxy_index(tab, "armor.ini")
        _select_index(tab, armor_idx)
        assert started.wait(timeout=5.0)
        tab.cancel_pending_preview()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()

        # 3) Closed session makes submit() raise ArchiveIOError immediately.
        session.on_read = None
        session.close()
        hero_idx = _find_proxy_index(tab, "hero.w3d")
        _select_index(tab, hero_idx)
        assert "Preview unavailable:" in tab.placeholder_text

        # 4) Direct stale/defensive callback guards.
        tab._active_preview_job_id = "active-id"
        tab._active_preview_registration = None
        tab._on_preview_succeeded("stale-id", object())
        assert tab._active_preview_job_id == "active-id"

        tab._on_preview_succeeded(
            "active-id",
            ReadPreviewResult("other.ini", PreviewPayload(b"", 0, False)),
        )
        assert tab._active_preview_job_id is None

        tab._active_preview_job_id = "fail-id"
        tab._on_preview_failed("wrong-id", "ignored")
        assert tab._active_preview_job_id == "fail-id"
        tab._on_preview_failed("fail-id", "plain error text")
        assert "Preview failed: plain error text" in tab.placeholder_text

        tab._active_preview_job_id = "cancel-id"
        tab._on_preview_cancelled("wrong-id", "ignored")
        assert tab._active_preview_job_id == "cancel-id"
        tab._on_preview_cancelled("cancel-id", "stopped")
        assert tab._active_preview_job_id is None
    finally:
        manager.shutdown()


def test_archive_tab_search_expand_collapse_and_large_tree_guard(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    session = _FakeTabSession("search.big")
    tree_root = build_archive_tree(session.get_entries())
    manager = JobManager(max_threads=1)
    tab = ArchiveTab(session, tree_root, manager)
    qtbot.addWidget(tab)

    try:
        messages: list[str] = []
        tab.status_message.connect(messages.append)

        # Live search filters and auto-expands matching branches.
        tab.set_search_query("*.ini")
        assert tab.search_input.text() == "*.ini"
        data_idx = _find_proxy_index(tab, "data")
        assert tab.tree_view.isExpanded(data_idx) is True

        tab._on_collapse_all()
        assert tab.tree_view.isExpanded(data_idx) is False

        tab._expand_all_safe()
        assert tab.tree_view.isExpanded(data_idx) is True

        # Clear search and simulate exceeding _MAX_AUTO_EXPAND_ROWS.
        tab.set_search_query("")
        monkeypatch.setattr(archive_tab_module, "_MAX_AUTO_EXPAND_ROWS", 1)
        tab._expand_all_safe()
        assert any("expanded top-level folders" in msg for msg in messages)
    finally:
        manager.shutdown()


def test_archive_tab_context_menus_and_clipboard(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
) -> None:
    session = _FakeTabSession("menu.big")
    tree_root = build_archive_tree(session.get_entries())
    manager = JobManager(max_threads=1)
    tab = ArchiveTab(session, tree_root, manager)
    qtbot.addWidget(tab)

    try:
        extract_targets: list[TreeNode] = []
        extract_all_calls: list[bool] = []
        open_editor_targets: list[object] = []
        messages: list[str] = []
        tab.extract_requested.connect(extract_targets.append)
        tab.extract_all_requested.connect(lambda: extract_all_calls.append(True))
        tab.open_in_editor_requested.connect(open_editor_targets.append)
        tab.status_message.connect(messages.append)

        # File context menu on editable .ini leaf includes "Open in Editor...".
        weapon_idx = _find_proxy_index(tab, "weapon.ini")
        weapon_node = tab.proxy_model.source_node_from_proxy_index(weapon_idx)
        assert weapon_node is not None
        file_menu = tab.build_context_menu(weapon_node)
        file_actions = {a.text(): a for a in file_menu.actions() if not a.isSeparator()}
        assert set(file_actions) == {
            "Open in Editor...",
            "Extract File...",
            "Copy Virtual Path",
            "Extract All...",
            "Analyze Workspace",
        }
        file_actions["Open in Editor..."].trigger()
        file_actions["Extract File..."].trigger()
        file_actions["Copy Virtual Path"].trigger()
        file_actions["Extract All..."].trigger()

        assert open_editor_targets == [weapon_node.entry]
        assert extract_targets == [weapon_node]
        assert extract_all_calls == [True]
        assert QGuiApplication.clipboard().text() == "data\\ini\\weapon.ini"
        assert any("Copied path: data\\ini\\weapon.ini" in msg for msg in messages)

        # Binary leaf omits "Open in Editor...".
        model_idx = _find_proxy_index(tab, "hero.w3d")
        model_node = tab.proxy_model.source_node_from_proxy_index(model_idx)
        assert model_node is not None
        bin_menu = tab.build_context_menu(model_node)
        bin_labels = {a.text() for a in bin_menu.actions() if not a.isSeparator()}
        assert "Open in Editor..." not in bin_labels

        # Staged changes bar toggles visibility and emits export/discard signals.
        export_clicks: list[bool] = []
        discard_clicks: list[bool] = []
        tab.export_staged_requested.connect(lambda: export_clicks.append(True))
        tab.discard_staged_requested.connect(lambda: discard_clicks.append(True))
        assert tab.staged_bar_visible is False
        tab.update_staged_summary(2, 2048)
        assert tab.staged_bar_visible is True
        assert "Staged Changes (2)" in tab.staged_summary_text
        tab._export_staged_btn.click()
        tab._discard_staged_btn.click()
        assert export_clicks == [True]
        assert discard_clicks == [True]
        tab.update_staged_summary(0, 0)
        assert tab.staged_bar_visible is False

        # Folder context menu.
        data_idx = _find_proxy_index(tab, "data")
        data_node = tab.proxy_model.source_node_from_proxy_index(data_idx)
        assert data_node is not None
        dir_menu = tab.build_context_menu(data_node)
        dir_labels = [a.text() for a in dir_menu.actions() if not a.isSeparator()]
        assert dir_labels == [
            "Extract Folder...",
            "Copy Virtual Path",
            "Extract All...",
            "Analyze Workspace",
        ]
        assert tab.select_virtual_path("data/ini/weapon.ini") is True
        assert tab.select_virtual_path("data/ini/missing.ini") is False
        assert tab.select_virtual_path("") is False

        # Empty-area context menu.
        empty_menu = tab.build_context_menu(None)
        empty_labels = [a.text() for a in empty_menu.actions() if not a.isSeparator()]
        assert empty_labels == ["Extract All...", "Analyze Workspace"]

        # Context menu slot invocation without opening a modal QMenu.
        built_nodes: list[TreeNode | None] = []
        exec_called: list[QPoint] = []

        class _StubMenu:
            def exec(self, pos: QPoint) -> None:
                exec_called.append(pos)

        def fake_build_menu(node: TreeNode | None) -> _StubMenu:
            built_nodes.append(node)
            return _StubMenu()

        monkeypatch.setattr(tab, "build_context_menu", fake_build_menu)
        tab._on_context_menu(QPoint(5, 5))
        assert len(built_nodes) == 1
        assert len(exec_called) == 1
    finally:
        manager.shutdown()
