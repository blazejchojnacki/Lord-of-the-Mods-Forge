"""
@file tests/ui/test_archive_tree_model.py
@brief pytest-qt model tester and filter/sort tests for archive tree models.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QAbstractItemModel, QModelIndex, QObject, Qt
from PySide6.QtGui import QIcon, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QApplication
from pytestqt.modeltest import ModelTester

from lotm_forge.core.session import ArchiveEntryInfo
from lotm_forge.core.tree_builder import TreeNode, build_archive_tree
from lotm_forge.ui.models.archive_tree_model import (
    ArchiveColumn,
    ArchiveDataRole,
    ArchiveFilterProxyModel,
    ArchiveTreeModel,
    format_byte_size,
    format_node_type,
)


def _sample_tree() -> TreeNode:
    """Build a representative multi-level archive tree for model and proxy tests."""
    return build_archive_tree(
        [
            ArchiveEntryInfo("data\\ini\\weapon.ini", 2_048, 0x100),
            ArchiveEntryInfo("data\\ini\\armor.ini", 900, 0x900),
            ArchiveEntryInfo("data\\art\\Hero.W3D", 4_096, 0x40),
            ArchiveEntryInfo("data\\solo\\only.txt", 12, 0x2000),
            ArchiveEntryInfo("README", 50, 0x10),
            ArchiveEntryInfo("notes.txt", 1_536, 0x300),
        ],
    )


def _visible_child_names(
    proxy: ArchiveFilterProxyModel,
    parent: QModelIndex | None = None,
) -> list[str]:
    """Collect display names of direct children visible under `parent` in `proxy`."""
    parent_idx = QModelIndex() if parent is None else parent
    return [
        str(proxy.index(row, ArchiveColumn.NAME, parent_idx).data())
        for row in range(proxy.rowCount(parent_idx))
    ]


@pytest.mark.parametrize(
    ("num_bytes", "expected"),
    [
        (0, "0 B"),
        (512, "512 B"),
        (1_023, "1023 B"),
        (1_024, "1.0 KB"),
        (1_536, "1.5 KB"),
        (2 * 1024**2, "2.0 MB"),
        (3 * 1024**3, "3.0 GB"),
        (4 * 1024**4, "4.0 TB"),
    ],
)
def test_format_byte_size(num_bytes: int, expected: str) -> None:
    assert format_byte_size(num_bytes) == expected


def test_format_byte_size_rejects_negative() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        format_byte_size(-1)


def test_format_node_type_variants() -> None:
    empty_dir = TreeNode(name="empty", virtual_path="empty", is_dir=True, file_count=0)
    one_dir = TreeNode(name="one", virtual_path="one", is_dir=True, file_count=1)
    many_dir = TreeNode(
        name="many",
        virtual_path="many",
        is_dir=True,
        file_count=1_234,
    )
    ini_file = TreeNode(
        name="weapon.ini",
        virtual_path="weapon.ini",
        is_dir=False,
        entry=ArchiveEntryInfo("weapon.ini", 10, 0),
    )
    plain_file = TreeNode(
        name="README",
        virtual_path="README",
        is_dir=False,
        entry=ArchiveEntryInfo("README", 10, 0),
    )

    assert format_node_type(empty_dir) == "Folder"
    assert format_node_type(one_dir) == "Folder (1 file)"
    assert format_node_type(many_dir) == "Folder (1,234 files)"
    assert format_node_type(ini_file) == "INI File"
    assert format_node_type(plain_file) == "File"


def _check_model(qtmodeltester: ModelTester, model: QAbstractItemModel) -> None:
    """Run Qt's C++ ModelTester on `model`."""
    qtmodeltester.check(model)  # type: ignore[no-untyped-call]


def test_archive_tree_model_passes_qt_model_tester(
    qtmodeltester: ModelTester,
) -> None:
    empty_model = ArchiveTreeModel()
    _check_model(qtmodeltester, empty_model)

    populated_model = ArchiveTreeModel(_sample_tree())
    _check_model(qtmodeltester, populated_model)

    populated_model.set_root(_sample_tree())
    _check_model(qtmodeltester, populated_model)

    populated_model.clear()
    assert populated_model.rowCount() == 0
    assert populated_model.hasChildren() is False
    _check_model(qtmodeltester, populated_model)


def test_archive_tree_model_data_roles_headers_and_navigation() -> None:
    owner = QObject()
    root = _sample_tree()
    model = ArchiveTreeModel(root, parent=owner)

    assert model.root_node is root
    assert model.parent() is owner
    assert model.columnCount() == 4
    assert model.rowCount() == 3
    assert model.hasChildren() is True

    # Horizontal headers and alignments.
    assert model.headerData(ArchiveColumn.NAME, Qt.Orientation.Horizontal) == "Name"
    assert model.headerData(ArchiveColumn.SIZE, Qt.Orientation.Horizontal) == "Size"
    assert model.headerData(ArchiveColumn.TYPE, Qt.Orientation.Horizontal) == "Type"
    assert model.headerData(ArchiveColumn.OFFSET, Qt.Orientation.Horizontal) == "Offset"
    assert model.headerData(-1, Qt.Orientation.Horizontal) is None
    assert model.headerData(99, Qt.Orientation.Horizontal) is None
    assert model.headerData(0, Qt.Orientation.Vertical) is None
    assert (
        model.headerData(
            ArchiveColumn.NAME,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        == Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    assert (
        model.headerData(
            ArchiveColumn.SIZE,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        == Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    )
    assert (
        model.headerData(
            ArchiveColumn.NAME,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.ToolTipRole,
        )
        is None
    )

    # Top-level directory node ("data").
    data_idx = model.index(0, ArchiveColumn.NAME)
    assert data_idx.isValid()
    assert model.parent(data_idx) == QModelIndex()
    assert model.parent(QModelIndex()) == QModelIndex()
    assert model.flags(QModelIndex()) == Qt.ItemFlag.NoItemFlags
    assert model.flags(data_idx) == (
        Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
    )
    assert model.rowCount(model.index(0, ArchiveColumn.SIZE)) == 0
    assert model.hasChildren(model.index(0, ArchiveColumn.SIZE)) is False

    assert model.data(data_idx, Qt.ItemDataRole.DisplayRole) == "data"
    assert (
        model.data(model.index(0, ArchiveColumn.SIZE), Qt.ItemDataRole.DisplayRole)
        == "6.9 KB"
    )
    assert (
        model.data(model.index(0, ArchiveColumn.TYPE), Qt.ItemDataRole.DisplayRole)
        == "Folder (4 files)"
    )
    assert (
        model.data(model.index(0, ArchiveColumn.OFFSET), Qt.ItemDataRole.DisplayRole)
        == ""
    )
    assert (
        model.data(
            model.index(0, ArchiveColumn.OFFSET),
            Qt.ItemDataRole.TextAlignmentRole,
        )
        == Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    )
    assert (
        model.data(
            model.index(0, ArchiveColumn.NAME),
            Qt.ItemDataRole.TextAlignmentRole,
        )
        == Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    dir_tooltip = str(model.data(data_idx, Qt.ItemDataRole.ToolTipRole))
    assert "4 files" in dir_tooltip
    assert model.data(data_idx, ArchiveDataRole.VIRTUAL_PATH) == "data"
    assert model.data(data_idx, ArchiveDataRole.IS_DIR) is True
    assert model.data(data_idx, ArchiveDataRole.SORT) == "data"
    assert model.data(model.index(0, ArchiveColumn.SIZE), ArchiveDataRole.SORT) == 7_056
    assert model.data(model.index(0, ArchiveColumn.TYPE), ArchiveDataRole.SORT) == ""
    assert model.data(model.index(0, ArchiveColumn.OFFSET), ArchiveDataRole.SORT) == -1
    dir_icon = model.data(data_idx, Qt.ItemDataRole.DecorationRole)
    assert isinstance(dir_icon, QIcon)
    assert (
        model.data(
            model.index(0, ArchiveColumn.SIZE),
            Qt.ItemDataRole.DecorationRole,
        )
        is None
    )
    # Subsequent lookups reuse the cached style icons.
    dir_icon_2 = model.data(data_idx, Qt.ItemDataRole.DecorationRole)
    assert isinstance(dir_icon_2, QIcon)
    assert dir_icon_2.cacheKey() == dir_icon.cacheKey()
    file_idx = model.index(1, ArchiveColumn.NAME)
    file_icon = model.data(file_idx, Qt.ItemDataRole.DecorationRole)
    assert isinstance(file_icon, QIcon)
    file_icon_2 = model.data(file_idx, Qt.ItemDataRole.DecorationRole)
    assert isinstance(file_icon_2, QIcon)
    assert file_icon_2.cacheKey() == file_icon.cacheKey()

    # Nested folder with 1 file ("data\\solo") checks singular tooltip wording.
    solo_idx = model.index(2, ArchiveColumn.NAME, data_idx)
    assert model.data(solo_idx, Qt.ItemDataRole.DisplayRole) == "solo"
    assert "1 file," in str(model.data(solo_idx, Qt.ItemDataRole.ToolTipRole))
    assert model.parent(solo_idx) == data_idx

    # Nested file leaf ("data\\art\\Hero.W3D").
    art_idx = model.index(0, ArchiveColumn.NAME, data_idx)
    hero_idx = model.index(0, ArchiveColumn.NAME, art_idx)
    assert model.parent(hero_idx) == art_idx
    assert model.data(hero_idx, Qt.ItemDataRole.DisplayRole) == "Hero.W3D"
    assert (
        model.data(
            model.index(0, ArchiveColumn.OFFSET, art_idx),
            Qt.ItemDataRole.DisplayRole,
        )
        == "0x00000040"
    )
    assert (
        model.data(
            model.index(0, ArchiveColumn.TYPE, art_idx),
            ArchiveDataRole.SORT,
        )
        == ".w3d"
    )
    assert (
        model.data(
            model.index(0, ArchiveColumn.OFFSET, art_idx),
            ArchiveDataRole.SORT,
        )
        == 0x40
    )
    hero_tooltip = str(model.data(hero_idx, Qt.ItemDataRole.ToolTipRole))
    assert "0x00000040" in hero_tooltip
    assert "4,096 bytes" in hero_tooltip


def test_archive_tree_model_defensive_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orphan_file = TreeNode(name="ghost", virtual_path="ghost", is_dir=False)
    root = TreeNode(
        name="",
        virtual_path="",
        is_dir=True,
        children=[orphan_file],
        file_count=1,
    )
    orphan_file.parent = root
    model = ArchiveTreeModel(root)

    orphan_idx = model.index(0, ArchiveColumn.OFFSET)
    assert model.data(orphan_idx, Qt.ItemDataRole.DisplayRole) == ""
    assert "Offset: N/A" in str(model.data(orphan_idx, Qt.ItemDataRole.ToolTipRole))
    assert model._display_data(orphan_file, 99) == ""
    assert model._sort_data(orphan_file, 99) == "ghost"

    assert model.node_from_index(QModelIndex()) is None
    assert model.data(QModelIndex(), Qt.ItemDataRole.DisplayRole) is None
    assert model.index(-1, 0) == QModelIndex()
    assert model.index(5, 0) == QModelIndex()

    # Bind sentinel to a local variable because createIndex stores a raw pointer.
    sentinel = object()
    bad_index = model.createIndex(0, 0, sentinel)
    assert model.node_from_index(bad_index) is None
    assert model.data(bad_index, Qt.ItemDataRole.DisplayRole) is None
    assert model.parent(bad_index) == QModelIndex()
    assert model._node_or_root(bad_index) is root

    with monkeypatch.context() as mp:
        mp.setattr(QApplication, "instance", staticmethod(lambda: None))
        assert (
            model.data(
                model.index(0, ArchiveColumn.NAME), Qt.ItemDataRole.DecorationRole
            )
            is None
        )

    monkeypatch.setattr(model, "hasIndex", lambda _r, _c, _p=None: True)
    assert model.index(99, 0) == QModelIndex()


def test_filter_proxy_substring_and_glob_queries(
    qtmodeltester: ModelTester,
) -> None:
    source = ArchiveTreeModel(_sample_tree())
    proxy = ArchiveFilterProxyModel()
    proxy.setSourceModel(source)
    _check_model(qtmodeltester, proxy)

    assert proxy.search_query == ""
    assert _visible_child_names(proxy) == ["data", "notes.txt", "README"]

    # Case-insensitive substring matching preserves ancestor folders.
    proxy.set_search_query("  WEAPON ")
    assert proxy.search_query == "WEAPON"
    assert _visible_child_names(proxy) == ["data"]
    data_idx = proxy.index(0, ArchiveColumn.NAME)
    assert _visible_child_names(proxy, data_idx) == ["ini"]
    ini_idx = proxy.index(0, ArchiveColumn.NAME, data_idx)
    assert _visible_child_names(proxy, ini_idx) == ["weapon.ini"]

    # Idempotent query update is a no-op.
    proxy.set_search_query("WEAPON")
    assert _visible_child_names(proxy, ini_idx) == ["weapon.ini"]

    # Path substring accepts forward slashes.
    proxy.set_search_query("data/art/hero")
    assert _visible_child_names(proxy) == ["data"]
    data_idx = proxy.index(0, ArchiveColumn.NAME)
    assert _visible_child_names(proxy, data_idx) == ["art"]

    # Filename glob skips directories directly while keeping matching ancestors.
    proxy.set_search_query("*.ini")
    assert _visible_child_names(proxy) == ["data"]
    data_idx = proxy.index(0, ArchiveColumn.NAME)
    assert _visible_child_names(proxy, data_idx) == ["ini"]
    ini_idx = proxy.index(0, ArchiveColumn.NAME, data_idx)
    assert _visible_child_names(proxy, ini_idx) == ["armor.ini", "weapon.ini"]

    # Path glob with forward slashes matches full virtual path.
    proxy.set_search_query("data/solo/*.txt")
    assert _visible_child_names(proxy) == ["data"]
    data_idx = proxy.index(0, ArchiveColumn.NAME)
    assert _visible_child_names(proxy, data_idx) == ["solo"]
    solo_idx = proxy.index(0, ArchiveColumn.NAME, data_idx)
    assert _visible_child_names(proxy, solo_idx) == ["only.txt"]

    # Clearing query restores full hierarchy.
    proxy.set_search_query("   ")
    assert proxy.search_query == ""
    assert _visible_child_names(proxy) == ["data", "notes.txt", "README"]
    _check_model(qtmodeltester, proxy)


def test_filter_proxy_sorting_pins_directories_above_files() -> None:
    source = ArchiveTreeModel(_sample_tree())
    proxy = ArchiveFilterProxyModel()
    proxy.setSourceModel(source)

    # Sort by Name ascending and descending: folder "data" stays first.
    proxy.sort(ArchiveColumn.NAME, Qt.SortOrder.AscendingOrder)
    assert _visible_child_names(proxy) == ["data", "notes.txt", "README"]
    proxy.sort(ArchiveColumn.NAME, Qt.SortOrder.DescendingOrder)
    assert _visible_child_names(proxy) == ["data", "README", "notes.txt"]

    # Sort by Size numerically (50 B < 1,536 B; 900 B < 2,048 B).
    proxy.sort(ArchiveColumn.SIZE, Qt.SortOrder.AscendingOrder)
    assert _visible_child_names(proxy) == ["data", "README", "notes.txt"]
    data_idx = proxy.index(0, ArchiveColumn.NAME)
    assert _visible_child_names(proxy, data_idx) == ["solo", "ini", "art"]

    proxy.sort(ArchiveColumn.SIZE, Qt.SortOrder.DescendingOrder)
    assert _visible_child_names(proxy) == ["data", "notes.txt", "README"]
    data_idx = proxy.index(0, ArchiveColumn.NAME)
    assert _visible_child_names(proxy, data_idx) == ["art", "ini", "solo"]

    # Sort by Type ("" < ".txt").
    proxy.sort(ArchiveColumn.TYPE, Qt.SortOrder.AscendingOrder)
    assert _visible_child_names(proxy) == ["data", "README", "notes.txt"]
    proxy.sort(ArchiveColumn.TYPE, Qt.SortOrder.DescendingOrder)
    assert _visible_child_names(proxy) == ["data", "notes.txt", "README"]

    # Sort by Offset numerically (0x10 < 0x300).
    proxy.sort(ArchiveColumn.OFFSET, Qt.SortOrder.AscendingOrder)
    assert _visible_child_names(proxy) == ["data", "README", "notes.txt"]
    proxy.sort(ArchiveColumn.OFFSET, Qt.SortOrder.DescendingOrder)
    assert _visible_child_names(proxy) == ["data", "notes.txt", "README"]

    node = proxy.source_node_from_proxy_index(proxy.index(0, ArchiveColumn.NAME))
    assert node is not None
    assert node.name == "data"


def test_filter_proxy_defensive_and_generic_model_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unattached = ArchiveFilterProxyModel()
    unattached.set_search_query("abc")
    assert unattached.filterAcceptsRow(0, QModelIndex()) is False
    assert unattached.source_node_from_proxy_index(QModelIndex()) is None

    # Generic QStandardItemModel exercises non-TreeNode fallback paths.
    generic_source = QStandardItemModel()
    generic_source.appendRow(QStandardItem("Beta"))
    generic_source.appendRow(QStandardItem("Alpha"))

    proxy = ArchiveFilterProxyModel()
    proxy.setSourceModel(generic_source)
    proxy.sort(0, Qt.SortOrder.AscendingOrder)
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == [
        "Alpha",
        "Beta",
    ]
    assert proxy.source_node_from_proxy_index(proxy.index(0, 0)) is None

    proxy.set_search_query("alp")
    assert proxy.rowCount() == 1
    assert proxy.index(0, 0).data() == "Alpha"
    assert proxy.filterAcceptsRow(99, QModelIndex()) is False

    # Guard against mapToSource returning an invalid index.
    valid_proxy_idx = proxy.index(0, 0)
    monkeypatch.setattr(proxy, "mapToSource", lambda _idx: QModelIndex())
    assert proxy.source_node_from_proxy_index(valid_proxy_idx) is None


def test_archive_tree_model_overlay_columns_filters_and_sorting(
    qtmodeltester: ModelTester,
    tmp_path: Path,
) -> None:
    base_big = tmp_path / "01_base.big"
    patch_big = tmp_path / "02_patch.big"
    tree = build_archive_tree(
        [
            ArchiveEntryInfo(
                "data\\ini\\weapon.ini",
                200,
                0x40,
                source_archive=patch_big,
                override_count=2,
            ),
            ArchiveEntryInfo(
                "data\\ini\\armor.ini",
                100,
                0x80,
                source_archive=base_big,
                override_count=0,
            ),
            ArchiveEntryInfo(
                "root_no_src.txt",
                50,
                0x10,
                source_archive=None,
                override_count=0,
            ),
        ],
    )

    model = ArchiveTreeModel(tree, show_overlay_columns=True)
    assert model.show_overlay_columns is True
    assert model.columnCount() == 6
    assert model.headerData(
        ArchiveColumn.SOURCE_ARCHIVE, Qt.Orientation.Horizontal
    ) == ("Source Archive")
    assert model.headerData(ArchiveColumn.OVERRIDES, Qt.Orientation.Horizontal) == (
        "Overrides"
    )
    assert (
        model.headerData(
            ArchiveColumn.OVERRIDES,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        == Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    )
    assert model.headerData(6, Qt.Orientation.Horizontal) is None
    _check_model(qtmodeltester, model)

    # Verify overlay cell display, sort roles, and tooltips on folders & leaves.
    data_idx = model.index(0, ArchiveColumn.NAME)
    assert model.index(0, ArchiveColumn.SOURCE_ARCHIVE).data() == ""
    assert model.index(0, ArchiveColumn.OVERRIDES).data() == ""
    assert model.index(0, ArchiveColumn.SOURCE_ARCHIVE).data(ArchiveDataRole.SORT) == ""
    assert model.index(0, ArchiveColumn.OVERRIDES).data(ArchiveDataRole.SORT) == -1

    ini_idx = model.index(0, ArchiveColumn.NAME, data_idx)
    armor_src = model.index(0, ArchiveColumn.SOURCE_ARCHIVE, ini_idx)
    armor_ovr = model.index(0, ArchiveColumn.OVERRIDES, ini_idx)
    weapon_src = model.index(1, ArchiveColumn.SOURCE_ARCHIVE, ini_idx)
    weapon_ovr = model.index(1, ArchiveColumn.OVERRIDES, ini_idx)

    assert armor_src.data() == "01_base.big"
    assert armor_ovr.data() == ""
    assert weapon_src.data() == "02_patch.big"
    assert weapon_ovr.data() == "2"
    assert weapon_src.data(ArchiveDataRole.SORT) == "02_patch.big"
    assert weapon_ovr.data(ArchiveDataRole.SORT) == 2

    weapon_tooltip = str(
        model.index(1, ArchiveColumn.NAME, ini_idx).data(Qt.ItemDataRole.ToolTipRole),
    )
    assert f"Source: {patch_big}" in weapon_tooltip
    assert "Overrides: 2" in weapon_tooltip

    armor_tooltip = str(
        model.index(0, ArchiveColumn.NAME, ini_idx).data(Qt.ItemDataRole.ToolTipRole),
    )
    assert f"Source: {base_big}" in armor_tooltip
    assert "Overrides:" not in armor_tooltip

    # Proxy overlay filters & sorting pass qtmodeltester and filter accurately.
    proxy = ArchiveFilterProxyModel()
    proxy.setSourceModel(model)
    _check_model(qtmodeltester, proxy)

    proxy.set_overridden_only(True)
    proxy.set_overridden_only(True)  # idempotent no-op
    assert _visible_child_names(proxy) == ["data"]
    p_data = proxy.index(0, ArchiveColumn.NAME)
    p_ini = proxy.index(0, ArchiveColumn.NAME, p_data)
    assert _visible_child_names(proxy, p_ini) == ["weapon.ini"]

    # Combined query + overridden_only.
    proxy.set_search_query("armor")
    assert proxy.rowCount() == 0
    proxy.set_search_query("weapon")
    assert proxy.rowCount() == 1
    proxy.set_search_query("")
    proxy.set_overridden_only(False)

    # Source archive filter isolates entries by winning archive filename.
    proxy.set_source_archive_filter("01_base.big")
    proxy.set_source_archive_filter("01_base.big")  # idempotent no-op
    p_data = proxy.index(0, ArchiveColumn.NAME)
    p_ini = proxy.index(0, ArchiveColumn.NAME, p_data)
    assert _visible_child_names(proxy, p_ini) == ["armor.ini"]
    proxy.set_source_archive_filter("")

    # Sort by Source Archive and Overrides columns.
    proxy.sort(ArchiveColumn.SOURCE_ARCHIVE, Qt.SortOrder.DescendingOrder)
    p_data = proxy.index(0, ArchiveColumn.NAME)
    p_ini = proxy.index(0, ArchiveColumn.NAME, p_data)
    assert _visible_child_names(proxy, p_ini) == ["weapon.ini", "armor.ini"]

    proxy.sort(ArchiveColumn.OVERRIDES, Qt.SortOrder.AscendingOrder)
    p_data = proxy.index(0, ArchiveColumn.NAME)
    p_ini = proxy.index(0, ArchiveColumn.NAME, p_data)
    assert _visible_child_names(proxy, p_ini) == ["armor.ini", "weapon.ini"]
