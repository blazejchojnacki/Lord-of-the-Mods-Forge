"""
@file tests/ui/test_workspace_folder_tab.py
@brief Headless pytest-qt tests for WorkspaceFolderTab browsing, preview, and safety.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QAction, QDesktopServices
from pytestqt.qtbot import QtBot

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.session import ArchiveEntryInfo
from lotm_forge.core.tree_builder import TreeNode, build_archive_tree
from lotm_forge.core.workspace import build_workspace_folder_tree
from lotm_forge.ui.models import ArchiveColumn
from lotm_forge.ui.views import (
    BasePreviewWidget,
    WorkspaceFolderTab,
    WorkspaceTabProtocol,
)
from lotm_forge.workers import JobManager
from lotm_forge.workers.job_manager import BaseJob, JobHandle


def _action_by_text(actions: list[QAction], text: str) -> QAction | None:
    """Return the first QAction matching `text`, if present."""
    for action in actions:
        if action.text() == text:
            return action
    return None


def _make_sample_workspace(tmp_path: Path) -> Path:
    """Create a tiny disk mod workspace directory with .ini, .inc, and .txt files."""
    root = tmp_path / "MyMod"
    ini_dir = root / "data" / "ini"
    ini_dir.mkdir(parents=True)
    (ini_dir / "unit.ini").write_text("Object UnitA\nEnd\n", encoding="utf-8")
    (ini_dir / "defines.inc").write_text("#define MAX_HP 100\n", encoding="utf-8")
    (root / "readme.txt").write_text("Hello mod workspace\n", encoding="utf-8")
    return root


def test_workspace_folder_tab_protocol_and_hidden_offset_column(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    root = _make_sample_workspace(tmp_path)
    tree = build_workspace_folder_tree(root)
    manager = JobManager()
    try:
        tab = WorkspaceFolderTab(root, tree, manager)
        qtbot.addWidget(tab)

        assert isinstance(tab, WorkspaceTabProtocol)
        assert tab.root_dir == root.resolve()
        assert tab.workspace_id == str(root.resolve())
        assert tab.tab_title == "MyMod"
        assert tab.tab_tooltip == str(root.resolve())
        assert tab.is_dirty is False
        assert tab.owned_sessions() == ()
        assert tab.undo_stack() is None
        assert tab.tree_view.isColumnHidden(ArchiveColumn.OFFSET) is True
        assert tab.tree_model.columnCount() == 4
        assert "MyMod" in tab.placeholder_text

        tab.set_search_query("defines")
        assert tab.proxy_model.search_query == "defines"
        tab.set_search_query("")

        assert tab.select_virtual_path("data/ini/unit.ini") is True
        qtbot.waitUntil(
            lambda: isinstance(tab.active_preview_widget, BasePreviewWidget),
            timeout=5_000,
        )
        assert tab.selected_node is not None
        assert tab.selected_node.virtual_path == "data\\ini\\unit.ini"
        tab.set_theme("light")

        # Selecting a directory shows folder summary; clearing resets prompt.
        assert tab.select_virtual_path("data\\ini") is True
        assert "Folder:" in tab.placeholder_text
        tab.tree_view.setCurrentIndex(tab.tree_view.rootIndex())

        # Expand / collapse / search actions exercise safe tree helpers.
        tab._expand_all_safe()
        tab._on_collapse_all()
        tab.set_search_query("unit")
        assert tab.proxy_model.search_query == "unit"
        tab.set_search_query("")

        # Preview viewer Open in Editor emits validated disk path.
        opened: list[Path] = []
        tab.open_in_editor_requested.connect(opened.append)
        tab._on_viewer_open_in_editor(
            ArchiveEntryInfo(name="data\\ini\\unit.ini", size=19, offset=0),
        )
        assert opened == [(root / "data" / "ini" / "unit.ini").resolve()]

        # Missing file on disk surfaces clean preview failure message.
        missing_file = root / "data" / "ini" / "unit.ini"
        missing_file.unlink()
        assert tab.select_virtual_path("data/ini/unit.ini") is True
        qtbot.waitUntil(
            lambda: "Preview failed" in tab.placeholder_text,
            timeout=5_000,
        )

        assert tab.select_virtual_path("data\\ini\\missing.ini") is False
        assert tab.select_virtual_path("") is False

        # Replace tree re-hides OFFSET and resets selection.
        new_tree = build_workspace_folder_tree(root)
        tab.replace_tree(new_tree)
        assert tab.selected_node is None
        assert tab.tree_view.isColumnHidden(ArchiveColumn.OFFSET) is True
        tab.cancel_pending_work()
    finally:
        manager.shutdown()


def test_workspace_folder_tab_context_menu_and_reveal_handler(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    root = _make_sample_workspace(tmp_path)
    tree = build_workspace_folder_tree(root)
    revealed: list[Path] = []
    opened: list[Path] = []
    found_refs: list[str] = []
    analyzed: list[bool] = []
    refreshed: list[bool] = []
    packed: list[Path] = []
    statuses: list[str] = []
    manager = JobManager()
    try:
        tab = WorkspaceFolderTab(
            root,
            tree,
            manager,
            reveal_handler=revealed.append,
        )
        qtbot.addWidget(tab)
        tab.open_in_editor_requested.connect(opened.append)
        tab.find_references_requested.connect(found_refs.append)
        tab.analyze_workspace_requested.connect(lambda: analyzed.append(True))
        tab.refresh_folder_requested.connect(lambda: refreshed.append(True))
        tab.pack_folder_requested.connect(packed.append)
        tab.status_message.connect(statuses.append)

        # .inc node exposes Open in Editor, Find References, Reveal, Copy, etc.
        assert tab.select_virtual_path("data\\ini\\defines.inc") is True
        inc_node = tab.selected_node
        assert inc_node is not None
        menu = tab.build_context_menu(inc_node)
        actions = menu.actions()
        open_action = _action_by_text(actions, "Open in Editor...")
        refs_action = _action_by_text(actions, "Find References")
        reveal_action = _action_by_text(actions, "Reveal in Explorer")
        copy_action = _action_by_text(actions, "Copy Relative Path")
        refresh_action = _action_by_text(actions, "Refresh Folder")
        analyze_action = _action_by_text(actions, "Analyze Workspace")
        pack_action = _action_by_text(actions, "Pack This Folder...")
        assert open_action is not None
        assert refs_action is not None
        assert reveal_action is not None
        assert copy_action is not None
        assert refresh_action is not None
        assert analyze_action is not None
        assert pack_action is not None

        open_action.trigger()
        refs_action.trigger()
        reveal_action.trigger()
        copy_action.trigger()
        refresh_action.trigger()
        analyze_action.trigger()
        pack_action.trigger()

        expected_inc = (root / "data" / "ini" / "defines.inc").resolve()
        assert opened == [expected_inc]
        assert found_refs == ["data\\ini\\defines.inc"]
        assert revealed == [expected_inc]
        assert any("Copied path" in msg for msg in statuses)
        assert refreshed == [True]
        assert analyzed == [True]
        assert packed == [root.resolve()]

        # .txt node omits Open in Editor and Find References.
        assert tab.select_virtual_path("readme.txt") is True
        txt_node = tab.selected_node
        assert txt_node is not None
        txt_menu = tab.build_context_menu(txt_node)
        assert _action_by_text(txt_menu.actions(), "Open in Editor...") is None
        assert _action_by_text(txt_menu.actions(), "Find References") is None

        # Empty-space context menu still exposes folder actions.
        empty_menu = tab.build_context_menu(None)
        assert _action_by_text(empty_menu.actions(), "Pack This Folder...") is not None
    finally:
        manager.shutdown()


def test_workspace_folder_tab_blocks_path_traversal(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    root = _make_sample_workspace(tmp_path)
    outside = tmp_path / "secret.ini"
    outside.write_text("Object Secret\nEnd\n", encoding="utf-8")

    # Synthesize a malicious TreeNode attempting relative traversal.
    bad_entry = ArchiveEntryInfo(name="..\\secret.ini", size=10, offset=0)
    bad_node = TreeNode(
        name="secret.ini",
        virtual_path="..\\secret.ini",
        is_dir=False,
        entry=bad_entry,
    )
    evil_tree = build_archive_tree([bad_entry])
    opened: list[Path] = []
    statuses: list[str] = []
    manager = JobManager()
    try:
        tab = WorkspaceFolderTab(root, evil_tree, manager)
        qtbot.addWidget(tab)
        tab.open_in_editor_requested.connect(opened.append)
        tab.status_message.connect(statuses.append)

        menu = tab.build_context_menu(bad_node)
        open_action = _action_by_text(menu.actions(), "Open in Editor...")
        assert open_action is not None
        open_action.trigger()

        assert opened == []
        assert any("Refused" in msg for msg in statuses)
        assert tab._resolve_disk_path("C:\\Windows\\win.ini") is None
        assert tab._resolve_disk_path("\\etc\\passwd") is None
        assert tab._resolve_disk_path("") is None
        tab._request_preview(bad_entry)
        assert "Preview blocked" in tab.placeholder_text

        # Default reveal fallback uses QDesktopServices.openUrl (monkeypatched).
        urls: list[str] = []

        def _fake_open_url(url: QUrl | str) -> bool:
            urls.append(url.toLocalFile() if isinstance(url, QUrl) else url)
            return True

        original_open = QDesktopServices.openUrl
        QDesktopServices.openUrl = staticmethod(_fake_open_url)  # type: ignore[method-assign]
        try:
            tab._reveal_virtual_path("data\\ini\\unit.ini")
        finally:
            QDesktopServices.openUrl = original_open  # type: ignore[method-assign]
        assert len(urls) == 1

        # Job submission ForgeError surfaces cleanly without raising.
        original_submit = manager.submit

        def _failing_submit(_job: BaseJob) -> JobHandle:
            raise ForgeError("Queue full.")

        manager.submit = _failing_submit  # type: ignore[assignment,method-assign]
        try:
            tab._request_preview(
                ArchiveEntryInfo(name="data\\ini\\unit.ini", size=19, offset=0),
            )
        finally:
            manager.submit = original_submit  # type: ignore[method-assign]
        assert "Preview unavailable" in tab.placeholder_text
    finally:
        manager.shutdown()


def test_workspace_folder_tab_cancels_inflight_preview_and_ignores_stale_job_ids(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    import threading

    from lotm_forge.core.session import PreviewPayload
    from lotm_forge.workers.workspace_jobs import ReadDiskPreviewResult

    root = _make_sample_workspace(tmp_path)
    tree = build_workspace_folder_tree(root)
    started = threading.Event()
    release = threading.Event()

    class _BlockingJob(BaseJob):
        def __init__(self) -> None:
            super().__init__("blocked preview")

        def execute(self) -> object:
            started.set()
            release.wait(timeout=5.0)
            self.cancel_token.raise_if_cancelled("Cancelled.")
            return None

    manager = JobManager()
    try:
        tab = WorkspaceFolderTab(root, tree, manager)
        qtbot.addWidget(tab)
        job = _BlockingJob()
        handle = manager.submit(job)
        assert started.wait(timeout=5.0)

        tab._active_preview_handle = handle
        tab._active_preview_job_id = job.job_id
        tab.cancel_pending_work()
        assert job.cancel_token.is_cancelled is True
        release.set()

        # Stale job_id callbacks are ignored and leave placeholder intact.
        tab._show_placeholder("Current message")
        stale_payload = PreviewPayload(data=b"stale", total_size=5, truncated=False)
        stale_result = ReadDiskPreviewResult(
            file_path=root / "readme.txt",
            entry_name="readme.txt",
            payload=stale_payload,
        )
        tab._active_preview_job_id = "active-job-id"
        tab._on_preview_succeeded("stale-job-id", stale_result)
        tab._on_preview_failed("stale-job-id", ForgeError("boom"))
        tab._on_preview_cancelled("stale-job-id", "cancelled")
        assert tab.placeholder_text == "Current message"
        assert tab._active_preview_job_id == "active-job-id"

        # select_virtual_path clears search filter when hiding target node.
        tab.set_search_query("nonexistent_filter_token")
        assert tab.select_virtual_path("readme.txt") is True
        assert tab.selected_node is not None
        assert tab.selected_node.name == "readme.txt"
    finally:
        release.set()
        manager.shutdown()
