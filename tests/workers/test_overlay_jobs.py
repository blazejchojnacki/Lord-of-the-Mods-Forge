"""
@file tests/workers/test_overlay_jobs.py
@brief pytest-qt tests for OpenOverlayJob and default_open_overlay.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from lotm.big import pack_to_memory
from pytestqt.qtbot import QtBot

from lotm_forge.core.errors import ArchiveIOError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
)
from lotm_forge.workers.job_manager import JobCategory, JobManager
from lotm_forge.workers.overlay_jobs import (
    OpenOverlayJob,
    OpenOverlayResult,
    default_open_overlay,
)


class _FakeOverlaySession:
    """Controllable stand-in implementing OverlaySessionProtocol."""

    def __init__(
        self,
        source_path: Path,
        mounted: tuple[Path, ...],
        *,
        source_dir: Path | None = None,
    ) -> None:
        self._source_path = source_path
        self._mounted = mounted
        self._source_dir = source_dir
        self._closed = False
        self.on_get_entries: Callable[[], None] | None = None

    @property
    def source_path(self) -> Path:
        return self._source_path

    @property
    def source_dir(self) -> Path | None:
        return self._source_dir

    @property
    def source_label(self) -> str:
        return f"Overlay ({len(self._mounted)} archives)"

    @property
    def mounted_archives(self) -> tuple[Path, ...]:
        return self._mounted

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        if self.on_get_entries is not None:
            self.on_get_entries()
        winner = self._mounted[-1] if self._mounted else self._source_path
        return [
            ArchiveEntryInfo(
                "data\\ini\\weapon.ini",
                128,
                64,
                source_archive=winner,
                override_count=1,
            ),
        ]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        return PreviewPayload(data=b"Weapon", total_size=6, truncated=False)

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

    def resolve_override_chain(
        self,
        entry_name: str,
    ) -> tuple[ArchiveEntryInfo, ...]:
        return ()


def test_default_open_overlay_handles_directory_and_archive_tuple(
    tmp_path: Path,
) -> None:
    stack_dir = tmp_path / "stack"
    stack_dir.mkdir()
    a = stack_dir / "01_a.big"
    b = stack_dir / "02_b.big"
    a.write_bytes(pack_to_memory({"data/a.ini": b"1"}))
    b.write_bytes(pack_to_memory({"data/a.ini": b"2"}))

    with default_open_overlay(stack_dir) as dir_session:
        assert dir_session.source_dir == stack_dir.resolve()
        assert len(dir_session.mounted_archives) == 2

    with default_open_overlay((b, a)) as list_session:
        assert list_session.source_dir is None
        assert list_session.mounted_archives == (b.resolve(), a.resolve())


def test_open_overlay_job_sync_async_cancel_and_error_cleanup(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    a = tmp_path / "a.big"
    b = tmp_path / "b.big"
    dir_session = _FakeOverlaySession(tmp_path, (a, b), source_dir=tmp_path)
    list_session = _FakeOverlaySession(tmp_path, (a, b))

    dir_job = OpenOverlayJob(tmp_path, overlay_factory=lambda _src: dir_session)
    assert dir_job.source == tmp_path
    assert dir_job.category == JobCategory.USER
    dir_result = dir_job.execute()
    assert isinstance(dir_result, OpenOverlayResult)
    assert dir_result.session is dir_session
    assert dir_result.tree_root.file_count == 1
    assert dir_session.closed is False

    sync_err_session = _FakeOverlaySession(tmp_path, (a,))

    def fail_sync() -> None:
        raise ArchiveIOError("sync failure")

    sync_err_session.on_get_entries = fail_sync
    sync_err_job = OpenOverlayJob([a], overlay_factory=lambda _src: sync_err_session)
    with pytest.raises(ArchiveIOError):
        sync_err_job.execute()
    assert sync_err_session.closed is True

    manager = JobManager(max_threads=1)
    results: list[object] = []
    cancelled: list[str] = []
    failed: list[object] = []
    manager.job_succeeded.connect(lambda _jid, res: results.append(res))
    manager.job_cancelled.connect(lambda _jid, reason: cancelled.append(reason))
    manager.job_failed.connect(lambda _jid, err: failed.append(err))

    list_job = OpenOverlayJob([a, b], overlay_factory=lambda _src: list_session)
    assert list_job.source == (a, b)

    cancel_session = _FakeOverlaySession(tmp_path, (a,))
    cancel_job = OpenOverlayJob([a], overlay_factory=lambda _src: cancel_session)
    cancel_session.on_get_entries = cancel_job.cancel

    error_session = _FakeOverlaySession(tmp_path, (a,))

    def fail_entries() -> None:
        raise ArchiveIOError("overlay read failed")

    error_session.on_get_entries = fail_entries
    error_job = OpenOverlayJob([a], overlay_factory=lambda _src: error_session)

    try:
        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(list_job)
        assert len(results) == 1
        assert isinstance(results[0], OpenOverlayResult)
        assert results[0].session is list_session

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(cancel_job)
        assert cancel_session.closed is True
        assert len(cancelled) == 1

        with qtbot.waitSignal(manager.job_finished, timeout=5_000):
            manager.submit(error_job)
        assert error_session.closed is True
        assert len(failed) == 1
        assert isinstance(failed[0], ArchiveIOError)
    finally:
        manager.shutdown()
