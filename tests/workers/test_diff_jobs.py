"""
@file tests/workers/test_diff_jobs.py
@brief pytest-qt tests for CompareArchivesJob, ReadDiffPreviewJob, and
       CreatePatchJob.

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

from lotm_forge.core.diff import DiffEntryInfo, DiffStatus, DiffSummary
from lotm_forge.core.errors import OperationCancelledError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
)
from lotm_forge.workers.diff_jobs import (
    CompareArchivesJob,
    CompareArchivesResult,
    CreatePatchJob,
    CreatePatchResult,
    ReadDiffPreviewJob,
    ReadDiffPreviewResult,
)
from lotm_forge.workers.job_manager import JobCategory, JobManager


class _FakeDiffSession:
    """Minimal ExtractableArchiveSession stand-in for diff worker tests."""

    def __init__(self, path: Path, payload: bytes) -> None:
        self._path = path
        self._payload = payload
        self._closed = False
        self.on_read: Callable[[str, int], PreviewPayload] | None = None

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
        return []

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        if self.on_read is not None:
            return self.on_read(entry_name, max_bytes)
        return PreviewPayload(
            data=self._payload[:max_bytes],
            total_size=len(self._payload),
            truncated=len(self._payload) > max_bytes,
        )

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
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
        return None

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        return 0


def _sample_summary(base: Path, target: Path) -> DiffSummary:
    return DiffSummary(
        base_path=base,
        target_path=target,
        filter_pattern="",
        entries=(
            DiffEntryInfo(
                "data\\ini\\weapon.ini",
                DiffStatus.MODIFIED,
                10,
                20,
                64,
                64,
            ),
        ),
        added_count=0,
        modified_count=1,
        removed_count=0,
        unchanged_count=0,
    )


def test_diff_jobs_execute_synchronously_and_clean_up_on_cancel(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base.big"
    target = tmp_path / "target.big"
    patch = tmp_path / "patch.big"
    summary = _sample_summary(base, target)

    base_sess = _FakeDiffSession(base, b"old")
    target_sess = _FakeDiffSession(target, b"new")
    cmp_job = CompareArchivesJob(
        base,
        target,
        compare_fn=lambda _b, _t, *, filter_pattern="", progress_callback=None: (
            summary,
            base_sess,
            target_sess,
        ),
    )
    assert cmp_job.base_path == base
    assert cmp_job.target_path == target
    assert cmp_job.category == JobCategory.USER
    cmp_res = cmp_job.execute()
    assert isinstance(cmp_res, CompareArchivesResult)
    assert cmp_res.summary == summary
    assert cmp_res.base_session is base_sess
    assert cmp_res.target_session is target_sess

    # Cancelling after compare_fn returns closes BOTH sessions cleanly.
    c_base = _FakeDiffSession(base, b"old")
    c_target = _FakeDiffSession(target, b"new")
    cancel_holder: list[CompareArchivesJob] = []

    def compare_and_cancel(
        _b: str | os.PathLike[str],
        _t: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[DiffSummary, _FakeDiffSession, _FakeDiffSession]:
        cancel_holder[0].cancel()
        return summary, c_base, c_target

    cancel_cmp = CompareArchivesJob(
        base,
        target,
        compare_fn=compare_and_cancel,
    )
    cancel_holder.append(cancel_cmp)
    with pytest.raises(OperationCancelledError):
        cancel_cmp.execute()
    assert c_base.closed is True
    assert c_target.closed is True

    # ReadDiffPreviewJob supports both sides, base-only, and target-only.
    both_job = ReadDiffPreviewJob(
        "data\\ini\\weapon.ini",
        1024,
        base_session=base_sess,
        target_session=target_sess,
    )
    assert both_job.entry_name == "data\\ini\\weapon.ini"
    assert both_job.category == JobCategory.BACKGROUND
    assert both_job.sessions == (base_sess, target_sess)
    both_res = both_job.execute()
    assert both_res.base_payload is not None
    assert both_res.target_payload is not None
    assert both_res.base_payload.data == b"old"
    assert both_res.target_payload.data == b"new"

    added_only = ReadDiffPreviewJob(
        "data\\added.ini",
        1024,
        base_session=None,
        target_session=target_sess,
    )
    assert added_only.sessions == (target_sess,)
    added_res = added_only.execute()
    assert added_res.base_payload is None
    assert added_res.target_payload is not None

    removed_only = ReadDiffPreviewJob(
        "data\\removed.ini",
        1024,
        base_session=base_sess,
        target_session=None,
    )
    assert removed_only.sessions == (base_sess,)
    removed_res = removed_only.execute()
    assert removed_res.base_payload is not None
    assert removed_res.target_payload is None

    # CreatePatchJob synchronous path.
    patch_job = CreatePatchJob(
        base,
        target,
        patch,
        filter_pattern="*.ini",
        patch_fn=lambda _b, _t, out, *, filter_pattern="", progress_callback=None: Path(
            out
        ).resolve(),
        progress_interval_sec=0.0,
    )
    assert patch_job.category == JobCategory.USER
    patch_res = patch_job.execute()
    assert isinstance(patch_res, CreatePatchResult)
    assert patch_res.output_file == patch.resolve()
    assert patch_res.filter_pattern == "*.ini"


def test_diff_jobs_async_with_job_manager(qtbot: QtBot, tmp_path: Path) -> None:
    base = tmp_path / "base.big"
    target = tmp_path / "target.big"
    patch = tmp_path / "patch.big"
    base_sess = _FakeDiffSession(base, b"old-data")
    target_sess = _FakeDiffSession(target, b"new-data")

    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    progress_events: list[ProgressInfo] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))
    manager.job_progress.connect(lambda _jid, info: progress_events.append(info))

    preview_job = ReadDiffPreviewJob(
        "data\\ini\\weapon.ini",
        64,
        base_session=base_sess,
        target_session=target_sess,
    )

    def fake_patch(
        _b: str | os.PathLike[str],
        _t: str | os.PathLike[str],
        out: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        step = ProgressInfo("data\\ini\\weapon.ini", 10, 10, 10, 10)
        if progress_callback is not None and not progress_callback(step):
            raise OperationCancelledError("Cancelled patch.")
        return Path(out).resolve()

    patch_job = CreatePatchJob(
        base,
        target,
        patch,
        patch_fn=fake_patch,
        progress_interval_sec=0.0,
    )
    cancel_preview = ReadDiffPreviewJob(
        "data\\ini\\weapon.ini",
        64,
        base_session=base_sess,
        target_session=target_sess,
    )

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(preview_job)
        assert isinstance(results[0], ReadDiffPreviewResult)

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(patch_job)
        assert isinstance(results[1], CreatePatchResult)
        assert len(progress_events) == 1

        def fake_compare_with_progress(
            _b: str | os.PathLike[str],
            _t: str | os.PathLike[str],
            *,
            filter_pattern: str = "",
            progress_callback: ProgressCallback | None = None,
        ) -> tuple[DiffSummary, _FakeDiffSession, _FakeDiffSession]:
            step = ProgressInfo("data\\ini\\weapon.ini", 5, 10, 5, 10)
            if progress_callback is not None and not progress_callback(step):
                raise OperationCancelledError("Cancelled compare.")
            return (
                _sample_summary(base, target),
                _FakeDiffSession(base, b"old"),
                _FakeDiffSession(target, b"new"),
            )

        cmp_progress_job = CompareArchivesJob(
            base,
            target,
            compare_fn=fake_compare_with_progress,
            progress_interval_sec=0.0,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cmp_progress_job)
        assert isinstance(results[2], CompareArchivesResult)
        assert len(progress_events) == 2

        cmp_cancel_job = CompareArchivesJob(
            base,
            target,
            compare_fn=fake_compare_with_progress,
            progress_interval_sec=0.0,
        )
        cmp_cancel_job.cancel()
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cmp_cancel_job)
        assert len(cancelled) == 1

        def cancel_on_base(_name: str, _cap: int) -> PreviewPayload:
            cancel_preview.cancel()
            return PreviewPayload(data=b"old", total_size=3, truncated=False)

        base_sess.on_read = cancel_on_base
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_preview)
        assert len(cancelled) == 2
    finally:
        manager.shutdown()


def test_read_diff_preview_job_prepare_fn_and_single_side(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    base_sess = _FakeDiffSession(tmp_path / "base.big", b"Object Base\nEnd\n")
    target_sess = _FakeDiffSession(tmp_path / "target.big", b"Object Target\nEnd\n")
    base_entry = ArchiveEntryInfo("data\\ini\\unit.ini", 16, 10)
    target_entry = ArchiveEntryInfo("data\\ini\\unit.ini", 18, 20)

    def prepare(entry: ArchiveEntryInfo, payload: PreviewPayload) -> tuple[str, int]:
        return (entry.name, len(payload.data))

    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))

    try:
        both_job = ReadDiffPreviewJob(
            "data\\ini\\unit.ini",
            256,
            base_session=base_sess,
            target_session=target_sess,
            base_entry=base_entry,
            target_entry=target_entry,
            prepare_fn=prepare,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(both_job)
        both_res = results[0]
        assert isinstance(both_res, ReadDiffPreviewResult)
        assert both_res.base_prepared == ("data\\ini\\unit.ini", 16)
        assert both_res.target_prepared == ("data\\ini\\unit.ini", 18)

        # Added-only entry (base_session=None) synthesizes target ArchiveEntryInfo.
        target_only = ReadDiffPreviewJob(
            "data\\ini\\added.ini",
            256,
            base_session=None,
            target_session=target_sess,
            prepare_fn=prepare,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(target_only)
        added_res = results[1]
        assert isinstance(added_res, ReadDiffPreviewResult)
        assert added_res.base_payload is None
        assert added_res.base_prepared is None
        assert added_res.target_prepared == ("data\\ini\\added.ini", 18)

        # Cancel during prepare_fn aborts cleanly.
        def prepare_cancel(
            _entry: ArchiveEntryInfo, _payload: PreviewPayload
        ) -> object:
            cancel_job.cancel()
            return None

        cancel_job = ReadDiffPreviewJob(
            "data\\ini\\unit.ini",
            256,
            base_session=base_sess,
            target_session=target_sess,
            prepare_fn=prepare_cancel,
        )
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert len(cancelled) == 1
    finally:
        manager.shutdown()

    # Synchronous execute() check for deterministic coverage tracing.
    sync_both = ReadDiffPreviewJob(
        "data\\ini\\unit.ini",
        256,
        base_session=base_sess,
        target_session=target_sess,
        base_entry=base_entry,
        target_entry=target_entry,
        prepare_fn=prepare,
    ).execute()
    assert sync_both.base_prepared == ("data\\ini\\unit.ini", 16)
    assert sync_both.target_prepared == ("data\\ini\\unit.ini", 18)

    sync_synth = ReadDiffPreviewJob(
        "data\\ini\\added.ini",
        256,
        base_session=None,
        target_session=target_sess,
        prepare_fn=prepare,
    ).execute()
    assert sync_synth.base_prepared is None
    assert sync_synth.target_prepared == ("data\\ini\\added.ini", 18)
