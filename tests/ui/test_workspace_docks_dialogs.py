"""
@file tests/ui/test_workspace_docks_dialogs.py
@brief Headless pytest-qt tests for workspace docks and dialogs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox
from pytestqt.qtbot import QtBot

from lotm_forge.core.workspace import (
    AVAILABLE_LUA_DIALECTS,
    DEFAULT_LUA_DIALECT,
    EXTERNAL_ENTRYPOINT_CLASSES,
    REFERENCEABLE_CONSTRUCT_CLASSES,
    ConstructDeclarationInfo,
    DuplicateConstructInfo,
    PatchedChildBlockInfo,
    PatchedPropertyInfo,
    ProblemCategory,
    ProblemSeverity,
    PropertyOverrideInfo,
    ReferenceHit,
    ReferenceRole,
    SymbolKind,
    TraceReport,
    WorkspaceAnalysisSnapshot,
    WorkspaceProblem,
    WorkspaceScopeOptions,
    WorkspaceSymbolItem,
)
from lotm_forge.ui.dialogs import (
    FindSymbolDialog,
    LoadOrderAction,
    ResolveLoadOrderDialog,
    SymbolAction,
    WorkspaceAnalysisDialog,
    score_symbol_match,
)
from lotm_forge.ui.widgets import ProblemsDock, ReferencesDock
from lotm_forge.workers import JobManager


def _make_duplicate_snapshot() -> WorkspaceAnalysisSnapshot:
    """Build a snapshot containing a duplicate construct and script diagnostics."""
    decl_a = ConstructDeclarationInfo(
        property="Object",
        delimiter="Object",
        args=("Hero",),
        file_path="data\\ini\\base.ini",
        line=1,
        end_line=4,
        node_path=(0,),
        block_path=("Object", "Hero"),
    )
    decl_b = ConstructDeclarationInfo(
        property="Object",
        delimiter="Object",
        args=("Hero",),
        file_path="data\\ini\\mod.ini",
        line=10,
        end_line=15,
        node_path=(2,),
        block_path=("Object", "Hero"),
    )
    dup_info = DuplicateConstructInfo(
        namespace="Object",
        name="Hero",
        declarations=(decl_a, decl_b),
        same_file=False,
        cross_file=True,
        effective_properties=(("BuildCost", "500"),),
        overridden_properties=(
            PropertyOverrideInfo(
                key="BuildCost",
                previous_value="300",
                previous_file="data\\ini\\base.ini",
                new_value="500",
                new_file="data\\ini\\mod.ini",
            ),
        ),
        added_properties=(
            PatchedPropertyInfo(
                key="VisionRange",
                value="400",
                file_path="data\\ini\\mod.ini",
            ),
        ),
        patched_child_blocks=(
            PatchedChildBlockInfo(
                label="Behavior = SlowDeath",
                file_path="data\\ini\\mod.ini",
            ),
        ),
    )
    problems = (
        WorkspaceProblem(
            category=ProblemCategory.DUPLICATE_CONSTRUCT,
            severity=ProblemSeverity.INFO,
            message="Duplicate Object 'Hero' (2 declarations, cross-file).",
            file_path="data\\ini\\base.ini",
            line=1,
            node_path=(0,),
            block_path=("Object", "Hero"),
            symbol_name="Hero",
            detail_payload=dup_info,
        ),
        WorkspaceProblem(
            category=ProblemCategory.MISSING_SCRIPT_REF,
            severity=ProblemSeverity.WARNING,
            message="Missing AudioEvent 'MissingSfx'.",
            file_path="data\\ini\\unit.ini",
            line=22,
            symbol_name="MissingSfx",
        ),
        WorkspaceProblem(
            category=ProblemCategory.SCRIPT_DIAGNOSTIC,
            severity=ProblemSeverity.ERROR,
            message="Lua syntax error.",
            file_path="data\\scripts\\ai.lua",
            line=5,
        ),
    )
    counts = (
        (ProblemCategory.DUPLICATE_CONSTRUCT, 1),
        (ProblemCategory.MISSING_SCRIPT_REF, 1),
        (ProblemCategory.SCRIPT_DIAGNOSTIC, 1),
    )
    return WorkspaceAnalysisSnapshot(
        problems=problems,
        duplicate_constructs=(dup_info,),
        category_counts=counts,
        symbols=(),
    )


def test_problems_dock_chips_banner_and_duplicate_inspector(
    qtbot: QtBot,
) -> None:
    dock = ProblemsDock()
    qtbot.addWidget(dock)

    ws_changes: list[str] = []
    pins: list[bool] = []
    analyzes: list[str] = []
    reindexes: list[str] = []
    scopes: list[str] = []
    activated_problems: list[tuple[str, WorkspaceProblem]] = []
    activated_decls: list[tuple[str, ConstructDeclarationInfo]] = []

    dock.workspace_changed.connect(ws_changes.append)
    dock.pin_toggled.connect(pins.append)
    dock.analyze_requested.connect(analyzes.append)
    dock.reindex_requested.connect(reindexes.append)
    dock.scope_options_requested.connect(scopes.append)
    dock.problem_activated.connect(
        lambda ws, p: activated_problems.append((ws, p)),
    )
    dock.declaration_activated.connect(
        lambda ws, d: activated_decls.append((ws, d)),
    )

    dock.set_workspaces([("ws1", "Mod One"), ("ws2", "Mod Two")], "ws1")
    assert dock.current_workspace_id() == "ws1"
    dock.set_current_workspace("ws2")
    assert dock.current_workspace_id() == "ws2"
    assert ws_changes == []  # Signals blocked on programmatic sync.

    dock.workspace_combo.setCurrentIndex(0)
    assert ws_changes == ["ws1"]

    dock.set_pinned(True)
    assert dock.is_pinned is True
    assert pins == [True]

    snapshot = _make_duplicate_snapshot()
    dock.set_snapshot(snapshot, workspace_id="ws1")
    assert dock.all_chip_button.text() == "All (3)"
    assert (
        "Missing Script Refs (1)"
        in dock.category_chip(
            ProblemCategory.MISSING_SCRIPT_REF,
        ).text()
    )
    assert (
        "Script Diagnostics (1)"
        in dock.category_chip(
            ProblemCategory.SCRIPT_DIAGNOSTIC,
        ).text()
    )

    # Category chip filters down and All resets.
    script_chip = dock.category_chip(ProblemCategory.MISSING_SCRIPT_REF)
    script_chip.click()
    assert dock.proxy_model.rowCount() == 1
    dock.all_chip_button.click()
    assert dock.proxy_model.rowCount() == 3

    # Duplicate construct selection reveals split patch-chain inspector.
    dup_chip = dock.category_chip(ProblemCategory.DUPLICATE_CONSTRUCT)
    dup_chip.click()
    group_idx = dock.proxy_model.index(0, 0)
    leaf_idx = dock.proxy_model.index(0, 0, group_idx)
    dock.tree_view.setCurrentIndex(leaf_idx)
    assert dock.duplicate_chain_pane.isHidden() is False
    assert dock.declarations_list.count() == 2
    assert dock.patch_summary_tree.topLevelItemCount() == 4

    # Enter key activates problem and inspector declaration.
    enter_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(dock.tree_view, enter_ev)
    assert len(activated_problems) == 1
    assert activated_problems[0][0] == "ws1"

    dock.declarations_list.setCurrentRow(1)
    enter_ev_2 = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Enter, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(dock.declarations_list, enter_ev_2)
    assert len(activated_decls) == 1
    assert activated_decls[0][1].file_path == "data\\ini\\mod.ini"

    # Stale banner, header buttons, grouping toggle, search, theme, and clear.
    dock.set_stale(True, "External edit detected.")
    assert dock.is_stale is True
    assert dock.stale_banner.isHidden() is False
    dock._on_analyze_clicked()
    dock._on_reindex_clicked()
    dock._on_scope_clicked()
    assert analyzes == ["ws1"]
    assert reindexes == ["ws1"]
    assert scopes == ["ws1"]

    dock.group_checkbox.setChecked(False)
    dock.search_input.setText("Hero")
    assert dock.proxy_model.rowCount() == 1
    dock.set_theme("light")
    dock.clear_problems()
    assert dock.is_stale is False
    assert dock.duplicate_chain_pane.isHidden() is True

    # Empty workspace list disables header buttons cleanly.
    dock.set_workspaces([])
    assert dock.current_workspace_id() is None
    dock.set_current_workspace("missing-ws")
    dock.set_snapshot(None)
    assert dock.all_chip_button.text() == "All (0)"

    # Re-populate and double-click group header (expands/collapses) + leaf.
    dock.set_workspaces([("ws1", "Mod One")])
    dock.set_snapshot(snapshot, workspace_id="ws1")
    dock.group_checkbox.setChecked(True)
    dock.search_input.clear()
    group_idx = dock.proxy_model.index(0, 0)
    dock._on_tree_double_clicked(group_idx)
    dock._on_tree_double_clicked(group_idx)
    leaf_idx = dock.proxy_model.index(0, 0, group_idx)
    dock._on_tree_double_clicked(leaf_idx)
    assert len(activated_problems) >= 2
    dock.set_current_workspace("ws1")
    assert dock.current_workspace_id() == "ws1"


def test_references_dock_toggles_and_activation(qtbot: QtBot) -> None:
    dock = ReferencesDock()
    qtbot.addWidget(dock)

    ws_changes: list[str] = []
    transitive_events: list[bool] = []
    activated: list[tuple[str, ReferenceHit]] = []
    dock.workspace_changed.connect(ws_changes.append)
    dock.transitive_toggled.connect(transitive_events.append)
    dock.reference_activated.connect(lambda ws, hit: activated.append((ws, hit)))

    dock.set_workspaces([("ws1", "Mod One"), ("ws2", "Mod Two")], "ws1")
    dock.set_current_workspace("ws2")
    assert ws_changes == []
    dock.workspace_combo.setCurrentIndex(0)
    assert ws_changes == ["ws1"]

    hit_def = ReferenceHit(
        role=ReferenceRole.DEFINITION,
        symbol_name="FireBall",
        file_path="data\\ini\\weapon.ini",
        context="definition",
        text="Weapon FireBall",
        line=1,
    )
    hit_ref = ReferenceHit(
        role=ReferenceRole.REFERENCE,
        symbol_name="FireBall",
        file_path="data\\ini\\unit.ini",
        context="property",
        text="Weapon = PRIMARY FireBall",
        line=5,
    )
    dock.set_report(
        TraceReport(
            query_label="FireBall",
            query_kind="construct",
            hits=(hit_def, hit_ref),
        ),
        workspace_id="ws1",
    )
    assert "2 hits" in dock.summary_label.text()
    assert dock.proxy_model.rowCount() == 2

    dock.definitions_toggle.click()
    assert dock.proxy_model.rowCount() == 1
    dock.definitions_toggle.click()
    dock.references_toggle.click()
    assert dock.proxy_model.rowCount() == 1
    dock.references_toggle.click()

    dock.set_transitive_enabled(False)
    assert dock.is_transitive_enabled is False
    assert transitive_events == [False]

    dock.set_pinned(True)
    assert dock.is_pinned is True

    dock.table_view.setCurrentIndex(dock.proxy_model.index(0, 0))
    enter_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(dock.table_view, enter_ev)
    assert len(activated) == 1
    assert activated[0] == ("ws1", hit_def)

    dock.set_theme("light")
    dock.clear_report()
    assert "No active" in dock.summary_label.text()

    # Empty workspace list and double-click branch checks.
    dock.set_workspaces([])
    assert dock.current_workspace_id() is None
    dock.set_current_workspace("nonexistent")
    dock.set_report(
        TraceReport(query_label="OneHit", query_kind="define", hits=(hit_def,)),
        workspace_id="ws1",
    )
    assert "1 hit" in dock.summary_label.text()
    dock._on_table_double_clicked(dock.proxy_model.index(0, 0))
    assert len(activated) == 2
    dock.set_report(None)
    assert "No active" in dock.summary_label.text()


def test_find_symbol_dialog_scoring_filtering_and_actions(qtbot: QtBot) -> None:
    symbols = (
        WorkspaceSymbolItem(
            kind=SymbolKind.CONSTRUCT,
            name="SuperHero",
            qualifier="Object",
            file_path="data\\ini\\other.ini",
            line=10,
        ),
        WorkspaceSymbolItem(
            kind=SymbolKind.CONSTRUCT,
            name="Hero",
            qualifier="Object",
            file_path="data\\ini\\hero.ini",
            line=1,
        ),
        WorkspaceSymbolItem(
            kind=SymbolKind.DEFINE,
            name="HERO_HP",
            qualifier="100",
            file_path="data\\ini\\defs.inc",
            line=2,
        ),
        WorkspaceSymbolItem(
            kind=SymbolKind.STR_KEY,
            name="OBJECT:Hero",
            qualifier="Localization",
            file_path="data\\lotr.str",
            line=4,
        ),
        WorkspaceSymbolItem(
            kind=SymbolKind.INCLUDE_FILE,
            name="hero_macro.inc",
            qualifier="Include",
            file_path="data\\ini\\hero_macro.inc",
        ),
    )

    exact = score_symbol_match(symbols[1], "hero")
    prefix = score_symbol_match(symbols[2], "hero")
    substring = score_symbol_match(symbols[0], "hero")
    miss = score_symbol_match(symbols[2], "zzzz")
    assert exact is not None and prefix is not None and substring is not None
    assert exact < prefix < substring
    assert miss is None

    dialog = FindSymbolDialog(symbols, initial_query="hero")
    qtbot.addWidget(dialog)
    assert dialog.visible_count == 5
    # Exact match "Hero" ranks first.
    first = dialog.selected_symbol()
    assert first is not None and first.name == "Hero"

    # Down/Up keyboard navigation from search box.
    down_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier
    )
    up_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(dialog.search_input, down_ev)
    assert dialog.results_list.currentRow() == 1
    QApplication.sendEvent(dialog.search_input, up_ev)
    assert dialog.results_list.currentRow() == 0

    # Kind filter chip restricts list.
    dialog.kind_button(SymbolKind.DEFINE).click()
    assert dialog.visible_count == 1
    dialog.kind_button(None).click()
    assert dialog.visible_count == 5

    # No-match disables action buttons.
    dialog.search_input.setText("nonexistent_xyz")
    assert dialog.visible_count == 0
    assert dialog.go_to_definition_button.isEnabled() is False
    assert dialog.find_references_button.isEnabled() is False
    assert dialog.selected_result() is None

    dialog.search_input.setText("hero_macro")
    dialog.find_references_button.click()
    res = dialog.selected_result()
    assert res is not None
    assert res.action == SymbolAction.FIND_REFERENCES
    assert res.symbol.name == "hero_macro.inc"

    # Qualifier/file match tier, double-click acceptance, and >500 truncation.
    assert score_symbol_match(symbols[0], "other.ini") is not None
    many = tuple(
        WorkspaceSymbolItem(
            kind=SymbolKind.CONSTRUCT,
            name=f"Obj_{i}",
            qualifier="Object",
            file_path="data\\ini\\many.ini",
            line=i + 1,
        )
        for i in range(520)
    )
    big_dialog = FindSymbolDialog(many)
    qtbot.addWidget(big_dialog)
    assert big_dialog.visible_count == 500
    assert "500 of 520" in big_dialog.count_label.text()
    first_item = big_dialog.results_list.item(0)
    assert first_item is not None
    big_dialog._on_item_double_clicked(first_item)
    big_res = big_dialog.selected_result()
    assert big_res is not None
    assert big_res.action == SymbolAction.GO_TO_DEFINITION


def test_workspace_analysis_dialog_round_trip_and_presets(qtbot: QtBot) -> None:
    initial = WorkspaceScopeOptions(
        virtual_root="data\\ini",
        filter_pattern="*.ini",
        include_scripts=False,
        include_archives=True,
        lua_dialect="invalid-fallback",
    )
    dialog = WorkspaceAnalysisDialog(initial, show_include_archives=False)
    qtbot.addWidget(dialog)

    assert dialog.include_archives_checkbox.isHidden() is True
    assert dialog.lua_dialect_combo.count() == len(AVAILABLE_LUA_DIALECTS)
    assert dialog.lua_dialect_combo.currentData() == DEFAULT_LUA_DIALECT

    # Select all -> explicit orphan allowlist (includes entrypoints).
    dialog.select_all_classes()
    all_opts = dialog.scope_options()
    assert all_opts.orphan_construct_classes is not None
    assert set(all_opts.orphan_construct_classes) >= EXTERNAL_ENTRYPOINT_CLASSES

    # Exclude entrypoints -> subset of referenceable classes if matching.
    dialog.exclude_entrypoint_classes()
    assert not (dialog.checked_classes() & EXTERNAL_ENTRYPOINT_CLASSES)

    dialog.clear_all_classes()
    cleared_opts = dialog.scope_options()
    assert cleared_opts.orphan_construct_classes is None
    assert (
        set(cleared_opts.exclude_construct_classes) == REFERENCEABLE_CONSTRUCT_CLASSES
    )

    dialog.select_default_classes()
    default_opts = dialog.scope_options()
    assert default_opts.orphan_construct_classes is None
    assert default_opts.exclude_construct_classes == ()

    # Custom orphan class list is preserved and shown.
    custom_dialog = WorkspaceAnalysisDialog(
        WorkspaceScopeOptions(orphan_construct_classes=("CustomClass",)),
    )
    qtbot.addWidget(custom_dialog)
    assert "CustomClass" in custom_dialog.checked_classes()
    assert custom_dialog.include_archives_checkbox.isEnabled() is True

    # Restore Defaults resets form without closing dialog.
    restore_btn = dialog.button_box.button(
        QDialogButtonBox.StandardButton.RestoreDefaults,
    )
    assert restore_btn is not None
    restore_btn.click()
    restored = dialog.scope_options()
    assert restored == WorkspaceScopeOptions()
    assert dialog.result() != int(QDialog.DialogCode.Accepted)


def test_resolve_load_order_dialog_headless(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    game_dir = tmp_path / "Game"
    mod_dir = tmp_path / "Mod"
    (game_dir / "data" / "ini").mkdir(parents=True)
    (mod_dir / "data" / "ini").mkdir(parents=True)
    exe = game_dir / "lotrbfme2.exe"
    exe.write_bytes(b"MZ")
    (game_dir / "data" / "ini" / "base.ini").write_text(
        "Object A\nEnd\n", encoding="utf-8"
    )
    (mod_dir / "data" / "ini" / "mod.ini").write_text(
        "Object B\nEnd\n", encoding="utf-8"
    )

    manager = JobManager()
    try:
        dialog = ResolveLoadOrderDialog(manager)
        qtbot.addWidget(dialog)
        assert dialog.open_overlay_button.isEnabled() is False
        assert dialog.open_workspace_button.isEnabled() is False

        # Empty command shows prompt without submitting job.
        dialog.resolve_button.click()
        assert "enter a launch command" in dialog.status_label.text().lower()

        cmd = f'"{exe}" -mod "{mod_dir}"'
        dialog.command_input.setText(cmd)
        dialog.resolve_button.click()
        qtbot.waitUntil(
            lambda: dialog.resolved_load_order is not None,
            timeout=5_000,
        )
        assert dialog.layers_table.rowCount() >= 1
        assert dialog.open_workspace_button.isEnabled() is True

        dialog.open_workspace_button.click()
        res = dialog.dialog_result()
        assert res is not None
        assert res.action == LoadOrderAction.OPEN_WORKSPACE
        assert res.target_dir == mod_dir.resolve()
        dialog.reject()

        # Resolve with a synthetic .big archive layer enables Open Resolved Overlay.
        from lotm.big import pack_to_memory

        base_big = game_dir / "Data.big"
        base_big.write_bytes(pack_to_memory({"data\\ini\\a.ini": b"Object A\nEnd\n"}))
        overlay_dialog = ResolveLoadOrderDialog(manager, initial_command=cmd)
        qtbot.addWidget(overlay_dialog)
        assert overlay_dialog.dialog_result() is None
        overlay_dialog.resolve_button.click()
        qtbot.waitUntil(
            lambda: overlay_dialog.resolved_load_order is not None,
            timeout=5_000,
        )
        assert overlay_dialog.open_overlay_button.isEnabled() is True
        overlay_dialog.open_overlay_button.click()
        overlay_res = overlay_dialog.dialog_result()
        assert overlay_res is not None
        assert overlay_res.action == LoadOrderAction.OPEN_OVERLAY
        assert base_big.resolve() in overlay_res.archive_paths

        # Invalid command surfaces a clean failure message.
        bad_dialog = ResolveLoadOrderDialog(manager)
        qtbot.addWidget(bad_dialog)
        bad_dialog.command_input.setText("-mod")
        bad_dialog.resolve_button.click()
        qtbot.waitUntil(
            lambda: "Resolve failed" in bad_dialog.status_label.text(),
            timeout=5_000,
        )
        assert bad_dialog.open_overlay_button.isEnabled() is False
        bad_dialog.close()

        # -mod pointing to a .big file keeps Open Mod / Base Folder enabled.
        mod_big = tmp_path / "custom_mod.big"
        mod_big.write_bytes(pack_to_memory({"data\\ini\\m.ini": b"Object M\nEnd\n"}))
        file_mod_dialog = ResolveLoadOrderDialog(manager)
        qtbot.addWidget(file_mod_dialog)
        file_mod_dialog.command_input.setText(f'"{exe}" -mod "{mod_big}"')
        file_mod_dialog.resolve_button.click()
        qtbot.waitUntil(
            lambda: file_mod_dialog.open_workspace_button.isEnabled(),
            timeout=5_000,
        )
        file_mod_dialog.open_workspace_button.click()
        file_mod_res = file_mod_dialog.dialog_result()
        assert file_mod_res is not None
        assert file_mod_res.target_dir == game_dir.resolve()
    finally:
        manager.shutdown()


def test_resolve_load_order_dialog_cancel_inflight_and_stale_job_id(
    qtbot: QtBot,
) -> None:
    import threading

    from lotm_forge.core.errors import ForgeError
    from lotm_forge.workers.job_manager import BaseJob

    started = threading.Event()
    release = threading.Event()

    class _BlockingResolveJob(BaseJob):
        def __init__(self) -> None:
            super().__init__("blocked resolve")

        def execute(self) -> object:
            started.set()
            release.wait(timeout=5.0)
            self.cancel_token.raise_if_cancelled("Cancelled.")
            return None

    manager = JobManager()
    try:
        dialog = ResolveLoadOrderDialog(manager)
        qtbot.addWidget(dialog)
        job = _BlockingResolveJob()
        handle = manager.submit(job)
        assert started.wait(timeout=5.0)

        dialog._active_handle = handle
        dialog._active_job_id = job.job_id
        dialog.reject()
        assert job.cancel_token.is_cancelled is True
        release.set()

        # Stale callbacks are ignored cleanly.
        dialog.status_label.setText("Fresh state")
        dialog._active_job_id = "new-job"
        dialog._on_resolve_succeeded("old-job", object())
        dialog._on_resolve_failed("old-job", ForgeError("stale"))
        dialog._on_resolve_cancelled("old-job", "stale")
        assert dialog.status_label.text() == "Fresh state"
        assert dialog._active_job_id == "new-job"
    finally:
        release.set()
        manager.shutdown()
