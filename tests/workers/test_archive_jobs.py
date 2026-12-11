"""
@file tests/workers/test_archive_jobs.py
@brief pytest-qt tests for concrete archive background jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

import lotm_forge.workers.archive_jobs as archive_jobs_module
from lotm_forge.core.errors import ArchiveIOError, OperationCancelledError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
)
from lotm_forge.workers.archive_jobs import (
    CheckOverwritesJob,
    CheckOverwritesResult,
    ExtractArchiveJob,
    ExtractArchiveResult,
    ExtractEntryJob,
    ExtractEntryResult,
    OpenArchiveJob,
    OpenArchiveResult,
    PackDirectoryJob,
    PackDirectoryResult,
    ReadPreviewJob,
    ReadPreviewResult,
)
from lotm_forge.workers.job_manager import JobCategory, JobManager


class _FakeExtractableSession:
    """Controllable stand-in implementing ExtractableArchiveSession."""

    def __init__(
        self,
        file_path: Path,
        entries: list[ArchiveEntryInfo] | None = None,
    ) -> None:
        self._path = file_path
        self._closed = False
        self.close_calls = 0
        self.entries = (
            entries
            if entries is not None
            else [
                ArchiveEntryInfo("data\\ini\\weapon.ini", 128, 64),
                ArchiveEntryInfo("readme.txt", 16, 192),
            ]
        )
        self.on_get_entries: Callable[[], None] | None = None
        self.on_read_preview: Callable[[str, int], PreviewPayload] | None = None
        self.on_find_overwrites: (
            Callable[[Path, str], list[OverwriteEntryInfo]] | None
        ) = None
        self.extract_calls: list[tuple[Path, str, bool, bool]] = []
        self.extract_entry_calls: list[tuple[str, Path]] = []
        self.progress_steps: list[ProgressInfo] = [
            ProgressInfo("data\\ini\\weapon.ini", 64, 128, 64, 128),
            ProgressInfo("data\\ini\\weapon.ini", 128, 128, 128, 128),
        ]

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
        self.close_calls += 1
        self._closed = True

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        if self.on_get_entries is not None:
            self.on_get_entries()
        return list(self.entries)

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        if self.on_read_preview is not None:
            return self.on_read_preview(entry_name, max_bytes)
        return PreviewPayload(data=b"Weapon Sword", total_size=12, truncated=False)

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        if self.on_find_overwrites is not None:
            return self.on_find_overwrites(Path(output_dir), filter_pattern)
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
        self.extract_calls.append(
            (Path(output_dir), filter_pattern, create_directories, safe_mode),
        )
        for step in self.progress_steps:
            if progress_callback is not None and not progress_callback(step):
                raise OperationCancelledError("Cancelled extract.")

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        self.extract_entry_calls.append((entry_name, Path(destination_file)))
        for step in self.progress_steps:
            if progress_callback is not None and not progress_callback(step):
                raise OperationCancelledError("Cancelled single entry extract.")
        return 128


def test_archive_jobs_execute_synchronously(tmp_path: Path) -> None:
    archive_path = tmp_path / "sync.big"
    session = _FakeExtractableSession(archive_path)

    open_job = OpenArchiveJob(archive_path, session_factory=lambda _p: session)
    assert open_job.category == JobCategory.USER
    open_result = open_job.execute()
    assert open_result.session is session
    assert open_result.tree_root.file_count == 2

    failing_session = _FakeExtractableSession(archive_path)

    def fail_entries() -> None:
        raise ArchiveIOError("broken index")

    failing_session.on_get_entries = fail_entries
    failing_open = OpenArchiveJob(
        archive_path,
        session_factory=lambda _p: failing_session,
    )
    with pytest.raises(ArchiveIOError):
        failing_open.execute()
    assert failing_session.closed is True

    preview_job = ReadPreviewJob(session, "readme.txt", max_bytes=64)
    assert preview_job.category == JobCategory.BACKGROUND
    preview_result = preview_job.execute()
    assert preview_result.entry_name == "readme.txt"
    assert preview_result.payload.data == b"Weapon Sword"
    assert preview_result.prepared is None

    prepared_job = ReadPreviewJob(
        session,
        "readme.txt",
        max_bytes=64,
        prepare_fn=lambda entry, payload: (entry.name, len(payload.data)),
    )
    prepared_res = prepared_job.execute()
    assert prepared_res.prepared == ("readme.txt", 12)

    explicit_prepared_job = ReadPreviewJob(
        session,
        "readme.txt",
        max_bytes=64,
        entry=ArchiveEntryInfo("readme.txt", 12, 192),
        prepare_fn=lambda entry, _payload: entry.offset,
    )
    assert explicit_prepared_job.execute().prepared == 192

    extract_dir = tmp_path / "out_dir"
    check_job = CheckOverwritesJob(
        session,
        extract_dir,
        filter_pattern="data\\*",
    )
    assert check_job.category == JobCategory.BACKGROUND
    check_result = check_job.execute()
    assert check_result.output_dir == extract_dir
    assert check_result.filter_pattern == "data\\*"
    assert check_result.conflicts == ()

    extract_job = ExtractArchiveJob(
        session,
        extract_dir,
        filter_pattern="data\\*",
        progress_interval_sec=0.0,
    )
    assert extract_job.category == JobCategory.USER
    extract_result = extract_job.execute()
    assert extract_result.output_dir == extract_dir
    assert extract_result.filter_pattern == "data\\*"

    dest_file = tmp_path / "out.ini"
    entry_job = ExtractEntryJob(
        session,
        "data\\ini\\weapon.ini",
        dest_file,
        progress_interval_sec=0.0,
    )
    assert entry_job.category == JobCategory.USER
    entry_result = entry_job.execute()
    assert entry_result.bytes_written == 128
    assert entry_result.destination_file == dest_file

    src_dir = tmp_path / "src"
    out_big = tmp_path / "packed.big"
    pack_job = PackDirectoryJob(
        src_dir,
        out_big,
        pack_fn=lambda _s, out, *, progress_callback=None: Path(out).resolve(),
        progress_interval_sec=0.0,
    )
    assert pack_job.category == JobCategory.USER
    pack_result = pack_job.execute()
    assert pack_result.source_dir == src_dir
    assert pack_result.output_file == out_big.resolve()


def test_open_archive_job_succeeds_and_builds_tree(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "mod.big"
    created_session = _FakeExtractableSession(archive_path)
    monkeypatch.setattr(
        archive_jobs_module,
        "BigArchiveSession",
        lambda path: created_session,
    )

    manager = JobManager(max_threads=1)
    results: list[object] = []
    job = OpenArchiveJob(archive_path)
    assert job.file_path == archive_path
    job.signals.succeeded.connect(lambda _jid, res: results.append(res))

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(job)

        assert len(results) == 1
        result = results[0]
        assert isinstance(result, OpenArchiveResult)
        assert result.session is created_session
        assert len(result.entries) == 2
        assert result.tree_root.file_count == 2
        assert result.tree_root.size == 144
        assert created_session.closed is False
    finally:
        manager.shutdown()


def test_open_archive_job_closes_session_on_cancel_or_error(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "cancel.big"
    session_cancel = _FakeExtractableSession(archive_path)
    session_error = _FakeExtractableSession(archive_path)

    cancel_job = OpenArchiveJob(
        archive_path,
        session_factory=lambda _p: session_cancel,
    )
    session_cancel.on_get_entries = cancel_job.cancel

    def fail_entries() -> None:
        raise ArchiveIOError("Corrupt index")

    session_error.on_get_entries = fail_entries
    error_job = OpenArchiveJob(
        archive_path,
        session_factory=lambda _p: session_error,
    )

    manager = JobManager(max_threads=1)
    cancelled: list[str] = []
    failed: list[object] = []
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))
    manager.job_failed.connect(lambda _jid, err: failed.append(err))

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert session_cancel.closed is True
        assert len(cancelled) == 1

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(error_job)
        assert session_error.closed is True
        assert len(failed) == 1
        assert isinstance(failed[0], ArchiveIOError)
    finally:
        manager.shutdown()


def test_read_preview_job_success_and_cancellation(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = _FakeExtractableSession(tmp_path / "mod.big")
    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    ok_job = ReadPreviewJob(session, "data\\ini\\weapon.ini", max_bytes=1024)
    assert ok_job.entry_name == "data\\ini\\weapon.ini"

    cancel_job = ReadPreviewJob(session, "readme.txt", max_bytes=64)

    def cancel_during_read(_name: str, _cap: int) -> PreviewPayload:
        cancel_job.cancel()
        return PreviewPayload(data=b"abc", total_size=3, truncated=False)

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(ok_job)

        assert len(results) == 1
        preview_res = results[0]
        assert isinstance(preview_res, ReadPreviewResult)
        assert preview_res.entry_name == "data\\ini\\weapon.ini"
        assert preview_res.payload.data == b"Weapon Sword"

        session.on_read_preview = cancel_during_read
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert len(cancelled) == 1
    finally:
        manager.shutdown()


def test_extract_archive_job_success_progress_and_cancel(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = _FakeExtractableSession(tmp_path / "mod.big")
    manager = JobManager(max_threads=1)
    results: list[object] = []
    progress_list: list[ProgressInfo] = []
    cancelled: list[str] = []

    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_progress.connect(lambda _jid, info: progress_list.append(info))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    out_dir = tmp_path / "extracted"
    job = ExtractArchiveJob(
        session,
        out_dir,
        filter_pattern="data\\ini\\*",
        create_directories=False,
        safe_mode=True,
        progress_interval_sec=0.0,
    )

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(job)

        assert len(results) == 1
        result = results[0]
        assert isinstance(result, ExtractArchiveResult)
        assert result.output_dir == out_dir
        assert result.filter_pattern == "data\\ini\\*"
        assert session.extract_calls == [(out_dir, "data\\ini\\*", False, True)]
        assert len(progress_list) == 2

        cancel_job = ExtractArchiveJob(session, out_dir, progress_interval_sec=0.0)
        original_emit = cancel_job.emit_progress

        def emit_then_cancel(info: ProgressInfo) -> None:
            original_emit(info)
            cancel_job.cancel()

        cancel_job.emit_progress = emit_then_cancel  # type: ignore[method-assign]

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert cancelled == ["Cancelled extract."]
    finally:
        manager.shutdown()


def test_extract_entry_job_success_and_cancel(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = _FakeExtractableSession(tmp_path / "mod.big")
    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    dest_file = tmp_path / "weapon.ini"
    job = ExtractEntryJob(
        session,
        "data\\ini\\weapon.ini",
        dest_file,
        progress_interval_sec=0.0,
    )

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(job)

        assert len(results) == 1
        result = results[0]
        assert isinstance(result, ExtractEntryResult)
        assert result.entry_name == "data\\ini\\weapon.ini"
        assert result.destination_file == dest_file
        assert result.bytes_written == 128
        assert session.extract_entry_calls == [("data\\ini\\weapon.ini", dest_file)]

        cancel_job = ExtractEntryJob(
            session,
            "data\\ini\\weapon.ini",
            dest_file,
            progress_interval_sec=0.0,
        )
        original_emit = cancel_job.emit_progress

        def emit_then_cancel(info: ProgressInfo) -> None:
            original_emit(info)
            cancel_job.cancel()

        cancel_job.emit_progress = emit_then_cancel  # type: ignore[method-assign]

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert cancelled == ["Cancelled single entry extract."]
    finally:
        manager.shutdown()


def test_pack_directory_job_default_fn_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    source_dir = tmp_path / "mod_src"
    output_file = tmp_path / "mod.big"
    recorded_calls: list[tuple[Path, Path]] = []

    def fake_pack(
        src: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        recorded_calls.append((Path(src), Path(out)))
        steps = [
            ProgressInfo("a.ini", 10, 20, 10, 20),
            ProgressInfo("a.ini", 20, 20, 20, 20),
        ]
        for step in steps:
            if progress_callback is not None and not progress_callback(step):
                raise OperationCancelledError("Cancelled pack.")
        return Path(out).resolve()

    monkeypatch.setattr(archive_jobs_module, "pack_directory", fake_pack)

    manager = JobManager(max_threads=1)
    results: list[object] = []
    progress_list: list[ProgressInfo] = []
    cancelled: list[str] = []

    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_progress.connect(lambda _jid, info: progress_list.append(info))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    job = PackDirectoryJob(source_dir, output_file, progress_interval_sec=0.0)
    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(job)

        assert len(results) == 1
        result = results[0]
        assert isinstance(result, PackDirectoryResult)
        assert result.source_dir == source_dir
        assert result.output_file == output_file.resolve()
        assert recorded_calls == [(source_dir, output_file)]
        assert len(progress_list) == 2

        cancel_job = PackDirectoryJob(
            source_dir,
            output_file,
            pack_fn=fake_pack,
            progress_interval_sec=0.0,
        )
        original_emit = cancel_job.emit_progress

        def emit_then_cancel(info: ProgressInfo) -> None:
            original_emit(info)
            cancel_job.cancel()

        cancel_job.emit_progress = emit_then_cancel  # type: ignore[method-assign]

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert cancelled == ["Cancelled pack."]
    finally:
        manager.shutdown()


def test_check_overwrites_job_success_and_cancellation(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = _FakeExtractableSession(tmp_path / "mod.big")
    out_dir = tmp_path / "dest"
    conflict = OverwriteEntryInfo(
        name="data\\ini\\weapon.ini",
        size=128,
        offset=64,
        target_path=out_dir / "data" / "ini" / "weapon.ini",
        existing_size=64,
        is_directory=False,
    )
    session.on_find_overwrites = lambda _dir, _pat: [conflict]

    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    ok_job = CheckOverwritesJob(session, out_dir, filter_pattern="data\\*")
    assert ok_job.category == JobCategory.BACKGROUND

    cancel_job = CheckOverwritesJob(session, out_dir)

    def cancel_during_scan(
        _dir: Path,
        _pat: str,
    ) -> list[OverwriteEntryInfo]:
        cancel_job.cancel()
        return [conflict]

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(ok_job)

        assert len(results) == 1
        res = results[0]
        assert isinstance(res, CheckOverwritesResult)
        assert res.output_dir == out_dir
        assert res.filter_pattern == "data\\*"
        assert res.conflicts == (conflict,)

        session.on_find_overwrites = cancel_during_scan
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert len(cancelled) == 1
    finally:
        manager.shutdown()


def test_read_preview_job_runs_prepare_fn_and_checks_cancel(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    session = _FakeExtractableSession(tmp_path / "mod.big")
    explicit_entry = ArchiveEntryInfo("data\\ini\\weapon.ini", 12, 64)
    seen: list[tuple[ArchiveEntryInfo, bytes]] = []

    def prepare(entry: ArchiveEntryInfo, payload: PreviewPayload) -> dict[str, object]:
        seen.append((entry, payload.data))
        return {"entry": entry.name, "length": len(payload.data)}

    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    try:
        job_explicit = ReadPreviewJob(
            session,
            "data\\ini\\weapon.ini",
            1024,
            entry=explicit_entry,
            prepare_fn=prepare,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(job_explicit)
        res_explicit = results[0]
        assert isinstance(res_explicit, ReadPreviewResult)
        assert res_explicit.prepared == {
            "entry": "data\\ini\\weapon.ini",
            "length": 12,
        }
        assert seen[0][0] == explicit_entry

        # Synthesizes ArchiveEntryInfo when entry is omitted.
        job_synth = ReadPreviewJob(
            session,
            "data\\ini\\weapon.ini",
            1024,
            prepare_fn=prepare,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(job_synth)
        assert seen[1][0] == ArchiveEntryInfo("data\\ini\\weapon.ini", 12, 0)

        # Cancellation triggered inside prepare_fn emits cancelled.
        def prepare_and_cancel(
            _entry: ArchiveEntryInfo,
            _payload: PreviewPayload,
        ) -> object:
            cancel_job.cancel()
            return "ignored"

        cancel_job = ReadPreviewJob(
            session,
            "data\\ini\\weapon.ini",
            1024,
            prepare_fn=prepare_and_cancel,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert len(cancelled) == 1
    finally:
        manager.shutdown()
