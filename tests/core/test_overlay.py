"""
@file tests/core/test_overlay.py
@brief Unit and lotm 0.7.0 contract tests for BigOverlaySession.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from lotm.big import BigArchiveError, pack_to_memory

import lotm_forge.core.overlay as overlay_module
from lotm_forge.core.errors import (
    ArchiveError,
    ArchiveFormatError,
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveValidationError,
    OperationCancelledError,
)
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.session import ProgressInfo


def _write_big(path: Path, files: dict[str, bytes]) -> Path:
    """Create a valid synthetic BIG4 archive at `path` via lotm.big.pack_to_memory."""
    path.write_bytes(pack_to_memory(files))
    return path


def _make_two_layer_archives(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Build a directory containing a 2-archive SAGE load-order stack."""
    stack_dir = tmp_path / "game"
    stack_dir.mkdir()
    base = _write_big(
        stack_dir / "01_base.big",
        {
            "data/ini/weapon.ini": b"Damage = 10\n" * 16,
            "data/ini/armor.ini": b"Armor = 5\n",
            "data/empty.txt": b"",
        },
    )
    patch = _write_big(
        stack_dir / "02_patch.big",
        {
            "data/ini/weapon.ini": b"Damage = 99\n" * 16,
            "data/new.txt": b"patch-only",
        },
    )
    return stack_dir, base, patch


@dataclass
class _FakeOverlayEntry:
    name: str
    size: int
    offset: int
    source_archive: Path
    override_count: int = 0


class _FakeNativeOverlay:
    """Controllable stand-in for lotm.big.BigOverlay to cover error branches."""

    def __init__(self, mounted: list[Path]) -> None:
        self.closed = False
        self.mounted_archives = mounted
        self.resolve_fn: Callable[[str], _FakeOverlayEntry] | None = None
        self.get_entries_fn: Callable[[str], list[_FakeOverlayEntry]] | None = None
        self.read_entry_fn: Callable[[str], bytes] | None = None
        self.stream_entry_fn: (
            Callable[[str, Callable[[memoryview], bool | None]], None] | None
        ) = None

    def close(self) -> None:
        self.closed = True

    def resolve(self, entry_name: str) -> _FakeOverlayEntry:
        assert self.resolve_fn is not None
        return self.resolve_fn(entry_name)

    def get_entries(self, filter_pattern: str = "") -> list[_FakeOverlayEntry]:
        assert self.get_entries_fn is not None
        return self.get_entries_fn(filter_pattern)

    def read_entry(self, entry_name: str) -> bytes:
        assert self.read_entry_fn is not None
        return self.read_entry_fn(entry_name)

    def stream_entry(
        self,
        entry_name: str,
        chunk_callback: Callable[[memoryview], bool | None],
    ) -> None:
        assert self.stream_entry_fn is not None
        self.stream_entry_fn(entry_name, chunk_callback)


def test_overlay_from_directory_and_from_archives_contract(tmp_path: Path) -> None:
    stack_dir, base, patch = _make_two_layer_archives(tmp_path)

    with BigOverlaySession.from_directory(stack_dir) as session:
        assert session.source_path == stack_dir.resolve()
        assert session.source_dir == stack_dir.resolve()
        assert session.source_label == "Overlay: game (2 archives)"
        assert session.mounted_archives == (base.resolve(), patch.resolve())
        assert session.closed is False

        entries = session.get_entries()
        by_name = {entry.name.lower(): entry for entry in entries}
        assert set(by_name) == {
            "data\\ini\\weapon.ini",
            "data\\ini\\armor.ini",
            "data\\empty.txt",
            "data\\new.txt",
        }
        weapon = by_name["data\\ini\\weapon.ini"]
        assert weapon.source_archive == patch.resolve()
        assert weapon.override_count == 1

        armor = by_name["data\\ini\\armor.ini"]
        assert armor.source_archive == base.resolve()
        assert armor.override_count == 0

        # Previews read the winning payload with full, capped, and zero-byte modes.
        full = session.read_preview("data\\new.txt", max_bytes=128)
        assert full.data == b"patch-only"
        assert full.truncated is False

        capped = session.read_preview("data\\ini\\weapon.ini", max_bytes=12)
        assert capped.data == b"Damage = 99\n"
        assert capped.total_size == len(b"Damage = 99\n" * 16)
        assert capped.truncated is True

        zero = session.read_preview("data\\new.txt", max_bytes=0)
        assert zero.data == b""
        assert zero.total_size == 10
        assert zero.truncated is True

        with pytest.raises(ArchiveValidationError):
            session.read_preview("data\\new.txt", max_bytes=-1)
        with pytest.raises(ArchiveNotFoundError):
            session.read_preview("data\\missing.ini", max_bytes=64)

    assert session.closed is True
    session.close()
    with pytest.raises(ArchiveIOError):
        session.get_entries()

    # Reversed custom load order lets base override patch.
    with BigOverlaySession.from_archives([patch, base]) as reversed_session:
        assert reversed_session.source_dir is None
        assert reversed_session.source_label == "Overlay (2 archives)"
        entries = {e.name.lower(): e for e in reversed_session.get_entries()}
        assert entries["data\\ini\\weapon.ini"].source_archive == base.resolve()
        assert entries["data\\ini\\weapon.ini"].override_count == 1

    # Single-archive custom overlay and empty directory overlay labels.
    with BigOverlaySession.from_archives([base]) as single_session:
        assert single_session.source_label == "Overlay: 01_base.big"

    empty_dir = tmp_path / "empty_stack"
    empty_dir.mkdir()
    with BigOverlaySession.from_directory(empty_dir) as empty_session:
        assert empty_session.source_label == "Overlay: empty_stack (empty)"
        assert empty_session.mounted_archives == ()
        assert empty_session.get_entries() == []
        # Extracting an empty overlay is a safe no-op.
        empty_session.extract(tmp_path / "empty_extract")

    one_dir = tmp_path / "single_dir"
    one_dir.mkdir()
    _write_big(one_dir / "solo.big", {"a.txt": b"1"})
    with BigOverlaySession.from_directory(one_dir) as one_dir_session:
        assert one_dir_session.source_label == "Overlay: single_dir (1 archive)"


def test_overlay_open_validation_and_corrupt_archive_errors(tmp_path: Path) -> None:
    with pytest.raises(ArchiveNotFoundError):
        BigOverlaySession.from_directory(tmp_path / "missing_dir")

    with pytest.raises(ArchiveValidationError):
        BigOverlaySession.from_archives([])

    with pytest.raises(ArchiveNotFoundError):
        BigOverlaySession.from_archives([tmp_path / "missing.big"])

    corrupt_dir = tmp_path / "corrupt_dir"
    corrupt_dir.mkdir()
    corrupt_big = corrupt_dir / "bad.big"
    corrupt_big.write_bytes(b"NOT_A_BIG4")

    with pytest.raises(ArchiveFormatError):
        BigOverlaySession.from_directory(corrupt_dir)
    with pytest.raises(ArchiveFormatError):
        BigOverlaySession.from_archives([corrupt_big])


def test_overlay_find_overwrites_and_extract_direct_and_safe_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stack_dir, _base, _patch = _make_two_layer_archives(tmp_path)
    out_dir = tmp_path / "out"

    with BigOverlaySession.from_directory(stack_dir) as session:
        # Non-existent destination has zero overwrites; file destination fails.
        assert session.find_overwrites(out_dir) == []
        not_a_dir = tmp_path / "plain_file"
        not_a_dir.write_bytes(b"x")
        with pytest.raises(ArchiveValidationError):
            session.find_overwrites(not_a_dir)
        with pytest.raises(ArchiveValidationError):
            session.extract(not_a_dir)
        with pytest.raises(ArchiveNotFoundError):
            session.extract(out_dir, create_directories=False)

        # Single-entry extraction (normal, zero-byte with progress, cancelled, bad dir).
        single_out = tmp_path / "weapon_out.ini"
        progress_log: list[ProgressInfo] = []

        def record_progress(info: ProgressInfo) -> bool:
            progress_log.append(info)
            return True

        written = session.extract_entry_to_file(
            "data\\ini\\weapon.ini",
            single_out,
            progress_callback=record_progress,
        )
        assert written == len(b"Damage = 99\n" * 16)
        assert single_out.read_bytes() == b"Damage = 99\n" * 16
        assert len(progress_log) > 0

        empty_out = tmp_path / "empty_out.txt"
        empty_events: list[ProgressInfo] = []

        def record_empty(info: ProgressInfo) -> bool:
            empty_events.append(info)
            return True

        assert (
            session.extract_entry_to_file(
                "data\\empty.txt",
                empty_out,
                progress_callback=record_empty,
            )
            == 0
        )
        assert len(empty_events) == 1

        with pytest.raises(OperationCancelledError):
            session.extract_entry_to_file(
                "data\\ini\\weapon.ini",
                tmp_path / "cancelled_entry.ini",
                progress_callback=lambda _info: False,
            )
        assert not (tmp_path / "cancelled_entry.ini").exists()

        with pytest.raises(OperationCancelledError):
            session.extract_entry_to_file(
                "data\\empty.txt",
                tmp_path / "cancelled_empty.txt",
                progress_callback=lambda _info: False,
            )
        assert not (tmp_path / "cancelled_empty.txt").exists()

        with pytest.raises(ArchiveNotFoundError):
            session.extract_entry_to_file(
                "data\\new.txt",
                tmp_path / "no_parent" / "new.txt",
            )

        # Direct directory extraction extracts winning entries.
        direct_dir = tmp_path / "direct_out"
        direct_progress: list[ProgressInfo] = []

        def record_direct(info: ProgressInfo) -> bool:
            direct_progress.append(info)
            return True

        session.extract(
            direct_dir,
            progress_callback=record_direct,
            safe_mode=False,
        )
        assert (direct_dir / "data" / "ini" / "weapon.ini").read_bytes() == (
            b"Damage = 99\n" * 16
        )
        assert (
            direct_dir / "data" / "ini" / "armor.ini"
        ).read_bytes() == b"Armor = 5\n"
        assert (direct_dir / "data" / "new.txt").read_bytes() == b"patch-only"
        assert (direct_dir / "data" / "empty.txt").read_bytes() == b""
        assert len(direct_progress) > 0

        # find_overwrites detects file and directory collisions accurately.
        safe_dir = tmp_path / "safe_out"
        (safe_dir / "data" / "ini").mkdir(parents=True)
        existing_weapon = safe_dir / "data" / "ini" / "weapon.ini"
        existing_weapon.write_bytes(b"old-weapon")
        (safe_dir / "data" / "new.txt").mkdir()

        conflicts = session.find_overwrites(safe_dir)
        by_name = {c.name.lower(): c for c in conflicts}
        assert set(by_name) == {"data\\ini\\weapon.ini", "data\\new.txt"}
        assert by_name["data\\ini\\weapon.ini"].existing_size == len(b"old-weapon")
        assert by_name["data\\ini\\weapon.ini"].is_directory is False
        assert by_name["data\\new.txt"].is_directory is True

        # Extracting when a directory collision exists fails before modifying disk.
        with pytest.raises(ArchiveIOError, match="existing directory"):
            session.extract(safe_dir, safe_mode=True)
        assert existing_weapon.read_bytes() == b"old-weapon"

        # Remove directory collision; safe_mode cancellation leaves original untouched.
        (safe_dir / "data" / "new.txt").rmdir()
        with pytest.raises(OperationCancelledError):
            session.extract(
                safe_dir,
                progress_callback=lambda _info: False,
                safe_mode=True,
            )
        assert existing_weapon.read_bytes() == b"old-weapon"
        assert not (safe_dir / "data" / "new.txt").exists()

        # Safe-mode rollback restores overwritten files and cleans new files on error.
        real_replace = os.replace
        replace_calls = 0

        def fail_second_commit(src: Any, dst: Any) -> None:
            nonlocal replace_calls
            if ".lotm-forge-stage-" in str(src):
                replace_calls += 1
                if replace_calls == 2:
                    raise OSError("disk full during commit")
            real_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(os, "replace", fail_second_commit)
            with pytest.raises(ArchiveIOError, match="disk full during commit"):
                session.extract(safe_dir, safe_mode=True)
        assert existing_weapon.read_bytes() == b"old-weapon"
        assert not (safe_dir / "data" / "new.txt").exists()
        # No hidden staging/backup directories left behind.
        leftovers = [p.name for p in safe_dir.iterdir() if ".lotm-forge-" in p.name]
        assert leftovers == []

        # Safe-mode commit succeeds and overwrites cleanly.
        session.extract(safe_dir, safe_mode=True)
        assert existing_weapon.read_bytes() == b"Damage = 99\n" * 16
        assert (safe_dir / "data" / "new.txt").read_bytes() == b"patch-only"
        leftovers = [p.name for p in safe_dir.iterdir() if ".lotm-forge-" in p.name]
        assert leftovers == []


def test_overlay_error_translation_and_edge_branches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "mock.big"
    archive_path.write_bytes(b"BIG4")
    fake = _FakeNativeOverlay([archive_path])
    session = BigOverlaySession(
        fake,  # type: ignore[arg-type]
        source_path=tmp_path,
        source_dir=None,
        label="Overlay: mock.big",
    )

    fake.resolve_fn = lambda _n: (_ for _ in ()).throw(BigArchiveError("io boom"))
    with pytest.raises(ArchiveIOError):
        session.read_preview("a.ini", max_bytes=16)

    fake.resolve_fn = lambda _n: (_ for _ in ()).throw(RuntimeError("unexpected"))
    with pytest.raises(ArchiveError):
        session.read_preview("a.ini", max_bytes=16)

    fake.get_entries_fn = lambda _p: (_ for _ in ()).throw(BigArchiveError("bad idx"))
    with pytest.raises(ArchiveIOError):
        session.get_entries()
    with pytest.raises(ArchiveIOError):
        session.find_overwrites(tmp_path)
    with pytest.raises(ArchiveIOError):
        session.extract(tmp_path)

    # Preview multi-chunk truncation and stream error translation.
    fake_entry = _FakeOverlayEntry("big.ini", 10, 0, archive_path, 0)
    fake.resolve_fn = lambda _n: fake_entry
    fake.read_entry_fn = lambda _n: (_ for _ in ()).throw(BigArchiveError("read fail"))
    with pytest.raises(ArchiveIOError):
        session.read_preview("big.ini", max_bytes=20)

    def stream_chunks(
        _name: str,
        cb: Callable[[memoryview], bool | None],
    ) -> None:
        assert cb(memoryview(b"abc")) is True
        assert cb(memoryview(b"def")) is True
        assert cb(memoryview(b"ghij")) is False
        assert cb(memoryview(b"extra")) is False

    fake.stream_entry_fn = stream_chunks
    payload = session.read_preview("big.ini", max_bytes=8)
    assert payload.data == b"abcdefgh"
    assert payload.truncated is True

    def stream_cancel_raises(
        _name: str,
        cb: Callable[[memoryview], bool | None],
    ) -> None:
        cb(memoryview(b"abcdefghij"))
        raise BigArchiveError("stopped by callback")

    fake.stream_entry_fn = stream_cancel_raises
    assert session.read_preview("big.ini", max_bytes=4).data == b"abcd"

    fake.stream_entry_fn = lambda _n, _cb: (_ for _ in ()).throw(
        BigArchiveError("broken stream"),
    )
    with pytest.raises(ArchiveIOError):
        session.read_preview("big.ini", max_bytes=4)

    fake.stream_entry_fn = lambda _n, _cb: (_ for _ in ()).throw(
        RuntimeError("unexpected stream"),
    )
    with pytest.raises(ArchiveError):
        session.read_preview("big.ini", max_bytes=4)

    # Zero-byte cancellation during directory extract + mkdir OSError + stat OSError.
    empty_entry = _FakeOverlayEntry("empty.txt", 0, 0, archive_path, 0)
    fake.get_entries_fn = lambda _p: [empty_entry]
    fake.stream_entry_fn = lambda _n, _cb: None
    with pytest.raises(OperationCancelledError):
        session.extract(
            tmp_path / "cancel_empty_dir",
            progress_callback=lambda _info: False,
        )

    existing_file = tmp_path / "stat_fail" / "empty.txt"
    existing_file.parent.mkdir()
    existing_file.write_bytes(b"123")
    resolved_existing = existing_file.resolve()

    class _BadStatPath(Path):
        def exists(self, *, follow_symlinks: bool = True) -> bool:
            return True

        def is_dir(self) -> bool:
            return False

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            raise OSError("stat denied")

    with monkeypatch.context() as mp:
        mp.setattr(
            overlay_module,
            "validate_extract_target",
            lambda _out, _vp: _BadStatPath(resolved_existing),
        )
        with pytest.raises(ArchiveIOError, match="Could not inspect existing file"):
            session.find_overwrites(existing_file.parent)

    def fail_mkdir(
        self: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        raise OSError("mkdir denied")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "mkdir", fail_mkdir)
        with pytest.raises(ArchiveIOError, match="Could not create extraction"):
            session.extract(tmp_path / "uncreatable")

    def fail_temp(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("temp denied")

    with monkeypatch.context() as mp:
        mp.setattr(tempfile, "NamedTemporaryFile", fail_temp)
        with pytest.raises(ArchiveIOError):
            session.extract_entry_to_file("big.ini", tmp_path / "never.ini")
        with pytest.raises(ArchiveIOError):
            session.extract(tmp_path / "direct_temp_fail")

    # Closing an already-closed underlying native overlay is a safe no-op.
    fake.closed = True
    session.close()
    assert overlay_module.BigOverlaySession is BigOverlaySession
