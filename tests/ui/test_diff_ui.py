"""
@file tests/ui/test_diff_ui.py
@brief Headless pytest-qt tests for DiffTableModel, DiffFilterProxyModel,
       CompareArchivesDialog, DiffTab, and DiffController.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import ClassVar

import pytest
from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt
from PySide6.QtGui import QBrush, QGuiApplication, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox
from pytestqt.modeltest import ModelTester
from pytestqt.qtbot import QtBot

import lotm_forge.ui.controllers.diff_controller as diff_controller_module
from lotm_forge.core.diff import DiffEntryInfo, DiffStatus, DiffSummary
from lotm_forge.core.errors import ArchiveIOError, ForgeError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.dialogs.compare_dialog import (
    CompareArchivesDialog,
    CompareRequest,
    validate_compare_paths,
)
from lotm_forge.ui.dialogs.export_patch_dialog import (
    ExportPatchDialog,
    ExportPatchRequest,
    validate_patch_output_path,
)
from lotm_forge.ui.models.diff_table_model import (
    DiffColumn,
    DiffDataRole,
    DiffFilterProxyModel,
    DiffTableModel,
    format_signed_byte_delta,
)
from lotm_forge.ui.views.diff_tab import (
    DiffTab,
    UnifiedDiffHighlighter,
    build_unified_text_diff,
)
from lotm_forge.ui.views.previews import IniPreviewWidget
from lotm_forge.workers.diff_jobs import CompareArchivesResult
from lotm_forge.workers.job_manager import JobManager


class _FakeDiffTabSession:
    """Controllable ExtractableArchiveSession stand-in for DiffTab/Controller tests."""

    def __init__(self, path: Path, payloads: dict[str, bytes]) -> None:
        self._path = path
        self._payloads = payloads
        self._closed = False
        self.fail_preview = False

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
            ArchiveEntryInfo(name, len(data), 64)
            for name, data in self._payloads.items()
        ]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        if self.fail_preview:
            raise ArchiveIOError("preview read failed")
        data = self._payloads[entry_name]
        return PreviewPayload(
            data=data[:max_bytes],
            total_size=len(data),
            truncated=len(data) > max_bytes,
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


class _StubErrorBox:
    """Non-blocking QMessageBox replacement capturing critical dialogs."""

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


def _check_model(qtmodeltester: ModelTester, model: QAbstractItemModel) -> None:
    qtmodeltester.check(model)  # type: ignore[no-untyped-call]


def _sample_diff_entries() -> tuple[DiffEntryInfo, ...]:
    return (
        DiffEntryInfo(
            "data\\added.ini",
            DiffStatus.ADDED,
            None,
            128,
            None,
            64,
        ),
        DiffEntryInfo(
            "data\\art\\hero.w3d",
            DiffStatus.MODIFIED,
            100,
            160,
            64,
            64,
        ),
        DiffEntryInfo(
            "data\\ini\\weapon.ini",
            DiffStatus.MODIFIED,
            20,
            40,
            128,
            128,
        ),
        DiffEntryInfo(
            "data\\removed.txt",
            DiffStatus.REMOVED,
            32,
            None,
            256,
            None,
        ),
        DiffEntryInfo(
            "data\\unchanged.txt",
            DiffStatus.UNCHANGED,
            16,
            16,
            512,
            512,
        ),
    )


def test_diff_table_model_and_proxy_qtmodeltester_and_sorting(
    qtmodeltester: ModelTester,
) -> None:
    assert format_signed_byte_delta(None) == "—"
    assert format_signed_byte_delta(0) == "0 B"
    assert format_signed_byte_delta(512) == "+512 B"
    assert format_signed_byte_delta(-1_536) == "-1.5 KB"

    empty_model = DiffTableModel()
    _check_model(qtmodeltester, empty_model)
    assert empty_model.rowCount() == 0
    assert empty_model.entry_at(0) is None
    assert empty_model.flags(QModelIndex()) == Qt.ItemFlag.NoItemFlags
    assert empty_model.data(QModelIndex()) is None
    assert empty_model.headerData(0, Qt.Orientation.Vertical) is None
    assert empty_model.headerData(99, Qt.Orientation.Horizontal) is None
    assert (
        empty_model.headerData(
            0,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.DecorationRole,
        )
        is None
    )

    entries = _sample_diff_entries()
    model = DiffTableModel(entries)
    _check_model(qtmodeltester, model)
    assert model.entries == entries
    assert model.rowCount(model.index(0, 0)) == 0
    assert model.columnCount(model.index(0, 0)) == 0

    assert model.index(0, DiffColumn.STATUS).data() == "Added"
    assert isinstance(
        model.index(0, DiffColumn.STATUS).data(Qt.ItemDataRole.ForegroundRole),
        QBrush,
    )
    assert model.index(4, DiffColumn.STATUS).data(Qt.ItemDataRole.ForegroundRole) is (
        None
    )
    assert model.index(0, DiffColumn.BASE_SIZE).data() == "—"
    assert model.index(0, DiffColumn.TARGET_SIZE).data() == "128 B"
    assert model.index(2, DiffColumn.DELTA).data() == "+20 B"
    assert "Delta: +20 B" in str(
        model.index(2, DiffColumn.PATH).data(Qt.ItemDataRole.ToolTipRole),
    )
    assert model.index(2, DiffColumn.PATH).data(DiffDataRole.STATUS) == (
        DiffStatus.MODIFIED
    )
    for col in range(len(DiffColumn)):
        assert model.index(2, col).data(DiffDataRole.SORT) is not None
    assert model._display_data(entries[0], 99) == ""
    assert model._sort_data(entries[0], 99) == entries[0].name.lower()

    model.set_entries(entries)
    _check_model(qtmodeltester, model)

    proxy = DiffFilterProxyModel()
    proxy.setSourceModel(model)
    _check_model(qtmodeltester, proxy)

    assert proxy.rowCount() == 5
    proxy.set_status_visible(DiffStatus.UNCHANGED, False)
    proxy.set_status_visible(DiffStatus.UNCHANGED, False)  # idempotent
    assert proxy.is_status_visible(DiffStatus.UNCHANGED) is False
    assert proxy.rowCount() == 4
    proxy.set_status_visible(DiffStatus.UNCHANGED, True)
    assert proxy.rowCount() == 5

    # Substring and glob search filters.
    proxy.set_search_query("weapon")
    proxy.set_search_query("weapon")  # idempotent
    assert proxy.search_query == "weapon"
    assert proxy.rowCount() == 1
    proxy.set_search_query("*.ini")
    assert proxy.rowCount() == 2
    proxy.set_search_query("data\\art\\*")
    assert proxy.rowCount() == 1
    proxy.set_search_query("")
    assert proxy.rowCount() == 5

    # Sorting across all columns.
    for col in DiffColumn:
        proxy.sort(col, Qt.SortOrder.AscendingOrder)
        proxy.sort(col, Qt.SortOrder.DescendingOrder)

    assert proxy.entry_from_proxy_index(QModelIndex()) is None
    assert proxy.entry_from_proxy_index(proxy.index(0, 0)) is not None

    # Defensive proxy fallbacks on unattached and generic models.
    unattached = DiffFilterProxyModel()
    assert unattached.filterAcceptsRow(0, QModelIndex()) is False

    generic = QStandardItemModel()
    generic.appendRow(QStandardItem("B"))
    generic.appendRow(QStandardItem("A"))
    g_proxy = DiffFilterProxyModel()
    g_proxy.setSourceModel(generic)
    assert g_proxy.filterAcceptsRow(0, QModelIndex()) is False
    assert g_proxy.filterAcceptsRow(99, QModelIndex()) is False
    assert g_proxy.lessThan(generic.index(0, 0), generic.index(1, 0)) is False


def test_compare_archives_dialog_validation_swap_and_browse(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    base = tmp_path / "base.big"
    target = tmp_path / "target.big"
    base.write_bytes(b"BIG4")
    target.write_bytes(b"BIG4")

    assert validate_compare_paths("", str(target)) is not None
    assert validate_compare_paths(str(tmp_path / "missing.big"), str(target)) is not (
        None
    )
    assert validate_compare_paths(str(base), "") is not None
    assert validate_compare_paths(str(base), str(tmp_path / "missing.big")) is not None
    assert validate_compare_paths(str(base), str(base)) is not None
    assert validate_compare_paths(str(base), str(target)) is None

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("unresolvable")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", fail_resolve)
        assert "Unable to resolve" in (
            validate_compare_paths(str(base), str(target)) or ""
        )

    # Pre-populates Base and Target from open_archives.
    prefilled = CompareArchivesDialog(open_archives=[base, target])
    qtbot.addWidget(prefilled)
    assert prefilled.base_input.text() == str(base)
    assert prefilled.target_input.text() == str(target)
    assert prefilled.compare_button.isEnabled() is True
    assert prefilled.validation_message == ""

    prefilled.swap_button.click()
    assert prefilled.base_input.text() == str(target)
    assert prefilled.target_input.text() == str(base)

    prefilled.filter_input.setText(" data\\ini\\*.ini ")
    req = prefilled.compare_request()
    assert req == CompareRequest(
        base_archive=target,
        target_archive=base,
        filter_pattern="data\\ini\\*.ini",
    )
    prefilled.accept()
    assert prefilled.result() == int(QDialog.DialogCode.Accepted)

    # Empty dialog rejects accept until valid paths are browsed.
    empty_dlg = CompareArchivesDialog(initial_dir=str(tmp_path))
    qtbot.addWidget(empty_dlg)
    assert empty_dlg.compare_request() is None
    empty_dlg.accept()
    assert empty_dlg.result() == 0

    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *_a, **_kw: (str(base), "BIG")),
    )
    empty_dlg._on_browse_base()
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *_a, **_kw: (str(target), "BIG")),
    )
    empty_dlg._on_browse_target()
    assert empty_dlg.compare_button.isEnabled() is True


def test_diff_tab_previews_unified_mode_context_menu_and_identical_state(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    base_path = tmp_path / "vanilla.big"
    target_path = tmp_path / "modded.big"
    entries = _sample_diff_entries()
    summary = DiffSummary(
        base_path=base_path,
        target_path=target_path,
        filter_pattern="data\\*",
        entries=entries,
        added_count=1,
        modified_count=2,
        removed_count=1,
        unchanged_count=1,
    )

    base_sess = _FakeDiffTabSession(
        base_path,
        {
            "data\\art\\hero.w3d": b"\x00\x01BASE",
            "data\\ini\\weapon.ini": b"Damage = 10\nRange = 5\n",
            "data\\removed.txt": b"gone",
            "data\\unchanged.txt": b"same",
        },
    )
    target_sess = _FakeDiffTabSession(
        target_path,
        {
            "data\\added.ini": b"New = 1\n",
            "data\\art\\hero.w3d": b"\x00\x01TARGET",
            "data\\ini\\weapon.ini": b"Damage = 99\nRange = 5\n",
            "data\\unchanged.txt": b"same",
        },
    )
    manager = JobManager(max_threads=1)
    tab = DiffTab(summary, base_sess, target_sess, manager)
    qtbot.addWidget(tab)

    try:
        assert tab.summary == summary
        assert tab.base_session is base_sess
        assert tab.target_session is target_sess
        assert tab.owned_sessions() == (base_sess, target_sess)
        assert "vanilla.big -> modded.big" in tab.tab_title
        assert "Filter: data\\*" in tab.tab_tooltip
        assert tab.export_patch_button.isEnabled() is True
        assert "removed entries are not included" in tab.export_patch_button.toolTip()
        assert tab.status_toggles[DiffStatus.UNCHANGED].isChecked() is False

        # Select MODIFIED text entry -> Side-by-Side renders both panes.
        def _select_path(target_vpath: str) -> None:
            for row in range(tab.proxy_model.rowCount()):
                idx = tab.proxy_model.index(row, DiffColumn.PATH)
                if idx.data() == target_vpath:
                    tab.diff_view.setCurrentIndex(idx)
                    return
            raise AssertionError(f"Row not found: {target_vpath}")

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_path("data\\ini\\weapon.ini")
        assert tab.selected_entry is not None
        assert tab.selected_entry.name == "data\\ini\\weapon.ini"
        assert tab.preview_mode == "side_by_side"

        # Switch to Unified Diff mode -> renders unified text diff.
        tab.unified_diff_button.click()
        assert tab.preview_mode == "unified"
        assert "-Damage = 10" in tab.unified_diff_text
        assert "+Damage = 99" in tab.unified_diff_text

        # Invalid preview mode is ignored safely.
        tab.set_preview_mode("invalid")
        assert tab.preview_mode == "unified"

        # Switch to binary entry while in Unified Diff -> clear binary notice.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_path("data\\art\\hero.w3d")
        assert "available for text entries only" in tab.unified_diff_text
        assert tab.sync_scroll_checkbox.isEnabled() is False

        # Switch back to Side-by-Side and verify synchronized scrolling on text entry.
        tab.resize(800, 600)
        tab.show()
        tab.side_by_side_button.click()
        assert tab.sync_scroll_checkbox.isEnabled() is True
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_path("data\\ini\\weapon.ini")
        base_widget = tab.base_preview_pane.active_widget
        target_widget = tab.target_preview_pane.active_widget
        assert isinstance(base_widget, IniPreviewWidget)
        assert isinstance(target_widget, IniPreviewWidget)
        assert base_widget.open_in_editor_visible is False
        assert target_widget.open_in_editor_visible is False
        long_text = "\n".join(f"Line {idx}" for idx in range(200))
        base_widget.editor.setPlainText(long_text)
        target_widget.editor.setPlainText(long_text)
        qtbot.waitUntil(
            lambda: (
                base_widget.editor.verticalScrollBar().maximum() >= 20
                and target_widget.editor.verticalScrollBar().maximum() >= 20
            ),
            timeout=5_000,
        )
        base_bar = base_widget.editor.verticalScrollBar()
        target_bar = target_widget.editor.verticalScrollBar()
        base_bar.setValue(15)
        assert target_bar.value() == 15
        target_bar.setValue(7)
        assert base_bar.value() == 7

        # Disabling sync scroll unlinks both scrollbars cleanly.
        tab.sync_scroll_checkbox.setChecked(False)
        base_bar.setValue(20)
        assert target_bar.value() == 7
        # Guard branches when unlinked or already syncing.
        tab._on_base_scroll_changed(12)
        tab._on_target_scroll_changed(12)
        tab.sync_scroll_checkbox.setChecked(True)
        tab._syncing_scroll = True
        tab._on_base_scroll_changed(18)
        tab._on_target_scroll_changed(18)
        tab._syncing_scroll = False

        # UnifiedDiffHighlighter styles headers, hunks, adds, removes, and context.
        assert isinstance(tab.unified_highlighter, UnifiedDiffHighlighter)
        tab.unified_diff_button.click()
        assert "--- " in tab.unified_diff_text
        assert "+++ " in tab.unified_diff_text
        assert "@@ " in tab.unified_diff_text
        assert "-Damage = 10" in tab.unified_diff_text
        assert "+Damage = 99" in tab.unified_diff_text
        tab.unified_highlighter.highlightBlock("")
        tab.unified_highlighter.highlightBlock(" context line")

        # Switch back to Side-by-Side, then inspect ADDED and REMOVED entries.
        tab.side_by_side_button.click()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_path("data\\added.ini")
        assert "Not present in base archive" in tab.base_preview_pane.placeholder_text

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_path("data\\removed.txt")
        assert (
            "Not present in target archive" in tab.target_preview_pane.placeholder_text
        )

        # Identical text payload helper returns explicit no-diff note.
        same_payload = PreviewPayload(data=b"abc\n", total_size=4, truncated=False)
        assert "No textual line differences" in build_unified_text_diff(
            "same.ini",
            "a.big",
            "b.big",
            same_payload,
            same_payload,
        )

        # Truncated unified preview triggers truncation banner.
        trunc_payload = PreviewPayload(data=b"abc\n", total_size=999, truncated=True)
        tab.set_preview_mode("unified")
        tab._render_loaded_preview(
            entries[2],
            tab._preview_registry.resolve(".ini"),
            diff_jobs_result := type(
                "R",
                (),
                {
                    "entry_name": entries[2].name,
                    "base_payload": trunc_payload,
                    "target_payload": same_payload,
                },
            )(),
        )
        assert diff_jobs_result is not None
        assert not tab._unified_banner.isHidden()

        # Context menu exposes Copy Virtual Path, Extract Base, Extract Target, Export.
        extracted: list[tuple[object, str]] = []
        exported: list[bool] = []
        tab.extract_version_requested.connect(
            lambda sess, name: extracted.append((sess, name)),
        )
        tab.export_patch_requested.connect(lambda: exported.append(True))

        menu = tab.build_context_menu(entries[2])
        actions = {a.text(): a for a in menu.actions()}
        actions["Copy Virtual Path"].trigger()
        assert QGuiApplication.clipboard().text() == entries[2].name
        actions["Extract Base Version..."].trigger()
        actions["Extract Target Version..."].trigger()
        actions["Export Delta Patch (.big)..."].trigger()
        assert extracted == [
            (base_sess, entries[2].name),
            (target_sess, entries[2].name),
        ]
        assert exported == [True]

        # Preview error & stale-job guard branches.
        base_sess.fail_preview = True
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            _select_path("data\\ini\\weapon.ini")
        assert "Preview failed:" in tab._placeholder_label.text()
        tab._on_preview_succeeded("stale", "ignored")
        tab._on_preview_failed("stale", ForgeError("ignored"))
        tab._on_preview_cancelled("stale", "ignored")

        # Clearing selection returns to summary placeholder.
        tab._on_current_changed(QModelIndex(), QModelIndex())
        assert tab.selected_entry is None

        # Identical archive summary disables Export Delta Patch button cleanly.
        identical_summary = DiffSummary(
            base_path=base_path,
            target_path=target_path,
            filter_pattern="",
            entries=(entries[4],),
            added_count=0,
            modified_count=0,
            removed_count=0,
            unchanged_count=1,
        )
        identical_tab = DiffTab(identical_summary, base_sess, target_sess, manager)
        qtbot.addWidget(identical_tab)
        assert identical_tab.export_patch_button.isEnabled() is False
        assert identical_tab.status_toggles[DiffStatus.UNCHANGED].isChecked() is True
    finally:
        tab.cancel_pending_work()
        manager.shutdown()


def test_diff_controller_compare_patch_conflicts_and_closing(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubErrorBox.shown.clear()
    monkeypatch.setattr(diff_controller_module, "QMessageBox", _StubErrorBox)

    base_path = tmp_path / "base.big"
    target_path = tmp_path / "target.big"
    patch_out = tmp_path / "delta_patch.big"
    base_path.write_bytes(b"BIG4")
    target_path.write_bytes(b"BIG4")

    summary = DiffSummary(
        base_path=base_path,
        target_path=target_path,
        filter_pattern="",
        entries=(_sample_diff_entries()[0],),
        added_count=1,
        modified_count=0,
        removed_count=0,
        unchanged_count=0,
    )
    empty_summary = DiffSummary(
        base_path=base_path,
        target_path=target_path,
        filter_pattern="",
        entries=(),
        added_count=0,
        modified_count=0,
        removed_count=0,
        unchanged_count=0,
    )

    manager = JobManager(max_threads=1)
    settings = AppSettings()
    guard = WritePathGuard()

    def fake_compare(
        _b: str | os.PathLike[str],
        _t: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[DiffSummary, _FakeDiffTabSession, _FakeDiffTabSession]:
        return (
            summary,
            _FakeDiffTabSession(base_path, {}),
            _FakeDiffTabSession(target_path, {}),
        )

    def fake_patch(
        _b: str | os.PathLike[str],
        _t: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        return Path(out).resolve()

    controller = diff_controller_module.DiffController(
        manager,
        settings,
        write_guard=guard,
        compare_fn=fake_compare,
        patch_fn=fake_patch,
    )
    opened: list[CompareArchivesResult] = []
    open_requests: list[Path] = []
    logs: list[tuple[str, str]] = []
    controller.diff_opened.connect(opened.append)
    controller.open_path_requested.connect(open_requests.append)
    controller.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))

    try:
        assert controller.write_guard is guard
        assert controller.is_closing is False

        # Active write lease blocks comparing target archive.
        write_lease = guard.acquire_write(target_path, kind="file", description="pack")
        assert controller.compare_archives(base_path, target_path) is None
        assert guard.open_archive_count == 0
        guard.release_write(write_lease)

        # Prompt compare (rejected then accepted).
        class _StubCompareDialog:
            code: ClassVar[int] = int(QDialog.DialogCode.Rejected)
            req: ClassVar[CompareRequest | None] = None

            def __init__(self, *_a: object, **_kw: object) -> None:
                return None

            def exec(self) -> int:
                return _StubCompareDialog.code

            def compare_request(self) -> CompareRequest | None:
                return _StubCompareDialog.req

        monkeypatch.setattr(
            diff_controller_module,
            "CompareArchivesDialog",
            _StubCompareDialog,
        )
        assert controller.prompt_and_compare_archives() is None

        _StubCompareDialog.code = int(QDialog.DialogCode.Accepted)
        _StubCompareDialog.req = CompareRequest(base_path, target_path, "")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.prompt_and_compare_archives() is not None
        assert len(opened) == 1
        assert guard.open_archive_count == 0

        # Exporting empty summary fails cleanly with validation dialog.
        assert controller.prompt_and_export_patch(empty_summary) is None
        assert _StubErrorBox.shown[-1][0] == "Export Delta Patch"

        # Exporting onto an open archive is blocked by WritePathGuard.
        open_lease = guard.acquire_open_archive(patch_out)
        assert controller.export_delta_patch(summary, patch_out) is None
        assert _StubErrorBox.shown[-1][0] == "Export Delta Patch Failed"
        guard.release_open_archive(open_lease)

        # Prompt export cancelled then accepted via ExportPatchDialog.
        class _StubExportDialog:
            code: ClassVar[int] = int(QDialog.DialogCode.Rejected)
            req: ClassVar[ExportPatchRequest | None] = None

            def __init__(self, *_a: object, **_kw: object) -> None:
                return None

            def exec(self) -> int:
                return _StubExportDialog.code

            def export_request(self) -> ExportPatchRequest | None:
                return _StubExportDialog.req

        monkeypatch.setattr(
            diff_controller_module,
            "ExportPatchDialog",
            _StubExportDialog,
        )
        assert controller.prompt_and_export_patch(summary) is None

        _StubExportDialog.code = int(QDialog.DialogCode.Accepted)
        _StubExportDialog.req = ExportPatchRequest(
            output_file=patch_out,
            open_after_export=True,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.prompt_and_export_patch(summary) is not None
        assert guard.active_write_count == 0
        assert open_requests == [patch_out.resolve()]

        # Submit failures release leases cleanly.
        def fail_submit(_job: object) -> object:
            raise ArchiveIOError("pool closed")

        with monkeypatch.context() as mp:
            mp.setattr(manager, "submit", fail_submit)
            assert controller.compare_archives(base_path, target_path) is None
            assert controller.export_delta_patch(summary, patch_out) is None
            assert guard.open_archive_count == 0
            assert guard.active_write_count == 0

        # Defensive error & cancel slots.
        controller._on_compare_succeeded("x", "invalid")
        controller._on_patch_succeeded("x", "invalid")
        controller._on_compare_failed("x", ForgeError("cmp err", "detail"))
        controller._on_compare_failed("x", RuntimeError("raw cmp"))
        controller._on_patch_failed("x", ForgeError("patch err", "detail"))
        controller._on_patch_failed("x", RuntimeError("raw patch"))
        controller._compare_labels["c1"] = "a vs b"
        controller._on_compare_cancelled("c1", "user cancelled")
        assert any("Cancelled comparing a vs b" in msg for msg, _ in logs)

        # Closing state closes late diff sessions cleanly and suppresses popups.
        controller.mark_closing()
        assert controller.is_closing is True
        late_b = _FakeDiffTabSession(base_path, {})
        late_t = _FakeDiffTabSession(target_path, {})
        prior = len(_StubErrorBox.shown)
        controller._on_compare_succeeded(
            "late",
            CompareArchivesResult(summary, late_b, late_t),
        )
        assert late_b.closed is True
        assert late_t.closed is True
        controller._on_compare_failed("late", ForgeError("ignored"))
        controller._on_patch_failed("late", ForgeError("ignored"))
        assert len(_StubErrorBox.shown) == prior
    finally:
        manager.shutdown()


def test_export_patch_dialog_validation_removed_notice_and_overwrite(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    base_path = tmp_path / "base.big"
    target_path = tmp_path / "target.big"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    existing_patch = out_dir / "existing.big"
    existing_patch.write_bytes(b"BIG4")

    assert validate_patch_output_path("") is not None
    assert validate_patch_output_path(str(out_dir)) is not None
    assert validate_patch_output_path(str(tmp_path / "missing" / "p.big")) is not None
    assert validate_patch_output_path(str(out_dir / "new.big")) is None

    summary_with_removed = DiffSummary(
        base_path=base_path,
        target_path=target_path,
        filter_pattern="*.ini",
        entries=_sample_diff_entries(),
        added_count=1,
        modified_count=1,
        removed_count=1,
        unchanged_count=1,
    )
    dialog = ExportPatchDialog(
        summary_with_removed,
        initial_output_dir=str(out_dir),
    )
    qtbot.addWidget(dialog)
    assert dialog.export_button.isEnabled() is True
    assert dialog.open_after_checkbox.isChecked() is True
    assert "1 removed entry" in dialog.removed_notice_text
    assert dialog.output_input.text() == str(out_dir / "target_patch.big")

    # Invalid output clears export_request and blocks accept().
    dialog.output_input.setText("")
    assert dialog.export_button.isEnabled() is False
    assert dialog.export_request() is None
    assert dialog.validation_message != ""
    dialog.accept()
    assert dialog.result() == 0

    # Browse button updates destination field (both cancelled and selected).
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *_a, **_kw: ("", "")),
    )
    dialog._on_browse_output()
    assert dialog.output_input.text() == ""

    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *_a, **_kw: (str(existing_patch), "BIG")),
    )
    dialog._on_browse_output()
    assert dialog.output_input.text() == str(existing_patch)

    # Existing output file prompts overwrite confirmation (No blocks, Yes accepts).
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(
        "lotm_forge.ui.dialogs.export_patch_dialog.QMessageBox.question",
        staticmethod(lambda *_a, **_kw: answers.pop(0)),
    )
    dialog.accept()
    assert dialog.result() == 0

    dialog.open_after_checkbox.setChecked(False)
    dialog.accept()
    assert dialog.result() == int(QDialog.DialogCode.Accepted)
    req = dialog.export_request()
    assert req == ExportPatchRequest(
        output_file=existing_patch,
        open_after_export=False,
    )

    # Zero removed entries hides deletion notice and falls back to target parent.
    summary_no_removed = DiffSummary(
        base_path=base_path,
        target_path=target_path,
        filter_pattern="",
        entries=(_sample_diff_entries()[0],),
        added_count=1,
        modified_count=0,
        removed_count=0,
        unchanged_count=0,
    )
    clean_dialog = ExportPatchDialog(
        summary_no_removed,
        initial_output_dir=str(tmp_path / "missing_dir"),
    )
    qtbot.addWidget(clean_dialog)
    assert clean_dialog.removed_notice_text == ""
    assert clean_dialog.output_input.text() == str(tmp_path / "target_patch.big")
