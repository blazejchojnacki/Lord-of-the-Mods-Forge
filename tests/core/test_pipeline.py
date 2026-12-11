"""
@file tests/core/test_pipeline.py
@brief Unit tests for DocumentOrigin, StagedPatchStore, and ArchiveEditor exports.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from lotm_forge.core.errors import (
    ArchiveError,
    ArchiveValidationError,
    OperationCancelledError,
)
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.pipeline import (
    ArchiveOrigin,
    DiskOrigin,
    StagedEntry,
    StagedPatchStore,
    export_staged_archive,
)
from lotm_forge.core.session import BigArchiveSession, ProgressInfo, pack_directory


def _build_sample_big(tmp_path: Path, name: str, files: dict[str, bytes]) -> Path:
    src_dir = tmp_path / f"{name}_src"
    for rel, content in files.items():
        target = src_dir / Path(rel.replace("\\", "/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    out_big = tmp_path / f"{name}.big"
    return pack_directory(src_dir, out_big)


def test_document_origin_dataclasses(tmp_path: Path) -> None:
    disk = DiskOrigin(file_path=tmp_path / "gamedata.ini")
    archive = ArchiveOrigin(
        workspace_id="tab-1",
        source_archives=(tmp_path / "INI.big",),
        source_label="INI.big",
        entry_name="data\\ini\\gamedata.ini",
        is_overlay=False,
    )
    assert disk.file_path.name == "gamedata.ini"
    assert archive.workspace_id == "tab-1"
    assert archive.is_overlay is False


def test_staged_patch_store_lifecycle_and_normalization() -> None:
    store = StagedPatchStore()
    assert store.count == 0
    assert store.total_bytes == 0
    assert store.entries() == ()

    first = store.stage("data/ini/gamedata.ini", b"GameData\nEnd\n", "utf-8")
    assert first.virtual_path == "data\\ini\\gamedata.ini"
    assert store.count == 1
    assert store.total_bytes == len(b"GameData\nEnd\n")
    assert store.has_entry("DATA\\INI\\GAMEDATA.INI")
    assert store.get("data/ini/GAMEDATA.INI") == first

    # Case-insensitive replacement overwrites the prior entry instead of duplicating.
    replaced = store.stage(
        "Data\\Ini\\GameData.ini", b"GameData\n    X = 1\nEnd\n", "cp1252"
    )
    assert store.count == 1
    assert store.get("data\\ini\\gamedata.ini") == replaced

    store.stage("data/lotr.str", b'Misc:Yes\n"Yes"\nEND\n', "cp1252")
    assert store.count == 2
    assert [item.virtual_path for item in store.entries()] == [
        "Data\\Ini\\GameData.ini",
        "data\\lotr.str",
    ]

    assert store.unstage("DATA/LOTR.STR") is True
    assert store.unstage("data\\missing.ini") is False
    assert store.count == 1

    assert store.clear() == 1
    assert store.clear() == 0
    assert store.count == 0
    assert store.total_bytes == 0


def test_staged_patch_store_rejects_empty_virtual_path() -> None:
    store = StagedPatchStore()
    with pytest.raises(ArchiveValidationError):
        store.stage("   ", b"x", "utf-8")
    with pytest.raises(ArchiveValidationError):
        store.stage("///", b"x", "utf-8")


def test_staged_patch_store_thread_safety() -> None:
    store = StagedPatchStore()
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            path = f"data\\ini\\unit_{idx}.ini"
            store.stage(path, b"Object A\nEnd\n", "utf-8")
            assert store.has_entry(path)
            _ = store.entries()
            _ = store.total_bytes
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert store.count == 16


def test_export_staged_archive_empty_rejected(tmp_path: Path) -> None:
    src_big = _build_sample_big(tmp_path, "base", {"data\\a.ini": b"A\n"})
    with pytest.raises(ArchiveValidationError):
        export_staged_archive(src_big, (), tmp_path / "out.big", patch_only=True)


def test_export_staged_archive_patch_only_and_full_session_exports(
    tmp_path: Path,
) -> None:
    base_big = _build_sample_big(
        tmp_path,
        "base",
        {
            "data\\ini\\a.ini": b"Object OriginalA\nEnd\n",
            "data\\ini\\b.ini": b"Object UntouchedB\nEnd\n",
        },
    )
    staged = (
        StagedEntry(
            virtual_path="data\\ini\\a.ini",
            data=b"Object EditedA\nEnd\n",
            encoding="utf-8",
        ),
    )

    patch_out = export_staged_archive(
        base_big,
        staged,
        tmp_path / "patch.big",
        patch_only=True,
    )
    with BigArchiveSession(patch_out) as patch_sess:
        names = [e.name for e in patch_sess.get_entries()]
        assert names == ["data\\ini\\a.ini"]
        assert (
            patch_sess.read_preview("data\\ini\\a.ini", 1024).data
            == b"Object EditedA\nEnd\n"
        )

    progress_events: list[ProgressInfo] = []

    def collect_progress(info: ProgressInfo) -> bool:
        progress_events.append(info)
        return True

    full_out = tmp_path / "full.big"
    with BigArchiveSession(base_big) as base_sess:
        exported = export_staged_archive(
            base_sess,
            staged,
            full_out,
            patch_only=False,
            progress_callback=collect_progress,
        )
    assert exported == full_out.resolve()
    assert len(progress_events) >= 1
    with BigArchiveSession(full_out) as full_sess:
        assert sorted(e.name for e in full_sess.get_entries()) == [
            "data\\ini\\a.ini",
            "data\\ini\\b.ini",
        ]
        assert (
            full_sess.read_preview("data\\ini\\a.ini", 1024).data
            == b"Object EditedA\nEnd\n"
        )
        assert (
            full_sess.read_preview("data\\ini\\b.ini", 1024).data
            == b"Object UntouchedB\nEnd\n"
        )


def test_export_staged_archive_from_overlay_session(tmp_path: Path) -> None:
    low_big = _build_sample_big(
        tmp_path,
        "low",
        {
            "data\\ini\\a.ini": b"Object Base\nEnd\n",
            "data\\ini\\c.ini": b"Object LowOnly\nEnd\n",
        },
    )
    high_big = _build_sample_big(
        tmp_path,
        "high",
        {"data\\ini\\a.ini": b"Object HighOverride\nEnd\n"},
    )
    staged = (
        StagedEntry(
            virtual_path="data\\ini\\a.ini",
            data=b"Object StagedWinner\nEnd\n",
            encoding="utf-8",
        ),
    )

    out_big = tmp_path / "overlay_rebuilt.big"
    with BigOverlaySession.from_archives([low_big, high_big]) as overlay_sess:
        export_staged_archive(
            overlay_sess,
            staged,
            out_big,
            patch_only=False,
        )

    with BigArchiveSession(out_big) as rebuilt:
        assert (
            rebuilt.read_preview("data\\ini\\a.ini", 1024).data
            == b"Object StagedWinner\nEnd\n"
        )
        assert (
            rebuilt.read_preview("data\\ini\\c.ini", 1024).data
            == b"Object LowOnly\nEnd\n"
        )


def test_export_staged_archive_cancellation_and_missing_source(
    tmp_path: Path,
) -> None:
    base_big = _build_sample_big(
        tmp_path,
        "base_cancel",
        {
            "data\\ini\\a.ini": b"A" * 1024,
            "data\\ini\\b.ini": b"B" * 1024,
        },
    )
    staged = (
        StagedEntry(
            virtual_path="data\\ini\\a.ini",
            data=b"Object Edited\nEnd\n",
            encoding="utf-8",
        ),
    )

    with pytest.raises(OperationCancelledError):
        export_staged_archive(
            base_big,
            staged,
            tmp_path / "cancelled.big",
            patch_only=False,
            progress_callback=lambda _info: False,
        )

    with pytest.raises(ArchiveError):
        export_staged_archive(
            tmp_path / "missing_source.big",
            staged,
            tmp_path / "failed.big",
            patch_only=True,
        )
