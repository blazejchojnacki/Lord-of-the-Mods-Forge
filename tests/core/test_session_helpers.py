"""
@file tests/core/test_session_helpers.py
@brief Pure-Python unit tests for session dataclasses and validation guards.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lotm_forge.core.errors import ArchiveNotFoundError
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    BigArchiveSession,
    ProgressInfo,
    pack_directory,
)


@pytest.mark.parametrize(
    ("name", "expected_ext"),
    [
        ("data\\ini\\Weapon.INI", ".ini"),
        ("data/art/model.w3d", ".w3d"),
        ("archive.tar.gz", ".gz"),
        ("data\\README", ""),
        (".gitignore", ""),
        ("folder\\.hidden", ""),
    ],
)
def test_archive_entry_info_extension(name: str, expected_ext: str) -> None:
    info = ArchiveEntryInfo(name=name, size=100, offset=0)
    assert info.extension == expected_ext


@pytest.mark.parametrize(
    ("transferred", "total", "expected"),
    [
        (0, 0, 0.0),
        (50, -10, 0.0),
        (0, 200, 0.0),
        (50, 200, 25.0),
        (200, 200, 100.0),
        (300, 200, 100.0),
        (-5, 200, 0.0),
    ],
)
def test_progress_info_percent(
    transferred: int,
    total: int,
    expected: float,
) -> None:
    progress = ProgressInfo(
        entry_name="data\\a.ini",
        bytes_transferred=transferred,
        file_size=total,
        total_bytes_transferred=transferred,
        total_archive_size=total,
    )
    assert progress.percent == pytest.approx(expected)


def test_open_missing_archive_raises_not_found(tmp_path: Path) -> None:
    with pytest.raises(ArchiveNotFoundError):
        BigArchiveSession(tmp_path / "does_not_exist.big")


def test_pack_missing_source_directory_raises_not_found(tmp_path: Path) -> None:
    with pytest.raises(ArchiveNotFoundError):
        pack_directory(tmp_path / "missing_dir", tmp_path / "out.big")
        