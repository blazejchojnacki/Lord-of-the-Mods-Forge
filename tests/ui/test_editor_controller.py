"""
@file tests/ui/test_editor_controller.py
@brief Headless pytest-qt tests for EditorController open/save/stage/export flows.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from lotm_forge.core.ini_document import IniDocumentSession
from lotm_forge.core.pipeline import ArchiveOrigin, DiskOrigin, StagedEntry
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.controllers.editor_controller import (
    EditorController,
    build_origin_key,
)
from lotm_forge.ui.dialogs.export_staged_patch_dialog import (
    ExportStagedPatchDialog,
    ExportStagedPatchRequest,
)
from lotm_forge.ui.views.ini_editor_tab import IniEditorTab
from lotm_forge.ui.views.str_editor_tab import StrEditorTab
from lotm_forge.workers.job_manager import JobManager


class _FakeEditorArchiveSession:
    """Minimal ArchiveSessionProtocol returning in-memory config bytes."""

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


def test_build_origin_key_disk_and_archive_isolation(tmp_path: Path) -> None:
    p1 = tmp_path / "Weapon.INI"
    p2 = tmp_path / "weapon.ini"
    assert build_origin_key(DiskOrigin(p1)) == build_origin_key(DiskOrigin(p2))

    a1 = ArchiveOrigin("ws-1", (tmp_path / "a.big",), "a.big", r"data\ini\w.ini", False)
    a2 = ArchiveOrigin("ws-2", (tmp_path / "a.big",), "a.big", r"data\ini\w.ini", False)
    assert build_origin_key(a1) != build_origin_key(a2)


def test_editor_controller_disk_open_dedup_save_copy_and_write_guard(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_file = tmp_path / "weapon.ini"
    ini_file.write_bytes(b"Weapon Sword\n    Damage = 10\nEnd\n")
    str_file = tmp_path / "lotr.str"
    str_file.write_bytes(b'MISC:Key\n"Value"\nEND\n')

    settings = AppSettings()
    manager = JobManager(max_threads=1)
    guard = WritePathGuard()
    ctrl = EditorController(settings, manager, guard)

    opened: list[object] = []
    focused: list[object] = []
    statuses: list[tuple[str, int]] = []
    ctrl.editor_opened.connect(opened.append)
    ctrl.focus_editor_requested.connect(focused.append)
    ctrl.status_message.connect(lambda m, t: statuses.append((m, t)))

    try:
        # Unsupported extension is rejected without submitting a job.
        assert ctrl.open_disk_file(tmp_path / "model.w3d") is None
        assert any("Unsupported" in msg for msg, _t in statuses)

        # Open INI from disk.
        with qtbot.waitSignal(ctrl.editor_opened, timeout=5_000):
            assert ctrl.open_disk_file(ini_file) is not None
        assert len(opened) == 1
        ini_tab = opened[0]
        assert isinstance(ini_tab, IniEditorTab)
        qtbot.addWidget(ini_tab)
        assert str(ini_file) in settings.recent_config_files

        # Re-opening the same file deduplicates and emits focus_editor_requested.
        assert ctrl.open_disk_file(ini_file) is None
        assert focused == [ini_tab]

        # Open STR from disk, edit, and save atomically to disk.
        with qtbot.waitSignal(ctrl.editor_opened, timeout=5_000):
            assert ctrl.open_disk_file(str_file) is not None
        str_tab = opened[1]
        assert isinstance(str_tab, StrEditorTab)
        qtbot.addWidget(str_tab)
        str_tab.select_source_row(0)
        str_tab._text_edit.setPlainText("Updated Value")
        str_tab._on_apply_entry()
        str_cb: list[bool] = []
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert ctrl.save_or_stage(str_tab, on_complete=str_cb.append) is True
        assert str_cb == [True]
        assert str_tab.is_dirty is False
        assert b"Updated Value" in str_file.read_bytes()

        # prompt_open_config_paths forwards selected paths from QFileDialog.
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileNames",
            staticmethod(lambda *_args, **_kw: ([str(ini_file)], "")),
        )
        assert ctrl.prompt_open_config_paths() == [ini_file]

        # Opening a missing disk file emits error dialog via _on_open_failed.
        missing_errors: list[str] = []
        monkeypatch.setattr(
            ctrl,
            "_show_error",
            lambda title, exc: missing_errors.append(f"{title}:{exc.user_message}"),
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            ctrl.open_disk_file(tmp_path / "does_not_exist.ini")
        assert len(missing_errors) == 1

        # Edit INI and save atomically to disk with on_complete callback.
        ini_tab.select_path((0, 0))
        ini_tab._stmt_value.setText("250")
        ini_tab._apply_statement_inspector()
        assert ini_tab.is_dirty is True

        callbacks: list[bool] = []
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert ctrl.save_or_stage(ini_tab, on_complete=callbacks.append) is True
        assert callbacks == [True]
        assert ini_tab.is_dirty is False
        assert b"250" in ini_file.read_bytes()

        # Overlapping WritePathGuard lease blocks save and invokes on_complete(False).
        error_boxes: list[str] = []
        monkeypatch.setattr(
            ctrl,
            "_show_error",
            lambda title, exc: error_boxes.append(f"{title}:{exc.user_message}"),
        )
        blocker_lease = guard.acquire_write(ini_file, kind="file", description="other")
        blocked_cb: list[bool] = []
        try:
            assert ctrl.save_or_stage(ini_tab, on_complete=blocked_cb.append) is False
            assert blocked_cb == [False]
            assert len(error_boxes) == 1
        finally:
            guard.release_write(blocker_lease)

        # Save Copy As (cancelled vs accepted).
        copy_target = tmp_path / "weapon_copy.ini"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_args, **_kw: ("", "")),
        )
        cancel_cb: list[bool] = []
        assert ctrl.save_copy_as(ini_tab, on_complete=cancel_cb.append) is False
        assert cancel_cb == [False]

        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_args, **_kw: (str(copy_target), "")),
        )
        copy_cb: list[bool] = []
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert ctrl.save_copy_as(ini_tab, on_complete=copy_cb.append) is True
        assert copy_cb == [True]
        assert copy_target.is_file()

        ctrl.unregister_editor(ini_tab)
        ctrl.unregister_editor(str_tab)
    finally:
        for tab in opened:
            if isinstance(tab, (IniEditorTab, StrEditorTab)):
                tab.cancel_pending_work()
        manager.shutdown()


def test_editor_controller_archive_staging_noop_unstage_cp1252_and_detach(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    big_path = tmp_path / "ini.big"
    big_path.write_bytes(b"BIGF")
    orig_ini = b'Object Hero\n    DisplayName = "Gondor"\nEnd\n'
    session = _FakeEditorArchiveSession(
        big_path,
        {r"data\ini\hero.ini": orig_ini},
    )
    entry = ArchiveEntryInfo(r"data\ini\hero.ini", len(orig_ini), 0)

    settings = AppSettings()
    manager = JobManager(max_threads=1)
    guard = WritePathGuard()
    ctrl = EditorController(settings, manager, guard)

    opened: list[object] = []
    store_events: list[tuple[str, int, int]] = []
    ctrl.editor_opened.connect(opened.append)
    ctrl.staged_store_changed.connect(
        lambda ws, count, size: store_events.append((ws, count, size)),
    )

    try:
        # Open archive entry.
        with qtbot.waitSignal(ctrl.editor_opened, timeout=5_000):
            assert (
                ctrl.open_archive_entry(
                    "ws-a",
                    session,
                    entry,
                    source_archives=(big_path,),
                    source_label="ini.big",
                    is_overlay=False,
                )
                is not None
            )
        tab = opened[0]
        assert isinstance(tab, IniEditorTab)
        qtbot.addWidget(tab)

        # Modify and stage into StagedPatchStore.
        tab.select_path((0, 0))
        tab._stmt_value.setText('"Rohan"')
        tab._apply_statement_inspector()
        assert ctrl.save_or_stage(tab) is True
        assert tab.is_dirty is False
        assert ctrl.staged_count("ws-a") == 1
        assert store_events[-1][0] == "ws-a"
        assert store_events[-1][1] == 1

        # Re-opening a staged archive entry after closing loads staged bytes
        # while retaining original_bytes for Revert to Original.
        ctrl.unregister_editor(tab)
        tab.cancel_pending_work()
        with qtbot.waitSignal(ctrl.editor_opened, timeout=5_000):
            ctrl.open_archive_entry(
                "ws-a",
                session,
                entry,
                source_archives=(big_path,),
                source_label="ini.big",
                is_overlay=False,
            )
        reopened = opened[1]
        assert isinstance(reopened, IniEditorTab)
        qtbot.addWidget(reopened)
        assert "Rohan" in reopened.session.render()
        assert reopened.session.original_bytes == orig_ini

        # Auto-unstage when Ctrl+S is pressed with serialized == original_bytes.
        reopened.revert_to_original()
        assert ctrl.save_or_stage(reopened) is True
        assert ctrl.staged_count("ws-a") == 0

        # Explicit legacy cp1252 -> UTF-8 fallback warning: Decline vs Accept.
        cp1252_bytes = "Object Café\n    Tag = 1\nEnd\n".encode("cp1252")
        cp_session = IniDocumentSession.from_bytes(
            "cafe.ini",
            cp1252_bytes,
            original_bytes=cp1252_bytes,
        )
        assert cp_session.source_encoding == "cp1252"
        cp_origin = ArchiveOrigin(
            "ws-a",
            (big_path,),
            "ini.big",
            r"data\ini\cafe.ini",
            False,
        )
        cp_tab = IniEditorTab(cp_session, cp_origin, manager)
        qtbot.addWidget(cp_tab)
        cp_tab.select_path((0, 0))
        cp_tab._stmt_value.setText("漢字")  # outside cp1252
        cp_tab._apply_statement_inspector()

        monkeypatch.setattr(
            QMessageBox,
            "question",
            staticmethod(lambda *_args, **_kw: QMessageBox.StandardButton.No),
        )
        assert ctrl.save_or_stage(cp_tab) is False
        assert ctrl.staged_count("ws-a") == 0

        monkeypatch.setattr(
            QMessageBox,
            "question",
            staticmethod(lambda *_args, **_kw: QMessageBox.StandardButton.Yes),
        )
        assert ctrl.save_or_stage(cp_tab) is True
        assert ctrl.staged_count("ws-a") == 1
        staged_item = ctrl.get_store("ws-a")
        assert staged_item is not None
        assert staged_item.get(r"data\ini\cafe.ini") is not None

        # Detach workspace editors switches them into Save Copy As mode.
        assert ctrl.detach_workspace_editors("ws-a", "ini.big") == 1
        assert reopened.is_detached is True

        # Detached save_or_stage delegates to save_copy_as.
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_args, **_kw: ("", "")),
        )
        assert ctrl.save_or_stage(reopened) is False

        # Unstage single entry + missing entry + discard on unknown workspace.
        assert ctrl.unstage_entry("ws-missing", r"data\ini\cafe.ini") is False
        assert ctrl.unstage_entry("ws-a", r"data\ini\cafe.ini") is True
        assert ctrl.staged_count("ws-a") == 0
        assert ctrl.discard_staged("ws-missing") == 0

        # Unsupported archive entry extension rejected cleanly.
        w3d_entry = ArchiveEntryInfo(r"data\art\hero.w3d", 4, 0)
        assert (
            ctrl.open_archive_entry(
                "ws-a",
                session,
                w3d_entry,
                source_archives=(big_path,),
                source_label="ini.big",
                is_overlay=False,
            )
            is None
        )

        # Open STR entry from archive and verify dedup focuses existing tab.
        str_payload = b'MISC:Hi\n"Hi"\nEND\n'
        str_sess = _FakeEditorArchiveSession(
            big_path,
            {r"data\lotr.str": str_payload},
        )
        str_entry = ArchiveEntryInfo(r"data\lotr.str", len(str_payload), 0)
        focused_archive: list[object] = []
        ctrl.focus_editor_requested.connect(focused_archive.append)
        with qtbot.waitSignal(ctrl.editor_opened, timeout=5_000):
            ctrl.open_archive_entry(
                "ws-str",
                str_sess,
                str_entry,
                source_archives=(big_path,),
                source_label="ini.big",
                is_overlay=True,
            )
        assert (
            ctrl.open_archive_entry(
                "ws-str",
                str_sess,
                str_entry,
                source_archives=(big_path,),
                source_label="ini.big",
                is_overlay=True,
            )
            is None
        )
        assert len(focused_archive) == 1

        ctrl.remove_workspace_store("ws-a")
        assert ctrl.get_store("ws-a") is None
        cp_tab.cancel_pending_work()
    finally:
        for item in opened:
            if isinstance(item, (IniEditorTab, StrEditorTab)):
                item.cancel_pending_work()
        manager.shutdown()


def test_editor_controller_export_staged_patch_and_open_archive_guard(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_big = tmp_path / "base.big"
    source_big.write_bytes(b"BIGF")
    patch_big = tmp_path / "patch.big"

    export_calls: list[tuple[Path, bool, int]] = []

    def fake_export(
        source: object,
        staged: Sequence[StagedEntry],
        output_file: str | os.PathLike[str],
        *,
        patch_only: bool,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        out = Path(output_file)
        export_calls.append((out, patch_only, len(staged)))
        out.write_bytes(b"BIGF")
        return out

    settings = AppSettings()
    manager = JobManager(max_threads=1)
    guard = WritePathGuard()
    open_lease = guard.acquire_open_archive(source_big)
    ctrl = EditorController(settings, manager, guard, export_fn=fake_export)

    open_requests: list[object] = []
    ctrl.open_archive_requested.connect(open_requests.append)
    errors: list[str] = []
    monkeypatch.setattr(
        ctrl,
        "_show_error",
        lambda title, exc: errors.append(f"{title}:{exc.user_message}"),
    )

    try:
        store = ctrl.get_or_create_store("ws-exp")
        store.stage(r"data\ini\hero.ini", b"Object Hero\nEnd\n", "utf-8")

        # Overwriting an open .big archive is blocked by WritePathGuard.
        assert (
            ctrl.export_staged_patch(
                "ws-exp",
                source_big,
                source_big,
                patch_only=True,
            )
            is None
        )
        assert len(errors) == 1

        # Accepted dialog exports staged patch and emits open_archive_requested.
        class _StubDialog(ExportStagedPatchDialog):
            def exec(self) -> int:
                return int(ExportStagedPatchDialog.DialogCode.Accepted)

            def export_request(self) -> ExportStagedPatchRequest:
                return ExportStagedPatchRequest(
                    output_file=patch_big,
                    patch_only=True,
                    open_after_export=True,
                )

        monkeypatch.setattr(
            "lotm_forge.ui.controllers.editor_controller.ExportStagedPatchDialog",
            _StubDialog,
        )
        with qtbot.waitSignal(ctrl.open_archive_requested, timeout=5_000):
            handle = ctrl.prompt_and_export_staged("ws-exp", source_big, "base.big")
            assert handle is not None

        assert export_calls == [(patch_big, True, 1)]
        assert open_requests == [patch_big]

        # Empty-store guards for prompt_and_export_staged and export_staged_patch.
        assert ctrl.prompt_and_export_staged("ws-empty", source_big, "b.big") is None
        assert (
            ctrl.export_staged_patch("ws-empty", source_big, patch_big, patch_only=True)
            is None
        )

        # Cancelled dialog returns None without submitting a job.
        class _CancelledDialog(ExportStagedPatchDialog):
            def exec(self) -> int:
                return int(ExportStagedPatchDialog.DialogCode.Rejected)

        monkeypatch.setattr(
            "lotm_forge.ui.controllers.editor_controller.ExportStagedPatchDialog",
            _CancelledDialog,
        )
        assert ctrl.prompt_and_export_staged("ws-exp", source_big, "base.big") is None

        # Failing export releases write lease and reports error via _show_error.
        def failing_export(
            _source: object,
            _staged: Sequence[StagedEntry],
            _output_file: str | os.PathLike[str],
            *,
            patch_only: bool,
            progress_callback: ProgressCallback | None = None,
        ) -> Path:
            raise OSError("disk full")

        ctrl_fail = EditorController(
            settings,
            manager,
            guard,
            export_fn=failing_export,
        )
        fail_errors: list[str] = []
        monkeypatch.setattr(
            ctrl_fail,
            "_show_error",
            lambda title, exc: fail_errors.append(f"{title}:{exc.user_message}"),
        )
        ctrl_fail.get_or_create_store("ws-f").stage(
            r"data\ini\hero.ini",
            b"Object Hero\nEnd\n",
            "utf-8",
        )
        fail_out = tmp_path / "fail.big"
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert (
                ctrl_fail.export_staged_patch(
                    "ws-f",
                    source_big,
                    fail_out,
                    patch_only=True,
                )
                is not None
            )
        assert len(fail_errors) == 1
        # Lease was released, so acquiring a write lease on fail_out succeeds.
        check_lease = guard.acquire_write(fail_out, kind="file", description="verify")
        guard.release_write(check_lease)

        # Cancelled save/open/export slots clean up pending state & release leases.
        save_cbs: list[bool] = []
        save_lease = guard.acquire_write(
            tmp_path / "c.ini", kind="file", description="x"
        )
        ctrl._pending_saves["fake-save-fail"] = type(
            "_PS",
            (),
            {
                "tab": None,
                "lease_id": save_lease,
                "is_copy": True,
                "on_complete": save_cbs.append,
            },
        )()
        ctrl._on_save_failed("fake-save-fail", RuntimeError("io err"))
        assert save_cbs == [False]

        save_lease2 = guard.acquire_write(
            tmp_path / "c2.ini", kind="file", description="x"
        )
        ctrl._pending_saves["fake-save-cancel"] = type(
            "_PS",
            (),
            {
                "tab": None,
                "lease_id": save_lease2,
                "is_copy": True,
                "on_complete": save_cbs.append,
            },
        )()
        ctrl._on_save_cancelled("fake-save-cancel", "user")
        assert save_cbs == [False, False]

        exp_lease = guard.acquire_write(
            tmp_path / "e2.big", kind="file", description="x"
        )
        ctrl._pending_exports["fake-exp-cancel"] = type(
            "_PE",
            (),
            {
                "workspace_id": "ws-exp",
                "lease_id": exp_lease,
                "open_after_export": False,
            },
        )()
        ctrl._on_export_cancelled("fake-exp-cancel", "user")
        ctrl._on_open_cancelled("fake-open-cancel", "user")
    finally:
        guard.release_open_archive(open_lease)
        manager.shutdown()


def test_editor_controller_close_during_save_and_submit_failure_lease_rollback(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lotm_forge.core.errors import ForgeError
    from lotm_forge.workers.ini_jobs import SaveDocumentResult

    ini_file = tmp_path / "race.ini"
    ini_file.write_bytes(b"Object Race\n    MaxHealth = 10\nEnd\n")
    settings = AppSettings()
    manager = JobManager(max_threads=1)
    guard = WritePathGuard()
    ctrl = EditorController(settings, manager, guard)

    errors: list[str] = []
    monkeypatch.setattr(
        ctrl,
        "_show_error",
        lambda title, exc: errors.append(f"{title}:{exc.user_message}"),
    )

    opened: list[object] = []
    ctrl.editor_opened.connect(opened.append)

    try:
        with qtbot.waitSignal(ctrl.editor_opened, timeout=5_000):
            ctrl.open_disk_file(ini_file)
        tab = opened[0]
        assert isinstance(tab, IniEditorTab)
        qtbot.addWidget(tab)

        # Case 1: JobManager.submit raises ForgeError during disk save & export ->
        # WritePathGuard leases are rolled back cleanly and on_complete(False) fires.
        def fail_submit(_job: object) -> object:
            raise ForgeError("Manager shutting down")

        monkeypatch.setattr(manager, "submit", fail_submit)
        save_cbs: list[bool] = []
        assert ctrl.save_or_stage(tab, on_complete=save_cbs.append) is False
        assert save_cbs == [False]
        # Lease was released: re-acquiring succeeds.
        verify_lease = guard.acquire_write(ini_file, kind="file", description="check")
        guard.release_write(verify_lease)

        out_big = tmp_path / "submit_fail.big"
        ctrl.get_or_create_store("ws-sub").stage(
            r"data\ini\a.ini",
            b"Object A\nEnd\n",
            "utf-8",
        )
        assert (
            ctrl.export_staged_patch("ws-sub", out_big, out_big, patch_only=True)
            is None
        )
        verify_exp = guard.acquire_write(out_big, kind="file", description="check")
        guard.release_write(verify_exp)
        assert len(errors) == 2

        # Case 2: Tab closed/unregistered while SaveDocumentJob is in flight ->
        # _on_save_succeeded releases lease without calling apply_saved_session.
        fresh_session = IniDocumentSession.from_bytes(
            "race.ini",
            b"Object Race\n    MaxHealth = 99\nEnd\n",
        )
        lease_closed = guard.acquire_write(
            ini_file, kind="file", description="inflight"
        )
        closed_cbs: list[bool] = []
        ctrl.unregister_editor(tab)
        ctrl._pending_saves["in-flight-closed"] = type(
            "_PS",
            (),
            {
                "tab": tab,
                "lease_id": lease_closed,
                "is_copy": False,
                "serialized": b"",
                "on_complete": closed_cbs.append,
            },
        )()
        ctrl._on_save_succeeded(
            "in-flight-closed",
            SaveDocumentResult(
                file_path=ini_file,
                bytes_written=32,
                revision=tab.revision,
                session=fresh_session,
            ),
        )
        assert closed_cbs == [False]
        verify_lease2 = guard.acquire_write(ini_file, kind="file", description="check2")
        guard.release_write(verify_lease2)

        # Case 3: Controller marked closing while SaveDocumentJob is in flight ->
        # _on_save_succeeded releases lease and invokes on_complete(False).
        lease_closing = guard.acquire_write(
            ini_file, kind="file", description="closing"
        )
        closing_cbs: list[bool] = []
        ctrl.mark_closing()
        ctrl._pending_saves["in-flight-closing"] = type(
            "_PS",
            (),
            {
                "tab": tab,
                "lease_id": lease_closing,
                "is_copy": False,
                "on_complete": closing_cbs.append,
            },
        )()
        ctrl._on_save_succeeded(
            "in-flight-closing",
            SaveDocumentResult(
                file_path=ini_file,
                bytes_written=32,
                revision=tab.revision,
                session=fresh_session,
            ),
        )
        assert closing_cbs == [False]
        verify_lease3 = guard.acquire_write(ini_file, kind="file", description="check3")
        guard.release_write(verify_lease3)
    finally:
        for item in opened:
            if isinstance(item, (IniEditorTab, StrEditorTab)):
                item.cancel_pending_work()
        manager.shutdown()
