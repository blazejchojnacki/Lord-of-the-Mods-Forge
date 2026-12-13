"""
@file src/lotm_forge/ui/models/str_table_model.py
@brief Virtualized Qt table model and filter proxy for `.str` localization files.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from enum import IntEnum

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QBrush, QColor

from lotm_forge.core.errors import StrValidationError
from lotm_forge.core.str_document import StrDocumentSession, StrEntrySnapshot

STR_SNAPSHOT_ROLE = int(Qt.ItemDataRole.UserRole) + 1
STR_DUPLICATE_ROLE = int(Qt.ItemDataRole.UserRole) + 2

_HEADERS = ("Category", "Identifier", "Text Preview", "Comment")
_INVALID_INDEX = QModelIndex()
_MAX_PREVIEW_CHARS = 120
_DUPLICATE_COLOR_DARK = "#F59E0B"
_DUPLICATE_COLOR_LIGHT = "#B45309"


class StrColumn(IntEnum):
    """Column indices exposed by `StrTableModel`."""

    CATEGORY = 0
    IDENTIFIER = 1
    TEXT_PREVIEW = 2
    COMMENT = 3


def _compact_preview(text: str) -> str:
    """Truncate long localization text to a single-line preview snippet."""
    single_line = text.replace("\r", " ").replace("\n", " ")
    if len(single_line) <= _MAX_PREVIEW_CHARS:
        return single_line
    return f"{single_line[: _MAX_PREVIEW_CHARS - 1]}\u2026"


class StrTableModel(QAbstractTableModel):
    """
    Virtualized table model over `StrDocumentSession` entries with duplicate badges.

    Parameters
    ----------
    session : StrDocumentSession
        Localization document session providing entry snapshots and mutations.
    theme : str, default="dark"
        Initial theme name governing duplicate-key warning foreground contrast.
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(
        self,
        session: StrDocumentSession,
        *,
        theme: str = "dark",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._theme = "light" if theme == "light" else "dark"
        self._entries: tuple[StrEntrySnapshot, ...] = ()
        self._duplicate_keys: frozenset[str] = frozenset()
        self._refresh_cache()

    @property
    def session(self) -> StrDocumentSession:
        """Localization document session currently backing this model."""
        return self._session

    @property
    def duplicate_key_count(self) -> int:
        """Number of distinct case-insensitive keys appearing more than once."""
        return len(self._duplicate_keys)

    @property
    def categories(self) -> tuple[str, ...]:
        """Sorted distinct categories present in the document."""
        return tuple(sorted({entry.category for entry in self._entries}))

    def set_theme(self, theme: str) -> None:
        """
        Update duplicate-key warning contrast for `theme`.

        Parameters
        ----------
        theme : str
            Active application theme identifier (``"dark"`` or ``"light"``).
        """
        normalized = "light" if theme == "light" else "dark"
        if normalized == self._theme:
            return
        self._theme = normalized
        if self._entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._entries) - 1, len(_HEADERS) - 1),
                [Qt.ItemDataRole.ForegroundRole],
            )

    def _refresh_cache(self) -> None:
        """Refresh immutable entry snapshots and lowercase duplicate-key set."""
        self._entries = self._session.entries
        self._duplicate_keys = frozenset(
            key.lower() for key in self._session.duplicate_keys()
        )

    def entry_at(self, row: int) -> StrEntrySnapshot:
        """
        Return the cached `StrEntrySnapshot` at `row`.

        Parameters
        ----------
        row : int
            Zero-based source row index.

        Returns
        -------
        StrEntrySnapshot
            Entry snapshot at `row`.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds.
        """
        if row < 0 or row >= len(self._entries):
            raise StrValidationError(f"STR row {row} is out of bounds.")
        return self._entries[row]

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return total number of localization entries (0 for child indices)."""
        if parent.isValid():
            return 0
        return len(self._entries)

    def columnCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the 4 fixed columns (`Category`, `Identifier`, `Text`, `Comment`)."""
        if parent.isValid():
            return 0
        return len(_HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        """Return column header labels for `StrTableModel`."""
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(_HEADERS)
        ):
            return _HEADERS[section]
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        """Return display values, duplicate-key highlights, and entry snapshots."""
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._entries):
            return None
        entry = self._entries[row]
        is_duplicate = entry.full_key.lower() in self._duplicate_keys
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == StrColumn.CATEGORY:
                return entry.category
            if col == StrColumn.IDENTIFIER:
                return entry.identifier
            if col == StrColumn.TEXT_PREVIEW:
                return _compact_preview(entry.text)
            if col == StrColumn.COMMENT:
                return entry.comment or entry.header_comment
            return None
        if role == Qt.ItemDataRole.ForegroundRole and is_duplicate:
            color_hex = (
                _DUPLICATE_COLOR_LIGHT
                if self._theme == "light"
                else _DUPLICATE_COLOR_DARK
            )
            return QBrush(QColor(color_hex))
        if role == Qt.ItemDataRole.ToolTipRole:
            if is_duplicate:
                return (
                    f"Duplicate key '{entry.full_key}': later entries override "
                    "earlier definitions in SAGE."
                )
            return entry.full_key
        if role == STR_SNAPSHOT_ROLE:
            return entry
        if role == STR_DUPLICATE_ROLE:
            return is_duplicate
        return None

    def edit_entry(self, row: int, snapshot: StrEntrySnapshot) -> None:
        """
        Update the STR entry at `row` and refresh affected cells and duplicate flags.

        Parameters
        ----------
        row : int
            Zero-based source row index to update.
        snapshot : StrEntrySnapshot
            Replacement entry data.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds or `snapshot` values are invalid.
        """
        if row < 0 or row >= len(self._entries):
            raise StrValidationError(f"STR row {row} is out of bounds.")
        prev_duplicates = self._duplicate_keys
        self._session.edit_entry(row, snapshot)
        self._refresh_cache()
        if self._duplicate_keys != prev_duplicates and self._entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._entries) - 1, len(_HEADERS) - 1),
            )
        else:
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, len(_HEADERS) - 1),
            )

    def insert_entry(self, row: int, snapshot: StrEntrySnapshot) -> int:
        """
        Insert a new STR entry at `row`, updating Qt row state only on success.

        Parameters
        ----------
        row : int
            Zero-based insertion row index.
        snapshot : StrEntrySnapshot
            Entry data to insert.

        Returns
        -------
        int
            Zero-based row index of the inserted entry.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds or `snapshot` values are invalid.
        """
        if row < 0 or row > len(self._entries):
            raise StrValidationError(f"Insert row {row} is out of bounds.")
        prev_duplicates = self._duplicate_keys
        inserted_row = self._session.insert_entry(row, snapshot)
        self.beginInsertRows(QModelIndex(), inserted_row, inserted_row)
        self._refresh_cache()
        self.endInsertRows()
        if self._duplicate_keys != prev_duplicates and self._entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._entries) - 1, len(_HEADERS) - 1),
                [
                    Qt.ItemDataRole.ForegroundRole,
                    Qt.ItemDataRole.ToolTipRole,
                    STR_DUPLICATE_ROLE,
                ],
            )
        return inserted_row

    def remove_entry(self, row: int) -> StrEntrySnapshot:
        """
        Remove the STR entry at `row`, updating Qt row state only on success.

        Parameters
        ----------
        row : int
            Zero-based source row index to remove.

        Returns
        -------
        StrEntrySnapshot
            Snapshot of the removed entry for undo re-insertion.

        Raises
        ------
        StrValidationError
            If `row` is out of bounds.
        """
        if row < 0 or row >= len(self._entries):
            raise StrValidationError(f"Remove row {row} is out of bounds.")
        prev_duplicates = self._duplicate_keys
        removed = self._session.remove_entry(row)
        self.beginRemoveRows(QModelIndex(), row, row)
        self._refresh_cache()
        self.endRemoveRows()
        if self._duplicate_keys != prev_duplicates and self._entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._entries) - 1, len(_HEADERS) - 1),
                [
                    Qt.ItemDataRole.ForegroundRole,
                    Qt.ItemDataRole.ToolTipRole,
                    STR_DUPLICATE_ROLE,
                ],
            )
        return removed

    def move_entry(self, source_row: int, target_row: int) -> int:
        """
        Move an entry from `source_row` to final index `target_row`.

        Passes Qt's required pre-removal destination (`target_row + 1` on downward
        moves) to `beginMoveRows` to satisfy `QAbstractItemModelTester`.

        Parameters
        ----------
        source_row : int
            Current zero-based source row index.
        target_row : int
            Destination zero-based final row index.

        Returns
        -------
        int
            Final zero-based row index after the move.

        Raises
        ------
        StrValidationError
            If `source_row` or `target_row` is out of bounds.
        """
        count = len(self._entries)
        if source_row < 0 or source_row >= count:
            raise StrValidationError(f"Source row {source_row} is out of bounds.")
        if target_row < 0 or target_row >= count:
            raise StrValidationError(f"Target row {target_row} is out of bounds.")
        if source_row == target_row:
            return source_row

        qt_dest = target_row + 1 if target_row > source_row else target_row
        moved_row = self._session.move_entry(source_row, target_row)
        started = self.beginMoveRows(
            QModelIndex(),
            source_row,
            source_row,
            QModelIndex(),
            qt_dest,
        )
        if started:
            self._refresh_cache()
            self.endMoveRows()
        else:
            self.beginResetModel()
            self._refresh_cache()
            self.endResetModel()
        return moved_row

    def reset_from_session(self, session: StrDocumentSession) -> None:
        """
        Replace or refresh the backing session inside a full model reset.

        Parameters
        ----------
        session : StrDocumentSession
            Updated localization session to bind to this model.
        """
        self.beginResetModel()
        self._session = session
        self._refresh_cache()
        self.endResetModel()


class StrFilterProxyModel(QSortFilterProxyModel):
    """
    Category, substring, and duplicate-key filter proxy for `StrTableModel`.

    Parameters
    ----------
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._category_filter = ""
        self._search_query = ""
        self._duplicates_only = False
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    @property
    def category_filter(self) -> str:
        """Currently active exact category filter (empty string means all)."""
        return self._category_filter

    @property
    def search_query(self) -> str:
        """Currently active case-folded substring search query."""
        return self._search_query

    @property
    def duplicates_only(self) -> bool:
        """Whether only duplicate-key rows are currently shown."""
        return self._duplicates_only

    def set_category_filter(self, category: str) -> None:
        """Restrict visible rows to a single category (or empty for all)."""
        cleaned = category.strip()
        if cleaned == self._category_filter:
            return
        self.beginFilterChange()
        self._category_filter = cleaned
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_search_query(self, query: str) -> None:
        """Filter rows case-insensitively across key, text, and comments."""
        cleaned = query.strip().lower()
        if cleaned == self._search_query:
            return
        self.beginFilterChange()
        self._search_query = cleaned
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_duplicates_only(self, enabled: bool) -> None:
        """Toggle showing only duplicate-key entries."""
        if enabled == self._duplicates_only:
            return
        self.beginFilterChange()
        self._duplicates_only = enabled
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Evaluate category, duplicate-only, and substring filters on `source_row`."""
        source = self.sourceModel()
        if not isinstance(source, StrTableModel):
            return True
        idx = source.index(source_row, StrColumn.CATEGORY, source_parent)
        entry = idx.data(STR_SNAPSHOT_ROLE)
        if not isinstance(entry, StrEntrySnapshot):
            return False

        if self._category_filter and (
            entry.category.lower() != self._category_filter.lower()
        ):
            return False

        if self._duplicates_only and not bool(idx.data(STR_DUPLICATE_ROLE)):
            return False

        if self._search_query:
            haystack = " ".join(
                (
                    entry.full_key,
                    entry.text,
                    entry.comment,
                    entry.header_comment,
                ),
            ).lower()
            return self._search_query in haystack
        return True

    def source_row_from_proxy_index(
        self,
        proxy_index: QModelIndex | QPersistentModelIndex,
    ) -> int:
        """Return the underlying `StrTableModel` row index, or ``-1`` if invalid."""
        if not proxy_index.isValid():
            return -1
        return self.mapToSource(proxy_index).row()


__all__ = [
    "STR_DUPLICATE_ROLE",
    "STR_SNAPSHOT_ROLE",
    "StrColumn",
    "StrFilterProxyModel",
    "StrTableModel",
]
