"""
@file tests/core/test_write_guard.py
@brief Unit and concurrency tests for WritePathGuard filesystem invariants.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lotm_forge.core import WritePathGuard
from lotm_forge.core.errors import ArchiveIOError


def test_write_guard_file_and_directory_overlap_rules(tmp_path: Path) -> None:
    guard = WritePathGuard()
    out_dir = tmp_path / "out"
    sub_dir = out_dir / "nested"
    sibling_dir = tmp_path / "out_2"
    file_in_out = out_dir / "weapon.ini"
    other_file = sibling_dir / "weapon.ini"

    assert guard.has_active_writes() is False
    assert guard.active_write_count == 0
    assert guard.open_archive_count == 0
    assert guard.is_write_target_active(file_in_out, kind="file") is False
    assert guard.is_write_target_active(out_dir, kind="directory") is False

    # Directory write blocks identical, nested, parent, and contained file writes.
    dir_lease = guard.acquire_write(out_dir, kind="directory", description="extract")
    assert guard.has_active_writes() is True
    assert guard.active_write_count == 1
    assert guard.is_write_target_active(out_dir, kind="directory") is True
    assert guard.is_write_target_active(sub_dir, kind="directory") is True
    assert guard.is_write_target_active(tmp_path, kind="directory") is True
    assert guard.is_write_target_active(file_in_out, kind="file") is True
    assert guard.is_write_target_active(sibling_dir, kind="directory") is False
    assert guard.is_write_target_active(other_file, kind="file") is False

    with pytest.raises(ArchiveIOError, match="already writing") as exc_dir:
        guard.acquire_write(sub_dir, kind="directory", description="second")
    assert "extract" in exc_dir.value.detail
    assert "second" in exc_dir.value.detail

    with pytest.raises(ArchiveIOError, match="already writing"):
        guard.acquire_write(tmp_path, kind="directory")

    with pytest.raises(ArchiveIOError, match="already writing"):
        guard.acquire_write(file_in_out, kind="file")

    # Sibling directory and file outside out_dir succeed concurrently.
    sibling_lease = guard.acquire_write(sibling_dir, kind="directory")
    assert guard.active_write_count == 2

    # Release is idempotent and restores write availability.
    assert guard.release_write(dir_lease) is True
    assert guard.release_write(dir_lease) is False
    assert guard.release_write("unknown") is False
    assert guard.release_write(sibling_lease) is True
    assert guard.has_active_writes() is False

    # File write blocks identical file write and ancestor directory write.
    file_lease = guard.acquire_write(file_in_out, kind="file")
    with pytest.raises(ArchiveIOError, match="already writing") as exc_file:
        guard.acquire_write(file_in_out, kind="file")
    assert str(file_in_out.resolve()) in exc_file.value.detail

    with pytest.raises(ArchiveIOError, match="already writing"):
        guard.acquire_write(out_dir, kind="directory")

    other_lease = guard.acquire_write(other_file, kind="file")
    assert guard.release_write(file_lease) is True
    assert guard.release_write(other_lease) is True


def test_write_guard_open_archive_read_write_coordination(
    tmp_path: Path,
) -> None:
    guard = WritePathGuard()
    archive_path = tmp_path / "INI.big"
    other_archive = tmp_path / "Textures.big"

    # Multiple open leases on the same archive coexist cleanly.
    open_a = guard.acquire_open_archive(archive_path)
    open_b = guard.acquire_open_archive(archive_path)
    assert guard.open_archive_count == 2
    assert guard.is_archive_open(archive_path) is True
    assert guard.is_archive_open(other_archive) is False

    # File write targeting the open archive is blocked.
    with pytest.raises(ArchiveIOError, match="currently open"):
        guard.acquire_write(archive_path, kind="file", description="packing")

    # Directory extraction into the archive's parent folder remains allowed.
    dir_lease = guard.acquire_write(tmp_path, kind="directory")
    assert guard.release_write(dir_lease) is True

    # Releasing only one lease keeps the archive guarded.
    assert guard.release_open_archive(open_a) is True
    assert guard.is_archive_open(archive_path) is True
    with pytest.raises(ArchiveIOError, match="currently open"):
        guard.acquire_write(archive_path, kind="file")

    # Releasing the final open lease unblocks file writes.
    assert guard.release_open_archive(open_b) is True
    assert guard.release_open_archive(open_b) is False
    assert guard.is_archive_open(archive_path) is False

    # Active file write blocks opening the same archive until released.
    pack_lease = guard.acquire_write(archive_path, kind="file", description="pack")
    with pytest.raises(ArchiveIOError, match="writing to it"):
        guard.acquire_open_archive(archive_path)

    # Opening an unrelated archive remains allowed during a file write.
    other_open = guard.acquire_open_archive(other_archive)
    assert guard.release_open_archive(other_open) is True

    # Active directory write does not block opening an archive in that folder.
    assert guard.release_write(pack_lease) is True
    extract_dir_lease = guard.acquire_write(tmp_path, kind="directory")
    reopened = guard.acquire_open_archive(archive_path)
    assert guard.release_open_archive(reopened) is True
    assert guard.release_write(extract_dir_lease) is True


def test_write_guard_resolve_oserror_translates_to_archive_io_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    guard = WritePathGuard()

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("unresolvable drive")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(ArchiveIOError, match="Unable to resolve path"):
        guard.acquire_write(tmp_path / "mod.big", kind="file")


def test_write_guard_concurrent_acquire_allows_single_winner(
    tmp_path: Path,
) -> None:
    guard = WritePathGuard()
    target = tmp_path / "contended.big"
    workers = 8
    barrier = threading.Barrier(workers)

    def attempt() -> str | None:
        barrier.wait()
        try:
            return guard.acquire_write(target, kind="file", description="race")
        except ArchiveIOError:
            return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _i: attempt(), range(workers)))

    winners = [lease for lease in results if lease is not None]
    assert len(winners) == 1
    assert guard.active_write_count == 1
    assert guard.release_write(winners[0]) is True
    assert guard.active_write_count == 0


def test_write_guard_multi_archive_leases_are_atomic_and_deduplicated(
    tmp_path: Path,
) -> None:
    guard = WritePathGuard()
    base = tmp_path / "01_base.big"
    patch = tmp_path / "02_patch.big"
    extra = tmp_path / "03_extra.big"

    # Empty batch acquires nothing cleanly.
    assert guard.acquire_open_archives([]) == ()
    assert guard.open_archive_count == 0
    assert guard.release_open_archives([]) == 0

    # Duplicate paths (including case/dot variants) collapse into unique leases.
    leases = guard.acquire_open_archives([base, tmp_path / "." / "01_base.big", patch])
    assert len(leases) == 2
    assert guard.open_archive_count == 2
    assert guard.is_archive_open(base) is True
    assert guard.is_archive_open(patch) is True

    # File write to any leased archive is blocked while overlay leases exist.
    with pytest.raises(ArchiveIOError, match="currently open"):
        guard.acquire_write(base, kind="file")
    with pytest.raises(ArchiveIOError, match="currently open"):
        guard.acquire_write(patch, kind="file")

    # Release removes all leases and is idempotent on repeat or unknown IDs.
    assert guard.release_open_archives([*leases, "nonexistent"]) == 2
    assert guard.release_open_archives(leases) == 0
    assert guard.open_archive_count == 0

    # Active file write on the second archive aborts the entire batch atomically.
    write_lease = guard.acquire_write(patch, kind="file", description="pack")
    with pytest.raises(ArchiveIOError, match="writing to it"):
        guard.acquire_open_archives([base, patch, extra])
    assert guard.open_archive_count == 0
    assert guard.is_archive_open(base) is False
    assert guard.is_archive_open(extra) is False

    assert guard.release_write(write_lease) is True
    # Directory write does not block acquire_open_archives.
    dir_lease = guard.acquire_write(tmp_path, kind="directory")
    ok_leases = guard.acquire_open_archives([base, patch])
    assert len(ok_leases) == 2
    assert guard.release_open_archives(ok_leases) == 2
    assert guard.release_write(dir_lease) is True
