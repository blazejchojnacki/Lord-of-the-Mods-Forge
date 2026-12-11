"""
@file tests/ui/test_archive_controller.py
@brief pytest-qt unit tests for ArchiveController and normalize_path_key.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import ClassVar

import pytest
from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot

import lotm_forge.ui.controllers.archive_controller as controller_module
from lotm_forge.core.errors import (
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveValidationError,
    ForgeError,
)
from lotm_forge.core.paths import normalize_path_key
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.core.settings import AppSettings
from lotm_forge.core.tree_builder import TreeNode, build_archive_tree
from lotm_forge.core.write_guard import WritePathGuard
from lotm_forge.ui.controllers import ArchiveController
from lotm_forge.ui.dialogs.pack_dialog import PackRequest
from lotm_forge.workers.archive_jobs import OpenArchiveResult, PackDirectoryResult
from lotm_forge.workers.job_manager import JobManager


class _FakeControllerSession:
    """Controllable ExtractableArchiveSession stand-in for controller tests."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._closed = False
        self.extract_calls: list[tuple[Path, str]] = []
        self.extract_safe_modes: list[bool] = []
        self.extract_entry_calls: list[tuple[str, Path]] = []
        self.extract_error: Exception | None = None
        self.extract_entry_error: Exception | None = None
        self.overwrite_conflicts: list[OverwriteEntryInfo] = []
        self.overwrite_error: Exception | None = None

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
        return [ArchiveEntryInfo("data\\ini\\weapon.ini", 64, 32)]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"abc", total_size=3, truncated=False)

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        if self.overwrite_error is not None:
            raise self.overwrite_error
        return list(self.overwrite_conflicts)

    def extract(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
        create_directories: bool = True,
        safe_mode: bool = False,
    ) -> None:
        self.extract_calls.append((Path(output_dir), filter_pattern))
        self.extract_safe_modes.append(safe_mode)
        if self.extract_error is not None:
            raise self.extract_error

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        self.extract_entry_calls.append((entry_name, Path(destination_file)))
        if self.extract_entry_error is not None:
            raise self.extract_entry_error
        return 64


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


def test_normalize_path_key_resolves_equivalent_paths(tmp_path: Path) -> None:
    direct = tmp_path / "Mod.big"
    via_dot = tmp_path / "." / "Mod.big"
    assert normalize_path_key(direct) == normalize_path_key(via_dot)


def test_archive_controller_open_dedup_and_closing_guards(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    manager = JobManager(max_threads=2)
    settings = AppSettings()
    started = threading.Event()
    release = threading.Event()

    def slow_factory(path: Path) -> _FakeControllerSession:
        started.set()
        release.wait(timeout=5.0)
        return _FakeControllerSession(path)

    controller = ArchiveController(
        manager,
        settings,
        session_factory=slow_factory,
    )
    opened: list[OpenArchiveResult] = []
    recent_signals: list[bool] = []
    settings_signals: list[bool] = []
    controller.archive_opened.connect(opened.append)
    controller.recent_files_changed.connect(lambda: recent_signals.append(True))
    controller.settings_changed.connect(lambda: settings_signals.append(True))

    archive_path = tmp_path / "mod.big"
    try:
        assert controller.is_closing is False
        assert controller.is_opening(archive_path) is False
        assert controller.write_guard.open_archive_count == 0

        handle = controller.open_archive(archive_path)
        assert handle is not None
        assert started.wait(timeout=5.0)
        assert controller.is_opening(archive_path) is True
        assert controller.write_guard.is_archive_open(archive_path) is True
        # Duplicate open request while loading is suppressed.
        assert controller.open_archive(archive_path) is None

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()

        assert controller.is_opening(archive_path) is False
        assert controller.write_guard.open_archive_count == 0
        assert len(opened) == 1
        assert str(archive_path) in settings.recent_files
        assert settings.last_open_dir == str(tmp_path)
        assert len(recent_signals) == 1
        assert len(settings_signals) == 1

        # Defensive _on_open_succeeded branches: bad payload, fallback path, closing.
        controller._on_open_succeeded("bad", "not-a-result")
        assert len(opened) == 1

        fallback_session = _FakeControllerSession(tmp_path / "fallback.big")
        fallback_result = OpenArchiveResult(
            session=fallback_session,
            entries=[],
            tree_root=build_archive_tree([]),
        )
        controller._on_open_succeeded("untracked", fallback_result)
        assert len(opened) == 2

        controller.mark_closing()
        assert controller.is_closing is True
        late_session = _FakeControllerSession(tmp_path / "late.big")
        late_result = OpenArchiveResult(
            session=late_session,
            entries=[],
            tree_root=build_archive_tree([]),
        )
        controller._on_open_succeeded("late", late_result)
        assert late_session.closed is True
        assert len(opened) == 2
    finally:
        release.set()
        manager.shutdown()


def test_archive_controller_open_errors_cancellation_and_prompts(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubErrorBox.shown.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubErrorBox)

    missing_path = tmp_path / "missing.big"
    settings = AppSettings(recent_files=[str(missing_path)])
    manager = JobManager(max_threads=1)

    def fail_open(path: Path) -> _FakeControllerSession:
        raise ArchiveNotFoundError(f"Not found: {path.name}", "ENOENT")

    controller = ArchiveController(manager, settings, session_factory=fail_open)
    logs: list[tuple[str, str]] = []
    controller.log_message.connect(lambda msg, lvl: logs.append((msg, lvl)))

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            controller.open_archive(missing_path)

        assert settings.recent_files == []
        assert controller.write_guard.open_archive_count == 0
        assert _StubErrorBox.shown == [
            ("Open Archive Failed", "Not found: missing.big", "ENOENT"),
        ]

        # Non-ForgeError and detail-free error dialog.
        controller._on_open_failed("untracked", "raw failure")
        controller.show_error_dialog("Simple", ForgeError("No detail"))
        assert _StubErrorBox.shown[-1] == ("Simple", "No detail", "")

        # Cancelled and finished open-job slots (including key-free fallback).
        fallback_path = tmp_path / "c.big"
        controller._open_jobs["cid"] = fallback_path
        controller._opening_keys.add(normalize_path_key(fallback_path))
        controller._on_open_cancelled("cid", "stopped")
        assert any("Cancelled opening 'c.big'" in msg for msg, _lvl in logs)
        controller._on_open_finished("cid")
        assert not controller.is_opening(fallback_path)

        controller._on_open_cancelled("unknown", "ignored")
        controller._on_open_finished("unknown")

        # Unresolvable OS paths are handled gracefully in is_opening/open_archive.
        def fail_resolve(self: Path, strict: bool = False) -> Path:
            raise OSError("bad drive")

        with monkeypatch.context() as mp:
            mp.setattr(Path, "resolve", fail_resolve)
            assert controller.is_opening(tmp_path / "bad.big") is False
            assert controller.open_archive(tmp_path / "bad.big") is None
            assert _StubErrorBox.shown[-1][0] == "Open Archive Failed"
            assert "Unable to resolve path" in _StubErrorBox.shown[-1][1]

            controller._open_jobs["bad-id"] = tmp_path / "bad.big"
            controller._on_open_finished("bad-id")

        # Open-archive native picker forwarding.
        picked = tmp_path / "picked.big"
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getOpenFileNames",
            staticmethod(lambda *_a, **_kw: ([str(picked)], "BIG")),
        )
        assert controller.prompt_open_archive_paths() == [picked]
    finally:
        manager.shutdown()


def test_archive_controller_extract_and_pack_workflows(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubErrorBox.shown.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubErrorBox)

    settings = AppSettings()
    manager = JobManager(max_threads=1)
    pack_calls: list[tuple[Path, Path]] = []
    pack_error: Exception | None = None

    def fake_pack(
        src: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        pack_calls.append((Path(src), Path(out)))
        if pack_error is not None:
            raise pack_error
        return Path(out).resolve()

    controller = ArchiveController(manager, settings, pack_fn=fake_pack)
    open_requests: list[Path] = []
    controller.open_path_requested.connect(open_requests.append)

    session = _FakeControllerSession(tmp_path / "mod.big")
    entry = ArchiveEntryInfo("data\\ini\\weapon.ini", 64, 32)
    dir_node = TreeNode(name="data", virtual_path="data", is_dir=True)
    file_node = TreeNode(
        name="weapon.ini",
        virtual_path="data\\ini\\weapon.ini",
        is_dir=False,
        entry=entry,
    )
    orphan_node = TreeNode(name="ghost", virtual_path="ghost", is_dir=False)

    try:
        # Cancelled extract pickers and orphan node return None.
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getExistingDirectory",
            staticmethod(lambda *_a, **_kw: ""),
        )
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getSaveFileName",
            staticmethod(lambda *_a, **_kw: ("", "")),
        )
        assert controller.prompt_and_extract_all(session) is None
        assert controller.extract_node(session, dir_node) is None
        assert controller.extract_node(session, file_node) is None
        assert controller.extract_node(session, orphan_node) is None

        # Successful single-file, folder, and full-archive extraction.
        out_file = tmp_path / "weapon.ini"
        out_dir = tmp_path / "extracted"
        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getSaveFileName",
            staticmethod(lambda *_a, **_kw: (str(out_file), "All")),
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.extract_node(session, file_node) is not None
        assert session.extract_entry_calls == [("data\\ini\\weapon.ini", out_file)]
        assert controller.write_guard.has_active_writes() is False

        monkeypatch.setattr(
            "lotm_forge.ui.controllers.archive_controller.QFileDialog.getExistingDirectory",
            staticmethod(lambda *_a, **_kw: str(out_dir)),
        )
        assert controller.extract_node(session, dir_node) is not None
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not controller.write_guard.has_active_writes()
            ),
            timeout=5_000,
        )
        assert session.extract_calls[-1] == (out_dir, "data\\*")
        assert session.extract_safe_modes[-1] is True

        assert controller.prompt_and_extract_all(session) is not None
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not controller.write_guard.has_active_writes()
            ),
            timeout=5_000,
        )
        assert session.extract_calls[-1] == (out_dir, "")

        # Direct extract skipping overwrite preflight forwards safe_extraction=False.
        settings.safe_extraction = False
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert (
                controller.extract_all(session, out_dir, check_overwrites=False)
                is not None
            )
        assert session.extract_safe_modes[-1] is False
        assert controller.write_guard.has_active_writes() is False
        settings.safe_extraction = True

        # Extraction worker failure & closed-session submission failure.
        session.extract_error = ArchiveIOError("Disk full", "ENOSPC")
        controller.extract_all(session, out_dir)
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not controller.write_guard.has_active_writes()
            ),
            timeout=5_000,
        )
        assert _StubErrorBox.shown[-1] == ("Extraction Failed", "Disk full", "ENOSPC")

        # Overwrite preflight: declined vs confirmed vs error.
        session.extract_error = None
        conflict = OverwriteEntryInfo(
            name="data\\ini\\weapon.ini",
            size=64,
            offset=32,
            target_path=out_dir / "data" / "ini" / "weapon.ini",
            existing_size=12,
            is_directory=False,
        )
        session.overwrite_conflicts = [conflict]
        confirm_answers = [False, True]
        monkeypatch.setattr(
            controller,
            "confirm_overwrite_conflicts",
            lambda _dir, _conflicts: confirm_answers.pop(0),
        )
        prior_extract_count = len(session.extract_calls)
        assert controller.extract_all(session, out_dir) is not None
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not controller.write_guard.has_active_writes()
            ),
            timeout=5_000,
        )
        assert len(session.extract_calls) == prior_extract_count

        assert controller.extract_all(session, out_dir) is not None
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not controller.write_guard.has_active_writes()
            ),
            timeout=5_000,
        )
        assert len(session.extract_calls) == prior_extract_count + 1

        session.overwrite_error = ArchiveIOError("Scan failed", "EACCES")
        assert controller.extract_all(session, out_dir) is not None
        qtbot.waitUntil(
            lambda: (
                not manager.has_active_jobs()
                and not controller.write_guard.has_active_writes()
            ),
            timeout=5_000,
        )
        assert _StubErrorBox.shown[-1] == ("Extraction Failed", "Scan failed", "EACCES")
        session.overwrite_error = None
        session.overwrite_conflicts = []

        # Defensive preflight slots (invalid payload, raw error, cancel cleanup).
        controller._on_preflight_succeeded("missing", "ignored")
        lease_a = controller.write_guard.acquire_write(out_dir, kind="directory")
        controller._pending_preflights["p1"] = controller_module._PendingExtract(
            session,
            out_dir,
            "",
            "mod.big",
            lease_a,
        )
        controller._on_preflight_succeeded("p1", "not-a-result")
        assert controller.write_guard.has_active_writes() is False

        lease_b = controller.write_guard.acquire_write(out_dir, kind="directory")
        controller._pending_preflights["p2"] = controller_module._PendingExtract(
            session,
            out_dir,
            "",
            "mod.big",
            lease_b,
        )
        controller._on_preflight_finished("p2")
        assert controller.write_guard.has_active_writes() is False

        controller._on_preflight_failed("none", RuntimeError("raw preflight"))
        assert _StubErrorBox.shown[-1][1] == "Failed to inspect extraction destination."

        controller._on_extract_succeeded("id", "ignored")
        controller._on_extract_failed("id", "plain extract err")
        assert _StubErrorBox.shown[-1][1] == "Failed to extract archive content."

        session.close()
        assert controller.extract_all(session, out_dir) is None
        assert controller.extract_all(session, out_dir, check_overwrites=False) is None
        assert controller.extract_entry(session, entry.name, out_file) is None
        assert controller.write_guard.has_active_writes() is False

        # Pack dialog rejected vs accepted.
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        packed_big = tmp_path / "out.big"
        outcomes: list[tuple[int, PackRequest | None]] = [
            (int(QDialog.DialogCode.Rejected), None),
            (
                int(QDialog.DialogCode.Accepted),
                PackRequest(src_dir, packed_big, open_after_pack=True),
            ),
        ]

        class _StubPackDlg:
            def __init__(self, **_kw: object) -> None:
                self._code, self._req = outcomes.pop(0)

            def exec(self) -> int:
                return self._code

            def pack_request(self) -> PackRequest | None:
                return self._req

        monkeypatch.setattr(controller_module, "PackDirectoryDialog", _StubPackDlg)

        assert controller.prompt_and_pack_directory() is None
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            assert controller.prompt_and_pack_directory() is not None
        assert pack_calls == [(src_dir, packed_big)]
        assert open_requests == [packed_big.resolve()]
        assert controller.write_guard.has_active_writes() is False

        # Pack worker failure + defensive direct slot paths.
        pack_error = ArchiveValidationError("Duplicate path", "a vs A")
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            controller.pack_directory(src_dir, packed_big)
        assert _StubErrorBox.shown[-1] == (
            "Pack Directory Failed",
            "Duplicate path",
            "a vs A",
        )
        assert controller.write_guard.has_active_writes() is False

        controller._on_pack_succeeded("id", "ignored")
        controller._on_pack_failed("id", "plain pack err")
        assert _StubErrorBox.shown[-1][1] == "Failed to pack directory."

        controller.mark_closing()
        controller._pack_jobs["cid"] = True
        controller._on_pack_succeeded("cid", PackDirectoryResult(src_dir, packed_big))
        assert len(open_requests) == 1

        shown_before_closing = len(_StubErrorBox.shown)
        controller._on_open_failed("late-open", "ignored during close")
        controller._on_extract_failed("late-extract", "ignored during close")
        controller._on_pack_failed("late-pack", "ignored during close")
        assert len(_StubErrorBox.shown) == shown_before_closing
    finally:
        manager.shutdown()


def test_archive_controller_write_guards_and_submit_rollback(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    _StubErrorBox.shown.clear()
    monkeypatch.setattr(controller_module, "QMessageBox", _StubErrorBox)

    guard = WritePathGuard()
    settings = AppSettings()
    manager = JobManager(max_threads=2)
    started = threading.Event()
    release = threading.Event()

    def slow_pack(
        src: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        started.set()
        release.wait(timeout=5.0)
        return Path(out).resolve()

    controller = ArchiveController(
        manager,
        settings,
        write_guard=guard,
        session_factory=_FakeControllerSession,
        pack_fn=slow_pack,
    )
    session = _FakeControllerSession(tmp_path / "open.big")
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    target_big = tmp_path / "target.big"
    extract_dir = tmp_path / "extract_here"
    extract_file = extract_dir / "weapon.ini"

    try:
        # Active pack blocks overlapping pack, overlapping extract, and open_archive.
        pack_handle = controller.pack_directory(src_dir, target_big)
        assert pack_handle is not None
        assert started.wait(timeout=5.0)

        assert controller.pack_directory(src_dir, target_big) is None
        assert _StubErrorBox.shown[-1][0] == "Pack Directory Failed"
        assert "already writing" in _StubErrorBox.shown[-1][1]

        assert controller.open_archive(target_big) is None
        assert _StubErrorBox.shown[-1][0] == "Open Archive Failed"
        assert "writing to it" in _StubErrorBox.shown[-1][1]

        assert controller.extract_entry(session, "w.ini", target_big) is None
        assert _StubErrorBox.shown[-1][0] == "Extraction Failed"

        assert controller.extract_all(session, tmp_path) is None
        assert _StubErrorBox.shown[-1][0] == "Extraction Failed"

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()
        assert guard.has_active_writes() is False

        # Open archive lease blocks packing and single-entry extraction over it.
        open_lease = guard.acquire_open_archive(target_big)
        assert controller.pack_directory(src_dir, target_big) is None
        assert "currently open" in _StubErrorBox.shown[-1][1]
        assert controller.extract_entry(session, "w.ini", target_big) is None
        assert "currently open" in _StubErrorBox.shown[-1][1]
        guard.release_open_archive(open_lease)

        # Overlapping directory write blocks extract_all and contained extract_entry.
        dir_lease = guard.acquire_write(extract_dir, kind="directory")
        assert controller.extract_all(session, extract_dir / "sub") is None
        assert controller.extract_entry(session, "w.ini", extract_file) is None
        guard.release_write(dir_lease)

        # JobManager.submit failure rolls back open and pack leases cleanly.
        def fail_submit(_job: object) -> object:
            raise ArchiveIOError("Pool unavailable")

        monkeypatch.setattr(manager, "submit", fail_submit)
        assert controller.open_archive(target_big) is None
        assert controller.is_opening(target_big) is False
        assert guard.open_archive_count == 0

        assert controller.pack_directory(src_dir, target_big) is None
        assert guard.active_write_count == 0
    finally:
        release.set()
        manager.shutdown()
