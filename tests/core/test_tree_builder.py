"""
@file tests/core/test_tree_builder.py
@brief Unit tests for virtual path normalization and hierarchical tree building.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import pytest

from lotm_forge.core.paths import normalize_virtual_path
from lotm_forge.core.session import ArchiveEntryInfo
from lotm_forge.core.tree_builder import (
    TreeNode,
    build_archive_tree,
    iter_node_files,
)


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


def test_build_archive_tree_empty() -> None:
    root = build_archive_tree([])
    assert root.is_dir is True
    assert root.name == ""
    assert root.virtual_path == ""
    assert root.size == 0
    assert root.file_count == 0
    assert root.children == []
    assert root.extract_filter_pattern() == ""
    assert list(iter_node_files(root)) == []


def test_build_archive_tree_merges_folders_sorts_and_aggregates() -> None:
    entries = [
        ArchiveEntryInfo("zeta.txt", 10, 0),
        ArchiveEntryInfo("Data\\INI\\weapon.ini", 200, 10),
        ArchiveEntryInfo("data\\ini\\Armor.INI", 150, 210),
        ArchiveEntryInfo("data\\art\\Hero.W3D", 500, 360),
        ArchiveEntryInfo("alpha.txt", 40, 860),
    ]

    root = build_archive_tree(entries)

    assert root.file_count == 5
    assert root.size == 900
    assert [c.name for c in root.children] == ["Data", "alpha.txt", "zeta.txt"]

    data_node = root.children[0]
    assert data_node.is_dir is True
    assert data_node.virtual_path == "Data"
    assert data_node.size == 850
    assert data_node.file_count == 3
    assert data_node.extract_filter_pattern() == "Data\\*"
    assert data_node.extension == ""

    assert [c.name for c in data_node.children] == ["art", "INI"]
    ini_node = data_node.children[1]
    assert ini_node.virtual_path == "Data\\INI"
    assert ini_node.size == 350
    assert ini_node.file_count == 2
    assert ini_node.extract_filter_pattern() == "Data\\INI\\*"

    assert [c.name for c in ini_node.children] == ["Armor.INI", "weapon.ini"]
    armor_node = ini_node.children[0]
    assert armor_node.is_dir is False
    assert armor_node.virtual_path == "data\\ini\\Armor.INI"
    assert armor_node.extension == ".ini"
    assert armor_node.extract_filter_pattern() == "data\\ini\\Armor.INI"

    _assert_tree_invariants(root)

    ordered_names = [e.name for e in iter_node_files(root)]
    assert ordered_names == [
        "data\\art\\Hero.W3D",
        "data\\ini\\Armor.INI",
        "Data\\INI\\weapon.ini",
        "alpha.txt",
        "zeta.txt",
    ]
    assert [e.name for e in iter_node_files(armor_node)] == ["data\\ini\\Armor.INI"]


def test_build_archive_tree_handles_empty_segment_entry_safely() -> None:
    weird_entry = ArchiveEntryInfo("\\\\", 12, 0)
    root = build_archive_tree([weird_entry])

    assert root.file_count == 1
    assert root.size == 12
    assert len(root.children) == 1
    assert root.children[0].entry == weird_entry
    _assert_tree_invariants(root)


def test_iter_node_files_skips_file_node_without_entry() -> None:
    orphan = TreeNode(name="ghost.ini", virtual_path="ghost.ini", is_dir=False)
    assert list(iter_node_files(orphan)) == []


def _assert_tree_invariants(node: TreeNode) -> None:
    """Verify parent back-references and cached row indices across the whole tree."""
    for idx, child in enumerate(node.children):
        assert child.parent is node
        assert child.row == idx
        _assert_tree_invariants(child)
