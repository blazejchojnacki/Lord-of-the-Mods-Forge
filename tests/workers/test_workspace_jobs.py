"""
@file tests/workers/test_workspace_jobs.py
@brief Headless pytest-qt concurrency and contract tests for workspace_jobs.py.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, cast

from lotm.big import pack_to_memory
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from lotm_forge.core.errors import (
    ForgeError,
    WorkspaceError,
)
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    BigArchiveSession,
    PreviewPayload,
    ProgressInfo,
)
from lotm_forge.core.workspace import (
    ProblemCategory,
    WorkspaceAnalysisSnapshot,
    WorkspaceIndexHandle,
    WorkspaceIndexService,
    WorkspaceProgressCallback,
    WorkspaceScopeOptions,
)
from lotm_forge.workers.job_manager import BaseJob, JobCategory, JobManager
from lotm_forge.workers.workspace_jobs import (
    AnalyzeWorkspaceJob,
    AnalyzeWorkspaceResult,
    IndexWorkspaceJob,
    IndexWorkspaceResult,
    ReadDiskPreviewJob,
    ReadDiskPreviewResult,
    ResolveGameLoadOrderJob,
    ResolveGameLoadOrderResult,
    ScanWorkspaceFolderJob,
    ScanWorkspaceFolderResult,
    TraceKind,
    TraceUsageJob,
    TraceUsageResult,
    UpdateWorkspaceEntryJob,
    UpdateWorkspaceEntryResult,
)


def _run_job(qtbot: QtBot, manager: JobManager, job: BaseJob) -> tuple[str, Any]:
    """Submit `job` and wait via QueuedConnection for succeeded/failed/cancelled."""
    outcome: list[tuple[str, Any]] = []
    done = threading.Event()

    def _on_ok(_jid: str, result: object) -> None:
        outcome.append(("ok", result))
        done.set()

    def _on_fail(_jid: str, error: ForgeError) -> None:
        outcome.append(("fail", error))
        done.set()

    def _on_cancel(_jid: str, reason: str) -> None:
        outcome.append(("cancel", reason))
        done.set()

    job.signals.succeeded.connect(_on_ok, Qt.ConnectionType.QueuedConnection)
    job.signals.failed.connect(_on_fail, Qt.ConnectionType.QueuedConnection)
    job.signals.cancelled.connect(_on_cancel, Qt.ConnectionType.QueuedConnection)
    manager.submit(job)
    qtbot.waitUntil(done.is_set, timeout=5000)
    assert len(outcome) == 1
    return outcome[0]


def _make_sample_mod_dir(root: Path) -> Path:
    """Create a minimal INI/INC/STR sample mod directory under `root`."""
    ini_dir = root / "data" / "ini"
    inc_dir = ini_dir / "includes"
    str_dir = root / "data" / "str"
    ini_dir.mkdir(parents=True)
    inc_dir.mkdir(parents=True)
    str_dir.mkdir(parents=True)
    (inc_dir / "common.inc").write_text("#define HP_VAL 100\n", encoding="utf-8")
    (ini_dir / "unit.ini").write_text(
        '#include "includes/common.inc"\n'
        "Object HeroA\n"
        "    MaxHealth = HP_VAL\n"
        "    CommandSet = MissingCmd\n"
        "End\n",
        encoding="utf-8",
    )
    (str_dir / "lotr.str").write_text(
        'OBJECT:HeroA\n"Hero A"\nEnd\n',
        encoding="utf-8",
    )
    return root


def test_scan_workspace_folder_job_happy_cancel_and_missing(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    mod_dir = _make_sample_mod_dir(tmp_path / "mod")
    manager = JobManager()
    try:
        scan = ScanWorkspaceFolderJob(mod_dir)
        assert scan.root_dir == mod_dir
        assert scan.category is JobCategory.USER
        status, result = _run_job(qtbot, manager, scan)
        assert status == "ok"
        assert isinstance(result, ScanWorkspaceFolderResult)
        assert result.tree_root.file_count == 3

        cancelled = ScanWorkspaceFolderJob(mod_dir)
        cancelled.cancel()
        status_c, _ = _run_job(qtbot, manager, cancelled)
        assert status_c == "cancel"

        missing = ScanWorkspaceFolderJob(tmp_path / "does_not_exist")
        status_m, err = _run_job(qtbot, manager, missing)
        assert status_m == "fail"
        assert isinstance(err, WorkspaceError)
    finally:
        manager.shutdown()


def test_read_disk_preview_job_prepare_cancel_and_missing(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    ini_file = tmp_path / "unit.ini"
    ini_file.write_bytes(b"Object A\nEnd\n")
    manager = JobManager()
    try:
        plain = ReadDiskPreviewJob(ini_file, "unit.ini", 1024)
        assert plain.entry_name == "unit.ini"
        assert plain.category is JobCategory.BACKGROUND
        status, result = _run_job(qtbot, manager, plain)
        assert status == "ok"
        assert isinstance(result, ReadDiskPreviewResult)
        assert result.payload.data == b"Object A\nEnd\n"
        assert result.prepared is None

        seen_entries: list[ArchiveEntryInfo] = []

        def _prepare(entry: ArchiveEntryInfo, payload: PreviewPayload) -> str:
            seen_entries.append(entry)
            return payload.data.decode("utf-8").upper()

        prepared_job = ReadDiskPreviewJob(
            ini_file,
            "data\\unit.ini",
            1024,
            prepare_fn=_prepare,
        )
        status_p, res_p = _run_job(qtbot, manager, prepared_job)
        assert status_p == "ok"
        assert isinstance(res_p, ReadDiskPreviewResult)
        assert res_p.prepared == "OBJECT A\nEND\n"
        assert seen_entries[0].name == "data\\unit.ini"

        # Cancel inside prepare_fn rejects the prepared result cleanly.
        def _cancel_prepare(
            _entry: ArchiveEntryInfo,
            _payload: PreviewPayload,
        ) -> str:
            cancel_job.cancel()
            return "late"

        cancel_job = ReadDiskPreviewJob(
            ini_file,
            "unit.ini",
            1024,
            prepare_fn=_cancel_prepare,
        )
        status_cancel, _ = _run_job(qtbot, manager, cancel_job)
        assert status_cancel == "cancel"

        missing_job = ReadDiskPreviewJob(tmp_path / "absent.ini", "absent.ini", 64)
        status_err, err = _run_job(qtbot, manager, missing_job)
        assert status_err == "fail"
        assert isinstance(err, WorkspaceError)
    finally:
        manager.shutdown()


def test_index_workspace_job_disk_archive_overlay_and_lease_deferral(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    mod_dir = _make_sample_mod_dir(tmp_path / "mod")
    base_arc = tmp_path / "01_base.big"
    patch_arc = tmp_path / "02_patch.big"
    base_arc.write_bytes(
        pack_to_memory({"data/ini/unit.ini": b"Object A\nEnd\n"}),
    )
    patch_arc.write_bytes(
        pack_to_memory({"data/ini/unit.ini": b"Object A\n    Side = Elves\nEnd\n"}),
    )

    manager = JobManager()
    try:
        # Disk folder with throttled progress telemetry.
        progress_events: list[ProgressInfo] = []
        disk_job = IndexWorkspaceJob("ws-disk", 1, mod_dir)
        assert disk_job.workspace_id == "ws-disk"
        assert disk_job.generation == 1

        def _on_progress(_jid: str, info: ProgressInfo) -> None:
            progress_events.append(info)

        disk_job.signals.progress.connect(
            _on_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        status, res = _run_job(qtbot, manager, disk_job)
        assert status == "ok"
        assert isinstance(res, IndexWorkspaceResult)
        assert res.workspace_id == "ws-disk"
        assert res.generation == 1
        assert res.analysis.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1
        assert len(progress_events) >= 1

        # Archive + staged override reflected in analysis while session stays open.
        with BigArchiveSession(base_arc) as arc:
            arc_job = IndexWorkspaceJob(
                "ws-arc",
                2,
                arc,
                overrides={
                    "data\\ini\\unit.ini": (
                        b"Object A\n    CommandSet = StagedMissing\nEnd\n"
                    ),
                },
            )
            status_a, res_a = _run_job(qtbot, manager, arc_job)
            assert status_a == "ok"
            assert isinstance(res_a, IndexWorkspaceResult)
            assert arc.closed is False
            assert res_a.analysis.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1

        # Session lease defers close_session_when_idle until IndexWorkspaceJob exits.
        started = threading.Event()
        release = threading.Event()
        real_service = WorkspaceIndexService()

        class _BlockingService(WorkspaceIndexService):
            def build_index(self, *args: Any, **kwargs: Any) -> WorkspaceIndexHandle:
                started.set()
                release.wait(timeout=5.0)
                return real_service.build_index(*args, **kwargs)

        ov = BigOverlaySession.from_archives([base_arc, patch_arc])
        ov_job = IndexWorkspaceJob("ws-ov", 3, ov, service=_BlockingService())
        done = threading.Event()
        ov_job.signals.finished.connect(
            lambda _jid: done.set(),
            Qt.ConnectionType.QueuedConnection,
        )
        manager.submit(ov_job)
        try:
            assert started.wait(timeout=5.0)
            assert manager.request_close_session(ov) is False
            assert ov.closed is False
        finally:
            release.set()
        qtbot.waitUntil(done.is_set, timeout=5000)
        qtbot.waitUntil(lambda: ov.closed, timeout=5000)
    finally:
        manager.shutdown()


def test_index_workspace_job_releases_handle_on_cancel_after_build(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    mod_dir = _make_sample_mod_dir(tmp_path / "mod")
    real_service = WorkspaceIndexService()
    created_handles: list[WorkspaceIndexHandle] = []
    job_ref: list[IndexWorkspaceJob] = []

    class _CancelOnAnalyzeService(WorkspaceIndexService):
        def build_index(self, *args: Any, **kwargs: Any) -> WorkspaceIndexHandle:
            handle = real_service.build_index(*args, **kwargs)
            created_handles.append(handle)
            job_ref[0].cancel()
            return handle

        def analyze(
            self,
            handle: WorkspaceIndexHandle,
            *,
            scope: WorkspaceScopeOptions | None = None,
            progress_callback: WorkspaceProgressCallback | None = None,
        ) -> WorkspaceAnalysisSnapshot:
            raise AssertionError("analyze should not run after cancellation")

    manager = JobManager()
    try:
        job = IndexWorkspaceJob("ws-c", 1, mod_dir, service=_CancelOnAnalyzeService())
        job_ref.append(job)
        status, _ = _run_job(qtbot, manager, job)
        assert status == "cancel"
        assert len(created_handles) == 1
        assert created_handles[0].documents_released is True
    finally:
        manager.shutdown()


def test_update_workspace_entry_job_update_unstage_and_fallbacks(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    arc_path = tmp_path / "base.big"
    arc_path.write_bytes(
        pack_to_memory(
            {
                "data/ini/unit.ini": b"Object A\n    Side = Men\nEnd\n",
            },
        ),
    )
    service = WorkspaceIndexService()
    manager = JobManager()
    try:
        with BigArchiveSession(arc_path) as arc:
            handle = service.build_index(arc)
            # Incremental staged bytes introduce a missing CommandSet.
            upd_job = UpdateWorkspaceEntryJob(
                "ws-arc",
                4,
                handle,
                "data\\ini\\unit.ini",
                b"Object A\n    CommandSet = StagedMissing\nEnd\n",
            )
            assert upd_job.workspace_id == "ws-arc"
            assert upd_job.generation == 4
            assert upd_job.category is JobCategory.BACKGROUND
            status, res = _run_job(qtbot, manager, upd_job)
            assert status == "ok"
            assert isinstance(res, UpdateWorkspaceEntryResult)
            assert res.needs_full_reindex is False
            assert res.analysis is not None
            assert res.analysis.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1

            # Single-entry unstage restores original archive bytes via session lease.
            restore_job = UpdateWorkspaceEntryJob(
                "ws-arc",
                5,
                handle,
                "data\\ini\\unit.ini",
                None,
                archive_session=arc,
            )
            status_r, res_r = _run_job(qtbot, manager, restore_job)
            assert status_r == "ok"
            assert isinstance(res_r, UpdateWorkspaceEntryResult)
            assert res_r.needs_full_reindex is False
            assert res_r.analysis is not None
            assert res_r.analysis.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) == 0

            # Missing base entry on unstage requests full re-index.
            missing_restore = UpdateWorkspaceEntryJob(
                "ws-arc",
                6,
                handle,
                "data\\ini\\added_only.ini",
                None,
                archive_session=arc,
            )
            status_m, res_m = _run_job(qtbot, manager, missing_restore)
            assert status_m == "ok"
            assert isinstance(res_m, UpdateWorkspaceEntryResult)
            assert res_m.needs_full_reindex is True
            assert res_m.analysis is None

            # Absent archive_session on unstage requests full re-index.
            no_sess = UpdateWorkspaceEntryJob(
                "ws-arc",
                7,
                handle,
                "data\\ini\\unit.ini",
                None,
            )
            status_ns, res_ns = _run_job(qtbot, manager, no_sess)
            assert status_ns == "ok"
            assert isinstance(res_ns, UpdateWorkspaceEntryResult)
            assert res_ns.needs_full_reindex is True

            # Truncated payload on unstage requests full re-index.
            class _TruncatedSession:
                closed = False
                source_label = "trunc.big"

                def read_preview(self, _name: str, _cap: int) -> PreviewPayload:
                    return PreviewPayload(data=b"abc", total_size=999, truncated=True)

            trunc_job = UpdateWorkspaceEntryJob(
                "ws-arc",
                8,
                handle,
                "data\\ini\\unit.ini",
                None,
                archive_session=cast(BigArchiveSession, _TruncatedSession()),
            )
            status_t, res_t = _run_job(qtbot, manager, trunc_job)
            assert status_t == "ok"
            assert isinstance(res_t, UpdateWorkspaceEntryResult)
            assert res_t.needs_full_reindex is True

            # Released handle fails cleanly with WorkspaceError.
            handle.release_documents()
            released_job = UpdateWorkspaceEntryJob(
                "ws-arc",
                9,
                handle,
                "data\\ini\\unit.ini",
                b"Object A\nEnd\n",
            )
            status_rel, err_rel = _run_job(qtbot, manager, released_job)
            assert status_rel == "fail"
            assert isinstance(err_rel, WorkspaceError)
    finally:
        manager.shutdown()


def test_analyze_trace_and_load_order_jobs(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    mod_dir = _make_sample_mod_dir(tmp_path / "mod")
    service = WorkspaceIndexService()
    handle = service.build_index(mod_dir)
    manager = JobManager()
    try:
        analyze_job = AnalyzeWorkspaceJob("ws-1", 10, handle)
        assert analyze_job.workspace_id == "ws-1"
        assert analyze_job.generation == 10
        status_a, res_a = _run_job(qtbot, manager, analyze_job)
        assert status_a == "ok"
        assert isinstance(res_a, AnalyzeWorkspaceResult)
        assert res_a.analysis.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1

        for kind, query in (
            ("construct", "HeroA"),
            ("str", "OBJECT:HeroA"),
            ("include", "includes/common.inc"),
            ("define", "HP_VAL"),
        ):
            t_job = TraceUsageJob(
                "ws-1",
                11,
                handle,
                cast(TraceKind, kind),
                query,
                transitive=True,
            )
            assert t_job.workspace_id == "ws-1"
            assert t_job.generation == 11
            status_t, res_t = _run_job(qtbot, manager, t_job)
            assert status_t == "ok"
            assert isinstance(res_t, TraceUsageResult)
            assert len(res_t.report.hits) >= 1

        bad_trace = TraceUsageJob(
            "ws-1",
            12,
            handle,
            cast(TraceKind, "unknown_kind"),
            "x",
        )
        status_bt, err_bt = _run_job(qtbot, manager, bad_trace)
        assert status_bt == "fail"
        assert isinstance(err_bt, WorkspaceError)

        # ResolveGameLoadOrderJob happy path, cancel, and error.
        game_dir = tmp_path / "bfme"
        game_dir.mkdir()
        exe = game_dir / "lotrbfme2.exe"
        exe.write_bytes(b"MZ")
        (game_dir / "INI.big").write_bytes(
            pack_to_memory({"a.ini": b"Object A\nEnd\n"})
        )
        lo_job = ResolveGameLoadOrderJob([str(exe)])
        status_lo, res_lo = _run_job(qtbot, manager, lo_job)
        assert status_lo == "ok"
        assert isinstance(res_lo, ResolveGameLoadOrderResult)
        assert res_lo.load_order.base_game_dir == game_dir.resolve()

        cancelled_lo = ResolveGameLoadOrderJob([str(exe)])
        cancelled_lo.cancel()
        status_loc, _ = _run_job(qtbot, manager, cancelled_lo)
        assert status_loc == "cancel"

        bad_lo = ResolveGameLoadOrderJob([str(exe), "-mod"])
        status_lob, err_lob = _run_job(qtbot, manager, bad_lo)
        assert status_lob == "fail"
        assert isinstance(err_lob, WorkspaceError)
    finally:
        manager.shutdown()
