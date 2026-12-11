"""
@file tests/core/test_paths.py
@brief Unit tests for unified OS path helpers and EA BIG4 virtual path splitting.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lotm_forge.core.errors import ArchiveIOError
from lotm_forge.core.paths import (
    is_path_inside,
    is_same_or_nested_path,
    normalize_path_key,
    normalize_virtual_path,
    normalized_path_parts,
    resolve_path,
)


def test_resolve_path_success_and_oserror_translation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "." / "mod.big"
    assert resolve_path(target) == (tmp_path / "mod.big").resolve()

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("device unreachable")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(ArchiveIOError, match="Unable to resolve path") as exc_info:
        resolve_path(target)
    assert "device unreachable" in exc_info.value.detail


def test_normalize_path_key_and_normalized_parts(tmp_path: Path) -> None:
    direct = tmp_path / "Mod.big"
    via_dot = tmp_path / "." / "Mod.big"
    key = normalize_path_key(direct)
    assert key == normalize_path_key(via_dot)
    assert key == os.path.normcase(str(direct.resolve()))

    parts = normalized_path_parts(direct.resolve())
    assert parts == Path(os.path.normcase(str(direct.resolve()))).parts


def test_is_same_or_nested_path_and_is_path_inside(tmp_path: Path) -> None:
    parent = tmp_path / "out"
    nested = parent / "data" / "weapon.ini"
    sibling_prefix = tmp_path / "out_2" / "weapon.ini"

    parent_parts = normalized_path_parts(parent.resolve())
    nested_parts = normalized_path_parts(nested.resolve())
    sibling_parts = normalized_path_parts(sibling_prefix.resolve())

    assert is_same_or_nested_path(parent_parts, parent_parts) is True
    assert is_same_or_nested_path(nested_parts, parent_parts) is True
    assert is_same_or_nested_path(parent_parts, nested_parts) is False
    assert is_same_or_nested_path(sibling_parts, parent_parts) is False

    assert is_path_inside(parent, parent) is True
    assert is_path_inside(nested, parent) is True
    assert is_path_inside(parent, nested) is False
    assert is_path_inside(sibling_prefix, parent) is False


def test_is_path_inside_propagates_archive_io_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("broken mount")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(ArchiveIOError, match="Unable to resolve path"):
        is_path_inside(tmp_path / "a.big", tmp_path)


@pytest.mark.parametrize(
    ("raw_path", "expected"),
    [
        ("data\\ini\\weapon.ini", ("data", "ini", "weapon.ini")),
        ("data/ini\\weapon.ini", ("data", "ini", "weapon.ini")),
        ("\\\\data///ini\\\\", ("data", "ini")),
        ("readme.txt", ("readme.txt",)),
        ("", ()),
        ("///\\\\\\", ()),
    ],
)
def test_normalize_virtual_path(raw_path: str, expected: tuple[str, ...]) -> None:
    assert normalize_virtual_path(raw_path) == expected
