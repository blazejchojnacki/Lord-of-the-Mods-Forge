"""
@file tests/ui/test_ini_str_previews.py
@brief Headless pytest-qt tests for SageIniHighlighter, IniPreviewWidget,
       StrPreviewWidget, and MainWindow/DiffTab integration.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QPlainTextEdit
from pytestqt.qtbot import QtBot

from lotm_forge.core.diff import DiffEntryInfo, DiffStatus, DiffSummary
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings, SettingsStore
from lotm_forge.core.tree_builder import build_archive_tree
from lotm_forge.ui.main_window import MainWindow
from lotm_forge.ui.models.archive_tree_model import ArchiveColumn
from lotm_forge.ui.views.archive_tab import ArchiveTab
from lotm_forge.ui.views.diff_tab import DiffTab
from lotm_forge.ui.views.previews import (
    IniPreviewWidget,
    SageIniHighlighter,
    StrPreviewWidget,
    prepare_ini_preview,
    prepare_str_preview,
)
from lotm_forge.workers.archive_jobs import OpenArchiveResult
from lotm_forge.workers.diff_jobs import CompareArchivesResult
from lotm_forge.workers.job_manager import JobManager


def test_sage_highlighter_dark_light_and_edge_lines(qtbot: QtBot) -> None:
    editor = QPlainTextEdit()
    qtbot.addWidget(editor)
    highlighter = SageIniHighlighter(editor.document(), theme="dark")
    assert highlighter.theme == "dark"

    sample = "\n".join(
        [
            "",
            "; semicolon comment",
            '#include "common.inc" // inline comment',
            "#define HERO_HP 500",
            "Object GondorSoldier",
            '    DisplayName = "Soldier ; not a comment \\"quoted\\"" ; real comment',
            "    MaxHealth = 250",
            "    Speed = 1.5%",
            "    HexVal = 0x1A",
            '    Unterminated = "abc',
            "End",
            "OBJECT:GondorSoldier",
            '"Gondor Soldier"',
            "END",
            "X" * 10_000,
        ]
    )
    editor.setPlainText(sample)

    highlighter.set_theme("light")
    assert highlighter.theme == "light"
    # Idempotent re-apply does not raise.
    highlighter.set_theme("light")
    highlighter.set_theme("dark")
    assert highlighter.theme == "dark"


def test_ini_preview_widget_modes_outline_truncation_and_signals(
    qtbot: QtBot,
) -> None:
    widget = IniPreviewWidget()
    qtbot.addWidget(widget)

    entry = ArchiveEntryInfo("data\\ini\\soldier.ini", 256, 0)
    raw = (
        b"; leading comment\n"
        b"#define HP 200\n"
        b'#include "shared.inc"\n'
        b"Object GondorSoldier\n"
        b"    MaxHealth = HP\n"
        b"    BeginScript\n"
        b"        NoOp\n"
        b"    EndScript\n"
        b"End\n"
    )
    payload = PreviewPayload(data=raw, total_size=len(raw), truncated=False)
    prepared = prepare_ini_preview(entry, payload)
    widget.display_prepared(entry, payload, prepared)

    assert widget.truncation_banner_visible is False
    assert widget.is_formatted_mode is False
    assert widget.open_in_editor_visible is True
    assert widget.open_in_editor_enabled is True
    assert widget.vertical_scroll_bar() is widget.editor.verticalScrollBar()
    assert "soldier.ini" in widget.header_text
    assert "1 block" in widget.header_text
    assert "#include" in widget.header_text
    assert "#define" in widget.header_text
    assert "1 script" in widget.header_text

    # Toggle formatted mode, outline, theme, and Open in Editor signal.
    widget._formatted_btn.click()
    assert widget.is_formatted_mode is True
    assert "Object GondorSoldier" in widget.preview_text

    widget._raw_btn.click()
    assert widget.is_formatted_mode is False

    widget._outline_btn.click()
    assert widget.outline_visible is True

    emitted: list[object] = []
    widget.open_in_editor_requested.connect(emitted.append)
    widget._open_editor_btn.click()
    assert emitted == [entry]

    widget.set_theme("light")
    widget.set_open_in_editor_visible(False)
    assert widget.open_in_editor_visible is False
    widget.set_open_in_editor_visible(True)

    # Unclosed block exposes diagnostic count in header.
    diag_payload = PreviewPayload(
        data=b"Object Broken\n    MaxHealth = 10\n",
        total_size=33,
        truncated=False,
    )
    widget.display_payload(entry, diag_payload)
    assert widget.diagnostic_count >= 1
    assert "diagnostic" in widget.header_text

    # Truncated payload skips AST parsing, hides outline, keeps Open in Editor enabled.
    trunc_payload = PreviewPayload(data=raw[:40], total_size=100_000, truncated=True)
    widget.display_payload(entry, trunc_payload)
    assert widget.truncation_banner_visible is True
    assert widget.is_formatted_mode is False
    assert widget.outline_visible is False
    assert widget.open_in_editor_enabled is True
    widget._on_formatted_clicked()
    assert widget.is_formatted_mode is False

    # Fallback when prepare_ini_preview receives an unsupported extension.
    bad_entry = ArchiveEntryInfo("data\\weird.txt", 10, 0)
    fallback_snap = prepare_ini_preview(
        bad_entry,
        PreviewPayload(data=b"Key = 1\n", total_size=8, truncated=False),
    )
    assert fallback_snap.raw_text == "Key = 1\n"

    widget.clear_preview()
    assert widget.header_text == ""
    assert widget.preview_text == ""
    assert widget.open_in_editor_enabled is False
    assert widget.diagnostic_count == 0

    # Empty and corrupt binary/NUL payloads render safely without crashing.
    widget.display_payload(
        entry, PreviewPayload(data=b"", total_size=0, truncated=False)
    )
    assert widget.preview_text == ""
    corrupt = b"\xff\xfe\x00\x00Object \x80\x81\x00Broken"
    widget.display_payload(
        entry,
        PreviewPayload(data=corrupt, total_size=len(corrupt), truncated=False),
    )
    assert widget.open_in_editor_enabled is True


def test_str_preview_widget_modes_table_truncation_and_signals(
    qtbot: QtBot,
) -> None:
    widget = StrPreviewWidget()
    qtbot.addWidget(widget)

    entry = ArchiveEntryInfo("data\\lotr.str", 256, 0)
    raw = (
        b'OBJECT:Hero\n"Hero"\nEND\n'
        b'object:hero\n"Duplicate"\nEND\n'
        b'CONTROLBAR:Train\n"Train"\nEND\n'
    )
    payload = PreviewPayload(data=raw, total_size=len(raw), truncated=False)
    prepared = prepare_str_preview(entry, payload)
    widget.display_prepared(entry, payload, prepared)

    assert widget.truncation_banner_visible is False
    assert widget.entry_count == 3
    assert widget.duplicate_count == 1
    assert "duplicate" in widget.header_text
    assert widget.vertical_scroll_bar() is widget.editor.verticalScrollBar()

    widget._formatted_btn.click()
    assert widget.is_formatted_mode is True
    widget._raw_btn.click()
    assert widget.is_formatted_mode is False

    widget._table_btn.click()
    assert widget.table_visible is True

    emitted: list[object] = []
    widget.open_in_editor_requested.connect(emitted.append)
    widget._open_editor_btn.click()
    assert emitted == [entry]

    widget.set_theme("light")
    widget.set_open_in_editor_visible(False)
    assert widget.open_in_editor_visible is False

    # Truncated payload skips STR parsing while keeping Open in Editor enabled.
    trunc_payload = PreviewPayload(data=raw[:20], total_size=50_000, truncated=True)
    widget.display_payload(entry, trunc_payload)
    assert widget.truncation_banner_visible is True
    assert widget.table_visible is False
    assert widget.open_in_editor_enabled is True
    widget._on_formatted_clicked()
    assert widget.is_formatted_mode is False

    # Error fallback snapshot on invalid extension.
    bad_entry = ArchiveEntryInfo("data\\weird.txt", 10, 0)
    fallback = prepare_str_preview(
        bad_entry,
        PreviewPayload(data=b'MISC:A\n"A"\nEND\n', total_size=15, truncated=False),
    )
    assert fallback.entry_count == 0

    widget.clear_preview()
    assert widget.header_text == ""
    assert widget.preview_text == ""
    assert widget.entry_count == 0
    assert widget.duplicate_count == 0

    # Empty and corrupt binary/NUL payloads render safely without crashing.
    widget.display_payload(
        entry, PreviewPayload(data=b"", total_size=0, truncated=False)
    )
    assert widget.entry_count == 0
    corrupt = b"\x00\xff\x80OBJECT:Broken\x00"
    widget.display_payload(
        entry,
        PreviewPayload(data=corrupt, total_size=len(corrupt), truncated=False),
    )
    assert widget.open_in_editor_enabled is True


def test_main_window_updates_all_text_limited_preview_registrations(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)
    try:
        window._update_preview_limits(32_768, 4_096)
        assert window._preview_registry.resolve(".txt").max_bytes == 32_768
        assert window._preview_registry.resolve(".ini").max_bytes == 32_768
        assert window._preview_registry.resolve(".inc").max_bytes == 32_768
        assert window._preview_registry.resolve(".str").max_bytes == 32_768
        assert window._preview_registry.resolve(".w3d").max_bytes == 4_096
    finally:
        window.close()
        manager.shutdown()


class _FakePreviewSession:
    """Minimal ExtractableArchiveSession for ArchiveTab/MainWindow preview tests."""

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


def test_archive_tab_str_preview_open_in_editor_and_light_theme_propagation(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    store.save(AppSettings(theme="light"))
    manager = JobManager(max_threads=1)
    window = MainWindow(
        settings_store=store,
        job_manager=manager,
        theme_applier=lambda _theme: None,
    )
    qtbot.addWidget(window)

    big_a = tmp_path / "a.big"
    big_b = tmp_path / "b.big"
    big_a.write_bytes(b"BIGF")
    big_b.write_bytes(b"BIGF")

    try:
        sess_a = _FakePreviewSession(
            big_a,
            {"data\\lotr.str": b'MISC:Hello\n"Hello"\nEND\n'},
        )
        entries = sess_a.get_entries()
        window._on_archive_opened(
            OpenArchiveResult(
                session=sess_a,
                entries=entries,
                tree_root=build_archive_tree(entries),
            )
        )
        archive_tab = window.current_tab
        assert isinstance(archive_tab, ArchiveTab)

        # Select data\lotr.str -> StrPreviewWidget uses Light theme & forwards signal.
        emitted: list[object] = []
        archive_tab.open_in_editor_requested.connect(emitted.append)
        data_idx = archive_tab.proxy_model.index(0, ArchiveColumn.NAME)
        str_idx = archive_tab.proxy_model.index(0, ArchiveColumn.NAME, data_idx)
        flags = (
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            archive_tab.tree_view.selectionModel().setCurrentIndex(str_idx, flags)

        viewer = archive_tab.active_preview_widget
        assert isinstance(viewer, StrPreviewWidget)
        assert viewer._highlighter.theme == "light"
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            viewer._open_editor_btn.click()
        assert len(emitted) == 1
        assert window.current_editor_tab is not None

        # Opening a DiffTab while in Light mode propagates "light" theme to both panes.
        base_sess = _FakePreviewSession(
            big_a, {"data\\lotr.str": b'MISC:A\n"A"\nEND\n'}
        )
        target_sess = _FakePreviewSession(
            big_b,
            {"data\\lotr.str": b'MISC:A\n"B"\nEND\n'},
        )
        summary = DiffSummary(
            base_path=big_a,
            target_path=big_b,
            filter_pattern="",
            added_count=0,
            modified_count=1,
            removed_count=0,
            unchanged_count=0,
            entries=(
                DiffEntryInfo(
                    name="data\\lotr.str",
                    status=DiffStatus.MODIFIED,
                    base_size=15,
                    target_size=15,
                    base_offset=0,
                    target_offset=0,
                ),
            ),
        )
        window._on_diff_opened(
            CompareArchivesResult(
                summary=summary,
                base_session=base_sess,
                target_session=target_sess,
            )
        )
        diff_tab = window.current_diff_tab
        assert isinstance(diff_tab, DiffTab)
        assert diff_tab._base_pane._theme == "light"
        assert diff_tab._target_pane._theme == "light"

        # Live theme switch propagates cleanly to all open tabs.
        window._apply_theme("dark")
        assert viewer._highlighter.theme == "dark"
        assert diff_tab._base_pane._theme == "dark"
    finally:
        window.close()
        manager.shutdown()
