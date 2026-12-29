"""
@file tests/ui/test_editor_tabs.py
@brief Headless pytest-qt tests for WorkspaceTabProtocol, IniEditorTab,
       and StrEditorTab.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QInputDialog
from pytestqt.qtbot import QtBot

from lotm_forge.core.format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from lotm_forge.core.ini_document import IniDocumentSession, IniNodeKind
from lotm_forge.core.pipeline import ArchiveOrigin, DiskOrigin
from lotm_forge.core.str_document import StrDocumentSession
from lotm_forge.ui.views.ini_editor_tab import IniEditorTab
from lotm_forge.ui.views.str_editor_tab import StrEditorTab
from lotm_forge.ui.views.workspace_tab import WorkspaceTabProtocol
from lotm_forge.workers.job_manager import JobManager

_SAMPLE_INI = (
    b"; Top comment\n"
    b'#include "common.inc"\n'
    b"#define HERO_HP 500\n"
    b"Object GondorHero\n"
    b"    MaxHealth = 250\n"
    b"    Behavior = SlowDeathBehavior ModuleTag_01\n"
    b"        DestructionDelay = 1000\n"
    b"    End\n"
    b"End\n"
)

_SAMPLE_SCRIPT_INI = (
    b"Object ScriptedUnit\n"
    b"    AnimationState = IDLE\n"
    b"        BeginScript\n"
    b"            Prev = CurDrawablePrevAnimationState()\n"
    b"        EndScript\n"
    b"    End\n"
    b"End\n"
)

_SAMPLE_STR = (
    b"OBJECT:GondorHero\n"
    b'    "Gondor Hero\\nDefender"\n'
    b"END\n"
    b"\n"
    b"OBJECT:GondorHero\n"
    b'    "Duplicate Override"\n'
    b"END\n"
    b"\n"
    b"TOOLTIP:HeroTip\n"
    b'    "Tooltip text"\n'
    b"END\n"
)


def test_ini_editor_tab_protocol_inspectors_context_menu_and_undo(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = IniDocumentSession.from_bytes("hero.ini", _SAMPLE_INI)
    origin = DiskOrigin(file_path=tmp_path / "hero.ini")
    manager = JobManager(max_threads=1)
    tab = IniEditorTab(session, origin, manager, theme="dark")
    qtbot.addWidget(tab)

    try:
        assert isinstance(tab, WorkspaceTabProtocol)
        assert tab.owned_sessions() == ()
        assert tab.undo_stack() is not None
        assert tab.is_dirty is False
        assert tab.tab_title == "hero.ini"
        assert str(origin.file_path) in tab.tab_tooltip

        # Inspect and edit Comment, Include, Define, Block, and Statement nodes.
        tab.select_path((0,))
        assert tab.selected_path == (0,)
        tab._cmt_text.setPlainText("; Updated comment")
        tab._apply_comment_inspector()
        assert tab.is_dirty is True
        assert tab.tab_title == "*hero.ini"
        assert "; Updated comment" in tab.session.render()

        tab.select_path((1,))
        tab._inc_raw_path.setText('"updated.inc"')
        tab._apply_include_inspector()
        assert '"updated.inc"' in tab.session.render()

        tab.select_path((2,))
        tab._def_text.setText("#define HERO_HP 999")
        tab._apply_define_inspector()
        assert "#define HERO_HP 999" in tab.session.render()

        tab.select_path((3,))
        tab._blk_args.setText("AragornHero")
        tab._apply_block_inspector()
        assert "Object AragornHero" in tab.session.render()

        # Verify direct properties summary table populates for selected block.
        assert tab._block_props_table.rowCount() >= 1
        key_item = tab._block_props_table.item(0, 0)
        assert key_item is not None
        assert key_item.text() == "MaxHealth"

        # Direct statement inspector edit.
        tab.select_path((3, 0))
        tab._stmt_key.setText("MaxHealth")
        tab._stmt_value.setText("888")
        tab._apply_statement_inspector()
        assert "888" in tab.session.render()

        # Context menu: Add Property, Include, Define, Comment, Custom Block, Duplicate.
        monkeypatch.setattr(
            QInputDialog,
            "getText",
            staticmethod(lambda *_args, **_kw: ("CustomBlock MyTag", True)),
        )
        root_menu = tab.build_context_menu((3,))
        actions = {a.text(): a for a in root_menu.actions() if not a.isSeparator()}
        assert "Add Property" in actions
        assert "Duplicate" in actions
        assert "Delete" in actions
        actions["Add Property"].trigger()
        actions["Add #include"].trigger()
        actions["Add #define"].trigger()
        actions["Add Comment"].trigger()
        actions["Duplicate"].trigger()

        # Trigger Custom Block inside submenu.
        add_block_menu = next(
            a.menu() for a in root_menu.actions() if a.text() == "Add Child Block"
        )
        assert add_block_menu is not None
        custom_act = next(
            a for a in add_block_menu.actions() if a.text() == "Custom Block..."
        )
        custom_act.trigger()
        assert "CustomBlock MyTag" in tab.session.render()

        # Sibling Move Up / Move Down + Delete via context menu.
        menu_second = tab.build_context_menu((1,))
        acts_second = {
            a.text(): a for a in menu_second.actions() if not a.isSeparator()
        }
        assert acts_second["Move Up"].isEnabled() is True
        acts_second["Move Up"].trigger()
        menu_first = tab.build_context_menu((0,))
        acts_first = {a.text(): a for a in menu_first.actions() if not a.isSeparator()}
        acts_first["Move Down"].trigger()
        acts_first["Delete"].trigger()

        # Undo/Redo increments revision counter.
        rev_before_undo = tab.revision
        stack = tab.undo_stack()
        assert stack is not None
        stack.undo()
        assert tab.revision > rev_before_undo
        rev_after_undo = tab.revision
        stack.redo()
        assert tab.revision > rev_after_undo

        # Rejected drag-drop emits status message cleanly.
        messages: list[str] = []
        tab.status_message.connect(messages.append)
        tab._on_model_move_requested((3,), (3, 1), 0)  # cycle rejected
        assert any("Cannot move" in m for m in messages)

        # Theme & preset switching + live preview refresh.
        tab.set_theme("light")
        assert tab._highlighter.theme == "light"
        tab.set_format_options(IniFormatOptionsSpec.canonical())
        assert tab._preset_combo.currentData() == FormatPreset.CANONICAL.value
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            tab._start_preview_format_job()

        # Explicit Format Document pushes FormatDocumentCommand.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            tab.request_format_document(IniFormatOptionsSpec.canonical())

        # apply_repair returns diagnostics tuple and catches ForgeError safely.
        tab.apply_repair(unsafe=False)
        from lotm_forge.core.errors import ForgeError

        repair_statuses: list[str] = []
        tab.status_message.connect(repair_statuses.append)
        with monkeypatch.context() as mp:
            mp.setattr(
                tab.session,
                "preview_repair",
                lambda *, unsafe=False: (_ for _ in ()).throw(
                    ForgeError("repair failure"),
                ),
            )
            assert tab.apply_repair(unsafe=False) == ()
        assert any("Repair failed" in m for m in repair_statuses)

        # apply_saved_session rejects stale revision and accepts current revision.
        fresh = IniDocumentSession.from_bytes("hero.ini", b"Object Fresh\nEnd\n")
        assert (
            tab.apply_saved_session(fresh, expected_revision=tab.revision - 1) is False
        )
        assert tab.apply_saved_session(fresh, expected_revision=tab.revision) is True
        assert tab.is_dirty is False

        # mark_staged rejects stale revision and accepts current revision.
        assert tab.mark_staged(b"Object Staged\nEnd\n", expected_revision=-1) is False
        assert (
            tab.mark_staged(b"Object Staged\nEnd\n", expected_revision=tab.revision)
            is True
        )
        assert "Object Staged" in tab.session.render()

        # Revert to original restores original bytes and marks clean.
        tab.select_path((0,))
        assert tab.selected_path == (0,)
        rev_before_revert = tab.revision
        tab.revert_to_original()
        assert tab.is_dirty is False
        assert tab.revision == rev_before_revert + 1
        assert tab.selected_path is None

        # Detach banner updates visibility and state.
        tab.detach_to_save_copy_mode("Parent archive closed.")
        assert tab.is_detached is True
        assert tab._detached_label.isHidden() is False

        # Cover widget/model properties, preset combo, and job failure/cancel slots.
        assert tab.model is tab._model
        assert tab.proxy_model is tab._proxy_model
        assert tab.tree_view is tab._tree_view
        assert tab.preview_editor is tab._preview_editor
        tab._preset_combo.setCurrentIndex(0)
        assert tab.format_options.enforce_equals is False
        tab._preset_combo.setCurrentIndex(1)
        assert tab.format_options.enforce_equals is True
        tab._active_format_job_id = "f-fail"
        tab._on_explicit_format_failed("f-fail", RuntimeError("boom"))
        tab._active_format_job_id = "f-cancel"
        tab._on_explicit_format_cancelled("f-cancel", "cancelled")
        tab._active_preview_job_id = "p-fail"
        tab._on_preview_format_failed("p-fail", RuntimeError("boom"))
        tab._active_preview_job_id = "p-cancel"
        tab._on_preview_format_cancelled("p-cancel", "cancelled")

        # Guarded JobManager.submit ForgeError in preview & explicit format.
        with monkeypatch.context() as mp:
            mp.setattr(
                manager,
                "submit",
                lambda _job: (_ for _ in ()).throw(ForgeError("shutdown")),
            )
            tab._start_preview_format_job()
            assert tab._active_preview_job_id is None
            tab.request_format_document()
            assert tab._active_format_job_id is None

        # Schema-allowed child block insertion via context menu on Object block.
        obj_menu = tab.build_context_menu((0,))
        add_menu = next(
            a.menu() for a in obj_menu.actions() if a.text() == "Add Child Block"
        )
        assert add_menu is not None
        schema_acts = [
            a
            for a in add_menu.actions()
            if not a.isSeparator() and a.text() != "Custom Block..."
        ]
        if schema_acts:
            schema_acts[0].trigger()
    finally:
        tab.cancel_pending_work()
        manager.shutdown()


def test_ini_editor_tab_script_inspector_and_diagnostics_banner(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = IniDocumentSession.from_bytes("anim.ini", _SAMPLE_SCRIPT_INI)
    origin = ArchiveOrigin(
        workspace_id="ws-1",
        source_archives=(tmp_path / "ini.big",),
        source_label="ini.big",
        entry_name=r"data\ini\anim.ini",
        is_overlay=False,
    )
    manager = JobManager(max_threads=1)
    tab = IniEditorTab(session, origin, manager)
    qtbot.addWidget(tab)

    try:
        assert tab.tab_title == "anim.ini"
        assert "ini.big" in tab.tab_tooltip
        # Locate SCRIPT leaf inside Object -> AnimationState -> Script.
        script_path: tuple[int, ...] | None = None
        stack = [tab.session.tree_root]
        while stack:
            item = stack.pop()
            if item.kind == IniNodeKind.SCRIPT:
                script_path = item.node_path()
                break
            stack.extend(item.children)
        assert script_path is not None

        tab.select_path(script_path)
        tab._scr_content.setPlainText('CurDrawableSetTransitionAnimState("TRANS")')
        tab._apply_script_inspector()
        assert "TRANS" in tab.session.render()

        tab.detach_to_save_copy_mode("Archive closed.")
        assert "detached" in tab.tab_tooltip.lower()

        # Unclosed block produces diagnostics and shows collapsible banner.
        bad_session = IniDocumentSession.from_bytes(
            "broken.ini",
            b"Object Unclosed\n    MaxHealth = 100\n",
        )
        bad_tab = IniEditorTab(
            bad_session,
            DiskOrigin(tmp_path / "broken.ini"),
            manager,
        )
        qtbot.addWidget(bad_tab)
        if bad_tab.diagnostics:
            assert bad_tab._diag_banner.isHidden() is False
            bad_tab._diag_toggle_btn.setChecked(True)
            assert bad_tab._diag_details.isHidden() is False
        bad_tab.apply_repair(unsafe=False)
        bad_tab.cancel_pending_work()
    finally:
        tab.cancel_pending_work()
        manager.shutdown()


def test_str_editor_tab_crud_filters_duplicates_format_and_lifecycle(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = StrDocumentSession.from_bytes("lotr.str", _SAMPLE_STR)
    origin = DiskOrigin(file_path=tmp_path / "lotr.str")
    manager = JobManager(max_threads=1)
    tab = StrEditorTab(session, origin, manager, theme="dark")
    qtbot.addWidget(tab)

    try:
        assert isinstance(tab, WorkspaceTabProtocol)
        assert tab.owned_sessions() == ()
        assert tab.undo_stack() is not None
        assert tab.is_dirty is False
        assert tab.tab_title == "lotr.str"
        assert tab._duplicate_badge.isHidden() is False
        assert "duplicate" in tab._duplicate_badge.text().lower()

        # Select row 0 and inspect multiline \n preview.
        tab.select_source_row(0)
        assert tab.selected_row == 0
        assert "\n" in tab._rendered_preview.text()

        # Edit entry via inspector.
        tab._text_edit.setPlainText("Updated Hero\\nLine Two")
        tab._comment_edit.setText("; hero comment")
        tab._on_apply_entry()
        assert tab.is_dirty is True
        assert tab.tab_title == "*lotr.str"
        assert tab.session.entries[0].text == "Updated Hero\\nLine Two"

        # Add, Duplicate, Move Up/Down, Delete.
        before_count = len(tab.session.entries)
        tab._on_add_entry()
        assert len(tab.session.entries) == before_count + 1
        tab._on_duplicate_entry()
        assert len(tab.session.entries) == before_count + 2
        tab._on_move_entry(-1)
        tab._on_move_entry(1)
        tab._on_remove_entry()
        assert len(tab.session.entries) == before_count + 1

        # Category, search, and duplicates-only filters disable Move Up/Down.
        tab.select_source_row(1)
        assert tab._up_btn.isEnabled() is True
        tab._category_combo.setCurrentText("TOOLTIP")
        assert tab._proxy_model.rowCount() == 1
        tab._category_combo.setCurrentIndex(0)
        tab.select_source_row(1)
        tab._dups_only_cb.setChecked(True)
        assert tab._proxy_model.rowCount() == 2
        assert tab._up_btn.isEnabled() is False
        assert tab._down_btn.isEnabled() is False
        tab._dups_only_cb.setChecked(False)
        assert tab._up_btn.isEnabled() is True
        tab._search_input.setText("Tooltip")
        assert tab._proxy_model.rowCount() == 1
        assert tab._up_btn.isEnabled() is False
        assert tab._down_btn.isEnabled() is False
        tab._search_input.clear()
        tab.select_source_row(1)
        assert tab._up_btn.isEnabled() is True

        # Undo/Redo bumps revision.
        rev0 = tab.revision
        stack = tab.undo_stack()
        assert stack is not None
        stack.undo()
        assert tab.revision > rev0
        stack.redo()

        # Explicit background FormatStrJob -> FormatDocumentCommand.
        tab.set_format_options(StrFormatOptionsSpec.canonical())
        assert tab._preset_combo.currentData() == FormatPreset.CANONICAL.value
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            tab.request_format_document(StrFormatOptionsSpec.canonical())

        # Theme update, apply_saved_session, mark_staged, revert, detach.
        tab.set_theme("light")
        fresh = StrDocumentSession.from_bytes(
            "lotr.str",
            b'MISC:Clean\n"Clean"\nEND\n',
        )
        assert tab.apply_saved_session(fresh, expected_revision=-1) is False
        assert tab.apply_saved_session(fresh, expected_revision=tab.revision) is True
        assert tab.is_dirty is False
        assert tab._duplicate_badge.isHidden() is True

        assert (
            tab.mark_staged(b'MISC:Staged\n"Staged"\nEND\n', expected_revision=-1)
            is False
        )
        assert (
            tab.mark_staged(
                b'MISC:Staged\n"Staged"\nEND\n',
                expected_revision=tab.revision,
            )
            is True
        )
        assert tab.session.entries[0].identifier == "Staged"

        tab.select_source_row(0)
        assert tab.selected_row == 0
        rev_before_revert = tab.revision
        tab.revert_to_original()
        assert tab.is_dirty is False
        assert tab.revision == rev_before_revert + 1
        assert tab.selected_row == -1
        tab.detach_to_save_copy_mode("Archive closed.")
        assert tab.is_detached is True
        assert tab._detached_label.isHidden() is False

        # Cover public properties, preset combo switching, job error/cancel slots,
        # and malformed STR parse-error banner.
        assert tab.model is tab._model
        assert tab.proxy_model is tab._proxy_model
        assert tab.table_view is tab._table_view
        assert tab.format_options is not None
        tab._preset_combo.setCurrentIndex(0)
        tab._preset_combo.setCurrentIndex(1)
        tab._active_format_job_id = "sf-fail"
        tab._on_explicit_format_failed("sf-fail", RuntimeError("boom"))
        tab._active_format_job_id = "sf-cancel"
        tab._on_explicit_format_cancelled("sf-cancel", "cancelled")

        malformed = StrDocumentSession.from_bytes(
            "bad.str",
            b'OBJECT:Broken\n"Unclosed quote\n',
        )
        bad_str_tab = StrEditorTab(
            malformed,
            ArchiveOrigin(
                "ws-str",
                (tmp_path / "str.big",),
                "str.big",
                r"data\bad.str",
                True,
            ),
            manager,
        )
        qtbot.addWidget(bad_str_tab)
        assert "str.big" in bad_str_tab.tab_tooltip
        if malformed.errors:
            assert bad_str_tab._errors_banner.isHidden() is False
        bad_str_tab.detach_to_save_copy_mode("Overlay closed.")
        assert "detached" in bad_str_tab.tab_tooltip.lower()
        bad_str_tab.cancel_pending_work()
    finally:
        tab.cancel_pending_work()
        manager.shutdown()


def test_editor_tabs_mark_staged_clone_reclaim_and_release_resources(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    ini_session = IniDocumentSession.from_bytes("unit.ini", _SAMPLE_INI)
    ini_origin = ArchiveOrigin(
        workspace_id="ws-ini",
        source_archives=(tmp_path / "ini.big",),
        source_label="ini.big",
        entry_name=r"data\ini\unit.ini",
        is_overlay=False,
    )
    str_session = StrDocumentSession.from_bytes("unit.str", _SAMPLE_STR)
    str_origin = ArchiveOrigin(
        workspace_id="ws-str",
        source_archives=(tmp_path / "str.big",),
        source_label="str.big",
        entry_name=r"data\unit.str",
        is_overlay=False,
    )
    manager = JobManager(max_threads=1)
    ini_tab = IniEditorTab(ini_session, ini_origin, manager)
    str_tab = StrEditorTab(str_session, str_origin, manager)
    qtbot.addWidget(ini_tab)
    qtbot.addWidget(str_tab)

    try:
        # Edit INI tab so undo stack is dirty and preview timer is active.
        ini_tab.select_path((3, 0))
        ini_tab._stmt_value.setText("777")
        ini_tab._apply_statement_inspector()
        assert ini_tab.is_dirty is True
        assert ini_tab._preview_timer.isActive() is True

        # mark_staged(None) reclaims retired slots via clone() without re-parsing.
        assert ini_tab.mark_staged(None, expected_revision=-1) is False
        assert ini_tab.is_dirty is True
        ini_doc_before = ini_tab.session._doc
        ini_orig_before = ini_tab.session.original_bytes
        assert ini_tab.mark_staged(expected_revision=ini_tab.revision) is True
        assert ini_tab.is_dirty is False
        assert ini_tab.is_reverted_to_original is False
        assert ini_tab.session._doc is not ini_doc_before
        assert ini_tab.session.original_bytes == ini_orig_before
        assert "777" in ini_tab.session.render()
        assert "777" in ini_tab.preview_editor.toPlainText()

        # Make another edit then release_resources() for teardown.
        ini_tab._stmt_value.setText("888")
        ini_tab._apply_statement_inspector()
        assert ini_tab.is_dirty is True
        ini_tab.release_resources()
        assert ini_tab._preview_timer.isActive() is False
        assert ini_tab._active_preview_handle is None
        assert ini_tab._active_format_handle is None
        ini_stack = ini_tab.undo_stack()
        assert ini_stack is not None
        assert ini_stack.count() == 0
        assert ini_tab.is_dirty is False
        assert ini_tab.session.tree_root.children == []
        assert ini_tab.model.rowCount() == 0
        assert ini_tab._reverting is False

        # Edit STR tab so undo stack is dirty, then mark_staged(None).
        str_tab.select_source_row(0)
        str_tab._text_edit.setPlainText("Compacted Hero")
        str_tab._on_apply_entry()
        assert str_tab.is_dirty is True

        assert str_tab.mark_staged(None, expected_revision=-1) is False
        assert str_tab.is_dirty is True
        str_doc_before = str_tab.session._doc
        str_orig_before = str_tab.session.original_bytes
        assert str_tab.mark_staged(expected_revision=str_tab.revision) is True
        assert str_tab.is_dirty is False
        assert str_tab.is_reverted_to_original is False
        assert str_tab.session._doc is not str_doc_before
        assert str_tab.session.original_bytes == str_orig_before
        assert str_tab.session.entries[0].text == "Compacted Hero"

        # Make another edit then release_resources() for teardown.
        str_tab._text_edit.setPlainText("Before Teardown")
        str_tab._on_apply_entry()
        assert str_tab.is_dirty is True
        str_tab.release_resources()
        assert str_tab._active_format_handle is None
        str_stack = str_tab.undo_stack()
        assert str_stack is not None
        assert str_stack.count() == 0
        assert str_tab.is_dirty is False
        assert str_tab.session.entries == ()
        assert str_tab.model.rowCount() == 0
        assert str_tab._reverting is False
    finally:
        ini_tab.cancel_pending_work()
        str_tab.cancel_pending_work()
        manager.shutdown()
