"""
@file tests/core/test_paths.py
@brief Unit tests for unified OS path helpers and EA BIG4 virtual path splitting.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Self

import pytest

from lotm_forge.core.errors import (
    ArchiveIOError,
    IniIOError,
    IniSecurityForgeError,
    raise_translated_ini_error,
)
from lotm_forge.core.paths import (
    is_path_inside,
    is_same_or_nested_path,
    normalize_path_key,
    normalize_virtual_path,
    normalized_path_parts,
    read_bounded_disk_bytes,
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


def _read_ini_bounded(path: Path, max_bytes: int) -> bytes:
    return read_bounded_disk_bytes(
        path,
        max_bytes,
        kind_label="INI/INC",
        security_error_cls=IniSecurityForgeError,
        io_error_cls=IniIOError,
        translate_os_error=raise_translated_ini_error,
    )


def test_read_bounded_disk_bytes_success_and_non_regular_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "unit.ini"
    payload = b"Object Unit\nEnd\n"
    file_path.write_bytes(payload)

    assert _read_ini_bounded(file_path, len(payload)) == payload
    assert _read_ini_bounded(file_path, len(payload) + 10) == payload

    with pytest.raises(IniIOError, match="not found"):
        _read_ini_bounded(tmp_path / "absent.ini", 1024)

    class _NonRegularStat:
        st_mode = stat.S_IFIFO | 0o644
        st_size = 4

    class _NoReadHandle:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def fileno(self) -> int:
            return 99

        def read(self, _size: int = -1) -> bytes:
            raise AssertionError("read must not be called for non-regular files")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", lambda _self, *_a, **_kw: _NoReadHandle())
        mp.setattr(os, "fstat", lambda _fd: _NonRegularStat())
        with pytest.raises(IniIOError, match="not found"):
            _read_ini_bounded(file_path, 1024)


def test_read_bounded_disk_bytes_directory_permission_and_oserror_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subdir = tmp_path / "ini_dir"
    subdir.mkdir()

    # On Windows opening a directory raises PermissionError;
    # is_dir() maps it to io_error_cls.
    with pytest.raises(IniIOError, match="not found"):
        _read_ini_bounded(subdir, 1024)

    regular_file = tmp_path / "locked.ini"
    regular_file.write_bytes(b"Object Locked\nEnd\n")

    def raise_permission_error(_self: Path, *_a: object, **_kw: object) -> object:
        raise PermissionError(13, "Access is denied", str(regular_file))

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", raise_permission_error)
        with pytest.raises(IniIOError, match=r"read 'locked\.ini'") as exc_info:
            _read_ini_bounded(regular_file, 1024)
        assert "Access is denied" in exc_info.value.detail

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", raise_permission_error)
        mp.setattr(
            Path,
            "is_dir",
            lambda _self: (_ for _ in ()).throw(OSError("share offline")),
        )
        with pytest.raises(IniIOError, match=r"read 'locked\.ini'") as exc_info:
            _read_ini_bounded(regular_file, 1024)
        assert "Access is denied" in exc_info.value.detail

    def raise_is_a_dir(_self: Path, *_a: object, **_kw: object) -> object:
        raise IsADirectoryError(21, "Is a directory", str(regular_file))

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", raise_is_a_dir)
        with pytest.raises(IniIOError, match="not found"):
            _read_ini_bounded(regular_file, 1024)

    def raise_io_oserror(_self: Path, *_a: object, **_kw: object) -> object:
        raise OSError(5, "I/O device failure")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", raise_io_oserror)
        with pytest.raises(IniIOError, match=r"read 'locked\.ini'") as exc_info:
            _read_ini_bounded(regular_file, 1024)
        assert "I/O device failure" in exc_info.value.detail


def test_read_bounded_disk_bytes_pre_read_and_post_read_growth_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "growing.ini"
    file_path.write_bytes(b"Object Small\nEnd\n")

    class _SmallStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = 8

    class _GrowingHandle:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def fileno(self) -> int:
            return 77

        def read(self, size: int = -1) -> bytes:
            assert size == 11
            return b"x" * 11

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", lambda _self, *_a, **_kw: _GrowingHandle())
        mp.setattr(os, "fstat", lambda _fd: _SmallStat())
        with pytest.raises(IniSecurityForgeError, match="exceeds maximum allowed"):
            _read_ini_bounded(file_path, 10)

    class _OversizedStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = 11

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", lambda _self, *_a, **_kw: _GrowingHandle())
        mp.setattr(os, "fstat", lambda _fd: _OversizedStat())
        with pytest.raises(IniSecurityForgeError, match="11 bytes"):
            _read_ini_bounded(file_path, 10)
