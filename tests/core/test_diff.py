"""
@file tests/core/test_diff.py
@brief Unit and lotm 0.8.0 contract tests for BigDiffService, compare_archives,
       and create_delta_patch.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest
from lotm.big import BigArchiveError, pack_to_memory

import lotm_forge.core.diff as diff_module
from lotm_forge.core.diff import (
    BigDiffService,
    DiffEntryInfo,
    DiffStatus,
    compare_archives,
    create_delta_patch,
)
from lotm_forge.core.errors import (
    ArchiveIOError,
    ArchiveNotFoundError,
    OperationCancelledError,
)
from lotm_forge.core.session import BigArchiveSession, ProgressInfo


def _make_diff_pair(tmp_path: Path) -> tuple[Path, Path]:
    """Create a synthetic base and target `.big` archive pair."""
    base = tmp_path / "vanilla.big"
    target = tmp_path / "modded.big"
    base.write_bytes(
        pack_to_memory(
            {
                "data/ini/weapon.ini": b"Damage = 10\n",
                "data/ini/same.ini": b"Same = 1\n",
                "data/removed.txt": b"gone",
            },
        ),
    )
    target.write_bytes(
        pack_to_memory(
            {
                "data/ini/weapon.ini": b"Damage = 999\n" * 4,
                "data/ini/same.ini": b"Same = 1\n",
                "data/added.txt": b"brand-new",
            },
        ),
    )
    return base, target


def test_diff_entry_info_properties() -> None:
    modified = DiffEntryInfo(
        name="data\\ini\\Weapon.INI",
        status=DiffStatus.MODIFIED,
        base_size=10,
        target_size=25,
        base_offset=64,
        target_offset=64,
    )
    assert modified.size_delta == 15
    assert modified.extension == ".ini"

    added = DiffEntryInfo(
        name="README",
        status=DiffStatus.ADDED,
        base_size=None,
        target_size=12,
        base_offset=None,
        target_offset=128,
    )
    assert added.size_delta is None
    assert added.extension == ""

    hidden = DiffEntryInfo(
        name="folder\\.hidden",
        status=DiffStatus.REMOVED,
        base_size=4,
        target_size=None,
        base_offset=32,
        target_offset=None,
    )
    assert hidden.extension == ""


def test_compare_archives_and_create_delta_patch_contract(tmp_path: Path) -> None:
    base, target = _make_diff_pair(tmp_path)
    service = BigDiffService()

    compare_events: list[ProgressInfo] = []

    def record_compare(info: ProgressInfo) -> bool:
        compare_events.append(info)
        return True

    summary, base_sess, target_sess = service.compare(
        base,
        target,
        progress_callback=record_compare,
    )
    try:
        assert len(compare_events) > 0
        assert summary.base_path == base.resolve()
        assert summary.target_path == target.resolve()
        assert summary.filter_pattern == ""
        assert summary.added_count == 1
        assert summary.modified_count == 1
        assert summary.removed_count == 1
        assert summary.unchanged_count == 1
        assert summary.total_count == 4
        assert summary.has_differences is True
        assert summary.has_patchable_entries is True
        assert summary.patch_payload_bytes == len(b"Damage = 999\n" * 4) + len(
            b"brand-new",
        )

        by_name = {entry.name.lower(): entry for entry in summary.entries}
        weapon = by_name["data\\ini\\weapon.ini"]
        assert weapon.status == DiffStatus.MODIFIED
        assert weapon.base_size == len(b"Damage = 10\n")
        assert weapon.target_size == len(b"Damage = 999\n" * 4)
        assert weapon.size_delta == len(b"Damage = 999\n" * 4) - len(b"Damage = 10\n")
        assert weapon.base_offset is not None
        assert weapon.target_offset is not None

        assert by_name["data\\added.txt"].status == DiffStatus.ADDED
        assert by_name["data\\removed.txt"].status == DiffStatus.REMOVED
        same = by_name["data\\ini\\same.ini"]
        assert same.status == DiffStatus.UNCHANGED
        assert same.base_offset is not None
        assert same.target_offset is not None
        # Target has data/added.txt before data/ini/same.ini vs removed.txt at the end,
        # so base and target offsets differ even for identical payloads.
        assert same.base_offset != same.target_offset
    finally:
        base_sess.close()
        target_sess.close()

    # Cooperative cancellation during compare_archives aborts and closes both sessions.
    with pytest.raises(OperationCancelledError):
        compare_archives(
            base,
            target,
            progress_callback=lambda _info: False,
        )

    # Filtered comparison restricts evaluated scope.
    filtered_summary, f_base, f_target = compare_archives(
        base,
        target,
        filter_pattern="data\\ini\\*",
    )
    try:
        assert filtered_summary.total_count == 2
        assert filtered_summary.modified_count == 1
        assert filtered_summary.unchanged_count == 1
        assert filtered_summary.added_count == 0
        assert filtered_summary.removed_count == 0
    finally:
        f_base.close()
        f_target.close()

    # Delta patch packs only added and modified entries with progress callbacks.
    patch_file = tmp_path / "delta.big"
    progress_events: list[ProgressInfo] = []

    def record_progress(info: ProgressInfo) -> bool:
        progress_events.append(info)
        return True

    created = service.create_patch(
        base,
        target,
        patch_file,
        progress_callback=record_progress,
    )
    assert created == patch_file.resolve()
    assert len(progress_events) > 0

    with BigArchiveSession(patch_file) as patch_sess:
        patch_names = {e.name.lower() for e in patch_sess.get_entries()}
        assert patch_names == {"data\\ini\\weapon.ini", "data\\added.txt"}

    # Cooperative cancellation during patch export translates cleanly.
    with pytest.raises(OperationCancelledError):
        create_delta_patch(
            base,
            target,
            tmp_path / "cancelled_patch.big",
            progress_callback=lambda _info: False,
        )


def test_compare_and_patch_error_translation_and_session_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    base, target = _make_diff_pair(tmp_path)

    with pytest.raises(ArchiveNotFoundError):
        compare_archives(tmp_path / "missing.big", target)

    with pytest.raises(ArchiveNotFoundError):
        compare_archives(base, tmp_path / "missing.big")

    def fail_diff(*_args: object, **_kwargs: object) -> object:
        raise BigArchiveError("native diff error")

    with monkeypatch.context() as mp:
        mp.setattr(diff_module, "diff", fail_diff)
        with pytest.raises(ArchiveIOError, match="native diff error"):
            compare_archives(base, target)

    with pytest.raises(ArchiveNotFoundError):
        create_delta_patch(base, target, tmp_path / "no_dir" / "patch.big")
