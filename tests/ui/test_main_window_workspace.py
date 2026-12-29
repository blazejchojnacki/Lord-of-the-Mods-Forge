"""
@file tests/ui/test_main_window_workspace.py
@brief Headless integration tests for MainWindow workspace menus, docks, and drops.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QAction, QDragEnterEvent, QDropEvent
from pytestqt.qtbot import QtBot

from lotm_forge.core.ini_document import IniDocumentSession
from lotm_forge.core.pipeline import DiskOrigin
from lotm_forge.core.settings import SettingsStore
from lotm_forge.core.str_document import StrDocumentSession
from lotm_forge.ui.main_window import MainWindow, _extract_drop_targets
from lotm_forge.ui.views import IniEditorTab, StrEditorTab
from lotm_forge.workers import JobManager


def _find_action(actions: list[QAction], text: str) -> QAction | None:
    """Return the first QAction matching `text`, if present."""
    for action in actions:
        if action.text() == text:
            return action
    return None


def test_main_window_workspace_menus_docks_and_folder_drop(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_dir = tmp_path / "MyMod"
    (mod_dir / "data" / "ini").mkdir(parents=True)
    (mod_dir / "data" / "ini" / "hero.ini").write_text(
        "Object HeroA\n  BuildCost = 500\nEnd\n",
        encoding="utf-8",
    )

    overlay_dir = tmp_path / "BigOverlayDir"
    overlay_dir.mkdir()
    (overlay_dir / "base.big").write_bytes(b"BIGF")

    store = SettingsStore(tmp_path / "settings.json")
    window = MainWindow(settings_store=store)
    qtbot.addWidget(window)
    try:
        # Both new docks start hidden and tabified with Output Log.
        assert window.problems_dock.isHidden() is True
        assert window.references_dock.isHidden() is True
        assert window.welcome_view.open_workspace_button.text() == (
            "Open Mod Workspace..."
        )
        assert window.workspace_menu.title() == "&Workspace"
        assert window.open_workspace_action.shortcut().toString() == "Ctrl+Alt+W"
        assert window.analyze_workspace_action.shortcut().toString() == "Ctrl+Shift+A"
        assert window.find_symbol_action.shortcut().toString() == "Ctrl+Alt+F"

        # Workspace actions are disabled before any workspace opens.
        assert window.analyze_workspace_action.isEnabled() is False
        assert window.find_symbol_action.isEnabled() is False

        # Drop target distinguishes overlay dir (.big at root) vs mod workspace.
        mime = QMimeData()
        mime.setUrls(
            [
                QUrl.fromLocalFile(str(overlay_dir)),
                QUrl.fromLocalFile(str(mod_dir)),
            ],
        )
        big_files, overlay_dirs, workspace_dirs, config_files = _extract_drop_targets(
            mime,
        )
        assert big_files == []
        assert overlay_dirs == [overlay_dir]
        assert workspace_dirs == [mod_dir]
        assert config_files == []

        ws_mime = QMimeData()
        ws_mime.setUrls([QUrl.fromLocalFile(str(mod_dir))])
        drag = QDragEnterEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            ws_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dragEnterEvent(drag)
        assert drag.isAccepted() is True

        drop = QDropEvent(
            QPointF(5.0, 5.0),
            Qt.DropAction.CopyAction,
            ws_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.dropEvent(drop)
        assert drop.isAccepted() is True

        qtbot.waitUntil(
            lambda: window.current_workspace_folder_tab is not None,
            timeout=5_000,
        )
        assert window.analyze_workspace_action.isEnabled() is True
        assert window.find_symbol_action.isEnabled() is True
        assert len(window.recent_workspaces_menu.actions()) >= 1

        # Trigger Ctrl+Shift+A analyze action and wait for snapshot.
        window.analyze_workspace_action.trigger()
        ws_tab = window.current_workspace_folder_tab
        assert ws_tab is not None
        ws_id = window.workspace_id_for_tab(ws_tab)
        assert ws_id is not None
        qtbot.waitUntil(
            lambda: (
                window.workspace_controller.snapshot_for_workspace(ws_id) is not None
            ),
            timeout=10_000,
        )
        assert window.problems_dock.isHidden() is False

        # Exercise remaining Workspace menu actions and slots cleanly.
        window.reindex_workspace_action.trigger()
        qtbot.waitUntil(
            lambda: window.workspace_controller._states[ws_id].in_flight_job_id is None,
            timeout=10_000,
        )
        window._on_focus_workspace_requested(ws_id)
        window._on_clear_recent_workspaces()
        assert window.settings.recent_workspaces == []
        window._on_open_overlay_archives_requested(())

        # Loose .ini file at folder root also registers as mod workspace drop.
        loose_ws = tmp_path / "LooseIniDir"
        loose_ws.mkdir()
        (loose_ws / "only.ini").write_text("Object L\nEnd\n", encoding="utf-8")
        loose_mime = QMimeData()
        loose_mime.setUrls([QUrl.fromLocalFile(str(loose_ws))])
        assert _extract_drop_targets(loose_mime) == ([], [], [loose_ws], [])

        # Open a workspace disk config via MainWindow and trigger nav actions.
        cfg = mod_dir / "data" / "ini" / "hero.ini"
        window._on_workspace_open_in_editor(cfg)
        qtbot.waitUntil(
            lambda: isinstance(window.current_editor_tab, IniEditorTab),
            timeout=5_000,
        )
        hero_tab = window.current_editor_tab
        assert isinstance(hero_tab, IniEditorTab)
        window._on_ini_find_references_requested(
            hero_tab,
            "construct",
            "HeroA",
            "Object",
        )
        window._on_ini_find_references_requested(hero_tab, "define", "X", "")
        window._on_ini_find_references_requested(hero_tab, "include", "a.inc", "")
        qtbot.waitUntil(
            lambda: window.workspace_controller._states[ws_id].in_flight_job_id is None,
            timeout=10_000,
        )
        window._on_ini_go_to_definition_requested(hero_tab, "construct", "HeroA", "")

        # Exercise editor->workspace reference/definition handlers without workspace.
        ini_sess = IniDocumentSession.from_bytes("solo.ini", b"Object Solo\nEnd\n")
        solo_ini = IniEditorTab(
            ini_sess, DiskOrigin(tmp_path / "solo.ini"), window.job_manager
        )
        qtbot.addWidget(solo_ini)
        window._on_ini_find_references_requested(
            solo_ini, "construct", "Solo", "Object"
        )
        window._on_ini_go_to_definition_requested(solo_ini, "construct", "Solo", "")
        str_sess = StrDocumentSession.from_bytes("solo.str", b'A:B\n  "x"\nEnd\n')
        solo_str = StrEditorTab(
            str_sess, DiskOrigin(tmp_path / "solo.str"), window.job_manager
        )
        qtbot.addWidget(solo_str)
        window._on_str_find_references_requested(solo_str, "A:B")

        # Pack This Folder signal forwards initial_source_dir cleanly.
        received_dirs: list[str] = []

        def _spy_pack(*, initial_source_dir: object = None) -> None:
            received_dirs.append(str(initial_source_dir))

        monkeypatch.setattr(
            window.controller,
            "prompt_and_pack_directory",
            _spy_pack,
        )
        ws_tab.pack_folder_requested.emit(mod_dir)
        assert received_dirs == [str(mod_dir)]

        # Trigger scope, find-symbol, open-workspace, and duplicate-folder slots.
        from PySide6.QtWidgets import QDialog, QFileDialog

        from lotm_forge.ui.dialogs import FindSymbolDialog, WorkspaceAnalysisDialog

        monkeypatch.setattr(
            WorkspaceAnalysisDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Rejected),
        )
        monkeypatch.setattr(
            FindSymbolDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Rejected),
        )
        monkeypatch.setattr(
            QFileDialog,
            "getExistingDirectory",
            staticmethod(lambda *_a, **_kw: ""),
        )
        window.workspace_scope_action.trigger()
        window.find_symbol_action.trigger()
        window._on_open_workspace_dialog()
        window._on_workspace_folder_opened(mod_dir, ws_tab.tree_model.root_node)
        window._on_workspace_folder_opened(object(), object())
        window._on_focus_workspace_requested("missing-ws")

        # Closing workspace tab unregisters workspace and clears dock state.
        assert (
            window.close_tab_at(window.tab_widget.indexOf(ws_tab), force=True) is True
        )
        assert window.workspace_controller.workspace_ids() == ()
        assert window.analyze_workspace_action.isEnabled() is False
    finally:
        window.close()


def test_ini_and_str_editor_navigation_and_context_menus(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_path = tmp_path / "hero.ini"
    ini_bytes = (
        b'#include "common.inc"\n'
        b"#define MAX_HP 500\n"
        b"Object HeroA\n"
        b"  Weapon = PRIMARY SwordWep\n"
        b"End\n"
    )
    ini_path.write_bytes(ini_bytes)

    str_path = tmp_path / "mod.str"
    str_bytes = b'OBJECT:HeroA\n  "Hero Alpha"\nEnd\n'
    str_path.write_bytes(str_bytes)

    manager = JobManager()
    try:
        ini_session = IniDocumentSession.from_bytes("hero.ini", ini_bytes)
        ini_tab = IniEditorTab(ini_session, DiskOrigin(ini_path), manager)
        qtbot.addWidget(ini_tab)

        refs_emitted: list[tuple[str, str, str]] = []
        defs_emitted: list[tuple[str, str, str]] = []
        ini_tab.find_references_requested.connect(
            lambda k, q, qual: refs_emitted.append((k, q, qual)),
        )
        ini_tab.go_to_definition_requested.connect(
            lambda k, q, qual: defs_emitted.append((k, q, qual)),
        )

        # Exact node_path, fallback block_path+property_key, line-only, & filter clear.
        assert ini_tab.navigate_to_target(node_path=(2,)) is True
        ini_tab._search_input.setText("nonexistent_filter_token")
        assert (
            ini_tab.navigate_to_target(
                node_path=(99,),
                block_path=("Object", "HeroA"),
                property_key="Weapon",
            )
            is True
        )
        assert ini_tab.selected_path == (2, 0)
        assert ini_tab._search_input.text() == ""
        assert ini_tab.navigate_to_target(line=3) is True
        assert ini_tab.navigate_to_target(line=4) is True

        # Context menu actions for INCLUDE, DEFINE, BLOCK, and STATEMENT.
        inc_menu = ini_tab.build_context_menu((0,))
        open_inc = _find_action(inc_menu.actions(), "Open Included File")
        refs_inc = _find_action(inc_menu.actions(), "Find All References")
        assert open_inc is not None and refs_inc is not None
        open_inc.trigger()
        refs_inc.trigger()

        def_menu = ini_tab.build_context_menu((1,))
        refs_def = _find_action(def_menu.actions(), "Find All References")
        assert refs_def is not None
        refs_def.trigger()

        blk_menu = ini_tab.build_context_menu((2,))
        refs_blk = _find_action(blk_menu.actions(), "Find All References")
        assert refs_blk is not None
        refs_blk.trigger()

        stmt_menu = ini_tab.build_context_menu((2, 0))
        def_stmt = _find_action(stmt_menu.actions(), "Go to Definition")
        refs_stmt = _find_action(stmt_menu.actions(), "Find All References")
        assert def_stmt is not None and refs_stmt is not None
        def_stmt.trigger()
        refs_stmt.trigger()

        assert ("include", "common.inc", "") in defs_emitted
        assert ("include", "common.inc", "") in refs_emitted
        assert ("define", "MAX_HP", "") in refs_emitted
        assert ("construct", "HeroA", "Object") in refs_emitted
        assert ("construct", "SwordWep", "") in defs_emitted
        assert ("construct", "SwordWep", "") in refs_emitted

        # Statement referencing a .str key classifies as "str"; URLs stay "construct".
        str_ref_session = IniDocumentSession.from_bytes(
            "ui_ref.ini",
            (
                b"Object StrRefHero\n"
                b"  DisplayName = OBJECT:HeroA\n"
                b"  Homepage = https://example.com/mod\n"
                b"End\n"
            ),
        )
        str_ref_tab = IniEditorTab(str_ref_session, DiskOrigin(ini_path), manager)
        qtbot.addWidget(str_ref_tab)
        str_ref_emitted: list[tuple[str, str, str]] = []
        str_ref_tab.find_references_requested.connect(
            lambda k, q, qual: str_ref_emitted.append((k, q, qual)),
        )
        disp_menu = str_ref_tab.build_context_menu((0, 0))
        disp_refs = _find_action(disp_menu.actions(), "Find All References")
        assert disp_refs is not None
        disp_refs.trigger()
        url_menu = str_ref_tab.build_context_menu((0, 1))
        url_refs = _find_action(url_menu.actions(), "Find All References")
        assert url_refs is not None
        url_refs.trigger()
        assert str_ref_emitted == [
            ("str", "OBJECT:HeroA", ""),
            ("construct", "https://example.com/mod", ""),
        ]
        # Verify MainWindow routes kind="str" to trace_symbol("str", ...).
        from lotm_forge.core.settings import AppSettings, SettingsStore
        from lotm_forge.ui.main_window import MainWindow

        ss = SettingsStore(tmp_path / "mw_str_ref.json")
        ss.save(AppSettings())
        mw = MainWindow(settings_store=ss, job_manager=manager)
        qtbot.addWidget(mw)
        traced: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            mw._workspace_controller,
            "resolve_workspace_for_widget",
            lambda _w: "ws_mock",
        )
        monkeypatch.setattr(
            mw._workspace_controller,
            "trace_symbol",
            lambda ws_id, kind, query, **_kw: traced.append((ws_id, kind, query)),
        )
        mw._on_ini_find_references_requested(str_ref_tab, "str", "OBJECT:HeroA", "")
        assert traced == [("ws_mock", "str", "OBJECT:HeroA")]

        # _on_ini_go_to_definition_requested forwards relative source_path.
        from lotm_forge.core.workspace import build_workspace_folder_tree
        from lotm_forge.ui.views.workspace_folder_tab import WorkspaceFolderTab

        mod_dir = tmp_path / "inc_ws"
        nested_ini = mod_dir / "data" / "ini" / "unit.ini"
        nested_ini.parent.mkdir(parents=True)
        nested_ini.write_bytes(b"Object U\nEnd\n")
        ws_tab = WorkspaceFolderTab(
            mod_dir,
            build_workspace_folder_tree(mod_dir),
            manager,
            workspace_id="ws_mock",
        )
        qtbot.addWidget(ws_tab)
        mw._workspace_tab_by_id["ws_mock"] = ws_tab
        nested_tab = IniEditorTab(
            IniDocumentSession.from_bytes("unit.ini", b"Object U\nEnd\n"),
            DiskOrigin(nested_ini),
            manager,
        )
        qtbot.addWidget(nested_tab)
        forwarded: list[tuple[str, str, str, str]] = []

        def _record_go(
            ws_id: str,
            kind: str,
            query: str,
            qual: str = "",
            *,
            source_path: str = "",
        ) -> bool:
            forwarded.append((ws_id, kind, query, source_path))
            return True

        monkeypatch.setattr(
            mw._workspace_controller,
            "go_to_definition",
            _record_go,
        )
        mw._on_ini_go_to_definition_requested(
            nested_tab,
            "include",
            "inc/common.inc",
            "",
        )
        assert forwarded == [
            ("ws_mock", "include", "inc/common.inc", "data\\ini\\unit.ini")
        ]
        # ArchiveOrigin forwards entry_name cleanly.
        from lotm_forge.core.pipeline import ArchiveOrigin

        arc_origin_tab = IniEditorTab(
            IniDocumentSession.from_bytes("unit.ini", b"Object U\nEnd\n"),
            ArchiveOrigin(
                workspace_id="ws_mock",
                source_archives=(tmp_path / "a.big",),
                source_label="a.big",
                entry_name="data\\ini\\arc_unit.ini",
                is_overlay=False,
            ),
            manager,
        )
        qtbot.addWidget(arc_origin_tab)
        forwarded.clear()
        mw._on_ini_go_to_definition_requested(
            arc_origin_tab,
            "include",
            "common.inc",
            "",
        )
        assert forwarded == [
            ("ws_mock", "include", "common.inc", "data\\ini\\arc_unit.ini")
        ]
        # No parent workspace emits status hint and returns cleanly.
        monkeypatch.setattr(
            mw._workspace_controller,
            "resolve_workspace_for_widget",
            lambda _w: None,
        )
        forwarded.clear()
        mw._on_ini_go_to_definition_requested(
            arc_origin_tab,
            "include",
            "common.inc",
            "",
        )
        mw._on_ini_find_references_requested(str_ref_tab, "str", "OBJECT:HeroA", "")
        assert forwarded == []
        # DiskOrigin outside workspace root forwards empty source_path cleanly.
        monkeypatch.setattr(
            mw._workspace_controller,
            "resolve_workspace_for_widget",
            lambda _w: "ws_mock",
        )
        outside_tab = IniEditorTab(
            IniDocumentSession.from_bytes("out.ini", b"Object O\nEnd\n"),
            DiskOrigin(tmp_path / "outside.ini"),
            manager,
        )
        qtbot.addWidget(outside_tab)
        mw._on_ini_go_to_definition_requested(outside_tab, "include", "a.inc", "")
        assert forwarded == [("ws_mock", "include", "a.inc", "")]
        mw._workspace_tab_by_id.pop("ws_mock", None)
        mw.close()

        # Malformed ":key" stays construct; invalid self-move is rejected.
        from lotm_forge.ui.views.ini_editor_tab import _classify_statement_ref_kind

        assert _classify_statement_ref_kind(":missingcat") == "construct"
        assert _classify_statement_ref_kind("OBJECT:") == "construct"
        assert _classify_statement_ref_kind("OBJECT:HeroA") == "str"
        move_msgs: list[str] = []
        nested_tab.status_message.connect(move_msgs.append)
        nested_tab._on_model_move_requested((0,), (0,), 0)
        assert any("Cannot move node" in msg for msg in move_msgs)

        # STR editor navigation and context menu.
        str_session = StrDocumentSession.from_bytes("mod.str", str_bytes)
        str_tab = StrEditorTab(str_session, DiskOrigin(str_path), manager)
        qtbot.addWidget(str_tab)
        str_refs: list[str] = []
        str_tab.find_references_requested.connect(str_refs.append)

        assert str_tab.navigate_to_target(entry_index=0, str_key="OBJECT:HeroA") is True
        str_tab._search_input.setText("no_match_filter")
        assert (
            str_tab.navigate_to_target(entry_index=99, str_key="object:heroa") is True
        )
        assert str_tab._search_input.text() == ""
        assert str_tab.navigate_to_target(str_key="MISSING:Key") is False
        assert str_tab.build_context_menu(-1).actions() == []

        str_menu = str_tab.build_context_menu(0)
        str_refs_act = _find_action(str_menu.actions(), "Find All References")
        assert str_refs_act is not None
        str_refs_act.trigger()
        assert str_refs == ["OBJECT:HeroA"]

        # Uncategorized .str key matches identically in menu and navigate_to_target.
        from lotm_forge.core.str_document import StrEntrySnapshot

        uncat_session = StrDocumentSession.from_bytes("uncat.str", b"")
        uncat_session.insert_entry(
            0,
            StrEntrySnapshot(
                category="",
                identifier="PlainKey",
                text="Plain Text",
            ),
        )
        uncat_tab = StrEditorTab(uncat_session, DiskOrigin(str_path), manager)
        qtbot.addWidget(uncat_tab)
        uncat_refs: list[str] = []
        uncat_tab.find_references_requested.connect(uncat_refs.append)
        assert uncat_tab.navigate_to_target(str_key="plainkey") is True
        uncat_menu = uncat_tab.build_context_menu(0)
        uncat_act = _find_action(uncat_menu.actions(), "Find All References")
        assert uncat_act is not None
        uncat_act.trigger()
        assert uncat_refs == ["PlainKey"]
    finally:
        manager.shutdown()


def test_main_window_close_skips_retired_release_when_workers_still_active(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtGui import QCloseEvent

    from lotm_forge.core.settings import AppSettings, SettingsStore
    from lotm_forge.ui.main_window import MainWindow

    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(confirm_exit_with_active_jobs=False))
    manager = JobManager()
    window = MainWindow(settings_store=settings_store, job_manager=manager)
    qtbot.addWidget(window)
    released_calls = 0

    def _track_release() -> None:
        nonlocal released_calls
        released_calls += 1

    monkeypatch.setattr(
        window._workspace_controller,
        "release_retired_handles",
        _track_release,
    )
    monkeypatch.setattr(manager, "has_active_jobs", lambda: True)
    try:
        ev = QCloseEvent()
        window.closeEvent(ev)
        assert released_calls == 0

        # Owned JobManager whose shutdown() returns False also skips release.
        window2 = MainWindow(settings_store=settings_store)
        qtbot.addWidget(window2)
        released_owned = 0

        def _track_owned_release() -> None:
            nonlocal released_owned
            released_owned += 1

        monkeypatch.setattr(
            window2._workspace_controller,
            "release_retired_handles",
            _track_owned_release,
        )
        orig_shutdown = window2._job_manager.shutdown
        monkeypatch.setattr(
            window2._job_manager,
            "shutdown",
            lambda *_a, **_kw: False,
        )
        window2.closeEvent(QCloseEvent())
        assert released_owned == 0
        orig_shutdown()
    finally:
        manager.shutdown()
