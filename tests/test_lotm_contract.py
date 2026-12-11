"""
@file tests/test_lotm_contract.py
@brief Thin integration smoke test verifying the PyPI lotm 0.8.0 API contract.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import tomllib
import warnings
from pathlib import Path

import pytest
from lotm.big import pack_to_memory

from lotm_forge.core import LOTM_VERSION
from lotm_forge.core.diff import compare_archives
from lotm_forge.core.errors import (
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveValidationError,
    OperationCancelledError,
)
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.session import BigArchiveSession, ProgressInfo, pack_directory


def _build_sample_archive(tmp_path: Path) -> tuple[Path, bytes]:
    """Create a small valid BIG4 archive via pack_directory for contract checks."""
    source_dir = tmp_path / "mod_src"
    ini_dir = source_dir / "data" / "ini"
    ini_dir.mkdir(parents=True)

    weapon_bytes = b"Weapon TestSword\n  Damage = 42\nEnd\n" * 16
    (ini_dir / "weapon.ini").write_bytes(weapon_bytes)
    (source_dir / "data" / "empty.txt").write_bytes(b"")
    (source_dir / "readme.txt").write_bytes(b"hello forge")

    archive_path = tmp_path / "sample.big"
    progress_events: list[ProgressInfo] = []

    def on_progress(info: ProgressInfo) -> bool:
        progress_events.append(info)
        return True

    packed = pack_directory(source_dir, archive_path, progress_callback=on_progress)
    assert packed == archive_path.resolve()
    assert archive_path.is_file()
    assert len(progress_events) > 0
    return archive_path, weapon_bytes


def test_lotm_dependency_is_exact_pin_and_matches_runtime() -> None:
    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    payload = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    dependencies = payload["project"]["dependencies"]
    lotm_specs = [
        dep for dep in dependencies if dep.lower().startswith("lord-of-the-mods")
    ]
    assert len(lotm_specs) == 1
    assert lotm_specs[0].startswith("lord-of-the-mods==")
    pinned_version = lotm_specs[0].split("==", maxsplit=1)[1]
    assert pinned_version == LOTM_VERSION


def test_lotm_pack_browse_preview_extract_and_close_contract(
    tmp_path: Path,
) -> None:
    archive_path, weapon_bytes = _build_sample_archive(tmp_path)

    with BigArchiveSession(archive_path) as session:
        assert session.source_path == archive_path
        assert session.source_label == "sample.big"
        assert session.closed is False

        entries = session.get_entries()
        names = {e.name.lower() for e in entries}
        assert names == {
            "data\\ini\\weapon.ini",
            "data\\empty.txt",
            "readme.txt",
        }

        filtered = session.get_entries("data\\ini\\*")
        assert len(filtered) == 1
        assert filtered[0].size == len(weapon_bytes)

        full_preview = session.read_preview("readme.txt", max_bytes=1024)
        assert full_preview.data == b"hello forge"
        assert full_preview.total_size == 11
        assert full_preview.truncated is False

        capped_preview = session.read_preview("data\\ini\\weapon.ini", max_bytes=32)
        assert capped_preview.data == weapon_bytes[:32]
        assert capped_preview.total_size == len(weapon_bytes)
        assert capped_preview.truncated is True

        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            zero_preview = session.read_preview("readme.txt", max_bytes=0)
        assert caught_warnings == []
        assert zero_preview.data == b""
        assert zero_preview.total_size == 11
        assert zero_preview.truncated is True

        with pytest.raises(ArchiveValidationError):
            session.read_preview("readme.txt", max_bytes=-1)

        with pytest.raises(ArchiveNotFoundError):
            session.read_preview("data\\missing.ini", max_bytes=64)

        extract_dir = tmp_path / "extracted"
        extract_events: list[ProgressInfo] = []

        def record_extract(info: ProgressInfo) -> bool:
            extract_events.append(info)
            return True

        session.extract(
            extract_dir,
            filter_pattern="data\\ini\\*",
            progress_callback=record_extract,
        )
        assert len(extract_events) > 0
        assert (extract_dir / "data" / "ini" / "weapon.ini").read_bytes() == (
            weapon_bytes
        )
        assert not (extract_dir / "readme.txt").exists()

        single_out = tmp_path / "single_weapon.ini"
        written = session.extract_entry_to_file("data\\ini\\weapon.ini", single_out)
        assert written == len(weapon_bytes)
        assert single_out.read_bytes() == weapon_bytes

        empty_out = tmp_path / "single_empty.txt"
        empty_events: list[ProgressInfo] = []

        def record_empty(info: ProgressInfo) -> bool:
            empty_events.append(info)
            return True

        written_empty = session.extract_entry_to_file(
            "data\\empty.txt",
            empty_out,
            progress_callback=record_empty,
        )
        assert written_empty == 0
        assert empty_out.read_bytes() == b""
        assert len(empty_events) == 1

        with pytest.raises(ArchiveNotFoundError):
            session.extract_entry_to_file(
                "readme.txt",
                tmp_path / "no_such_dir" / "readme.txt",
            )

    assert session.closed is True
    with pytest.raises(ArchiveIOError):
        session.get_entries()


def test_lotm_cooperative_cancellation_contract(tmp_path: Path) -> None:
    archive_path, _ = _build_sample_archive(tmp_path)

    with (
        BigArchiveSession(archive_path) as session,
        pytest.raises(OperationCancelledError),
    ):
        session.extract(
            tmp_path / "cancelled_dir",
            progress_callback=lambda _info: False,
        )

    cancelled_file = tmp_path / "cancelled_single.ini"
    with (
        BigArchiveSession(archive_path) as session,
        pytest.raises(OperationCancelledError),
    ):
        session.extract_entry_to_file(
            "data\\ini\\weapon.ini",
            cancelled_file,
            progress_callback=lambda _info: False,
        )
    assert not cancelled_file.exists()

    with pytest.raises(OperationCancelledError):
        pack_directory(
            tmp_path / "mod_src",
            tmp_path / "cancelled_pack.big",
            progress_callback=lambda _info: False,
        )


def test_lotm_find_overwrites_and_safe_mode_extraction_contract(
    tmp_path: Path,
) -> None:
    archive_path, weapon_bytes = _build_sample_archive(tmp_path)
    out_dir = tmp_path / "safe_out"

    with BigArchiveSession(archive_path) as session:
        # Missing destination directory reports zero conflicts.
        assert session.find_overwrites(out_dir) == []

        # Create a file collision and a directory collision.
        (out_dir / "data" / "ini").mkdir(parents=True)
        existing_weapon = out_dir / "data" / "ini" / "weapon.ini"
        existing_weapon.write_bytes(b"original-content")
        (out_dir / "readme.txt").mkdir()

        conflicts = session.find_overwrites(out_dir)
        by_name = {item.name.lower(): item for item in conflicts}
        assert set(by_name) == {"data\\ini\\weapon.ini", "readme.txt"}
        assert by_name["data\\ini\\weapon.ini"].existing_size == len(
            b"original-content",
        )
        assert by_name["data\\ini\\weapon.ini"].is_directory is False
        assert by_name["readme.txt"].is_directory is True

        # Filtered scan isolates only matching entries.
        ini_conflicts = session.find_overwrites(out_dir, filter_pattern="data\\ini\\*")
        assert len(ini_conflicts) == 1
        assert ini_conflicts[0].name.lower() == "data\\ini\\weapon.ini"

        # Transactional safe_mode rolls back cleanly when cancelled mid-extraction.
        with pytest.raises(OperationCancelledError):
            session.extract(
                out_dir,
                filter_pattern="data\\ini\\*",
                progress_callback=lambda _info: False,
                safe_mode=True,
            )
        assert existing_weapon.read_bytes() == b"original-content"

        # Transactional safe_mode commits cleanly on completion.
        session.extract(
            out_dir,
            filter_pattern="data\\ini\\*",
            safe_mode=True,
        )
        assert existing_weapon.read_bytes() == weapon_bytes


def test_lotm_v080_overlay_and_diff_parity_contract(tmp_path: Path) -> None:
    base_arc = tmp_path / "01_base.big"
    patch_arc = tmp_path / "02_patch.big"
    base_arc.write_bytes(
        pack_to_memory(
            {
                "data/ini/weapon.ini": b"Damage = 10\n",
                "data/ini/same.ini": b"Same = 1\n",
            },
        ),
    )
    patch_arc.write_bytes(
        pack_to_memory(
            {
                "data/added.txt": b"new-content",
                "data/ini/weapon.ini": b"Damage = 99\n" * 4,
                "data/ini/same.ini": b"Same = 1\n",
            },
        ),
    )

    with BigOverlaySession.from_archives([base_arc, patch_arc]) as overlay:
        chain = overlay.resolve_override_chain("data\\ini\\weapon.ini")
        assert [item.source_archive for item in chain] == [
            base_arc.resolve(),
            patch_arc.resolve(),
        ]
        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            zero = overlay.read_preview("data\\added.txt", max_bytes=0)
        assert caught_warnings == []
        assert zero.data == b""
        assert zero.truncated is True

        capped = overlay.read_preview("data\\ini\\weapon.ini", max_bytes=12)
        assert capped.data == b"Damage = 99\n"
        assert capped.truncated is True

        extract_dir = tmp_path / "ov_out"
        (extract_dir / "data" / "ini").mkdir(parents=True)
        (extract_dir / "data" / "ini" / "weapon.ini").write_bytes(b"existing")
        conflicts = overlay.find_overwrites(extract_dir)
        assert [c.name.lower() for c in conflicts] == ["data\\ini\\weapon.ini"]
        overlay.extract(extract_dir, safe_mode=True)
        assert (extract_dir / "data" / "ini" / "weapon.ini").read_bytes() == (
            b"Damage = 99\n" * 4
        )

    events: list[ProgressInfo] = []

    def _record_compare(info: ProgressInfo) -> bool:
        events.append(info)
        return True

    summary, base_sess, target_sess = compare_archives(
        base_arc,
        patch_arc,
        progress_callback=_record_compare,
    )
    try:
        assert len(events) > 0
        by_name = {entry.name.lower(): entry for entry in summary.entries}
        mod = by_name["data\\ini\\weapon.ini"]
        assert mod.base_size == len(b"Damage = 10\n")
        assert mod.target_size == len(b"Damage = 99\n" * 4)
        assert mod.size_delta == mod.target_size - mod.base_size
    finally:
        base_sess.close()
        target_sess.close()
