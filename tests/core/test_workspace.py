"""
@file tests/core/test_workspace.py
@brief Pure-Python unit and contract tests for core/workspace.py.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NoReturn

import pytest
from lotm.big import pack_to_memory

from lotm_forge.core.errors import (
    ArchiveIOError,
    OperationCancelledError,
    WorkspaceError,
)
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.session import BigArchiveSession
from lotm_forge.core.tree_builder import iter_node_files
from lotm_forge.core.workspace import (
    AVAILABLE_LUA_DIALECTS,
    DEFAULT_LUA_DIALECT,
    EXTERNAL_ENTRYPOINT_CLASSES,
    REFERENCEABLE_CONSTRUCT_CLASSES,
    DuplicateConstructInfo,
    DuplicateDefineInfo,
    DuplicateStrInfo,
    OverlayShadowInfo,
    ProblemCategory,
    ProblemSeverity,
    ReferenceRole,
    SymbolKind,
    WorkspaceIndexService,
    WorkspaceProgressInfo,
    WorkspaceScopeOptions,
    build_workspace_folder_tree,
    read_disk_preview,
    resolve_game_load_order,
)


def _create_sample_mod_dir(root: Path) -> Path:
    """Create a synthetic disk mod directory exercising all diagnostic categories."""
    ini_dir = root / "data" / "ini"
    inc_dir = ini_dir / "includes"
    str_dir = root / "data" / "str"
    scripts_dir = root / "data" / "scripts"
    ini_dir.mkdir(parents=True)
    inc_dir.mkdir(parents=True)
    str_dir.mkdir(parents=True)
    scripts_dir.mkdir(parents=True)

    (inc_dir / "shared.inc").write_text(
        "#define HERO_HP 500\n#define HERO_HP 750\nMaxHealth = HERO_HP\n",
        encoding="utf-8",
    )
    (inc_dir / "unused.inc").write_text("Side = Men\n", encoding="utf-8")
    (ini_dir / "weapon.ini").write_text(
        "Weapon TestSword\n"
        "    AttackRange = 100\n"
        "End\n"
        "Weapon OrphanBlade\n"
        "    AttackRange = 50\n"
        "End\n",
        encoding="utf-8",
    )
    (ini_dir / "hero.ini").write_text(
        '#include "includes/shared.inc"\n'
        '#include "includes/missing.inc"\n'
        "Object GondorHero\n"
        "    DisplayName = OBJECT:GondorHero\n"
        "    BuildVariations = OBJECT:MissingStrKey\n"
        "    CommandSet = MissingCmdSet\n"
        "    MaxHealth = HERO_HP\n"
        "    Side = Men\n"
        "    BeginScript\n"
        '        CurDrawablePlaySound("MissingAudioEvent")\n'
        "    EndScript\n"
        "    WeaponSet\n"
        "        Weapon = PRIMARY TestSword\n"
        "        Weapon = SECONDARY GhostWeapon\n"
        "    End\n"
        "End\n",
        encoding="utf-8",
    )
    (ini_dir / "patch_hero.ini").write_text(
        "Object GondorHero\n"
        "    Side = Elves\n"
        "    CommandPoints = 10\n"
        "    Draw = W3DScriptedModelDraw TagPatch\n"
        "    End\n"
        "End\n",
        encoding="utf-8",
    )
    (ini_dir / "broken.ini").write_text(
        "Object BrokenUnit\n    Side = Men\n",
        encoding="utf-8",
    )
    (str_dir / "lotr.str").write_text(
        "OBJECT:GondorHero\n"
        '"Hero One"\n'
        "End\n"
        "OBJECT:GondorHero\n"
        '"Hero Two"\n'
        "End\n"
        "OBJECT:UnusedStrKey\n"
        '"Never Used"\n'
        "End\n",
        encoding="utf-8",
    )
    (scripts_dir / "bad.lua").write_text(
        "function broken_lua(\n",
        encoding="utf-8",
    )
    return root


def test_reexported_constants_and_progress_percent() -> None:
    assert "CommandSet" in REFERENCEABLE_CONSTRUCT_CLASSES
    assert isinstance(EXTERNAL_ENTRYPOINT_CLASSES, frozenset)
    assert len(AVAILABLE_LUA_DIALECTS) >= 1
    assert DEFAULT_LUA_DIALECT == "4.0"

    assert WorkspaceProgressInfo("a.ini", 0, 0, "indexing").percent == 0.0
    assert WorkspaceProgressInfo("a.ini", 5, 10, "indexing").percent == 50.0
    assert WorkspaceProgressInfo("a.ini", 20, 10, "indexing").percent == 100.0
    assert WorkspaceProgressInfo("a.ini", -1, 10, "indexing").percent == 0.0


def test_build_workspace_folder_tree_filters_staging_temp_and_symlinks(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mod_root"
    (root / "data" / "ini").mkdir(parents=True)
    (root / "data" / "ini" / "hero.ini").write_bytes(b"Object A\nEnd\n")
    (root / "readme.txt").write_bytes(b"hello")
    # Staging directories and atomic temp files must be skipped.
    (root / ".lotm-forge-abc").mkdir()
    (root / ".lotm-forge-abc" / "tmp.ini").write_bytes(b"skip")
    (root / ".lotm_stg_123").mkdir()
    (root / ".lotm_stg_123" / "tmp2.ini").write_bytes(b"skip")
    (root / ".hero.ini.1234.tmp").write_bytes(b"skip")

    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    escape_link = root / "escape.txt"
    broken_link = root / "broken.txt"
    links_created = False
    try:
        os.symlink(outside, escape_link)
        os.symlink(tmp_path / "does_not_exist.txt", broken_link)
        links_created = True
    except OSError:
        links_created = False

    tree = build_workspace_folder_tree(root)
    rel_names = {entry.name.lower() for entry in iter_node_files(tree)}
    assert rel_names == {"data\\ini\\hero.ini", "readme.txt"}
    if links_created:
        assert "escape.txt" not in rel_names
        assert "broken.txt" not in rel_names
    assert tree.file_count == 2
    assert tree.size == len(b"Object A\nEnd\n") + len(b"hello")

    # Cancellation raises OperationCancelledError.
    with pytest.raises(OperationCancelledError):
        build_workspace_folder_tree(root, cancel_check=lambda: True)

    # Missing path and file path raise WorkspaceError.
    with pytest.raises(WorkspaceError):
        build_workspace_folder_tree(tmp_path / "missing_dir")
    with pytest.raises(WorkspaceError):
        build_workspace_folder_tree(outside)


def test_build_workspace_folder_tree_handles_scandir_os_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "mod"
    root.mkdir()

    def _boom(_path: Path) -> NoReturn:
        raise OSError("access denied")

    monkeypatch.setattr(os, "scandir", _boom)
    with pytest.raises(WorkspaceError, match="scan workspace"):
        build_workspace_folder_tree(root)


def test_build_workspace_folder_tree_skips_symlinks_and_junctions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "mod"
    root.mkdir()
    real_file = root / "keep.ini"
    real_file.write_bytes(b"ok")

    class _FakeDirEntry:
        def __init__(
            self,
            path: Path,
            name: str,
            *,
            is_link: bool = False,
            is_junction: bool = False,
            is_directory: bool = False,
        ) -> None:
            self.path = str(path)
            self.name = name
            self._is_link = is_link
            self._is_junction = is_junction
            self._is_directory = is_directory

        def is_symlink(self) -> bool:
            return self._is_link

        def is_junction(self) -> bool:
            return self._is_junction

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return self._is_directory

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            return os.stat(self.path, follow_symlinks=follow_symlinks)

    class _FakeScan:
        def __enter__(self) -> list[_FakeDirEntry]:
            return [
                _FakeDirEntry(real_file, "keep.ini"),
                _FakeDirEntry(
                    root / "dir_link", "dir_link", is_link=True, is_directory=True
                ),
                _FakeDirEntry(root / "file_link.ini", "file_link.ini", is_link=True),
                _FakeDirEntry(
                    root / "junction_dir",
                    "junction_dir",
                    is_junction=True,
                    is_directory=True,
                ),
            ]

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(os, "scandir", lambda _p: _FakeScan())
    tree = build_workspace_folder_tree(root)
    assert [e.name for e in iter_node_files(tree)] == ["keep.ini"]


def test_read_disk_preview_bounds_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "sample.ini"
    payload = b"Object Hero\n    Side = Men\nEnd\n"
    target.write_bytes(payload)

    full = read_disk_preview(target, 1024)
    assert full.data == payload
    assert full.total_size == len(payload)
    assert full.truncated is False

    prefix = read_disk_preview(target, 6)
    assert prefix.data == b"Object"
    assert prefix.total_size == len(payload)
    assert prefix.truncated is True

    zero = read_disk_preview(target, 0)
    assert zero.data == b""
    assert zero.total_size == len(payload)
    assert zero.truncated is True

    with pytest.raises(WorkspaceError, match="non-negative"):
        read_disk_preview(target, -1)
    with pytest.raises(WorkspaceError, match="not found"):
        read_disk_preview(tmp_path / "missing.ini", 64)
    with pytest.raises(WorkspaceError):
        read_disk_preview(tmp_path, 64)

    # PermissionError on a directory vs regular file maps cleanly to WorkspaceError.
    def _deny_open(*_args: object, **_kwargs: object) -> NoReturn:
        raise PermissionError("access denied")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", _deny_open)
        with pytest.raises(WorkspaceError, match="not a regular file"):
            read_disk_preview(tmp_path, 64)
        with pytest.raises(WorkspaceError, match=r"preview 'sample\.ini'"):
            read_disk_preview(target, 64)


def test_workspace_service_disk_full_diagnostics_tracing_and_updates(
    tmp_path: Path,
) -> None:
    mod_root = _create_sample_mod_dir(tmp_path / "mod_ws")
    service = WorkspaceIndexService()
    progress_events: list[WorkspaceProgressInfo] = []

    def _record_progress(info: WorkspaceProgressInfo) -> bool:
        progress_events.append(info)
        return True

    handle = service.build_index(
        mod_root,
        scope=WorkspaceScopeOptions(include_scripts=True, include_archives=True),
        progress_callback=_record_progress,
    )
    assert handle.source_kind == "disk"
    assert handle.source_label == "mod_ws"
    assert handle.root_path == mod_root.resolve()
    assert handle.disk_root == mod_root.resolve()
    assert handle.lua_dialect == "4.0"
    assert handle.entry_count >= 7
    assert handle.documents_released is False
    assert len(progress_events) > 0
    assert len(service.list_entries(handle)) == handle.entry_count

    snapshot = service.analyze(handle)
    assert snapshot.count_for(ProblemCategory.PARSE_ERROR) >= 1
    assert snapshot.count_for(ProblemCategory.UNRESOLVED_INCLUDE) >= 1
    assert snapshot.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1
    assert snapshot.count_for(ProblemCategory.MISSING_STR_REF) >= 1
    assert snapshot.count_for(ProblemCategory.MISSING_SCRIPT_REF) >= 1
    assert snapshot.count_for(ProblemCategory.ORPHAN_INCLUDE) >= 1
    assert snapshot.count_for(ProblemCategory.ORPHAN_CONSTRUCT) >= 1
    assert snapshot.count_for(ProblemCategory.ORPHAN_STR) >= 1
    assert snapshot.count_for(ProblemCategory.DUPLICATE_CONSTRUCT) >= 1
    assert snapshot.count_for(ProblemCategory.DUPLICATE_DEFINE) >= 1
    assert snapshot.count_for(ProblemCategory.DUPLICATE_STR) >= 1
    assert snapshot.count_for(ProblemCategory.SCRIPT_DIAGNOSTIC) >= 1
    assert snapshot.count_for(ProblemCategory.OVERLAY_SHADOW) == 0

    dup_construct = next(
        p
        for p in snapshot.problems
        if p.category is ProblemCategory.DUPLICATE_CONSTRUCT
    )
    assert dup_construct.severity is ProblemSeverity.INFO
    assert isinstance(dup_construct.detail_payload, DuplicateConstructInfo)
    assert dup_construct.detail_payload.cross_file is True

    dup_define = next(
        p for p in snapshot.problems if p.category is ProblemCategory.DUPLICATE_DEFINE
    )
    assert isinstance(dup_define.detail_payload, DuplicateDefineInfo)
    assert dup_define.detail_payload.value_changed is True
    assert dup_define.severity is ProblemSeverity.WARNING

    dup_str = next(
        p for p in snapshot.problems if p.category is ProblemCategory.DUPLICATE_STR
    )
    assert isinstance(dup_str.detail_payload, DuplicateStrInfo)
    assert dup_str.detail_payload.text_changed is True
    assert dup_str.severity is ProblemSeverity.WARNING

    # Symbols cover constructs, defines, .str keys, and .inc files.
    symbol_kinds = {sym.kind for sym in snapshot.symbols}
    assert {
        SymbolKind.CONSTRUCT,
        SymbolKind.DEFINE,
        SymbolKind.STR_KEY,
        SymbolKind.INCLUDE_FILE,
    }.issubset(symbol_kinds)

    # Tracing & preprocessor queries.
    weapon_trace = service.trace_construct(handle, "TestSword", block_class="Weapon")
    assert weapon_trace.query_label == "Weapon TestSword"
    assert any(h.role is ReferenceRole.DEFINITION for h in weapon_trace.hits)
    assert any(h.role is ReferenceRole.REFERENCE for h in weapon_trace.hits)

    str_trace = service.trace_str(handle, "OBJECT:GondorHero")
    assert any(h.role is ReferenceRole.DEFINITION for h in str_trace.hits)

    inc_trace = service.trace_include(handle, "includes/shared.inc", transitive=False)
    assert len(inc_trace.hits) >= 1

    def_trace = service.trace_define(handle, "HERO_HP")
    assert any(h.role is ReferenceRole.DEFINITION for h in def_trace.hits)
    assert any(h.role is ReferenceRole.REFERENCE for h in def_trace.hits)

    hero_includes = service.list_includes_for(handle, "data/ini/hero.ini")
    assert len(hero_includes) >= 2
    shared_defines = service.list_defines_for(handle, "data/ini/includes/shared.inc")
    assert len(shared_defines) >= 1

    # Incremental update removes the missing CommandSet reference.
    updated_hero = (
        (mod_root / "data" / "ini" / "hero.ini")
        .read_text(encoding="utf-8")
        .replace("    CommandSet = MissingCmdSet\n", "")
        .encode("utf-8")
    )
    service.update_entry(handle, "data/ini/hero.ini", updated_hero)
    post_update = service.analyze(handle)
    assert post_update.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) < (
        snapshot.count_for(ProblemCategory.MISSING_CONSTRUCT_REF)
    )

    # release_documents() is idempotent and causes subsequent update_entry() to fail.
    handle.release_documents()
    assert handle.documents_released is True
    handle.release_documents()
    with pytest.raises(WorkspaceError, match="released"):
        service.update_entry(handle, "data/ini/hero.ini", updated_hero)


def test_workspace_service_archive_overlay_overrides_and_cancellation(
    tmp_path: Path,
) -> None:
    base_arc = tmp_path / "01_base.big"
    patch_arc = tmp_path / "02_patch.big"
    base_arc.write_bytes(
        pack_to_memory(
            {
                "data/ini/unit.ini": b"Object BaseUnit\n    Side = Men\nEnd\n",
                "data/ini/shared.ini": b"Object SharedUnit\n    Side = Men\nEnd\n",
            },
        ),
    )
    patch_arc.write_bytes(
        pack_to_memory(
            {
                "data/ini/shared.ini": b"Object SharedUnit\n    Side = Elves\nEnd\n",
            },
        ),
    )

    service = WorkspaceIndexService()

    # Single archive + staged override reflected in index, handle stays open.
    with BigArchiveSession(base_arc) as arc_session:
        handle = service.build_index(
            arc_session,
            overrides={
                "data\\ini\\unit.ini": (
                    b"Object BaseUnit\n    CommandSet = StagedGhostCmdSet\nEnd\n"
                ),
            },
        )
        assert arc_session.closed is False
        assert handle.source_kind == "archive"
        snap = service.analyze(handle)
        assert snap.count_for(ProblemCategory.MISSING_CONSTRUCT_REF) >= 1

    # Overlay session surfaces OVERLAY_SHADOW, borrowed handle stays open.
    with BigOverlaySession.from_archives([base_arc, patch_arc]) as ov_session:
        ov_handle = service.build_index(ov_session)
        assert ov_session.closed is False
        assert ov_handle.source_kind == "overlay"
        ov_snap = service.analyze(ov_handle)
        assert ov_snap.count_for(ProblemCategory.OVERLAY_SHADOW) >= 1
        shadow = next(
            p for p in ov_snap.problems if p.category is ProblemCategory.OVERLAY_SHADOW
        )
        assert isinstance(shadow.detail_payload, OverlayShadowInfo)
        assert shadow.detail_payload.override_count >= 1

    # Cooperative cancellation during build_index raises OperationCancelledError.
    with pytest.raises(OperationCancelledError):
        service.build_index(
            base_arc,
            progress_callback=lambda _info: False,
        )

    # Closed borrowed archive and overlay sessions raise ArchiveIOError cleanly.
    closed_arc = BigArchiveSession(base_arc)
    closed_arc.close()
    with pytest.raises(ArchiveIOError):
        service.build_index(closed_arc)

    closed_ov = BigOverlaySession.from_archives([base_arc, patch_arc])
    closed_ov.close()
    with pytest.raises(ArchiveIOError):
        service.build_index(closed_ov)


def test_resolve_game_load_order_layers_and_errors(tmp_path: Path) -> None:
    game_dir = tmp_path / "bfme"
    lang_dir = game_dir / "lang"
    mod_dir = tmp_path / "my_mod"
    lang_dir.mkdir(parents=True)
    mod_dir.mkdir(parents=True)

    exe = game_dir / "lotrbfme2.exe"
    exe.write_bytes(b"MZ")
    base_big = game_dir / "INI.big"
    base_big.write_bytes(pack_to_memory({"data/ini/a.ini": b"Object A\nEnd\n"}))
    lang_big = lang_dir / "English.big"
    lang_big.write_bytes(pack_to_memory({"data/str/lotr.str": b""}))
    mod_big = mod_dir / "mod.big"
    mod_big.write_bytes(
        pack_to_memory({"data/ini/a.ini": b"Object A\nSide = Men\nEnd\n"})
    )
    (game_dir / "loose.txt").write_bytes(b"loose")

    order = resolve_game_load_order([str(exe), "-mod", str(mod_big)])
    assert order.base_game_dir == game_dir.resolve()
    assert order.executable == exe.resolve()
    assert order.mod_targets == (mod_big.resolve(),)
    archive_paths = order.archive_paths()
    assert base_big.resolve() in archive_paths
    assert lang_big.resolve() in archive_paths
    assert mod_big.resolve() in archive_paths
    assert game_dir.resolve() not in archive_paths
    assert any(entry.override_count >= 1 for entry in order.entries)

    with pytest.raises(WorkspaceError):
        resolve_game_load_order([str(exe), "-mod"])
