"""
@file src/lotm_forge/ui/models/diff_table_model.py
@brief QAbstractTableModel and filter/sort proxy for BigDiff entry comparisons.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import fnmatch
from collections.abc import Sequence
from enum import IntEnum
from typing import cast

from PySide6.QtCore import (
    QAbstractItemModel,
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QBrush, QColor

from lotm_forge.core.diff import DiffEntryInfo, DiffStatus

from .archive_tree_model import format_byte_size

_INVALID_INDEX = QModelIndex()
_DISPLAY_ROLE = int(Qt.ItemDataRole.DisplayRole)
_GLOB_CHARS = frozenset({"*", "?", "["})
_COLUMN_HEADERS = ("Status", "Virtual Path", "Base Size", "Target Size", "Delta")

_STATUS_LABELS: dict[DiffStatus, str] = {
    DiffStatus.ADDED: "Added",
    DiffStatus.MODIFIED: "Modified",
    DiffStatus.REMOVED: "Removed",
    DiffStatus.UNCHANGED: "Unchanged",
}

_STATUS_ORDER: dict[DiffStatus, int] = {
    DiffStatus.ADDED: 0,
    DiffStatus.MODIFIED: 1,
    DiffStatus.REMOVED: 2,
    DiffStatus.UNCHANGED: 3,
}

# Dual-theme balanced status foreground colors (legible on dark and light backgrounds).
_STATUS_COLORS: dict[DiffStatus, QColor] = {
    DiffStatus.ADDED: QColor("#2f9e44"),
    DiffStatus.MODIFIED: QColor("#d9822b"),
    DiffStatus.REMOVED: QColor("#d64545"),
}


class DiffColumn(IntEnum):
    """Column indices exposed by `DiffTableModel`."""

    STATUS = 0
    PATH = 1
    BASE_SIZE = 2
    TARGET_SIZE = 3
    DELTA = 4


class DiffDataRole(IntEnum):
    """Custom Qt item data roles exposed by `DiffTableModel`."""

    ENTRY = int(Qt.ItemDataRole.UserRole) + 1
    STATUS = int(Qt.ItemDataRole.UserRole) + 2
    SORT = int(Qt.ItemDataRole.UserRole) + 3


def format_signed_byte_delta(delta: int | None) -> str:
    """
    Format a signed byte difference into a concise human-readable string.

    Parameters
    ----------
    delta : int | None
        Byte size change (``target_size - base_size``), or ``None`` if absent.

    Returns
    -------
    str
        Signed formatted delta (e.g., ``"+1.5 KB"``, ``"-256 B"``, ``"0 B"``),
        or ``"—"`` when `delta` is ``None``.

    Examples
    --------
    >>> format_signed_byte_delta(1536)
    '+1.5 KB'
    >>> format_signed_byte_delta(-64)
    '-64 B'
    """
    if delta is None:
        return "—"
    if delta == 0:
        return "0 B"
    prefix = "+" if delta > 0 else "-"
    return f"{prefix}{format_byte_size(abs(delta))}"


def _format_diff_tooltip(entry: DiffEntryInfo) -> str:
    """Build a multi-line tooltip describing status and sizes on both sides."""
    lines = [
        entry.name,
        f"Status: {_STATUS_LABELS[entry.status]}",
    ]
    if entry.base_size is not None:
        lines.append(f"Base size: {entry.base_size:,} bytes")
    if entry.target_size is not None:
        lines.append(f"Target size: {entry.target_size:,} bytes")
    if entry.size_delta is not None:
        lines.append(f"Delta: {format_signed_byte_delta(entry.size_delta)}")
    return "\n".join(lines)


class DiffTableModel(QAbstractTableModel):
    """
    Read-only Qt table model exposing `DiffEntryInfo` archive comparison records.

    Parameters
    ----------
    entries : Sequence[DiffEntryInfo], default=()
        Comparison records to display.
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(
        self,
        entries: Sequence[DiffEntryInfo] = (),
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._entries: tuple[DiffEntryInfo, ...] = tuple(entries)

    @property
    def entries(self) -> tuple[DiffEntryInfo, ...]:
        """Immutable tuple of `DiffEntryInfo` rows backing the model."""
        return self._entries

    def set_entries(self, entries: Sequence[DiffEntryInfo]) -> None:
        """Replace all rows and notify attached Qt views."""
        self.beginResetModel()
        self._entries = tuple(entries)
        self.endResetModel()

    def entry_at(self, row: int) -> DiffEntryInfo | None:
        """Return the `DiffEntryInfo` at `row`, or ``None`` when out of bounds."""
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the number of compared entries when `parent` is the root."""
        if parent.isValid():
            return 0
        return len(self._entries)

    def columnCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the fixed number of columns exposed by `DiffTableModel`."""
        if parent.isValid():
            return 0
        return len(DiffColumn)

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
        """Return horizontal column captions and alignment."""
        if orientation != Qt.Orientation.Horizontal:
            return None
        if section < 0 or section >= len(_COLUMN_HEADERS):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return _COLUMN_HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if section in (
                DiffColumn.BASE_SIZE,
                DiffColumn.TARGET_SIZE,
                DiffColumn.DELTA,
            ):
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = _DISPLAY_ROLE,
    ) -> object:
        """Return cell display text, status colors, alignment, and custom roles."""
        if not index.isValid():
            return None
        entry = self.entry_at(index.row())
        if entry is None:
            return None

        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display_data(entry, column)
        if role == Qt.ItemDataRole.ForegroundRole and column == DiffColumn.STATUS:
            color = _STATUS_COLORS.get(entry.status)
            return QBrush(color) if color is not None else None
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if column in (
                DiffColumn.BASE_SIZE,
                DiffColumn.TARGET_SIZE,
                DiffColumn.DELTA,
            ):
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ToolTipRole:
            return _format_diff_tooltip(entry)
        if role == DiffDataRole.ENTRY:
            return entry
        if role == DiffDataRole.STATUS:
            return entry.status
        if role == DiffDataRole.SORT:
            return self._sort_data(entry, column)
        return None

    @staticmethod
    def _display_data(entry: DiffEntryInfo, column: int) -> str:
        """Format visible cell text for a single comparison column."""
        if column == DiffColumn.STATUS:
            return _STATUS_LABELS[entry.status]
        if column == DiffColumn.PATH:
            return entry.name
        if column == DiffColumn.BASE_SIZE:
            return (
                format_byte_size(entry.base_size)
                if entry.base_size is not None
                else "—"
            )
        if column == DiffColumn.TARGET_SIZE:
            return (
                format_byte_size(entry.target_size)
                if entry.target_size is not None
                else "—"
            )
        if column == DiffColumn.DELTA:
            return format_signed_byte_delta(entry.size_delta)
        return ""

    @staticmethod
    def _sort_data(entry: DiffEntryInfo, column: int) -> object:
        """Return raw sortable key for a single comparison column."""
        if column == DiffColumn.STATUS:
            return _STATUS_ORDER[entry.status]
        if column == DiffColumn.PATH:
            return entry.name.lower()
        if column == DiffColumn.BASE_SIZE:
            return entry.base_size if entry.base_size is not None else -1
        if column == DiffColumn.TARGET_SIZE:
            return entry.target_size if entry.target_size is not None else -1
        if column == DiffColumn.DELTA:
            return (1, entry.size_delta) if entry.size_delta is not None else (0, 0)
        return entry.name.lower()


class DiffFilterProxyModel(QSortFilterProxyModel):
    """
    Category-toggle, path search, and numeric sort proxy over `DiffTableModel`.

    Parameters
    ----------
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._visible_statuses: set[DiffStatus] = set(DiffStatus)
        self._raw_query = ""
        self._normalized_query = ""
        self._is_glob = False
        self.setDynamicSortFilter(True)
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    @property
    def search_query(self) -> str:
        """Current raw search filter text."""
        return self._raw_query

    def is_status_visible(self, status: DiffStatus) -> bool:
        """Return whether rows with `status` are currently included."""
        return status in self._visible_statuses

    def set_status_visible(self, status: DiffStatus, visible: bool) -> None:
        """Toggle visibility of rows matching `status`."""
        currently = status in self._visible_statuses
        if currently == visible:
            return
        self.beginFilterChange()
        if visible:
            self._visible_statuses.add(status)
        else:
            self._visible_statuses.discard(status)
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_search_query(self, query: str) -> None:
        """Update the live virtual-path substring or glob search filter."""
        cleaned = query.strip()
        normalized = cleaned.replace("/", "\\").lower()
        if normalized == self._normalized_query and cleaned == self._raw_query:
            return
        self.beginFilterChange()
        self._raw_query = cleaned
        self._normalized_query = normalized
        self._is_glob = any(ch in normalized for ch in _GLOB_CHARS)
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def entry_from_proxy_index(
        self,
        proxy_index: QModelIndex | QPersistentModelIndex,
    ) -> DiffEntryInfo | None:
        """Map a proxy index back to its underlying `DiffEntryInfo`."""
        if not proxy_index.isValid():
            return None
        source_index = self.mapToSource(proxy_index)
        if not source_index.isValid():
            return None
        raw = source_index.data(DiffDataRole.ENTRY)
        return raw if isinstance(raw, DiffEntryInfo) else None

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Accept rows matching both active status toggles and path search."""
        source_model = cast(QAbstractItemModel | None, self.sourceModel())
        if source_model is None:
            return False
        source_index = source_model.index(source_row, DiffColumn.STATUS, source_parent)
        if not source_index.isValid():
            return False
        raw = source_index.data(DiffDataRole.ENTRY)
        if not isinstance(raw, DiffEntryInfo):
            return False
        if raw.status not in self._visible_statuses:
            return False
        if not self._normalized_query:
            return True

        vpath_lower = raw.name.replace("/", "\\").lower()
        if self._is_glob:
            if "\\" in self._normalized_query:
                return fnmatch.fnmatchcase(vpath_lower, self._normalized_query)
            filename = vpath_lower.rsplit("\\", maxsplit=1)[-1]
            return fnmatch.fnmatchcase(filename, self._normalized_query)
        return self._normalized_query in vpath_lower

    def lessThan(
        self,
        source_left: QModelIndex | QPersistentModelIndex,
        source_right: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Sort diff rows by status order, path, or numeric byte sizes/deltas."""
        left_raw = source_left.data(DiffDataRole.ENTRY)
        right_raw = source_right.data(DiffDataRole.ENTRY)
        if not isinstance(left_raw, DiffEntryInfo) or not isinstance(
            right_raw,
            DiffEntryInfo,
        ):
            return super().lessThan(source_left, source_right)

        column = source_left.column()
        left_name = (left_raw.name.lower(), left_raw.name)
        right_name = (right_raw.name.lower(), right_raw.name)

        if column == DiffColumn.STATUS:
            return (_STATUS_ORDER[left_raw.status], left_name) < (
                _STATUS_ORDER[right_raw.status],
                right_name,
            )
        if column == DiffColumn.BASE_SIZE:
            left_sz = left_raw.base_size if left_raw.base_size is not None else -1
            right_sz = right_raw.base_size if right_raw.base_size is not None else -1
            return (left_sz, left_name) < (right_sz, right_name)
        if column == DiffColumn.TARGET_SIZE:
            left_sz = left_raw.target_size if left_raw.target_size is not None else -1
            right_sz = (
                right_raw.target_size if right_raw.target_size is not None else -1
            )
            return (left_sz, left_name) < (right_sz, right_name)
        if column == DiffColumn.DELTA:
            left_delta = (
                (1, left_raw.size_delta) if left_raw.size_delta is not None else (0, 0)
            )
            right_delta = (
                (1, right_raw.size_delta)
                if right_raw.size_delta is not None
                else (0, 0)
            )
            return (left_delta, left_name) < (right_delta, right_name)
        return left_name < right_name


__all__ = [
    "DiffColumn",
    "DiffDataRole",
    "DiffFilterProxyModel",
    "DiffTableModel",
    "format_signed_byte_delta",
]
