"""
@file tests/core/test_session_helpers.py
@brief Pure-Python unit tests for session dataclasses, guards, and error paths.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from lotm.big import BigArchiveError, BigCancelledError

import lotm_forge.core.session as session_module
from lotm_forge.core.errors import (
    ArchiveError,
    ArchiveFormatError,
    ArchiveIOError,
    ArchiveNotFoundError,
    OperationCancelledError,
)
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    BigArchiveSession,
    OverwriteEntryInfo,
    ProgressInfo,
    pack_directory,
)


@dataclass
class _FakeEntry:
    name: str
    size: int
    offset: int = 0


@dataclass
class _FakeOverwrite:
    name: str
    size: int
    offset: int
    target_path: Path
    existing_size: int
    is_directory: bool


class _FakeNativeArchive:
    """Configurable stand-in for lotm.big.BigArchive to test wrapper branches."""

    def __init__(self, _path: Path) -> None:
        self.closed = False
        self.resolve_fn: Callable[[str], _FakeEntry] | None = None
        self.get_entries_fn: Callable[[str], list[_FakeEntry]] | None = None
        self.find_overwrites_fn: Callable[[Path, str], list[_FakeOverwrite]] | None = (
            None
        )
        self.extract_all_calls: list[tuple[Path, str, bool, bool]] = []
        self.read_entry_fn: Callable[[Any, int | None], bytes] | None = None
        self.extract_entry_to_file_fn: (
            Callable[[Any, Path, Callable[[Any], bool] | None, bool], int] | None
        ) = None

    def close(self) -> None:
        self.closed = True

    def resolve(self, entry_name: str) -> _FakeEntry:
        assert self.resolve_fn is not None
        return self.resolve_fn(entry_name)

    def get_entries(self, filter_pattern: str = "") -> list[_FakeEntry]:
        assert self.get_entries_fn is not None
        return self.get_entries_fn(filter_pattern)

    def find_overwrites(
        self,
        output_dir: Path,
        filter_pattern: str = "",
    ) -> list[_FakeOverwrite]:
        assert self.find_overwrites_fn is not None
        return self.find_overwrites_fn(output_dir, filter_pattern)

    def extract_all(
        self,
        output_dir: Path,
        *,
        progress_callback: Any = None,
        filter_pattern: str = "",
        create_directories: bool = True,
        safe_mode: bool = False,
    ) -> None:
        self.extract_all_calls.append(
            (output_dir, filter_pattern, create_directories, safe_mode),
        )

    def read_entry(self, entry: Any, max_bytes: int | None = None) -> bytes:
        assert self.read_entry_fn is not None
        return self.read_entry_fn(entry, max_bytes)

    def extract_entry_to_file(
        self,
        entry: Any,
        destination_file: Path,
        *,
        progress_callback: Callable[[Any], bool] | None = None,
        atomic: bool = True,
    ) -> int:
        assert self.extract_entry_to_file_fn is not None
        return self.extract_entry_to_file_fn(
            entry,
            destination_file,
            progress_callback,
            atomic,
        )


def _make_fake_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[BigArchiveSession, _FakeNativeArchive]:
    """Construct a BigArchiveSession backed by a controllable fake archive."""
    archive_file = tmp_path / "fake.big"
    archive_file.write_bytes(b"BIG4")
    fake = _FakeNativeArchive(archive_file)
    monkeypatch.setattr(session_module, "BigArchive", lambda _p: fake)
    return BigArchiveSession(archive_file), fake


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


def test_open_corrupt_archive_raises_format_error(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.big"
    corrupt.write_bytes(b"NOT_A_BIG4_ARCHIVE")
    with pytest.raises(ArchiveFormatError):
        BigArchiveSession(corrupt)


def test_pack_missing_source_directory_raises_not_found(tmp_path: Path) -> None:
    with pytest.raises(ArchiveNotFoundError):
        pack_directory(tmp_path / "missing_dir", tmp_path / "out.big")


def test_close_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session, _ = _make_fake_session(monkeypatch, tmp_path)
    session.close()
    session.close()
    assert session.closed is True


def test_resolve_and_get_entries_error_translation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session, fake = _make_fake_session(monkeypatch, tmp_path)

    def fail_resolve_io(_name: str) -> _FakeEntry:
        raise BigArchiveError("disk read failed")

    fake.resolve_fn = fail_resolve_io
    with pytest.raises(ArchiveIOError):
        session.read_preview("a.ini", max_bytes=16)

    def fail_resolve_unexpected(_name: str) -> _FakeEntry:
        raise RuntimeError("boom")

    fake.resolve_fn = fail_resolve_unexpected
    with pytest.raises(ArchiveError):
        session.read_preview("a.ini", max_bytes=16)

    def fail_get_entries(_pattern: str) -> list[_FakeEntry]:
        raise BigArchiveError("index unreadable")

    fake.get_entries_fn = fail_get_entries
    with pytest.raises(ArchiveIOError):
        session.get_entries()


def test_read_preview_bounded_and_error_branches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session, fake = _make_fake_session(monkeypatch, tmp_path)
    fake.resolve_fn = lambda name: _FakeEntry(name=name, size=10)

    def fail_read(_entry: Any, _max_bytes: int | None = None) -> bytes:
        raise BigArchiveError("read failed")

    fake.read_entry_fn = fail_read
    with pytest.raises(ArchiveIOError):
        session.read_preview("small.ini", max_bytes=20)

    def fail_unexpected(_entry: Any, _max_bytes: int | None = None) -> bytes:
        raise RuntimeError("unexpected read error")

    fake.read_entry_fn = fail_unexpected
    with pytest.raises(ArchiveError):
        session.read_preview("small.ini", max_bytes=20)

    captured_caps: list[int | None] = []

    def bounded_read(_entry: Any, max_bytes: int | None = None) -> bytes:
        captured_caps.append(max_bytes)
        return b"abcdefgh"[:max_bytes]

    fake.read_entry_fn = bounded_read
    payload = session.read_preview("big.ini", max_bytes=8)
    assert payload.data == b"abcdefgh"
    assert payload.total_size == 10
    assert payload.truncated is True
    assert captured_caps == [8]


def test_extract_entry_native_delegation_and_error_translation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session, fake = _make_fake_session(monkeypatch, tmp_path)
    fake.resolve_fn = lambda name: _FakeEntry(name=name, size=0)

    class _FakeReport:
        def __init__(self, entry_name: str) -> None:
            self.entry_name = entry_name
            self.bytes_transferred = 0
            self.file_size = 0
            self.total_bytes_transferred = 0
            self.total_archive_size = 0

    atomic_flags: list[bool] = []

    def _ok_extract(
        entry: Any,
        destination_file: Path,
        progress_callback: Callable[[Any], bool] | None,
        atomic: bool,
    ) -> int:
        atomic_flags.append(atomic)
        if progress_callback is not None:
            assert progress_callback(_FakeReport(entry.name)) is True
        destination_file.write_bytes(b"")
        return 0

    fake.extract_entry_to_file_fn = _ok_extract
    events: list[ProgressInfo] = []
    out_file = tmp_path / "empty.txt"

    def _record(info: ProgressInfo) -> bool:
        events.append(info)
        return True

    written = session.extract_entry_to_file(
        "empty.txt",
        out_file,
        progress_callback=_record,
    )
    assert written == 0
    assert out_file.read_bytes() == b""
    assert len(events) == 1
    assert atomic_flags == [True]

    # Native BigCancelledError and callback-driven cancellation both translate cleanly.
    def _cancel_extract(
        entry: Any,
        _destination_file: Path,
        progress_callback: Callable[[Any], bool] | None,
        _atomic: bool,
    ) -> int:
        if progress_callback is not None and not progress_callback(
            _FakeReport(entry.name)
        ):
            raise BigCancelledError("cancelled")
        return 0

    fake.extract_entry_to_file_fn = _cancel_extract
    with pytest.raises(OperationCancelledError):
        session.extract_entry_to_file(
            "empty.txt",
            tmp_path / "cancelled_empty.txt",
            progress_callback=lambda _info: False,
        )

    def _fail_io(
        _entry: Any,
        _destination_file: Path,
        _progress_callback: Callable[[Any], bool] | None,
        _atomic: bool,
    ) -> int:
        raise OSError("cannot create temp file")

    fake.extract_entry_to_file_fn = _fail_io
    with pytest.raises(ArchiveIOError):
        session.extract_entry_to_file("empty.txt", tmp_path / "never.txt")


def test_find_overwrites_and_safe_mode_forwarding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session, fake = _make_fake_session(monkeypatch, tmp_path)
    target = tmp_path / "out" / "data" / "weapon.ini"
    fake.find_overwrites_fn = lambda _out, _pat: [
        _FakeOverwrite(
            name="data\\weapon.ini",
            size=64,
            offset=32,
            target_path=target,
            existing_size=12,
            is_directory=False,
        ),
    ]

    overwrites = session.find_overwrites(tmp_path / "out", filter_pattern="*.ini")
    assert overwrites == [
        OverwriteEntryInfo(
            name="data\\weapon.ini",
            size=64,
            offset=32,
            target_path=target,
            existing_size=12,
            is_directory=False,
        ),
    ]

    def fail_overwrites(_out: Path, _pat: str) -> list[_FakeOverwrite]:
        raise BigArchiveError("scan failed")

    fake.find_overwrites_fn = fail_overwrites
    with pytest.raises(ArchiveIOError):
        session.find_overwrites(tmp_path / "out")

    session.extract(
        tmp_path / "out",
        filter_pattern="data\\*",
        create_directories=False,
        safe_mode=True,
    )
    assert fake.extract_all_calls == [(tmp_path / "out", "data\\*", False, True)]

    overlay_entry = ArchiveEntryInfo(
        name="data\\a.ini",
        size=10,
        offset=64,
        source_archive=tmp_path / "patch.big",
        override_count=2,
    )
    assert overlay_entry.source_archive == tmp_path / "patch.big"
    assert overlay_entry.override_count == 2
