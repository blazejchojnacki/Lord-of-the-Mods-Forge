"""
@file src/lotm_forge/core/tree_builder.py
@brief Build a deterministic hierarchical folder/file tree from flat BIG4 paths.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from .session import ArchiveEntryInfo


@dataclass(slots=True)
class TreeNode:
    """
    Node in a virtual BIG archive hierarchy (root, folder, or file leaf).

    Attributes
    ----------
    name : str
        Display segment name (empty string for the invisible root node).
    virtual_path : str
        ``\\``-delimited virtual path for folders, exact archive entry path for
        files, or empty string for the root node.
    is_dir : bool
        ``True`` for virtual directories and the root node, ``False`` for files.
    size : int
        File byte size for leaves, or aggregated descendant size for directories.
    file_count : int
        ``1`` for file leaves, or aggregated descendant file count for directories.
    entry : ArchiveEntryInfo | None
        Underlying entry metadata for file leaves, ``None`` for directories.
    parent : TreeNode | None
        Parent node reference, or ``None`` for the root node.
    children : list[TreeNode]
        Sorted child nodes (directories first, then files, case-insensitive).
    row : int
        Cached zero-based index of this node inside ``parent.children`` for O(1)
        tree-model parent lookups.
    """

    name: str
    virtual_path: str
    is_dir: bool
    size: int = 0
    file_count: int = 0
    entry: ArchiveEntryInfo | None = None
    parent: TreeNode | None = None
    children: list[TreeNode] = field(default_factory=list)
    row: int = 0

    @property
    def extension(self) -> str:
        """Lowercase file extension for file leaves, or ``""`` for directories."""
        if self.is_dir or self.entry is None:
            return ""
        return self.entry.extension

    def extract_filter_pattern(self) -> str:
        """
        Return the `lotm` glob filter pattern matching this node's subtree.

        Returns
        -------
        str
            Empty string for the root node, ``"<folder>\\*"`` for directories,
            or the exact entry path for files.
        """
        if not self.virtual_path:
            return ""
        if self.is_dir:
            return f"{self.virtual_path}\\*"
        return self.virtual_path


def normalize_virtual_path(raw_path: str) -> tuple[str, ...]:
    """
    Split an archive virtual path into non-empty path segments.

    Normalizes forward slashes to EA BIG4 backslashes and drops empty segments
    from leading, trailing, or repeated separators.

    Parameters
    ----------
    raw_path : str
        Virtual entry path from an archive index.

    Returns
    -------
    tuple[str, ...]
        Ordered non-empty path segments.

    Examples
    --------
    >>> normalize_virtual_path("data/ini\\\\weapon.ini")
    ('data', 'ini', 'weapon.ini')
    """
    normalized = raw_path.replace("/", "\\")
    return tuple(segment for segment in normalized.split("\\") if segment)


def _finalize_tree(node: TreeNode) -> tuple[int, int]:
    """Sort children, assign cached row indices, and aggregate subtree sizes."""
    if not node.is_dir:
        return node.size, 1

    node.children.sort(
        key=lambda child: (not child.is_dir, child.name.lower(), child.name),
    )

    total_size = 0
    total_files = 0
    for index, child in enumerate(node.children):
        child.row = index
        child_size, child_files = _finalize_tree(child)
        total_size += child_size
        total_files += child_files

    node.size = total_size
    node.file_count = total_files
    return total_size, total_files


def build_archive_tree(entries: Iterable[ArchiveEntryInfo]) -> TreeNode:
    """
    Construct a sorted hierarchical `TreeNode` tree from flat BIG archive entries.

    Directories sharing the same path differing only in letter case are merged
    (matching SAGE's case-insensitive virtual lookup rules), while each file
    leaf retains its original `ArchiveEntryInfo.name`.

    Parameters
    ----------
    entries : Iterable[ArchiveEntryInfo]
        Flat sequence or iterable of archive entries.

    Returns
    -------
    TreeNode
        Invisible root directory node containing the complete archive tree.

    Examples
    --------
    >>> root = build_archive_tree([ArchiveEntryInfo("data\\\\a.ini", 12, 64)])
    >>> root.file_count, root.size
    (1, 12)
    """
    root = TreeNode(name="", virtual_path="", is_dir=True)
    # Maps (parent_node_id, segment.lower()) -> directory TreeNode for O(1) merging.
    dir_lookup: dict[tuple[int, str], TreeNode] = {}

    for entry in entries:
        segments = normalize_virtual_path(entry.name)
        if not segments:
            file_node = TreeNode(
                name=entry.name,
                virtual_path=entry.name,
                is_dir=False,
                size=entry.size,
                file_count=1,
                entry=entry,
                parent=root,
            )
            root.children.append(file_node)
            continue

        current_parent = root
        for segment in segments[:-1]:
            key = (id(current_parent), segment.lower())
            folder_node = dir_lookup.get(key)
            if folder_node is None:
                folder_path = (
                    f"{current_parent.virtual_path}\\{segment}"
                    if current_parent.virtual_path
                    else segment
                )
                folder_node = TreeNode(
                    name=segment,
                    virtual_path=folder_path,
                    is_dir=True,
                    parent=current_parent,
                )
                current_parent.children.append(folder_node)
                dir_lookup[key] = folder_node
            current_parent = folder_node

        file_node = TreeNode(
            name=segments[-1],
            virtual_path=entry.name,
            is_dir=False,
            size=entry.size,
            file_count=1,
            entry=entry,
            parent=current_parent,
        )
        current_parent.children.append(file_node)

    _finalize_tree(root)
    return root


def iter_node_files(node: TreeNode) -> Iterator[ArchiveEntryInfo]:
    """
    Yield every `ArchiveEntryInfo` beneath `node` in depth-first display order.

    Parameters
    ----------
    node : TreeNode
        Root, directory, or file node to traverse.

    Yields
    ------
    ArchiveEntryInfo
        Each file leaf's metadata record.
    """
    stack: list[TreeNode] = [node]
    while stack:
        current = stack.pop()
        if not current.is_dir:
            if current.entry is not None:
                yield current.entry
            continue
        stack.extend(reversed(current.children))


__all__ = [
    "TreeNode",
    "build_archive_tree",
    "iter_node_files",
    "normalize_virtual_path",
]
