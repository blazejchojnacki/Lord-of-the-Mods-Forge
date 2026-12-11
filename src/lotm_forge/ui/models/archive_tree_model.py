"""
@file src/lotm_forge/ui/models/archive_tree_model.py
@brief QAbstractItemModel and recursive filter/sort proxy for virtual BIG trees.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import fnmatch
from enum import IntEnum
from typing import cast, overload

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QStyle

from lotm_forge.core.tree_builder import TreeNode

_INVALID_INDEX = QModelIndex()
_DISPLAY_ROLE = int(Qt.ItemDataRole.DisplayRole)
_GLOB_CHARS = frozenset({"*", "?", "["})
_SIZE_UNITS = ("KB", "MB", "GB", "TB")
_COLUMN_HEADERS = (
    "Name",
    "Size",
    "Type",
    "Offset",
    "Source Archive",
    "Overrides",
)
_BASE_COLUMN_COUNT = 4


class ArchiveColumn(IntEnum):
    """Column indices exposed by `ArchiveTreeModel`."""

    NAME = 0
    SIZE = 1
    TYPE = 2
    OFFSET = 3
    SOURCE_ARCHIVE = 4
    OVERRIDES = 5


class ArchiveDataRole(IntEnum):
    """Custom Qt item data roles exposed by `ArchiveTreeModel`."""

    NODE = int(Qt.ItemDataRole.UserRole) + 1
    VIRTUAL_PATH = int(Qt.ItemDataRole.UserRole) + 2
    SORT = int(Qt.ItemDataRole.UserRole) + 3
    IS_DIR = int(Qt.ItemDataRole.UserRole) + 4


def format_byte_size(num_bytes: int) -> str:
    """
    Format a non-negative byte count into a human-readable IEC unit string.

    Parameters
    ----------
    num_bytes : int
        Size in bytes (must be non-negative).

    Returns
    -------
    str
        Formatted size string (e.g., ``"512 B"``, ``"1.5 KB"``, ``"2.0 MB"``).

    Raises
    ------
    ValueError
        If `num_bytes` is negative.

    Examples
    --------
    >>> format_byte_size(1536)
    '1.5 KB'
    """
    if num_bytes < 0:
        raise ValueError("num_bytes must be non-negative.")
    if num_bytes < 1024:
        return f"{num_bytes} B"

    value = float(num_bytes)
    for unit in _SIZE_UNITS[:-1]:
        value /= 1024.0
        if value < 1024.0:
            return f"{value:.1f} {unit}"
    return f"{value / 1024.0:.1f} {_SIZE_UNITS[-1]}"


def format_node_type(node: TreeNode) -> str:
    """
    Return a concise human-readable type label for a directory or file node.

    Parameters
    ----------
    node : TreeNode
        Archive tree node to describe.

    Returns
    -------
    str
        Folder summary (with item count) or uppercase extension file label.
    """
    if node.is_dir:
        if node.file_count == 1:
            return "Folder (1 file)"
        if node.file_count > 1:
            return f"Folder ({node.file_count:,} files)"
        return "Folder"

    ext = node.extension
    if ext:
        return f"{ext[1:].upper()} File"
    return "File"


def _format_node_tooltip(node: TreeNode) -> str:
    """Build a multi-line tooltip detailing virtual path, byte size, and offset."""
    if node.is_dir:
        item_word = "file" if node.file_count == 1 else "files"
        return (
            f"{node.virtual_path}\n"
            f"Folder — {node.file_count:,} {item_word}, {node.size:,} bytes"
        )
    offset_text = f"0x{node.entry.offset:08X}" if node.entry is not None else "N/A"
    lines = [
        node.virtual_path,
        f"Size: {node.size:,} bytes",
        f"Offset: {offset_text}",
    ]
    if node.entry is not None and node.entry.source_archive is not None:
        lines.append(f"Source: {node.entry.source_archive}")
        if node.entry.override_count > 0:
            lines.append(f"Overrides: {node.entry.override_count}")
    return "\n".join(lines)


def _type_sort_key(node: TreeNode) -> str:
    """Return a normalized lowercase type key for deterministic column sorting."""
    if node.is_dir:
        return ""
    return node.extension


def _offset_sort_key(node: TreeNode) -> int:
    """Return the physical BIG4 byte offset for file leaves, or -1 for folders."""
    if node.is_dir or node.entry is None:
        return -1
    return node.entry.offset


def _source_archive_sort_key(node: TreeNode) -> str:
    """Return lowercase winning archive filename for file leaves, or ''."""
    if node.is_dir or node.entry is None or node.entry.source_archive is None:
        return ""
    return node.entry.source_archive.name.lower()


def _overrides_sort_key(node: TreeNode) -> int:
    """Return override count for file leaves, or -1 for folders."""
    if node.is_dir or node.entry is None:
        return -1
    return node.entry.override_count


def _empty_root() -> TreeNode:
    """Create an empty invisible root directory node."""
    return TreeNode(name="", virtual_path="", is_dir=True)


class ArchiveTreeModel(QAbstractItemModel):
    """
    Read-only Qt item model exposing a `TreeNode` virtual BIG archive hierarchy.

    Parameters
    ----------
    root_node : TreeNode | None, default=None
        Invisible root directory node produced by `build_archive_tree`.
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(
        self,
        root_node: TreeNode | None = None,
        parent: QObject | None = None,
        *,
        show_overlay_columns: bool = False,
    ) -> None:
        super().__init__(parent)
        self._root = root_node if root_node is not None else _empty_root()
        self._show_overlay_columns = show_overlay_columns
        self._dir_icon: QIcon | None = None
        self._file_icon: QIcon | None = None

    @property
    def show_overlay_columns(self) -> bool:
        """Whether Source Archive and Overrides columns are exposed."""
        return self._show_overlay_columns

    @property
    def root_node(self) -> TreeNode:
        """Current invisible root directory node backing the model."""
        return self._root

    def set_root(self, root_node: TreeNode) -> None:
        """
        Replace the entire backing tree and notify attached Qt views.

        Parameters
        ----------
        root_node : TreeNode
            New invisible root directory node.
        """
        self.beginResetModel()
        self._root = root_node
        self.endResetModel()

    def clear(self) -> None:
        """Reset the model to an empty virtual archive tree."""
        self.set_root(_empty_root())

    def node_from_index(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> TreeNode | None:
        """
        Resolve a model index back to its backing `TreeNode`.

        Parameters
        ----------
        index : QModelIndex | QPersistentModelIndex
            Source index belonging to this model.

        Returns
        -------
        TreeNode | None
            Backing node if `index` is valid, otherwise ``None``.
        """
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        return ptr if isinstance(ptr, TreeNode) else None

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> QModelIndex:
        """Create a model index for `(row, column)` under `parent`."""
        if not self.hasIndex(row, column, parent):
            return QModelIndex()

        parent_node = self._node_or_root(parent)
        if row < 0 or row >= len(parent_node.children):
            return QModelIndex()
        return self.createIndex(row, column, parent_node.children[row])

    @overload
    def parent(self) -> QObject | None: ...

    @overload
    def parent(
        self,
        child: QModelIndex | QPersistentModelIndex,
    ) -> QModelIndex: ...

    def parent(
        self,
        child: QModelIndex | QPersistentModelIndex | None = None,
    ) -> QObject | QModelIndex | None:
        """Return the parent index of `child`, or the parent `QObject` when omitted."""
        if child is None:
            return super().parent()
        if not child.isValid():
            return QModelIndex()

        node = self.node_from_index(child)
        if node is None or node.parent is None or node.parent is self._root:
            return QModelIndex()
        return self.createIndex(node.parent.row, 0, node.parent)

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the number of direct children under `parent`."""
        if parent.isValid() and parent.column() > 0:
            return 0
        return len(self._node_or_root(parent).children)

    def columnCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the number of columns exposed by the model."""
        return len(ArchiveColumn) if self._show_overlay_columns else _BASE_COLUMN_COUNT

    def hasChildren(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> bool:
        """Return whether `parent` has any child rows."""
        if parent.isValid() and parent.column() > 0:
            return False
        return bool(self._node_or_root(parent).children)

    def flags(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> Qt.ItemFlag:
        """Return read-only selectable item flags for valid indices."""
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = _DISPLAY_ROLE,
    ) -> object:
        """Return horizontal column header captions and alignment."""
        if orientation != Qt.Orientation.Horizontal:
            return None
        if section < 0 or section >= self.columnCount():
            return None

        if role == Qt.ItemDataRole.DisplayRole:
            return _COLUMN_HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if section in (
                ArchiveColumn.SIZE,
                ArchiveColumn.OFFSET,
                ArchiveColumn.OVERRIDES,
            ):
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = _DISPLAY_ROLE,
    ) -> object:
        """Return cell display text, alignment, tooltips, or custom node metadata."""
        if not index.isValid():
            return None
        node = self.node_from_index(index)
        if node is None:
            return None

        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display_data(node, column)
        if role == Qt.ItemDataRole.DecorationRole and column == ArchiveColumn.NAME:
            return self._icon_for_node(node)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if column in (
                ArchiveColumn.SIZE,
                ArchiveColumn.OFFSET,
                ArchiveColumn.OVERRIDES,
            ):
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ToolTipRole:
            return _format_node_tooltip(node)
        if role == ArchiveDataRole.NODE:
            return node
        if role == ArchiveDataRole.VIRTUAL_PATH:
            return node.virtual_path
        if role == ArchiveDataRole.IS_DIR:
            return node.is_dir
        if role == ArchiveDataRole.SORT:
            return self._sort_data(node, column)
        return None

    def _icon_for_node(self, node: TreeNode) -> QIcon | None:
        """Return cached standard folder/file icons when a QApplication exists."""
        if not isinstance(QApplication.instance(), QApplication):
            return None
        if self._dir_icon is None or self._file_icon is None:
            style = QApplication.style()
            self._dir_icon = style.standardIcon(QStyle.StandardPixmap.SP_DirIcon)
            self._file_icon = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        return self._dir_icon if node.is_dir else self._file_icon

    def _node_or_root(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> TreeNode:
        """Return the node at `index`, falling back to the invisible root."""
        if not index.isValid():
            return self._root
        node = self.node_from_index(index)
        return node if node is not None else self._root

    @staticmethod
    def _display_data(node: TreeNode, column: int) -> str:
        """Format the visible text value for a single cell."""
        if column == ArchiveColumn.NAME:
            return node.name
        if column == ArchiveColumn.SIZE:
            return format_byte_size(node.size)
        if column == ArchiveColumn.TYPE:
            return format_node_type(node)
        if column == ArchiveColumn.OFFSET:
            if node.is_dir or node.entry is None:
                return ""
            return f"0x{node.entry.offset:08X}"
        if column == ArchiveColumn.SOURCE_ARCHIVE:
            if node.is_dir or node.entry is None or node.entry.source_archive is None:
                return ""
            return node.entry.source_archive.name
        if column == ArchiveColumn.OVERRIDES:
            if node.is_dir or node.entry is None or node.entry.override_count <= 0:
                return ""
            return str(node.entry.override_count)
        return ""

    @staticmethod
    def _sort_data(node: TreeNode, column: int) -> object:
        """Return raw sortable metadata for a single cell."""
        if column == ArchiveColumn.NAME:
            return node.name.lower()
        if column == ArchiveColumn.SIZE:
            return node.size
        if column == ArchiveColumn.TYPE:
            return _type_sort_key(node)
        if column == ArchiveColumn.OFFSET:
            return _offset_sort_key(node)
        if column == ArchiveColumn.SOURCE_ARCHIVE:
            return _source_archive_sort_key(node)
        if column == ArchiveColumn.OVERRIDES:
            return _overrides_sort_key(node)
        return node.name.lower()


class ArchiveFilterProxyModel(QSortFilterProxyModel):
    """
    Recursive search and directories-first sort proxy over `ArchiveTreeModel`.

    Parameters
    ----------
    parent : QObject | None, default=None
        Optional Qt parent object.

    Notes
    -----
    Supports both case-insensitive substring matching (against normalized BIG4
    virtual paths, accepting either ``/`` or ``\\`` separators) and shell-style
    glob queries containing ``*``, ``?``, or ``[``. Ancestor folders remain
    visible automatically whenever any descendant entry matches.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._raw_query = ""
        self._normalized_query = ""
        self._is_glob = False
        self._overridden_only = False
        self._source_archive_filter = ""
        self.setRecursiveFilteringEnabled(True)
        self.setDynamicSortFilter(True)
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    @property
    def search_query(self) -> str:
        """Current raw search query string."""
        return self._raw_query

    @property
    def overridden_only(self) -> bool:
        """Whether filtering is restricted to overridden overlay entries."""
        return self._overridden_only

    @property
    def source_archive_filter(self) -> str:
        """Active lowercase source-archive filename filter (empty if unfiltered)."""
        return self._source_archive_filter

    def set_search_query(self, query: str) -> None:
        """
        Update the live search query and re-evaluate visible rows.

        Parameters
        ----------
        query : str
            User search input (substring or glob pattern).
        """
        cleaned = query.strip()
        normalized = cleaned.replace("/", "\\").lower()
        if normalized == self._normalized_query and cleaned == self._raw_query:
            return
        self.beginFilterChange()
        self._raw_query = cleaned
        self._normalized_query = normalized
        self._is_glob = any(ch in normalized for ch in _GLOB_CHARS)
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_overridden_only(self, enabled: bool) -> None:
        """
        Toggle filtering to show only entries overriding an earlier archive.

        Parameters
        ----------
        enabled : bool
            When ``True``, hides entries with ``override_count == 0``.
        """
        if enabled == self._overridden_only:
            return
        self.beginFilterChange()
        self._overridden_only = enabled
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_source_archive_filter(self, archive_name: str) -> None:
        """
        Restrict visible entries to those won by a specific overlay archive.

        Parameters
        ----------
        archive_name : str
            Winning archive filename (case-insensitive) or empty string for all.
        """
        normalized = archive_name.strip().lower()
        if normalized == self._source_archive_filter:
            return
        self.beginFilterChange()
        self._source_archive_filter = normalized
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def source_node_from_proxy_index(
        self,
        proxy_index: QModelIndex | QPersistentModelIndex,
    ) -> TreeNode | None:
        """
        Map a proxy index to its underlying `TreeNode`, if available.

        Parameters
        ----------
        proxy_index : QModelIndex | QPersistentModelIndex
            Index belonging to this proxy model.

        Returns
        -------
        TreeNode | None
            Backing `TreeNode`, or ``None`` if invalid or unmapped.
        """
        if not proxy_index.isValid():
            return None
        source_index = self.mapToSource(proxy_index)
        if not source_index.isValid():
            return None
        raw = source_index.data(ArchiveDataRole.NODE)
        return raw if isinstance(raw, TreeNode) else None

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Evaluate whether a row matches active search and overlay filters."""
        has_overlay_filter = self._overridden_only or bool(self._source_archive_filter)
        if not self._normalized_query and not has_overlay_filter:
            return True

        source_model = cast(QAbstractItemModel | None, self.sourceModel())
        if source_model is None:
            return False

        source_index = source_model.index(source_row, 0, source_parent)
        if not source_index.isValid():
            return False

        raw_node = source_index.data(ArchiveDataRole.NODE)
        if isinstance(raw_node, TreeNode):
            if has_overlay_filter and not self._matches_overlay_filters(raw_node):
                return False
            if self._normalized_query:
                return self._matches_node(raw_node)
            return True

        display_text = str(source_index.data(Qt.ItemDataRole.DisplayRole) or "")
        return self._normalized_query in display_text.lower()

    def lessThan(
        self,
        source_left: QModelIndex | QPersistentModelIndex,
        source_right: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Sort rows with directories pinned above files and numeric size/offset."""
        left_node = source_left.data(ArchiveDataRole.NODE)
        right_node = source_right.data(ArchiveDataRole.NODE)
        if not isinstance(left_node, TreeNode) or not isinstance(right_node, TreeNode):
            return super().lessThan(source_left, source_right)

        if left_node.is_dir != right_node.is_dir:
            ascending = self.sortOrder() == Qt.SortOrder.AscendingOrder
            return left_node.is_dir if ascending else not left_node.is_dir

        column = source_left.column()
        left_name_key = (left_node.name.lower(), left_node.name)
        right_name_key = (right_node.name.lower(), right_node.name)

        if column == ArchiveColumn.SIZE:
            return (left_node.size, left_name_key) < (right_node.size, right_name_key)
        if column == ArchiveColumn.TYPE:
            return (_type_sort_key(left_node), left_name_key) < (
                _type_sort_key(right_node),
                right_name_key,
            )
        if column == ArchiveColumn.OFFSET:
            return (_offset_sort_key(left_node), left_name_key) < (
                _offset_sort_key(right_node),
                right_name_key,
            )
        if column == ArchiveColumn.SOURCE_ARCHIVE:
            return (_source_archive_sort_key(left_node), left_name_key) < (
                _source_archive_sort_key(right_node),
                right_name_key,
            )
        if column == ArchiveColumn.OVERRIDES:
            return (_overrides_sort_key(left_node), left_name_key) < (
                _overrides_sort_key(right_node),
                right_name_key,
            )
        return left_name_key < right_name_key

    def _matches_overlay_filters(self, node: TreeNode) -> bool:
        """Test a file node against active overridden-only and source filters."""
        if node.is_dir or node.entry is None:
            return False
        if self._overridden_only and node.entry.override_count <= 0:
            return False
        if self._source_archive_filter:
            source = node.entry.source_archive
            if source is None:
                return False
            if source.name.lower() != self._source_archive_filter:
                return False
        return True

    def _matches_node(self, node: TreeNode) -> bool:
        """Test a single `TreeNode` against the normalized search query."""
        name_lower = node.name.lower()
        vpath_lower = node.virtual_path.replace("/", "\\").lower()

        if self._is_glob:
            if "\\" in self._normalized_query:
                return fnmatch.fnmatchcase(vpath_lower, self._normalized_query)
            if node.is_dir:
                return False
            return fnmatch.fnmatchcase(name_lower, self._normalized_query)

        return (
            self._normalized_query in vpath_lower
            or self._normalized_query in name_lower
        )


__all__ = [
    "ArchiveColumn",
    "ArchiveDataRole",
    "ArchiveFilterProxyModel",
    "ArchiveTreeModel",
    "format_byte_size",
    "format_node_type",
]
