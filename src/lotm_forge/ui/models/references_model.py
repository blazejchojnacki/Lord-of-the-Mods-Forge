"""
@file src/lotm_forge/ui/models/references_model.py
@brief QAbstractTableModel and filter/sort proxy for workspace trace results.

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

from lotm_forge.core.workspace import ReferenceHit, ReferenceRole, TraceReport

_INVALID_INDEX = QModelIndex()
_GLOB_CHARS = frozenset({"*", "?", "["})
_MAX_SNIPPET_CHARS = 140
_HEADERS = (
    "Role",
    "File",
    "Line",
    "Context",
    "Enclosing Construct",
    "Block Path",
    "Snippet",
)
_ROLE_COLOR_DARK: dict[ReferenceRole, str] = {
    ReferenceRole.DEFINITION: "#34D399",
    ReferenceRole.REFERENCE: "#93C5FD",
}
_ROLE_COLOR_LIGHT: dict[ReferenceRole, str] = {
    ReferenceRole.DEFINITION: "#047857",
    ReferenceRole.REFERENCE: "#1D4ED8",
}
_ROLE_RANK: dict[ReferenceRole, int] = {
    ReferenceRole.DEFINITION: 0,
    ReferenceRole.REFERENCE: 1,
}


class ReferenceColumn(IntEnum):
    """Column indices exposed by `ReferencesTableModel`."""

    ROLE = 0
    FILE = 1
    LINE = 2
    CONTEXT = 3
    ENCLOSING_CONSTRUCT = 4
    BLOCK_PATH = 5
    SNIPPET = 6


class ReferenceDataRole(IntEnum):
    """Custom Qt item data roles exposed by `ReferencesTableModel`."""

    HIT = int(Qt.ItemDataRole.UserRole) + 1
    ROLE = int(Qt.ItemDataRole.UserRole) + 2
    SORT = int(Qt.ItemDataRole.UserRole) + 3


def _compact_snippet(text: str) -> str:
    """Collapse newlines and truncate long snippets to a single table cell."""
    single_line = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    if len(single_line) <= _MAX_SNIPPET_CHARS:
        return single_line
    return f"{single_line[: _MAX_SNIPPET_CHARS - 1]}\u2026"


def _format_hit_tooltip(hit: ReferenceHit) -> str:
    """Build a multi-line tooltip describing a trace hit."""
    role_label = "Definition" if hit.role == ReferenceRole.DEFINITION else "Reference"
    location = f"{hit.file_path}:{hit.line}" if hit.line is not None else hit.file_path
    lines = [
        f"[{role_label}] {hit.symbol_name}",
        f"Location: {location}",
        f"Context: {hit.context}",
    ]
    if hit.enclosing_construct:
        lines.append(f"Enclosing: {hit.enclosing_construct}")
    if hit.block_path:
        lines.append(f"Block: {' / '.join(hit.block_path)}")
    if hit.text:
        lines.append(hit.text)
    return "\n".join(lines)


class ReferencesTableModel(QAbstractTableModel):
    """
    Table model displaying `ReferenceHit` rows from a workspace symbol trace.

    Parameters
    ----------
    report : TraceReport | None, default=None
        Optional initial trace report.
    theme : str, default="dark"
        Active theme name governing definition/reference colour contrast.
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(
        self,
        report: TraceReport | None = None,
        *,
        theme: str = "dark",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme = "light" if theme == "light" else "dark"
        self._report: TraceReport | None = report
        self._hits: tuple[ReferenceHit, ...] = report.hits if report is not None else ()

    @property
    def report(self) -> TraceReport | None:
        """Trace report currently backing the table, if any."""
        return self._report

    @property
    def hit_count(self) -> int:
        """Total number of reference/definition rows in the model."""
        return len(self._hits)

    def set_report(self, report: TraceReport | None) -> None:
        """
        Replace model contents with `report`, or clear when ``None``.

        Parameters
        ----------
        report : TraceReport | None
            New trace report to display.
        """
        self.beginResetModel()
        self._report = report
        self._hits = report.hits if report is not None else ()
        self.endResetModel()

    def set_hits(self, hits: Sequence[ReferenceHit]) -> None:
        """
        Replace table rows directly from a sequence of `ReferenceHit` items.

        Parameters
        ----------
        hits : Sequence[ReferenceHit]
            New trace hits to display.
        """
        self.beginResetModel()
        self._report = None
        self._hits = tuple(hits)
        self.endResetModel()

    def clear(self) -> None:
        """Remove all rows and clear the active trace report."""
        if not self._hits and self._report is None:
            return
        self.beginResetModel()
        self._report = None
        self._hits = ()
        self.endResetModel()

    def set_theme(self, theme: str) -> None:
        """
        Update role foreground colours for the active UI theme.

        Parameters
        ----------
        theme : str
            Theme identifier (``"dark"`` or ``"light"``).
        """
        normalized = "light" if theme == "light" else "dark"
        if normalized == self._theme:
            return
        self._theme = normalized
        if self._hits:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._hits) - 1, len(_HEADERS) - 1),
                [Qt.ItemDataRole.ForegroundRole],
            )

    def hit_at(self, row: int) -> ReferenceHit | None:
        """
        Return the `ReferenceHit` at source `row`, or ``None`` if out of bounds.

        Parameters
        ----------
        row : int
            Zero-based source row index.

        Returns
        -------
        ReferenceHit | None
            Matching hit snapshot or ``None``.
        """
        if 0 <= row < len(self._hits):
            return self._hits[row]
        return None

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return total row count for the table root."""
        if parent.isValid():
            return 0
        return len(self._hits)

    def columnCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return fixed column count for the table root."""
        if parent.isValid():
            return 0
        return len(_HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> object:
        """Return column headers and line column alignment."""
        if orientation != Qt.Orientation.Horizontal:
            return None
        if not (0 <= section < len(_HEADERS)):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return _HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if section == ReferenceColumn.LINE:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> object:
        """Return display text, role colours, tooltips, and sort values."""
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if not (0 <= row < len(self._hits)) or not (0 <= col < len(_HEADERS)):
            return None

        hit = self._hits[row]
        if role == ReferenceDataRole.HIT:
            return hit
        if role == ReferenceDataRole.ROLE:
            return hit.role
        if role == ReferenceDataRole.SORT:
            return self._sort_key(hit, col)
        if role == Qt.ItemDataRole.ForegroundRole and col == ReferenceColumn.ROLE:
            palette = _ROLE_COLOR_LIGHT if self._theme == "light" else _ROLE_COLOR_DARK
            return QBrush(QColor(palette[hit.role]))
        if role == Qt.ItemDataRole.TextAlignmentRole and col == ReferenceColumn.LINE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole:
            return _format_hit_tooltip(hit)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display_text(hit, col)
        return None

    def _display_text(self, hit: ReferenceHit, col: int) -> str:
        """Format cell display text for `hit` at column `col`."""
        if col == ReferenceColumn.ROLE:
            return "Definition" if hit.role == ReferenceRole.DEFINITION else "Reference"
        if col == ReferenceColumn.FILE:
            return hit.file_path
        if col == ReferenceColumn.LINE:
            return str(hit.line) if hit.line is not None else ""
        if col == ReferenceColumn.CONTEXT:
            return hit.context
        if col == ReferenceColumn.ENCLOSING_CONSTRUCT:
            return hit.enclosing_construct or ""
        if col == ReferenceColumn.BLOCK_PATH:
            return " / ".join(hit.block_path)
        return _compact_snippet(hit.text)

    def _sort_key(self, hit: ReferenceHit, col: int) -> object:
        """Return deterministic sort key for `hit` at column `col`."""
        if col == ReferenceColumn.ROLE:
            return f"{_ROLE_RANK[hit.role]}:{hit.file_path.casefold()}"
        if col == ReferenceColumn.FILE:
            return hit.file_path.casefold()
        if col == ReferenceColumn.LINE:
            return hit.line if hit.line is not None else -1
        if col == ReferenceColumn.CONTEXT:
            return hit.context.casefold()
        if col == ReferenceColumn.ENCLOSING_CONSTRUCT:
            return (hit.enclosing_construct or "").casefold()
        if col == ReferenceColumn.BLOCK_PATH:
            return " / ".join(hit.block_path).casefold()
        return hit.text.casefold()


class ReferencesFilterProxyModel(QSortFilterProxyModel):
    """Filter and sort proxy over `ReferencesTableModel`."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._show_definitions = True
        self._show_references = True
        self._raw_query = ""
        self._normalized_query = ""
        self._is_glob = False
        self.setSortRole(int(ReferenceDataRole.SORT))
        self.setDynamicSortFilter(True)

    @property
    def show_definitions(self) -> bool:
        """Whether definition hits are currently visible."""
        return self._show_definitions

    @property
    def show_references(self) -> bool:
        """Whether reference hits are currently visible."""
        return self._show_references

    @property
    def search_query(self) -> str:
        """Current raw search filter text."""
        return self._raw_query

    def set_show_definitions(self, enabled: bool) -> None:
        """
        Toggle visibility of `ReferenceRole.DEFINITION` rows.

        Parameters
        ----------
        enabled : bool
            When ``True``, definition rows are shown.
        """
        if enabled == self._show_definitions:
            return
        self.beginFilterChange()
        self._show_definitions = enabled
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_show_references(self, enabled: bool) -> None:
        """
        Toggle visibility of `ReferenceRole.REFERENCE` rows.

        Parameters
        ----------
        enabled : bool
            When ``True``, reference rows are shown.
        """
        if enabled == self._show_references:
            return
        self.beginFilterChange()
        self._show_references = enabled
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_search_query(self, query: str) -> None:
        """
        Update the case-insensitive substring or glob search filter.

        Parameters
        ----------
        query : str
            Search text (supports ``*``, ``?``, and ``[...]`` globs).
        """
        cleaned = query.strip()
        normalized = cleaned.replace("/", "\\").casefold()
        if cleaned == self._raw_query and normalized == self._normalized_query:
            return
        self.beginFilterChange()
        self._raw_query = cleaned
        self._normalized_query = normalized
        self._is_glob = any(ch in normalized for ch in _GLOB_CHARS)
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def hit_from_proxy_index(
        self,
        proxy_index: QModelIndex | QPersistentModelIndex,
    ) -> ReferenceHit | None:
        """
        Map `proxy_index` back to its underlying `ReferenceHit`, if valid.

        Parameters
        ----------
        proxy_index : QModelIndex | QPersistentModelIndex
            Index belonging to this proxy model.

        Returns
        -------
        ReferenceHit | None
            Backing trace hit, or ``None`` if invalid or unmapped.
        """
        if not proxy_index.isValid():
            return None
        source_index = self.mapToSource(proxy_index)
        if not source_index.isValid():
            return None
        raw = source_index.data(ReferenceDataRole.HIT)
        return raw if isinstance(raw, ReferenceHit) else None

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Accept rows matching active role toggles and search query."""
        source_model = cast(QAbstractItemModel | None, self.sourceModel())
        if source_model is None:
            return False
        source_index = source_model.index(source_row, 0, source_parent)
        if not source_index.isValid():
            return False

        raw_hit = source_index.data(ReferenceDataRole.HIT)
        if not isinstance(raw_hit, ReferenceHit):
            return False

        if raw_hit.role == ReferenceRole.DEFINITION and not self._show_definitions:
            return False
        if raw_hit.role == ReferenceRole.REFERENCE and not self._show_references:
            return False
        if not self._normalized_query:
            return True

        haystack_parts = (
            raw_hit.file_path.replace("/", "\\").casefold(),
            raw_hit.context.casefold(),
            (raw_hit.enclosing_construct or "").casefold(),
            " ".join(raw_hit.block_path).casefold(),
            raw_hit.text.casefold(),
            (raw_hit.property_key or "").casefold(),
            raw_hit.symbol_name.casefold(),
        )
        if self._is_glob:
            return any(
                fnmatch.fnmatchcase(part, self._normalized_query)
                for part in haystack_parts
            )
        return any(self._normalized_query in part for part in haystack_parts)


__all__ = [
    "ReferenceColumn",
    "ReferenceDataRole",
    "ReferencesFilterProxyModel",
    "ReferencesTableModel",
]
