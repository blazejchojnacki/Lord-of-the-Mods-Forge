"""
@file tests/workers/test_ini_jobs.py
@brief pytest-qt concurrency and contract tests for INI/STR and staged export jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import stat
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from lotm_forge.core.errors import (
    ArchiveValidationError,
    ForgeError,
    IniIOError,
    IniParseForgeError,
    IniSecurityForgeError,
    IniValidationError,
    OperationCancelledError,
    StrIOError,
    StrParseForgeError,
    StrSecurityForgeError,
    StrValidationError,
)
from lotm_forge.core.format_options import (
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from lotm_forge.core.ini_document import MAX_INI_FILE_SIZE, IniDocumentSession
from lotm_forge.core.pipeline import StagedEntry
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    BigArchiveSession,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
    pack_directory,
)
from lotm_forge.core.str_document import MAX_STR_FILE_SIZE, StrDocumentSession
from lotm_forge.workers.ini_jobs import (
    ArchiveExportSource,
    ExportStagedPatchJob,
    ExportStagedPatchResult,
    FormatIniJob,
    FormatIniResult,
    FormatStrJob,
    FormatStrResult,
    OpenIniDocumentJob,
    OpenIniResult,
    OpenStrDocumentJob,
    OpenStrResult,
    SaveDocumentJob,
    SaveDocumentResult,
)
from lotm_forge.workers.job_manager import JobCategory, JobManager


class _FakeArchiveSession:
    """Controllable ArchiveSessionProtocol stand-in for INI/STR worker tests."""

    def __init__(self, path: Path, payload: bytes, *, truncated: bool = False) -> None:
        self._path = path
        self._payload = payload
        self._truncated = truncated
        self._closed = False
        self.close_calls = 0
        self.on_read_preview: Callable[[str, int], PreviewPayload] | None = None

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
        return []

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        if self.on_read_preview is not None:
            return self.on_read_preview(entry_name, max_bytes)
        if self._truncated:
            return PreviewPayload(
                data=self._payload[:max_bytes],
                total_size=max_bytes + 128,
                truncated=True,
            )
        return PreviewPayload(
            data=self._payload,
            total_size=len(self._payload),
            truncated=False,
        )


def test_open_ini_and_str_jobs_disk_archive_staged_and_errors(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    ini_bytes = b"Object GondorSoldier\r\n    MaxHealth = 200\r\nEnd\r\n"
    staged_ini = b"Object GondorSoldier\r\n    MaxHealth = 350\r\nEnd\r\n"
    ini_file = tmp_path / "soldier.ini"
    ini_file.write_bytes(ini_bytes)

    str_bytes = b'OBJECT:Soldier\r\n"Gondor Soldier"\r\nEND\r\n'
    staged_str = b'OBJECT:Soldier\r\n"Tower Guard"\r\nEND\r\n'
    str_file = tmp_path / "lotr.str"
    str_file.write_bytes(str_bytes)

    with pytest.raises(ValueError, match="OpenIniDocumentJob"):
        OpenIniDocumentJob()
    with pytest.raises(ValueError, match="OpenStrDocumentJob"):
        OpenStrDocumentJob()

    manager = JobManager(max_threads=2)
    results: list[object] = []
    errors: list[object] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_failed.connect(lambda _jid, err: errors.append(err))

    try:
        # Disk open for INI & STR.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    ini_file,
                    format_options=IniFormatOptionsSpec.canonical(),
                )
            )
        ini_res = results[-1]
        assert isinstance(ini_res, OpenIniResult)
        assert ini_res.session.original_bytes == ini_bytes
        assert "MaxHealth = 200" in ini_res.formatted_text

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    str_file,
                    format_options=StrFormatOptionsSpec.canonical(),
                )
            )
        str_res = results[-1]
        assert isinstance(str_res, OpenStrResult)
        assert str_res.session.original_bytes == str_bytes
        assert "Gondor Soldier" in str_res.formatted_text

        # Archive open and staged archive open retaining original_bytes.
        arch_ini = _FakeArchiveSession(tmp_path / "INI.big", ini_bytes)
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    session=arch_ini,
                    entry_name="data\\ini\\soldier.ini",
                )
            )
        assert isinstance(results[-1], OpenIniResult)

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    session=arch_ini,
                    entry_name="data\\ini\\soldier.ini",
                    staged_bytes=staged_ini,
                )
            )
        staged_ini_res = results[-1]
        assert isinstance(staged_ini_res, OpenIniResult)
        assert staged_ini_res.session.original_bytes == ini_bytes
        assert "350" in staged_ini_res.formatted_text

        arch_str = _FakeArchiveSession(tmp_path / "STR.big", str_bytes)
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    session=arch_str,
                    entry_name="data\\lotr.str",
                    staged_bytes=staged_str,
                )
            )
        staged_str_res = results[-1]
        assert isinstance(staged_str_res, OpenStrResult)
        assert staged_str_res.session.original_bytes == str_bytes
        assert "Tower Guard" in staged_str_res.formatted_text

        # Staged-only with disk baseline and without baseline fallback.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    ini_file,
                    staged_bytes=staged_ini,
                )
            )
        assert isinstance(results[-1], OpenIniResult)
        assert results[-1].session.original_bytes == ini_bytes

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    str_file,
                    staged_bytes=staged_str,
                )
            )
        assert isinstance(results[-1], OpenStrResult)
        assert results[-1].session.original_bytes == str_bytes

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    entry_name="memory.ini",
                    staged_bytes=staged_ini,
                )
            )
        assert isinstance(results[-1], OpenIniResult)
        assert results[-1].session.original_bytes == staged_ini

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    entry_name="memory.str",
                    staged_bytes=staged_str,
                )
            )
        assert isinstance(results[-1], OpenStrResult)
        assert results[-1].session.original_bytes == staged_str

        # Archive direct STR open (non-staged).
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    session=arch_str,
                    entry_name="data\\lotr.str",
                )
            )
        assert isinstance(results[-1], OpenStrResult)

        # Oversized truncated archive entries rejected with SecurityError.
        oversized_ini = _FakeArchiveSession(
            tmp_path / "HUGE.big",
            b"Object X\nEnd\n",
            truncated=True,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    session=oversized_ini,
                    entry_name="data\\ini\\huge.ini",
                )
            )
        assert isinstance(errors[-1], IniSecurityForgeError)

        oversized_str = _FakeArchiveSession(
            tmp_path / "HUGE_STR.big",
            str_bytes,
            truncated=True,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    session=oversized_str,
                    entry_name="data\\huge.str",
                )
            )
        assert isinstance(errors[-1], StrSecurityForgeError)

        # Oversized staged bytes rejected cleanly.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    entry_name="big.ini",
                    staged_bytes=b"x" * (MAX_INI_FILE_SIZE + 1),
                )
            )
        assert isinstance(errors[-1], IniSecurityForgeError)

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    entry_name="big.str",
                    staged_bytes=b"x" * (MAX_STR_FILE_SIZE + 1),
                )
            )
        assert isinstance(errors[-1], StrSecurityForgeError)

        # Staged disk baseline missing -> IOError.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(
                    tmp_path / "missing.ini",
                    staged_bytes=staged_ini,
                )
            )
        assert isinstance(errors[-1], IniIOError)

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(
                    tmp_path / "missing.str",
                    staged_bytes=staged_str,
                )
            )
        assert isinstance(errors[-1], StrIOError)
    finally:
        manager.shutdown()


def test_open_ini_job_defers_archive_session_close_under_lease(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    ini_bytes = b"Object LeasedHero\nEnd\n"
    started = threading.Event()
    release = threading.Event()
    session = _FakeArchiveSession(tmp_path / "leased.big", ini_bytes)

    def slow_preview(_name: str, _max_bytes: int) -> PreviewPayload:
        started.set()
        release.wait(timeout=5.0)
        return PreviewPayload(
            data=ini_bytes, total_size=len(ini_bytes), truncated=False
        )

    session.on_read_preview = slow_preview

    manager = JobManager(max_threads=1)
    try:
        job = OpenIniDocumentJob(session=session, entry_name="data\\ini\\hero.ini")
        manager.submit(job)
        assert started.wait(timeout=5.0)

        assert manager.request_close_session(session) is False
        assert session.closed is False

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()
        qtbot.waitUntil(lambda: session.closed, timeout=5_000)
        assert session.close_calls == 1
    finally:
        manager.shutdown()


def test_format_ini_and_str_jobs_revision_encoding_and_errors(
    qtbot: QtBot,
) -> None:
    ini_raw = "Object Unit\r\n    DisplayName = Elf \u2605\r\nEnd\r\n".encode("utf-8")
    str_raw = 'MISC:Star\r\n"Star \u2605"\r\nEND\r\n'.encode("utf-8")

    manager = JobManager(max_threads=1)
    results: list[object] = []
    errors: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_failed.connect(lambda _jid, err: errors.append(err))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    try:
        ini_job = FormatIniJob(
            "unit.ini",
            ini_raw,
            IniFormatOptionsSpec.canonical(),
            revision=7,
            encoding="cp1252",
            line_ending="\r\n",
            category=JobCategory.USER,
        )
        assert ini_job.revision == 7
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(ini_job)
        ini_res = results[-1]
        assert isinstance(ini_res, FormatIniResult)
        assert ini_res.revision == 7
        assert ini_res.encoding_warning is not None
        assert b"\r\n" in ini_res.formatted_bytes
        assert isinstance(ini_res.session, IniDocumentSession)

        str_job = FormatStrJob(
            "lotr.str",
            str_raw,
            StrFormatOptionsSpec.canonical(),
            revision=9,
            encoding="cp1252",
            line_ending="\n",
            category=JobCategory.USER,
        )
        assert str_job.revision == 9
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(str_job)
        str_res = results[-1]
        assert isinstance(str_res, FormatStrResult)
        assert str_res.revision == 9
        assert str_res.encoding_warning is not None
        assert b"\r\n" not in str_res.formatted_bytes
        assert isinstance(str_res.session, StrDocumentSession)

        # BACKGROUND preview category skips building a fresh session.
        bg_ini_job = FormatIniJob(
            "unit.ini",
            b"Object BgUnit\nEnd\n",
            IniFormatOptionsSpec.canonical(),
            revision=10,
            category=JobCategory.BACKGROUND,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(bg_ini_job)
        bg_ini_res = results[-1]
        assert isinstance(bg_ini_res, FormatIniResult)
        assert bg_ini_res.revision == 10
        assert bg_ini_res.session is None

        bg_str_job = FormatStrJob(
            "lotr.str",
            b'MISC:Bg\n"Bg"\nEND\n',
            StrFormatOptionsSpec.canonical(),
            revision=11,
            category=JobCategory.BACKGROUND,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(bg_str_job)
        bg_str_res = results[-1]
        assert isinstance(bg_str_res, FormatStrResult)
        assert bg_str_res.revision == 11
        assert bg_str_res.session is None

        # Invalid encodings translate into typed validation errors.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                FormatIniJob(
                    "unit.ini",
                    b"Object A\nEnd\n",
                    IniFormatOptionsSpec(),
                    revision=1,
                    encoding="bogus-codec",
                )
            )
        assert isinstance(errors[-1], IniValidationError)

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                FormatStrJob(
                    "lotr.str",
                    b'A:B\n"X"\nEND\n',
                    StrFormatOptionsSpec(),
                    revision=2,
                    encoding="bogus-codec",
                )
            )
        assert isinstance(errors[-1], StrValidationError)

        # Pre-cancelled format job emits cancelled signal.
        cancel_job = FormatIniJob(
            "unit.ini",
            b"Object A\nEnd\n",
            IniFormatOptionsSpec(),
            revision=3,
        )
        cancel_job.cancel()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert len(cancelled) == 1
    finally:
        manager.shutdown()


def test_save_document_job_atomic_write_cleanup_and_cancel(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_target = tmp_path / "nested" / "unit.ini"
    ini_payload = b"Object SavedHero\r\n    MaxHealth = 500\r\nEnd\r\n"
    str_target = tmp_path / "nested" / "lotr.str"
    str_payload = b'MISC:Ok\r\n"OK"\r\nEND\r\n'

    with pytest.raises(IniValidationError):
        SaveDocumentJob(tmp_path / "notes.txt", b"hello", revision=1)

    manager = JobManager(max_threads=1)
    results: list[object] = []
    errors: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_failed.connect(lambda _jid, err: errors.append(err))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    try:
        save_ini = SaveDocumentJob(ini_target, ini_payload, revision=4)
        assert save_ini.file_path == ini_target
        assert save_ini.revision == 4
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(save_ini)
        ini_res = results[-1]
        assert isinstance(ini_res, SaveDocumentResult)
        assert ini_res.revision == 4
        assert ini_res.bytes_written == len(ini_payload)
        assert isinstance(ini_res.session, IniDocumentSession)
        assert ini_target.read_bytes() == ini_payload

        save_str = SaveDocumentJob(str_target, str_payload, revision=5)
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(save_str)
        str_res = results[-1]
        assert isinstance(str_res, SaveDocumentResult)
        assert isinstance(str_res.session, StrDocumentSession)
        assert str_target.read_bytes() == str_payload

        # Cancelled save never writes target file.
        untouched = tmp_path / "untouched.ini"
        cancel_save = SaveDocumentJob(untouched, ini_payload, revision=6)
        cancel_save.cancel()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_save)
        assert len(cancelled) == 1
        assert not untouched.exists()

        # Simulate os.replace failure -> temp file cleaned up & IOError emitted.
        def fail_replace(_src: object, _dst: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", fail_replace)
        fail_dir = tmp_path / "fail_dir"
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                SaveDocumentJob(fail_dir / "bad.ini", ini_payload, revision=7)
            )
        assert isinstance(errors[-1], IniIOError)
        assert list(fail_dir.iterdir()) == []

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                SaveDocumentJob(fail_dir / "bad.str", str_payload, revision=8)
            )
        assert isinstance(errors[-1], StrIOError)
        assert list(fail_dir.iterdir()) == []
    finally:
        manager.shutdown()


def test_export_staged_patch_job_leases_session_progress_and_cancel(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    src_dir = tmp_path / "src_big"
    (src_dir / "data" / "ini").mkdir(parents=True)
    (src_dir / "data" / "ini" / "a.ini").write_bytes(b"Object Orig\nEnd\n")
    (src_dir / "data" / "ini" / "b.ini").write_bytes(b"Object Keep\nEnd\n")
    base_big = pack_directory(src_dir, tmp_path / "base.big")

    staged = (
        StagedEntry(
            virtual_path="data\\ini\\a.ini",
            data=b"Object Staged\nEnd\n",
            encoding="utf-8",
        ),
    )

    manager = JobManager(max_threads=1)
    results: list[object] = []
    progress_events: list[ProgressInfo] = []
    errors: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_progress.connect(lambda _jid, info: progress_events.append(info))
    manager.job_failed.connect(lambda _jid, err: errors.append(err))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    try:
        # Real ArchiveEditor delta patch export from Path source.
        patch_out = tmp_path / "delta_patch.big"
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                ExportStagedPatchJob(
                    base_big,
                    staged,
                    patch_out,
                    patch_only=True,
                )
            )
        patch_res = results[-1]
        assert isinstance(patch_res, ExportStagedPatchResult)
        assert patch_res.output_file == patch_out.resolve()
        assert patch_res.patch_only is True
        assert patch_res.entry_count == 1
        assert len(progress_events) >= 1
        progress_events.clear()

        # Session-backed full export holds _SessionLease until completion.
        started = threading.Event()
        release = threading.Event()

        def slow_export(
            _source: ArchiveExportSource,
            entries: Sequence[StagedEntry],
            output_file: str | os.PathLike[str],
            *,
            patch_only: bool,
            progress_callback: ProgressCallback | None = None,
        ) -> Path:
            started.set()
            release.wait(timeout=5.0)
            step = ProgressInfo(entries[0].virtual_path, 10, 10, 10, 10)
            if progress_callback is not None and not progress_callback(step):
                raise OperationCancelledError("Cancelled export.")
            return Path(output_file).resolve()

        open_session = BigArchiveSession(base_big)
        session_job = ExportStagedPatchJob(
            open_session,
            staged,
            tmp_path / "rebuilt.big",
            patch_only=False,
            export_fn=slow_export,
            progress_interval_sec=0.0,
        )
        assert session_job.sessions == (open_session,)
        manager.submit(session_job)
        assert started.wait(timeout=5.0)
        assert manager.request_close_session(open_session) is False
        assert open_session.closed is False

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            release.set()
        qtbot.waitUntil(lambda: open_session.closed, timeout=5_000)
        assert len(progress_events) == 1

        # Empty staged sequence fails cleanly via ArchiveValidationError.
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                ExportStagedPatchJob(
                    base_big,
                    (),
                    tmp_path / "empty.big",
                    patch_only=True,
                )
            )
        assert isinstance(errors[-1], ArchiveValidationError)

        # Pre-cancelled export emits cancelled signal.
        cancel_job = ExportStagedPatchJob(
            base_big,
            staged,
            tmp_path / "cancelled.big",
            patch_only=True,
        )
        cancel_job.cancel()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert len(cancelled) == 1
    finally:
        manager.shutdown()


def test_save_document_job_explicit_doc_kind(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    target = tmp_path / "custom.inc"
    payload = b"Object IncFrag\nEnd\n"
    manager = JobManager(max_threads=1)
    results: list[object] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                SaveDocumentJob(
                    target,
                    payload,
                    revision=1,
                    doc_kind="ini",
                )
            )
        assert isinstance(results[0], SaveDocumentResult)
        assert isinstance(results[0].session, IniDocumentSession)
    finally:
        manager.shutdown()


def test_open_staged_disk_oversized_and_forge_error_passthrough(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_path = tmp_path / "huge.ini"
    ini_path.write_bytes(b"Object A\nEnd\n")
    str_path = tmp_path / "huge.str"
    str_path.write_bytes(b'A:B\n"x"\nEND\n')

    class _HugeStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = max(MAX_INI_FILE_SIZE, MAX_STR_FILE_SIZE) + 1

    monkeypatch.setattr(os, "fstat", lambda _fd: _HugeStat())

    manager = JobManager(max_threads=1)
    errors: list[ForgeError] = []
    manager.job_failed.connect(lambda _jid, err: errors.append(err))
    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenIniDocumentJob(ini_path, staged_bytes=b"Object A\nEnd\n")
            )
        assert isinstance(errors[-1], IniSecurityForgeError)

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(
                OpenStrDocumentJob(str_path, staged_bytes=b'A:B\n"x"\nEND\n')
            )
        assert isinstance(errors[-1], StrSecurityForgeError)
    finally:
        manager.shutdown()


def test_ini_jobs_execute_synchronously_for_full_branch_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ini_bytes = b"Object Hero\r\n    MaxHealth = 100\r\nEnd\r\n"
    staged_ini = b"Object Hero\r\n    MaxHealth = 250\r\nEnd\r\n"
    ini_file = tmp_path / "hero.ini"
    ini_file.write_bytes(ini_bytes)

    str_bytes = b'OBJECT:Hero\r\n"Hero"\r\nEND\r\n'
    staged_str = b'OBJECT:Hero\r\n"Champion"\r\nEND\r\n'
    str_file = tmp_path / "lotr.str"
    str_file.write_bytes(str_bytes)

    arch_ini = _FakeArchiveSession(tmp_path / "ini.big", ini_bytes)
    arch_str = _FakeArchiveSession(tmp_path / "str.big", str_bytes)
    trunc_ini = _FakeArchiveSession(tmp_path / "big.big", ini_bytes, truncated=True)
    trunc_str = _FakeArchiveSession(tmp_path / "bigs.big", str_bytes, truncated=True)

    # OpenIniDocumentJob sync branches.
    assert OpenIniDocumentJob(ini_file).execute().session.original_bytes == ini_bytes
    assert (
        OpenIniDocumentJob(session=arch_ini, entry_name="data\\hero.ini")
        .execute()
        .session.original_bytes
        == ini_bytes
    )
    assert (
        OpenIniDocumentJob(
            session=arch_ini,
            entry_name="data\\hero.ini",
            staged_bytes=staged_ini,
        )
        .execute()
        .session.original_bytes
        == ini_bytes
    )
    assert (
        OpenIniDocumentJob(ini_file, staged_bytes=staged_ini)
        .execute()
        .session.original_bytes
        == ini_bytes
    )
    assert (
        OpenIniDocumentJob(entry_name="mem.ini", staged_bytes=staged_ini)
        .execute()
        .session.original_bytes
        == staged_ini
    )
    with pytest.raises(IniSecurityForgeError):
        OpenIniDocumentJob(session=trunc_ini, entry_name="data\\huge.ini").execute()
    with pytest.raises(IniSecurityForgeError):
        OpenIniDocumentJob(
            entry_name="huge.ini",
            staged_bytes=b"x" * (MAX_INI_FILE_SIZE + 1),
        ).execute()
    with pytest.raises(IniIOError):
        OpenIniDocumentJob(
            tmp_path / "absent.ini",
            staged_bytes=staged_ini,
        ).execute()

    # OpenStrDocumentJob sync branches.
    assert OpenStrDocumentJob(str_file).execute().session.original_bytes == str_bytes
    assert (
        OpenStrDocumentJob(session=arch_str, entry_name="data\\lotr.str")
        .execute()
        .session.original_bytes
        == str_bytes
    )
    assert (
        OpenStrDocumentJob(
            session=arch_str,
            entry_name="data\\lotr.str",
            staged_bytes=staged_str,
        )
        .execute()
        .session.original_bytes
        == str_bytes
    )
    assert (
        OpenStrDocumentJob(str_file, staged_bytes=staged_str)
        .execute()
        .session.original_bytes
        == str_bytes
    )
    assert (
        OpenStrDocumentJob(entry_name="mem.str", staged_bytes=staged_str)
        .execute()
        .session.original_bytes
        == staged_str
    )
    with pytest.raises(StrSecurityForgeError):
        OpenStrDocumentJob(session=trunc_str, entry_name="data\\huge.str").execute()
    with pytest.raises(StrSecurityForgeError):
        OpenStrDocumentJob(
            entry_name="huge.str",
            staged_bytes=b"x" * (MAX_STR_FILE_SIZE + 1),
        ).execute()
    with pytest.raises(StrIOError):
        OpenStrDocumentJob(
            tmp_path / "absent.str",
            staged_bytes=staged_str,
        ).execute()

    # FormatIniJob & FormatStrJob sync branches (BACKGROUND vs USER).
    fmt_ini = FormatIniJob(
        "hero.ini",
        "Object Hero\r\n    Name = \u2605\r\nEnd\r\n".encode("utf-8"),
        IniFormatOptionsSpec.canonical(),
        revision=3,
        encoding="cp1252",
        line_ending="\r\n",
    ).execute()
    assert fmt_ini.revision == 3
    assert fmt_ini.encoding_warning is not None
    assert fmt_ini.session is None
    fmt_ini_user = FormatIniJob(
        "hero.ini",
        ini_bytes,
        IniFormatOptionsSpec.canonical(),
        revision=5,
        original_bytes=b"Object Orig\r\nEnd\r\n",
        category=JobCategory.USER,
    ).execute()
    assert isinstance(fmt_ini_user.session, IniDocumentSession)
    assert fmt_ini_user.session.original_bytes == b"Object Orig\r\nEnd\r\n"
    with pytest.raises(IniValidationError):
        FormatIniJob(
            "hero.ini",
            ini_bytes,
            IniFormatOptionsSpec(),
            revision=1,
            encoding="no-such-codec",
        ).execute()

    fmt_str = FormatStrJob(
        "lotr.str",
        'MISC:S\r\n"\u2605"\r\nEND\r\n'.encode("utf-8"),
        StrFormatOptionsSpec.canonical(),
        revision=4,
        encoding="cp1252",
        line_ending="\n",
    ).execute()
    assert fmt_str.revision == 4
    assert fmt_str.encoding_warning is not None
    assert fmt_str.session is None
    fmt_str_user = FormatStrJob(
        "lotr.str",
        str_bytes,
        StrFormatOptionsSpec.canonical(),
        revision=6,
        original_bytes=b'MISC:Orig\r\n"Orig"\r\nEND\r\n',
        category=JobCategory.USER,
    ).execute()
    assert isinstance(fmt_str_user.session, StrDocumentSession)
    assert fmt_str_user.session.original_bytes == b'MISC:Orig\r\n"Orig"\r\nEND\r\n'
    with pytest.raises(StrValidationError):
        FormatStrJob(
            "lotr.str",
            str_bytes,
            StrFormatOptionsSpec(),
            revision=2,
            encoding="no-such-codec",
        ).execute()

    # SaveDocumentJob & ExportStagedPatchJob sync branches.
    saved_ini = SaveDocumentJob(
        tmp_path / "saved" / "hero.ini",
        ini_bytes,
        revision=10,
    ).execute()
    assert saved_ini.bytes_written == len(ini_bytes)
    saved_str = SaveDocumentJob(
        tmp_path / "saved" / "lotr.str",
        str_bytes,
        revision=11,
    ).execute()
    assert saved_str.bytes_written == len(str_bytes)

    src_dir = tmp_path / "sync_big_src"
    (src_dir / "data").mkdir(parents=True)
    (src_dir / "data" / "hero.ini").write_bytes(ini_bytes)
    src_big = pack_directory(src_dir, tmp_path / "sync_base.big")
    exported = ExportStagedPatchJob(
        src_big,
        (StagedEntry("data\\hero.ini", staged_ini, "utf-8"),),
        tmp_path / "sync_patch.big",
        patch_only=True,
    ).execute()
    assert exported.entry_count == 1

    # Simulated stat/read OSError and replace OSError paths.
    class _HugeStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = max(MAX_INI_FILE_SIZE, MAX_STR_FILE_SIZE) + 1

    with monkeypatch.context() as mp:
        mp.setattr(os, "fstat", lambda _fd: _HugeStat())
        with pytest.raises(IniSecurityForgeError):
            OpenIniDocumentJob(ini_file, staged_bytes=staged_ini).execute()
        with pytest.raises(StrSecurityForgeError):
            OpenStrDocumentJob(str_file, staged_bytes=staged_str).execute()

    with monkeypatch.context() as mp:

        def fail_read(_self: Path, *_args: object, **_kwargs: object) -> object:
            raise OSError("locked")

        mp.setattr(Path, "open", fail_read)
        with pytest.raises(IniIOError):
            OpenIniDocumentJob(ini_file, staged_bytes=staged_ini).execute()
        with pytest.raises(StrIOError):
            OpenStrDocumentJob(str_file, staged_bytes=staged_str).execute()

    # Open-job cooperative cancellation, strict parse errors, and STR lease check.
    cancel_ini = OpenIniDocumentJob(ini_file)
    cancel_ini.cancel()
    with pytest.raises(OperationCancelledError):
        cancel_ini.execute()
    cancel_str = OpenStrDocumentJob(str_file)
    cancel_str.cancel()
    with pytest.raises(OperationCancelledError):
        cancel_str.execute()

    with pytest.raises(IniParseForgeError):
        OpenIniDocumentJob(
            entry_name="bad.ini",
            staged_bytes=b"Object Unclosed\n    MaxHealth = 1\n",
            strict=True,
        ).execute()
    with pytest.raises(StrParseForgeError):
        OpenStrDocumentJob(
            entry_name="bad.str",
            staged_bytes=b'OBJECT:Broken\n"unterminated\n',
            strict=True,
        ).execute()

    leased_str_job = OpenStrDocumentJob(session=arch_str, entry_name="data\\lotr.str")
    assert leased_str_job.sessions == (arch_str,)

    # Oversized SaveDocumentJob rejects before writing to disk.
    untouched_ini = tmp_path / "untouched_huge.ini"
    with pytest.raises(IniSecurityForgeError):
        SaveDocumentJob(
            untouched_ini,
            b"x" * (MAX_INI_FILE_SIZE + 1),
            revision=1,
        ).execute()
    assert not untouched_ini.exists()

    with monkeypatch.context() as mp:

        def fail_replace(_src: object, _dst: object) -> None:
            raise OSError("replace failed")

        mp.setattr(os, "replace", fail_replace)
        err_dir = tmp_path / "sync_err"
        with pytest.raises(IniIOError):
            SaveDocumentJob(err_dir / "a.ini", ini_bytes, revision=1).execute()
        with pytest.raises(StrIOError):
            SaveDocumentJob(err_dir / "a.str", str_bytes, revision=2).execute()
        assert list(err_dir.iterdir()) == []
