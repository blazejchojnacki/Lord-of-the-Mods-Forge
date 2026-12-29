"""
@file tests/ui/test_workspace_controller.py
@brief Headless integration tests for WorkspaceController indexing, sync, and jumps.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog
from pytestqt.qtbot import QtBot

from lotm_forge.core.session import BigArchiveSession
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.tree_builder import build_archive_tree
from lotm_forge.core.workspace import (
    ProblemCategory,
    build_workspace_folder_tree,
)
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.controllers import EditorController, WorkspaceController
from lotm_forge.ui.controllers.workspace_controller import (
    _PendingNavigation,
    _TraceRequest,
)
from lotm_forge.ui.dialogs import FindSymbolDialog, WorkspaceAnalysisDialog
from lotm_forge.ui.views import (
    ArchiveTab,
    IniEditorTab,
    StrEditorTab,
    WorkspaceFolderTab,
)
from lotm_forge.ui.widgets import ProblemsDock, ReferencesDock
from lotm_forge.workers import JobManager


def _create_mod_folder(root: Path) -> Path:
    """Create a synthetic disk mod directory with cross-file constructs and STR."""
    ini_dir = root / "data" / "ini"
    inc_dir = ini_dir / "inc"
    str_dir = root / "data" / "str"
    scripts_dir = root / "data" / "scripts"
    ini_dir.mkdir(parents=True)
    inc_dir.mkdir(parents=True)
    str_dir.mkdir(parents=True)
    scripts_dir.mkdir(parents=True)

    (inc_dir / "common.inc").write_text(
        "#define HERO_COST 500\n",
        encoding="utf-8",
    )
    (ini_dir / "commandset.ini").write_text(
        "CommandSet GoodCmdSet\n  1 = Command_Build\nEnd\n",
        encoding="utf-8",
    )
    (ini_dir / "hero.ini").write_text(
        '#include "inc/common.inc"\n'
        "Object HeroA\n"
        "  BuildCost = HERO_COST\n"
        "  CommandSet = MissingCmdSet\n"
        "  DisplayName = OBJECT:HeroA\n"
        "End\n"
        "Object HeroA\n"
        "  BuildCost = 700\n"
        "End\n",
        encoding="utf-8",
    )
    (str_dir / "mod.str").write_text(
        'OBJECT:HeroA\n  "Hero Alpha"\nEnd\n',
        encoding="utf-8",
    )
    (scripts_dir / "ai.lua").write_text("function main() end\n", encoding="utf-8")
    return root


def _make_controller(
    qtbot: QtBot,
    settings: AppSettings | None = None,
) -> tuple[
    JobManager,
    AppSettings,
    EditorController,
    ProblemsDock,
    ReferencesDock,
    WorkspaceController,
]:
    """Assemble a headless WorkspaceController stack."""
    manager = JobManager()
    app_settings = settings if settings is not None else AppSettings()
    guard = WritePathGuard()
    editor_ctrl = EditorController(app_settings, manager, guard)
    problems_dock = ProblemsDock()
    references_dock = ReferencesDock()
    qtbot.addWidget(problems_dock)
    qtbot.addWidget(references_dock)
    ws_ctrl = WorkspaceController(
        manager,
        app_settings,
        editor_ctrl,
        problems_dock,
        references_dock,
    )
    return manager, app_settings, editor_ctrl, problems_dock, references_dock, ws_ctrl


def test_workspace_controller_index_live_update_trace_and_navigation(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    mod_root = _create_mod_folder(tmp_path / "ModAlpha")
    manager, settings, editor_ctrl, problems_dock, references_dock, ws_ctrl = (
        _make_controller(qtbot)
    )
    opened_editors: list[IniEditorTab | StrEditorTab] = []
    focused_ws: list[str] = []
    editor_ctrl.editor_opened.connect(opened_editors.append)
    ws_ctrl.focus_workspace_requested.connect(focused_ws.append)
    try:
        # Open via background ScanWorkspaceFolderJob.
        scanned: list[tuple[Path, object]] = []
        ws_ctrl.workspace_folder_opened.connect(lambda p, t: scanned.append((p, t)))
        assert ws_ctrl.open_workspace_folder(mod_root) is not None
        qtbot.waitUntil(lambda: len(scanned) == 1, timeout=5_000)
        assert settings.recent_workspaces == [str(mod_root)]

        tree = build_workspace_folder_tree(mod_root)
        tab = WorkspaceFolderTab(mod_root, tree, manager, workspace_id="ws1")
        qtbot.addWidget(tab)
        ws_ctrl.register_workspace("ws1", tab)

        # Duplicate open focuses existing tab instead of scanning again.
        assert ws_ctrl.open_workspace_folder(mod_root) is None
        assert focused_ws == ["ws1"]

        # Analyze workspace populates ProblemsDock with MissingCmdSet & duplicate.
        ws_ctrl.analyze_workspace("ws1")
        qtbot.waitUntil(
            lambda: ws_ctrl.snapshot_for_workspace("ws1") is not None,
            timeout=10_000,
        )
        snap = ws_ctrl.snapshot_for_workspace("ws1")
        assert snap is not None
        assert snap.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1
        assert snap.count_for(ProblemCategory.DUPLICATE_CONSTRUCT) >= 1
        assert ws_ctrl.is_indexed("ws1") is True
        assert ws_ctrl.scope_for_workspace("ws1") is not None

        # Incremental update via document_saved resolves MissingCmdSet live!
        fixed_hero = (
            b'#include "inc/common.inc"\n'
            b"Object HeroA\n"
            b"  BuildCost = HERO_COST\n"
            b"  CommandSet = GoodCmdSet\n"
            b"  DisplayName = OBJECT:HeroA\n"
            b"End\n"
        )
        hero_path = mod_root / "data" / "ini" / "hero.ini"
        hero_path.write_bytes(fixed_hero)
        ws_ctrl.on_document_saved(hero_path, fixed_hero)
        qtbot.waitUntil(
            lambda: (
                (s := ws_ctrl.snapshot_for_workspace("ws1")) is not None
                and s.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) == 0
            ),
            timeout=10_000,
        )

        # Trace #include references and toggle transitive.
        ws_ctrl.trace_symbol("ws1", "include", "inc/common.inc")
        qtbot.waitUntil(
            lambda: references_dock.model.hit_count >= 1,
            timeout=10_000,
        )
        references_dock.set_transitive_enabled(False)
        qtbot.waitUntil(
            lambda: references_dock.model.hit_count >= 1,
            timeout=10_000,
        )

        # Trace .str key and go_to_definition.
        assert ws_ctrl.go_to_definition("ws1", "include", "data\\ini\\inc\\common.inc")
        qtbot.waitUntil(lambda: len(opened_editors) == 1, timeout=5_000)
        assert isinstance(opened_editors[0], IniEditorTab)

        # Second jump reuses already-open editor without spawning another.
        assert ws_ctrl.go_to_definition("ws1", "define", "HERO_COST") is True
        assert len(opened_editors) == 1

        # Problem on .lua file selects it inside WorkspaceFolderTab (no editor tab).
        lua_problem_found = False
        ws_ctrl._navigate_to_location("ws1", "data\\scripts\\ai.lua")
        if tab.selected_node is not None:
            lua_problem_found = tab.selected_node.virtual_path.endswith("ai.lua")
        assert lua_problem_found is True

        # Unrelated standalone disk file preserves existing dock selection.
        standalone = tmp_path / "outside.ini"
        standalone.write_text("Object Solo\nEnd\n", encoding="utf-8")
        assert ws_ctrl.resolve_workspace_for_widget(tab) == "ws1"
        assert ws_ctrl.resolve_workspace_for_widget(None) is None
        ws_ctrl.sync_active_tab(tab)
        assert problems_dock.current_workspace_id() == "ws1"

        # Refresh folder marks index stale.
        assert ws_ctrl.refresh_workspace_folder(tab) is not None
        assert problems_dock.is_stale is True
        qtbot.waitUntil(lambda: not ws_ctrl._pending_scans, timeout=5_000)

        # Unregister cancels jobs and releases native handle memory.
        handle = ws_ctrl._states["ws1"].handle
        assert handle is not None
        ws_ctrl.unregister_workspace("ws1")
        assert handle.documents_released is True
        assert ws_ctrl.workspace_ids() == ()
    finally:
        ws_ctrl.mark_closing()
        manager.shutdown()


def test_workspace_controller_archive_staging_and_dialogs(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lotm.big import pack_to_memory

    big_path = tmp_path / "mod.big"
    big_bytes = pack_to_memory(
        {
            "data\\ini\\unit.ini": (
                b"Object ArchUnit\n  CommandSet = MissingCmd\nEnd\n"
            ),
            "data\\ini\\cmd.ini": b"CommandSet GoodCmd\n  1 = Build\nEnd\n",
        },
    )
    big_path.write_bytes(big_bytes)

    manager, _settings, editor_ctrl, _prob_dock, _ref_dock, ws_ctrl = _make_controller(
        qtbot,
    )
    session = BigArchiveSession(big_path)
    try:
        tree = build_archive_tree(session.get_entries())
        tab = ArchiveTab(session, tree, manager)
        qtbot.addWidget(tab)
        ws_ctrl.register_workspace("arc1", tab)

        ws_ctrl.analyze_workspace("arc1")
        qtbot.waitUntil(
            lambda: (
                (s := ws_ctrl.snapshot_for_workspace("arc1")) is not None
                and s.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) == 1
            ),
            timeout=10_000,
        )

        # Stage fix -> incremental update clears MissingCmd.
        fixed = b"Object ArchUnit\n  CommandSet = GoodCmd\nEnd\n"
        store = editor_ctrl.get_or_create_store("arc1")
        store.stage("data\\ini\\unit.ini", fixed, "utf-8")
        ws_ctrl.on_staged_entry_changed("arc1", "data\\ini\\unit.ini", fixed)
        qtbot.waitUntil(
            lambda: (
                (s := ws_ctrl.snapshot_for_workspace("arc1")) is not None
                and s.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) == 0
            ),
            timeout=10_000,
        )

        # Unstage single entry restores original bytes via session lease.
        store.unstage("data\\ini\\unit.ini")
        ws_ctrl.on_staged_entry_changed("arc1", "data\\ini\\unit.ini", None)
        qtbot.waitUntil(
            lambda: (
                (s := ws_ctrl.snapshot_for_workspace("arc1")) is not None
                and s.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) == 1
            ),
            timeout=10_000,
        )

        # Bulk discard triggers full re-index.
        ws_ctrl.on_staged_entry_changed("arc1", "", None)
        qtbot.waitUntil(
            lambda: (
                ws_ctrl.is_indexed("arc1")
                and ws_ctrl._states["arc1"].in_flight_job_id is None
            ),
            timeout=10_000,
        )

        # Exercise FindSymbolDialog and WorkspaceAnalysisDialog cancel/accept paths.
        monkeypatch.setattr(
            FindSymbolDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Rejected),
        )
        monkeypatch.setattr(
            WorkspaceAnalysisDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Accepted),
        )
        monkeypatch.setattr(
            QFileDialog,
            "getExistingDirectory",
            staticmethod(lambda *_a, **_kw: ""),
        )
        ws_ctrl.prompt_find_symbol("arc1")
        ws_ctrl.prompt_scope_options("arc1")
        assert ws_ctrl.prompt_open_workspace_folder() is None
        qtbot.waitUntil(
            lambda: ws_ctrl._states["arc1"].in_flight_job_id is None,
            timeout=10_000,
        )

        # Test queued trace behind an active job.
        state = ws_ctrl._states["arc1"]
        state.pending_trace = _TraceRequest(kind="construct", query="GoodCmd")
        ws_ctrl._dispatch_next(state)
        qtbot.waitUntil(
            lambda: state.last_trace is not None and state.in_flight_job_id is None,
            timeout=10_000,
        )
        assert ws_ctrl.go_to_definition("arc1", "construct", "GoodCmd") is True
        assert ws_ctrl.go_to_definition("arc1", "construct", "NonExistent") is False
    finally:
        ws_ctrl.mark_closing()
        manager.shutdown()
        session.close()


def test_workspace_controller_edge_cases_errors_and_cleanup(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lotm_forge.core.errors import ForgeError
    from lotm_forge.core.workspace import (
        ConstructDeclarationInfo,
        ProblemCategory,
        ProblemSeverity,
        ReferenceHit,
        ReferenceRole,
        SymbolKind,
        WorkspaceProblem,
        WorkspaceSymbolItem,
    )
    from lotm_forge.ui.dialogs import ResolveLoadOrderDialog
    from lotm_forge.workers.workspace_jobs import IndexWorkspaceResult

    mod_root = _create_mod_folder(tmp_path / "EdgeMod")
    settings = AppSettings(workspace_auto_analyze_on_open=True)
    manager, app_settings, _editor_ctrl, prob_dock, ref_dock, ws_ctrl = (
        _make_controller(qtbot, settings=settings)
    )
    try:
        tree = build_workspace_folder_tree(mod_root)
        tab = WorkspaceFolderTab(mod_root, tree, manager, workspace_id="ew1")
        qtbot.addWidget(tab)
        # Auto-analyze triggers on register_workspace.
        ws_ctrl.register_workspace("ew1", tab)
        ws_ctrl.register_workspace("ew1", tab)  # Duplicate register is no-op.
        qtbot.waitUntil(
            lambda: ws_ctrl.snapshot_for_workspace("ew1") is not None,
            timeout=10_000,
        )

        # Problem/declaration/reference/symbol activation helpers.
        ws_ctrl._on_problem_activated(
            "ew1",
            WorkspaceProblem(
                category=ProblemCategory.PARSE_ERROR,
                severity=ProblemSeverity.ERROR,
                message="err",
                file_path="data\\ini\\hero.ini",
                line=2,
            ),
        )
        ws_ctrl._on_declaration_activated(
            "ew1",
            ConstructDeclarationInfo(
                property="Object",
                delimiter="Object",
                args=("HeroA",),
                file_path="data\\ini\\hero.ini",
                line=2,
                end_line=5,
                node_path=(1,),
                block_path=("Object", "HeroA"),
            ),
        )
        ws_ctrl._on_reference_activated(
            "ew1",
            ReferenceHit(
                role=ReferenceRole.REFERENCE,
                symbol_name="HeroA",
                file_path="data\\ini\\hero.ini",
                context="property",
                text="HeroA",
                line=2,
            ),
        )
        ws_ctrl.navigate_to_symbol(
            "ew1",
            WorkspaceSymbolItem(
                kind=SymbolKind.STR_KEY,
                name="OBJECT:HeroA",
                qualifier="",
                file_path="data\\str\\mod.str",
                entry_index=0,
            ),
        )
        ws_ctrl._on_editor_open_failed("nonexistent-key")

        # Stale IndexWorkspaceResult releases native documents immediately.
        state = ws_ctrl._states["ew1"]
        assert state.handle is not None
        stale_handle = state.handle
        ws_ctrl._on_index_succeeded(
            "wrong-job-id",
            IndexWorkspaceResult(
                workspace_id="ew1",
                generation=0,
                index=stale_handle,
                analysis=state.analysis,  # type: ignore[arg-type]
            ),
        )
        assert stale_handle.documents_released is True

        # Missing folder scan failure prunes recent workspaces cleanly.
        missing = tmp_path / "DoesNotExist"
        app_settings.add_recent_workspace(missing)
        ws_ctrl._pending_scans["bad-scan"] = (missing, None)
        ws_ctrl._on_scan_failed("bad-scan", ForgeError("Missing."))
        assert str(missing) not in app_settings.recent_workspaces

        ws_ctrl._pending_scans["cancel-scan"] = (mod_root, None)
        ws_ctrl._on_scan_cancelled("cancel-scan", "cancelled")

        # Pinned docks ignore sync_active_tab.
        prob_dock.set_pinned(True)
        ref_dock.set_pinned(True)
        ws_ctrl.sync_active_tab(tab)
        prob_dock.set_pinned(False)
        ref_dock.set_pinned(False)
        ws_ctrl._display_problems_for(None)
        ws_ctrl._display_problems_for("missing")
        ws_ctrl._display_references_for(None)
        ws_ctrl._display_references_for("missing")

        # Workspace job failure/cancel clear in-flight tracking cleanly.
        state.in_flight_job_id = "fail-ws-job"
        ws_ctrl._on_workspace_job_failed("fail-ws-job", ForgeError("boom"))
        assert state.in_flight_job_id is None
        state.in_flight_job_id = "cancel-ws-job"
        ws_ctrl._on_workspace_job_cancelled("cancel-ws-job", "cancelled")
        assert state.in_flight_job_id is None

        # Rejecting ResolveLoadOrderDialog returns cleanly without emitting.
        monkeypatch.setattr(
            ResolveLoadOrderDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Rejected),
        )
        ws_ctrl.prompt_resolve_load_order()

        # Submitting scan/index jobs when JobManager raises ForgeError fails cleanly.
        from lotm_forge.workers.job_manager import BaseJob, JobHandle

        def _boom(_job: BaseJob) -> JobHandle:
            raise ForgeError("queue full")

        from lotm_forge.workers.workspace_jobs import AnalyzeWorkspaceJob

        dummy_job = AnalyzeWorkspaceJob("ew1", state.generation, stale_handle)
        monkeypatch.setattr(manager, "submit", _boom)
        assert ws_ctrl.open_workspace_folder(tmp_path / "AnotherMod") is None
        assert ws_ctrl._track_and_submit(state, dummy_job, "analyze") is None
    finally:
        ws_ctrl.mark_closing()
        manager.shutdown()


def test_workspace_controller_navigation_queue_and_prompt_actions(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lotm.big import pack_to_memory

    from lotm_forge.core.errors import ForgeError
    from lotm_forge.core.pipeline import ArchiveOrigin, DiskOrigin
    from lotm_forge.core.workspace import (
        GameLoadOrderInfo,
        SymbolKind,
        WorkspaceSymbolItem,
    )
    from lotm_forge.ui.controllers.editor_controller import build_origin_key
    from lotm_forge.ui.dialogs import (
        FindSymbolResult,
        LoadOrderAction,
        ResolveLoadOrderDialog,
        ResolveLoadOrderDialogResult,
        SymbolAction,
    )
    from lotm_forge.workers.workspace_jobs import (
        AnalyzeWorkspaceResult,
        UpdateWorkspaceEntryResult,
    )

    mod_root = _create_mod_folder(tmp_path / "NavMod")
    big_path = tmp_path / "nav.big"
    big_path.write_bytes(
        pack_to_memory(
            {
                "data\\ini\\unit.ini": b"Object NavUnit\nEnd\n",
                "data\\str\\mod.str": b'OBJECT:NavUnit\n  "Nav"\nEnd\n',
            },
        ),
    )

    manager, _settings, editor_ctrl, _prob_dock, _ref_dock, ws_ctrl = _make_controller(
        qtbot,
    )
    session = BigArchiveSession(big_path)
    opened_overlays: list[object] = []
    ws_ctrl.open_overlay_archives_requested.connect(opened_overlays.append)
    try:
        ws_tab = WorkspaceFolderTab(
            mod_root,
            build_workspace_folder_tree(mod_root),
            manager,
            workspace_id="w_disk",
        )
        qtbot.addWidget(ws_tab)
        ws_ctrl.register_workspace("w_disk", ws_tab)

        arc_tab = ArchiveTab(
            session, build_archive_tree(session.get_entries()), manager
        )
        qtbot.addWidget(arc_tab)
        ws_ctrl.register_workspace("w_arc", arc_tab)

        # Calling prompt_find_symbol / trace_symbol before indexing starts index.
        ws_ctrl.prompt_find_symbol("w_disk")
        qtbot.waitUntil(
            lambda: (
                ws_ctrl.snapshot_for_workspace("w_disk") is not None
                and ws_ctrl._states["w_disk"].in_flight_job_id is None
            ),
            timeout=10_000,
        )
        ws_ctrl.trace_symbol("w_arc", "construct", "NavUnit")
        qtbot.waitUntil(
            lambda: (
                ws_ctrl._states["w_arc"].last_trace is not None
                and ws_ctrl._states["w_arc"].in_flight_job_id is None
            ),
            timeout=10_000,
        )

        # Navigating to archive entry (open async) and missing entry.
        opened: list[object] = []
        editor_ctrl.editor_opened.connect(opened.append)
        ws_ctrl._navigate_to_location("w_arc", "data\\ini\\unit.ini", line=1)
        qtbot.waitUntil(lambda: len(opened) == 1, timeout=5_000)
        ws_ctrl._navigate_to_location("w_arc", "data\\ini\\unit.ini", line=1)
        ws_ctrl._navigate_to_location("w_arc", "data\\ini\\does_not_exist.ini")
        ws_ctrl._navigate_to_location("w_disk", "..\\escape.ini")

        # Resolve workspace from ArchiveOrigin and DiskOrigin editors.
        ini_arc = opened[0]
        assert isinstance(ini_arc, IniEditorTab)
        assert ws_ctrl.resolve_workspace_for_widget(ini_arc) == "w_arc"

        ws_ctrl._navigate_to_location("w_disk", "data\\ini\\hero.ini", line=2)
        qtbot.waitUntil(lambda: len(opened) == 2, timeout=5_000)
        ini_disk = opened[1]
        assert isinstance(ini_disk, IniEditorTab)
        assert isinstance(ini_disk.origin, DiskOrigin)
        assert ws_ctrl.resolve_workspace_for_widget(ini_disk) == "w_disk"

        # Unrelated disk save outside workspace root is ignored cleanly.
        outside_file = tmp_path / "unrelated.ini"
        outside_file.write_text("Object X\nEnd\n", encoding="utf-8")
        ws_ctrl.on_document_saved(outside_file, b"Object X\nEnd\n")
        ws_ctrl.on_staged_entry_changed("unknown-ws", "a.ini", b"")

        # go_to_definition before analysis gives clean status and returns False.
        dummy_ws = WorkspaceFolderTab(
            mod_root,
            build_workspace_folder_tree(mod_root),
            manager,
            workspace_id="w_unanalyzed",
        )
        qtbot.addWidget(dummy_ws)
        ws_ctrl.register_workspace("w_unanalyzed", dummy_ws)
        assert ws_ctrl.go_to_definition("w_unanalyzed", "construct", "HeroA") is False
        ws_ctrl.unregister_workspace("w_unanalyzed")

        # Queue coalescing while a job is in flight + drain priority.
        state = ws_ctrl._states["w_disk"]
        state.in_flight_job_id = "busy"
        assert ws_ctrl.analyze_workspace("w_disk") is None
        assert state.pending_analyze is True
        ws_ctrl._queue_incremental_update(
            state,
            entry_name="data\\ini\\hero.ini",
            raw_bytes=b"Object HeroA\nEnd\n",
            archive_session=None,
        )
        assert len(state.pending_updates) == 1
        # Drain pending_updates -> pending_analyze -> pending_trace in order.
        state.in_flight_job_id = None
        state.pending_trace = _TraceRequest(kind="construct", query="HeroA")
        ws_ctrl._dispatch_next(state)
        qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)
        if state.pending_analyze:
            ws_ctrl._dispatch_next(state)
            qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)
        if state.pending_trace is not None:
            ws_ctrl._dispatch_next(state)
            qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)

        # Simulate stale analyze/update/trace completions -> ignored cleanly.
        assert state.analysis is not None
        ws_ctrl._on_analyze_succeeded(
            "wrong",
            AnalyzeWorkspaceResult("w_disk", state.generation, state.analysis),
        )
        ws_ctrl._on_update_succeeded(
            "wrong",
            UpdateWorkspaceEntryResult("w_disk", state.generation, state.analysis),
        )
        # Real update needing full re-index triggers _start_reindex.
        state.in_flight_job_id = "upd-reindex"
        ws_ctrl._on_update_succeeded(
            "upd-reindex",
            UpdateWorkspaceEntryResult(
                "w_disk",
                state.generation,
                None,
                needs_full_reindex=True,
            ),
        )
        qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)

        # FindSymbolDialog dispatching GO_TO_DEFINITION and FIND_REFERENCES.
        monkeypatch.setattr(
            FindSymbolDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Accepted),
        )
        for sym, action in (
            (
                WorkspaceSymbolItem(
                    SymbolKind.CONSTRUCT,
                    "HeroA",
                    "Object",
                    "data\\ini\\hero.ini",
                    line=2,
                ),
                SymbolAction.GO_TO_DEFINITION,
            ),
            (
                WorkspaceSymbolItem(
                    SymbolKind.DEFINE,
                    "HERO_COST",
                    "",
                    "data\\ini\\inc\\common.inc",
                    line=1,
                ),
                SymbolAction.FIND_REFERENCES,
            ),
            (
                WorkspaceSymbolItem(
                    SymbolKind.STR_KEY,
                    "OBJECT:HeroA",
                    "",
                    "data\\str\\mod.str",
                    entry_index=0,
                ),
                SymbolAction.FIND_REFERENCES,
            ),
            (
                WorkspaceSymbolItem(
                    SymbolKind.INCLUDE_FILE,
                    "common.inc",
                    "",
                    "data\\ini\\inc\\common.inc",
                ),
                SymbolAction.FIND_REFERENCES,
            ),
        ):
            result_obj = FindSymbolResult(sym, action)
            monkeypatch.setattr(
                FindSymbolDialog,
                "selected_result",
                lambda _self, r=result_obj: r,
            )
            ws_ctrl.prompt_find_symbol("w_disk")
            qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)

        # ResolveLoadOrderDialog accepted OPEN_OVERLAY emits archive paths.
        fake_order = GameLoadOrderInfo(
            executable=None,
            base_game_dir=tmp_path,
            mod_targets=(),
            layers=(),
            entries=(),
        )
        monkeypatch.setattr(
            ResolveLoadOrderDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Accepted),
        )
        monkeypatch.setattr(
            ResolveLoadOrderDialog,
            "dialog_result",
            lambda _self: ResolveLoadOrderDialogResult(
                load_order=fake_order,
                action=LoadOrderAction.OPEN_OVERLAY,
                target_dir=mod_root,
                archive_paths=(big_path,),
            ),
        )
        ws_ctrl.prompt_resolve_load_order()
        assert opened_overlays == [(big_path,)]

        # ResolveLoadOrderDialog accepted OPEN_WORKSPACE triggers folder scan.
        scans: list[object] = []
        ws_ctrl.workspace_folder_opened.connect(lambda p, t: scans.append((p, t)))
        other_mod = _create_mod_folder(tmp_path / "OtherMod")
        monkeypatch.setattr(
            ResolveLoadOrderDialog,
            "dialog_result",
            lambda _self: ResolveLoadOrderDialogResult(
                load_order=fake_order,
                action=LoadOrderAction.OPEN_WORKSPACE,
                target_dir=other_mod,
                archive_paths=(),
            ),
        )
        ws_ctrl.prompt_resolve_load_order()
        qtbot.waitUntil(lambda: len(scans) == 1, timeout=5_000)

        # Scope dialog: cancel is no-op; changing include_scripts only avoids reindex.
        from lotm_forge.core.workspace import WorkspaceScopeOptions

        monkeypatch.setattr(
            WorkspaceAnalysisDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Rejected),
        )
        ws_ctrl.prompt_scope_options("w_disk")

        monkeypatch.setattr(
            WorkspaceAnalysisDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Accepted),
        )
        monkeypatch.setattr(
            WorkspaceAnalysisDialog,
            "scope_options",
            lambda _self: WorkspaceScopeOptions(
                include_scripts=False,
                filter_pattern="*",
                include_archives=True,
            ),
        )
        gen_before = state.generation
        ws_ctrl.prompt_scope_options("w_disk")
        qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)
        assert state.generation == gen_before

        # Unregistering an ArchiveTab leaves w_disk open and refreshes docks.
        assert isinstance(
            ArchiveOrigin("w_arc", (big_path,), "nav", "a.ini", False),
            ArchiveOrigin,
        )
        ws_ctrl.unregister_workspace("w_arc")
        assert not ws_ctrl.is_indexed("w_arc")
        assert ws_ctrl.is_indexed("w_disk")

        # Extra defensive guards and branches.
        assert ws_ctrl.resolve_workspace_for_widget(ini_arc) is None
        assert ws_ctrl.go_to_definition("w_disk", "construct", "   ") is False
        ws_ctrl.prompt_find_symbol("missing-ws")
        ws_ctrl.prompt_scope_options("missing-ws")
        # FindSymbolDialog returning None or CONSTRUCT FIND_REFERENCES.
        monkeypatch.setattr(
            FindSymbolDialog,
            "exec",
            lambda _self: int(QDialog.DialogCode.Accepted),
        )
        monkeypatch.setattr(FindSymbolDialog, "selected_result", lambda _self: None)
        ws_ctrl.prompt_find_symbol("w_disk")
        construct_ref = FindSymbolResult(
            WorkspaceSymbolItem(
                SymbolKind.CONSTRUCT,
                "HeroA",
                "Object",
                "data\\ini\\hero.ini",
                line=2,
            ),
            SymbolAction.FIND_REFERENCES,
        )
        monkeypatch.setattr(
            FindSymbolDialog,
            "selected_result",
            lambda _self: construct_ref,
        )
        ws_ctrl.prompt_find_symbol("w_disk")
        qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)

        # ResolveLoadOrderDialog accepted with None result is a no-op.
        monkeypatch.setattr(
            ResolveLoadOrderDialog,
            "dialog_result",
            lambda _self: None,
        )
        ws_ctrl.prompt_resolve_load_order()

        # Navigate empty/root path and focus-editor pending nav consumption.
        ws_ctrl._navigate_to_location("w_disk", "")
        ws_ctrl._navigate_to_location("w_disk", "///")
        ws_ctrl._pending_nav[build_origin_key(ini_disk.origin)] = _PendingNavigation(
            workspace_id="w_disk",
            file_path="data\\ini\\hero.ini",
            line=1,
        )
        ws_ctrl._on_focus_editor_requested(ini_disk)

        # Non-result payload in _on_scan_succeeded and raw Exception in job_failed.
        ws_ctrl._pending_scans["bad-payload"] = (mod_root, None)
        ws_ctrl._on_scan_succeeded("bad-payload", object())
        state.in_flight_job_id = "raw-err"
        ws_ctrl._on_workspace_job_failed("raw-err", RuntimeError("raw boom"))
        assert state.in_flight_job_id is None

        ws_ctrl._on_transitive_toggled(True)
        ws_ctrl.sync_active_tab(None)
        ws_ctrl.on_document_saved(object(), b"")
        ws_ctrl._on_editor_opened(object())
        ws_ctrl._on_problem_activated("w_disk", object())
        ws_ctrl._on_declaration_activated("w_disk", object())
        ws_ctrl._on_reference_activated("w_disk", object())
        assert ws_ctrl._find_state_by_job_id("no-such-job") is None
        ws_ctrl._on_workspace_job_failed("no-such-job", ForgeError("x"))
        ws_ctrl._on_workspace_job_cancelled("no-such-job", "x")
        ws_ctrl._on_scan_succeeded("no-such-scan", object())
        ws_ctrl._on_scan_failed("no-such-scan", ForgeError("x"))
        ws_ctrl._on_scan_cancelled("no-such-scan", "x")
        ws_ctrl._on_index_succeeded("no-such-idx", object())
        ws_ctrl._on_analyze_succeeded("no-such-an", object())
        ws_ctrl._on_update_succeeded("no-such-up", object())
        ws_ctrl._on_trace_succeeded("no-such-tr", object())
        assert ws_ctrl.is_closing is False
        ws_ctrl.mark_closing()
        assert ws_ctrl.is_closing is True
        ws_ctrl.on_document_saved(mod_root / "data" / "ini" / "hero.ini", b"")
        assert ws_ctrl.analyze_workspace("w_disk") is None
        assert ws_ctrl.trace_symbol("w_disk", "construct", "HeroA") is None
    finally:
        ws_ctrl.mark_closing()
        manager.shutdown()
        session.close()


def test_workspace_controller_deferred_handle_release_refresh_cancel_and_reload(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from lotm_forge.core.errors import ForgeError
    from lotm_forge.workers.job_manager import BaseJob, JobHandle

    mod_root = _create_mod_folder(tmp_path / "RaceMod")
    manager, _settings, _editor_ctrl, prob_dock, _ref_dock, ws_ctrl = _make_controller(
        qtbot,
    )
    try:
        tab = WorkspaceFolderTab(
            mod_root,
            build_workspace_folder_tree(mod_root),
            manager,
            workspace_id="r1",
        )
        qtbot.addWidget(tab)
        ws_ctrl.register_workspace("r1", tab)
        ws_ctrl.analyze_workspace("r1")
        qtbot.waitUntil(
            lambda: (
                ws_ctrl.snapshot_for_workspace("r1") is not None
                and ws_ctrl._states["r1"].in_flight_job_id is None
            ),
            timeout=10_000,
        )
        state = ws_ctrl._states["r1"]
        assert state.handle is not None
        active_handle = state.handle

        # Differently cased saved path still resolves and updates cleanly on Windows.
        hero_path = mod_root / "data" / "ini" / "hero.ini"
        hero_alt = Path(str(hero_path).upper())
        fixed_bytes = (
            b'#include "inc/common.inc"\n'
            b"Object HeroA\n  BuildCost = 1\n  CommandSet = GoodCmdSet\nEnd\n"
        )
        hero_path.write_bytes(fixed_bytes)
        ws_ctrl.on_document_saved(hero_alt, fixed_bytes)
        qtbot.waitUntil(
            lambda: (
                (s := ws_ctrl.snapshot_for_workspace("r1")) is not None
                and s.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) == 0
            ),
            timeout=10_000,
        )

        # In-place reload marks stale and triggers full re-index.
        ws_ctrl.handle_workspace_reloaded("r1")
        assert prob_dock.is_stale is True
        qtbot.waitUntil(
            lambda: state.in_flight_job_id is None and not prob_dock.is_stale,
            timeout=10_000,
        )
        assert state.handle is not None
        reloaded_handle = state.handle

        # Active job keeps handle retired until job_finished emits.
        started = threading.Event()
        release = threading.Event()

        class _HeldJob(BaseJob):
            def __init__(self) -> None:
                super().__init__("held handle job")

            def execute(self) -> object:
                started.set()
                release.wait(timeout=5.0)
                return None

        held = _HeldJob()
        ws_ctrl._acquire_handle_ref(reloaded_handle, held.job_id)
        manager.submit(held)
        assert started.wait(timeout=5.0)

        # Even if reindex submit fails with ForgeError, held handle stays busy.
        def _fail_submit(_job: BaseJob) -> JobHandle:
            raise ForgeError("queue full")

        orig_submit = manager.submit
        monkeypatch.setattr(manager, "submit", _fail_submit)
        assert ws_ctrl.analyze_workspace("r1", force_reindex=True) is None
        assert ws_ctrl._is_handle_busy(reloaded_handle) is True
        assert ws_ctrl.analyze_workspace("r1") is None
        assert state.pending_analyze is True
        monkeypatch.setattr(manager, "submit", orig_submit)

        # Unregistering while job runs defers release_documents() until finished.
        ws_ctrl.unregister_workspace("r1")
        assert reloaded_handle.documents_released is False
        assert id(reloaded_handle) in ws_ctrl._retiring_handles
        release.set()
        qtbot.waitUntil(
            lambda: reloaded_handle.documents_released is True, timeout=5_000
        )
        assert active_handle.documents_released is True

        # Closing tab during refresh scan cancels/ignores replace_tree safely.
        tab2 = WorkspaceFolderTab(
            mod_root,
            build_workspace_folder_tree(mod_root),
            manager,
            workspace_id="r2",
        )
        qtbot.addWidget(tab2)
        ws_ctrl.register_workspace("r2", tab2)
        scan_handle = ws_ctrl.refresh_workspace_folder(tab2)
        assert scan_handle is not None
        ws_ctrl.unregister_workspace("r2")
        assert scan_handle.cancel_token.is_cancelled is True
        # Late _on_scan_succeeded for unregistered tab is ignored without crashing.
        from lotm_forge.workers.workspace_jobs import ScanWorkspaceFolderResult

        ws_ctrl._pending_scans["late"] = (mod_root, tab2)
        ws_ctrl._on_scan_succeeded(
            "late",
            ScanWorkspaceFolderResult(
                root_dir=mod_root,
                tree_root=build_workspace_folder_tree(mod_root),
            ),
        )
        # Additional defensive edges for reload, focus nav, and handle refs.
        ws_ctrl.handle_workspace_reloaded("missing-ws")
        ws_ctrl._on_focus_editor_requested(object())
        ws_ctrl._release_handle_ref("no-such-job")
        ws_ctrl._on_job_finished("no-such-job")
        ws_ctrl._on_scan_failed("missing-scan", ForgeError("x"))
        ws_ctrl._on_scan_cancelled("missing-scan", "x")
        ws_ctrl.on_staged_entry_changed("r1", "a.ini", None)
    finally:
        ws_ctrl.mark_closing()
        manager.shutdown()
        ws_ctrl.release_retired_handles()


def test_workspace_controller_navigation_concurrency_and_index_queueing(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lotm.big import pack_to_memory

    from lotm_forge.core.pipeline import DiskOrigin
    from lotm_forge.ui.controllers.workspace_controller import _TraceRequest

    mod_root = _create_mod_folder(tmp_path / "AuditMod")
    (mod_root / "data" / "shared.inc").write_text(
        "#define SHARED_VAL 42\n",
        encoding="utf-8",
    )
    (mod_root / "extra.big").write_bytes(
        pack_to_memory({"data/ini/extra.ini": b"Object ExtraUnit\nEnd\n"}),
    )

    manager, _settings, editor_ctrl, _prob_dock, ref_dock, ws_ctrl = _make_controller(
        qtbot,
    )
    opened: list[object] = []
    statuses: list[str] = []
    editor_ctrl.editor_opened.connect(opened.append)
    ws_ctrl.status_message.connect(lambda msg, _ms: statuses.append(msg))
    try:
        tab = WorkspaceFolderTab(
            mod_root,
            build_workspace_folder_tree(mod_root),
            manager,
            workspace_id="a1",
        )
        qtbot.addWidget(tab)
        ws_ctrl.register_workspace("a1", tab)

        # Disk save during initial index (handle is None) is queued, not dropped.
        state = ws_ctrl._states["a1"]
        state.in_flight_kind = "index"
        state.in_flight_job_id = "idx-job"
        hero_path = mod_root / "data" / "ini" / "hero.ini"
        ws_ctrl.on_document_saved(hero_path, b"Object HeroA\nEnd\n")
        assert "data\\ini\\hero.ini" in state.pending_updates
        state.pending_updates.clear()

        # Bulk staged discard during initial index sets pending_reindex.
        ws_ctrl.on_staged_entry_changed("a1", "data\\ini\\hero.ini", b"Object X\nEnd\n")
        assert "data\\ini\\hero.ini" in state.pending_updates
        ws_ctrl.on_staged_entry_changed("a1", "", None)
        assert state.pending_reindex is True
        assert state.pending_updates == {}
        state.pending_reindex = False
        state.in_flight_kind = None
        state.in_flight_job_id = None

        # Include escape path through virtual_root is refused cleanly.
        orig_sc = state.scope
        state.scope = orig_sc.__class__(virtual_root="data/ini")
        assert ws_ctrl.go_to_definition("a1", "include", "../../../escape.inc") is False
        state.scope = orig_sc

        # Now run a real index+analyze.
        ws_ctrl.analyze_workspace("a1")
        qtbot.waitUntil(
            lambda: (
                ws_ctrl.snapshot_for_workspace("a1") is not None
                and state.in_flight_job_id is None
            ),
            timeout=10_000,
        )

        # Relative and parent-relative #include resolve from nested hero.ini.
        assert (
            ws_ctrl.go_to_definition(
                "a1",
                "include",
                "inc/common.inc",
                source_path="data\\ini\\hero.ini",
            )
            is True
        )
        qtbot.waitUntil(lambda: len(opened) == 1, timeout=5_000)
        assert isinstance(opened[0], IniEditorTab)
        assert opened[0].origin == DiskOrigin(
            (mod_root / "data" / "ini" / "inc" / "common.inc").resolve(),
        )
        assert (
            ws_ctrl.go_to_definition(
                "a1",
                "include",
                "../shared.inc",
                source_path="data\\ini\\hero.ini",
            )
            is True
        )
        qtbot.waitUntil(lambda: len(opened) == 2, timeout=5_000)
        assert isinstance(opened[1], IniEditorTab)
        assert opened[1].origin == DiskOrigin(
            (mod_root / "data" / "shared.inc").resolve(),
        )
        assert (
            ws_ctrl.go_to_definition(
                "a1",
                "include",
                "../../../escape.inc",
                source_path="data\\ini\\hero.ini",
            )
            is False
        )

        # Unqualified "construct" falls back to DEFINE symbol lookup.
        assert ws_ctrl.go_to_definition("a1", "construct", "HERO_COST") is True

        # Navigating to entry inside nested extra.big reports archive status
        # instead of calling open_disk_file and raising an error dialog.
        statuses.clear()
        opened_before_f3 = len(opened)
        ws_ctrl._navigate_to_location("a1", "data\\ini\\extra.ini")
        assert any("extra.big" in msg for msg in statuses)
        assert len(opened) == opened_before_f3
        assert tab.selected_node is not None and tab.selected_node.name == "extra.big"
        statuses.clear()
        ws_ctrl._navigate_to_location("a1", "data\\ini\\gone.ini")
        assert any("not found" in msg for msg in statuses)

        # Indexed include edge returns resolved_path directly; unindexed
        # fallback resolves against source_path and virtual_root.
        from lotm_forge.core.workspace import WorkspaceScopeOptions

        assert ws_ctrl._resolve_include_target(
            state, "inc/common.inc", "data\\ini\\hero.ini"
        ) in {"data/ini/inc/common.inc", "data\\ini\\inc\\common.inc"}
        # Edge lookup with no matching raw_path falls through to directory join.
        assert (
            ws_ctrl._resolve_include_target(
                state, "inc/other.inc", "data\\ini\\hero.ini"
            )
            == "data\\ini\\inc\\other.inc"
        )
        # Missing source_archive lookup when handle is busy returns None cleanly.
        assert state.handle is not None
        ws_ctrl._acquire_handle_ref(state.handle, "busy-lookup")
        assert (
            ws_ctrl._find_nested_archive_source(state, "data\\ini\\extra.ini") is None
        )
        ws_ctrl._release_handle_ref("busy-lookup")
        assert ws_ctrl._find_nested_archive_source(state, "") is None

        # ForgeError from list_entries / list_includes_for degrades gracefully.
        from lotm_forge.core.errors import ForgeError

        def _fail_entries(_h: object) -> tuple[()]:
            raise ForgeError("entries boom")

        def _fail_includes(*_a: object, **_kw: object) -> tuple[()]:
            raise ForgeError("includes boom")

        with monkeypatch.context() as mp:
            mp.setattr(ws_ctrl._service, "list_entries", _fail_entries)
            assert (
                ws_ctrl._find_nested_archive_source(state, "data\\ini\\extra.ini")
                is None
            )
            mp.setattr(ws_ctrl._service, "list_includes_for", _fail_includes)
            assert (
                ws_ctrl._resolve_include_target(
                    state, "inc/common.inc", "data\\ini\\hero.ini"
                )
                == "data\\ini\\inc\\common.inc"
            )

        orig_scope = state.scope
        orig_handle = state.handle
        state.handle = None
        assert ws_ctrl._resolve_include_target(state, "   ", "") is None
        assert (
            ws_ctrl._resolve_include_target(
                state, "inc/common.inc", "data\\ini\\hero.ini"
            )
            == "data\\ini\\inc\\common.inc"
        )
        assert (
            ws_ctrl._resolve_include_target(
                state, "../../../bad.inc", "data\\ini\\hero.ini"
            )
            is None
        )
        state.scope = WorkspaceScopeOptions(virtual_root="data/ini")
        assert (
            ws_ctrl._resolve_include_target(state, "inc/common.inc", "")
            == "data\\ini\\inc\\common.inc"
        )
        assert ws_ctrl._resolve_include_target(state, "../../../bad.inc", "") is None
        state.scope = orig_scope
        assert ws_ctrl._resolve_include_target(state, "data/ini/a.inc", "") == (
            "data\\ini\\a.inc"
        )
        assert ws_ctrl._resolve_include_target(state, "../bad.inc", "") is None
        state.handle = orig_handle

        # _dispatch_next drains pending_reindex before pending_updates.
        state.pending_reindex = True
        ws_ctrl._dispatch_next(state)
        qtbot.waitUntil(lambda: state.in_flight_job_id is None, timeout=10_000)
        assert state.pending_reindex is False

        # _on_transitive_toggled queues when handle is busy and skips when closing.
        assert state.handle is not None
        ref_dock.set_current_workspace("a1")
        state.last_trace_request = _TraceRequest(
            kind="include",
            query="inc/common.inc",
            transitive=False,
        )
        state.in_flight_job_id = None
        ws_ctrl._acquire_handle_ref(state.handle, "busy-ref")
        ws_ctrl._on_transitive_toggled(True)
        assert state.pending_trace is not None
        assert state.pending_trace.transitive is True
        ws_ctrl._release_handle_ref("busy-ref")

        state.pending_trace = None
        ws_ctrl.mark_closing()
        ws_ctrl._on_transitive_toggled(False)
        assert state.pending_trace is None
    finally:
        ws_ctrl.mark_closing()
        manager.shutdown()
        ws_ctrl.release_retired_handles()
