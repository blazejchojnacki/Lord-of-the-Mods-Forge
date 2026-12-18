"""
@file src/lotm_forge/ui/models/ini_ast_model.py
@brief Qt tree item model and recursive search proxy for INI/INC AST editing.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from enum import IntEnum

from PySide6.QtCore import (
    QAbstractItemModel,
    QByteArray,
    QMimeData,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)

from lotm_forge.core.errors import IniValidationError
from lotm_forge.core.ini_document import (
    IniDocumentSession,
    IniNodeKind,
    IniNodeSnapshot,
    IniTreeItem,
)
from lotm_forge.core.ini_schema import IniSchemaValidator, NodePath

INI_NODE_MIME_TYPE = "application/x-lotm-forge-ini-node-path"
NODE_PATH_ROLE = int(Qt.ItemDataRole.UserRole) + 1
NODE_KIND_ROLE = int(Qt.ItemDataRole.UserRole) + 2

_HEADERS = ("Node", "Detail")
_INVALID_INDEX = QModelIndex()


class IniAstColumn(IntEnum):
    """Column indices exposed by `IniAstModel`."""

    NAME = 0
    DETAIL = 1


def _clone_tree_item(
    source: IniTreeItem,
    *,
    parent: IniTreeItem | None = None,
) -> IniTreeItem:
    """Deep-copy an `IniTreeItem` subtree so `IniAstModel` owns its Qt tree state."""
    cloned = IniTreeItem(
        kind=source.kind,
        label=source.label,
        detail=source.detail,
        property=source.property,
        delimiter=source.delimiter,
        has_equals=source.has_equals,
        args=source.args,
        source_line=source.source_line,
        parent=parent,
    )
    for child in source.children:
        cloned.children.append(_clone_tree_item(child, parent=cloned))
    return cloned


def _sync_item_fields(target: IniTreeItem, source: IniTreeItem) -> None:
    """Copy display and schema metadata fields from `source` onto `target`."""
    target.kind = source.kind
    target.label = source.label
    target.detail = source.detail
    target.property = source.property
    target.delimiter = source.delimiter
    target.has_equals = source.has_equals
    target.args = source.args
    target.source_line = source.source_line


def _resolve_tree_item(root: IniTreeItem, path: NodePath) -> IniTreeItem:
    """Resolve `path` under `root`, raising `IniValidationError` if out of bounds."""
    current = root
    for row in path:
        if row < 0 or row >= len(current.children):
            raise IniValidationError(
                f"Node path {path} is out of bounds at segment {row}.",
            )
        current = current.children[row]
    return current


def _decode_mime_payload(
    data: QMimeData,
) -> tuple[str, NodePath] | None:
    """Decode `(tab_id, NodePath)` from `INI_NODE_MIME_TYPE`, or return `None`."""
    if not data.hasFormat(INI_NODE_MIME_TYPE):
        return None
    raw = bytes(data.data(INI_NODE_MIME_TYPE).data())
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    tab_id = parsed.get("tab_id")
    raw_path = parsed.get("path")
    if not isinstance(tab_id, str) or not isinstance(raw_path, list) or not raw_path:
        return None
    if not all(isinstance(seg, int) and not isinstance(seg, bool) for seg in raw_path):
        return None
    return tab_id, tuple(raw_path)


class IniAstModel(QAbstractItemModel):
    """
    Qt tree model backed by pure-Python `IniTreeItem` nodes and `IniDocumentSession`.

    All tree mutations run strictly between Qt `begin*` and `end*` notifications so
    `QAbstractItemModelTester` invariants hold across edits, inserts, removals,
    reorders, and `StableVector` reloads.

    Parameters
    ----------
    session : IniDocumentSession
        Active INI/INC document session owning the pure-Python `IniTreeItem` tree.
    validator : IniSchemaValidator | None, default=None
        Schema validator governing drag-and-drop moves; defaults to a fresh instance.
    tab_id : str | None, default=None
        Unique tab UUID isolating drag-and-drop MIME payloads across tabs.
    parent : QObject | None, default=None
        Optional Qt parent object.

    Attributes
    ----------
    move_requested : Signal(object, object, int)
        Emitted with `(source_path, target_parent_path, target_row)` on drop so
        callers execute every drag-and-drop move through `QUndoStack`.
    """

    move_requested = Signal(object, object, int)

    def __init__(
        self,
        session: IniDocumentSession,
        *,
        validator: IniSchemaValidator | None = None,
        tab_id: str | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._tree_root = _clone_tree_item(session.tree_root)
        self._validator = validator if validator is not None else IniSchemaValidator()
        self._tab_id = tab_id if tab_id else uuid.uuid4().hex

    @property
    def session(self) -> IniDocumentSession:
        """Document session currently backing this model."""
        return self._session

    @property
    def tab_id(self) -> str:
        """Unique tab UUID embedded in drag-and-drop MIME payloads."""
        return self._tab_id

    @property
    def validator(self) -> IniSchemaValidator:
        """Schema validator checking drag-and-drop nesting rules."""
        return self._validator

    def _item_from_index(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> IniTreeItem:
        """Resolve a valid model index to its `IniTreeItem`, or root when invalid."""
        if index.isValid():
            ptr = index.internalPointer()
            if isinstance(ptr, IniTreeItem):
                return ptr
        return self._tree_root

    def item_for_path(self, path: NodePath) -> IniTreeItem:
        """
        Resolve `path` to its live `IniTreeItem` in the model's mirror tree.

        Parameters
        ----------
        path : NodePath
            Index path from root (``()`` resolves to the model root).

        Returns
        -------
        IniTreeItem
            Resolved mirror tree node.

        Raises
        ------
        IniValidationError
            If any segment of `path` is out of bounds.
        """
        return _resolve_tree_item(self._tree_root, path)

    def index_for_path(self, path: NodePath, column: int = 0) -> QModelIndex:
        """
        Build a `QModelIndex` for `path`, returning an invalid index for root `()`.

        Parameters
        ----------
        path : NodePath
            Index path from root.
        column : int, default=0
            Target column index.

        Returns
        -------
        QModelIndex
            Valid index for non-empty paths, or invalid `QModelIndex()` for root.
        """
        if not path:
            return QModelIndex()
        item = self.item_for_path(path)
        return self.createIndex(item.row, column, item)

    def path_from_index(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> NodePath | None:
        """
        Return the `NodePath` for a valid index, or ``None`` if invalid.

        Parameters
        ----------
        index : QModelIndex | QPersistentModelIndex
            Model index to inspect.

        Returns
        -------
        NodePath | None
            Index path tuple, or ``None`` for invalid root indices.
        """
        if not index.isValid():
            return None
        return self._item_from_index(index).node_path()

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> QModelIndex:
        """Create a child index for `(row, column)` under `parent`."""
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        parent_item = self._item_from_index(parent)
        if row < 0 or row >= len(parent_item.children):
            return QModelIndex()
        return self.createIndex(row, column, parent_item.children[row])

    def parent(  # type: ignore[override]
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QModelIndex:
        """Return the parent index of `index`, or invalid index for top-level nodes."""
        if not index.isValid():
            return QModelIndex()
        item = self._item_from_index(index)
        parent_item = item.parent
        if parent_item is None or parent_item is self._tree_root:
            return QModelIndex()
        return self.createIndex(parent_item.row, 0, parent_item)

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the number of direct children under `parent`."""
        if parent.isValid() and parent.column() > 0:
            return 0
        return len(self._item_from_index(parent).children)

    def columnCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return the fixed 2-column count (`Node`, `Detail`)."""
        return len(_HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        """Return horizontal header titles for `IniAstModel` columns."""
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
        """Return display labels, tooltips, or node metadata roles for `index`."""
        if not index.isValid():
            return None
        item = self._item_from_index(index)
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == IniAstColumn.NAME:
                return item.label
            if col == IniAstColumn.DETAIL:
                return item.detail
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            if item.source_line > 0:
                return f"{item.kind.value} (line {item.source_line}): {item.label}"
            return f"{item.kind.value}: {item.label}"
        if role == NODE_PATH_ROLE:
            return item.node_path()
        if role == NODE_KIND_ROLE:
            return item.kind
        return None

    def flags(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> Qt.ItemFlag:
        """Enable drag on all valid nodes and drop on root and block containers."""
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        item = self._item_from_index(index)
        base = (
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDragEnabled
        )
        if item.kind == IniNodeKind.BLOCK:
            return base | Qt.ItemFlag.ItemIsDropEnabled
        return base

    def supportedDropActions(self) -> Qt.DropAction:
        """Allow move-only drag-and-drop operations."""
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        """Declare custom MIME format carrying `(tab_id, NodePath)`."""
        return [INI_NODE_MIME_TYPE]

    def mimeData(
        self,
        indexes: Sequence[QModelIndex],
    ) -> QMimeData:
        """Encode the first dragged node's `(tab_id, NodePath)` as UTF-8 JSON."""
        mime = QMimeData()
        for idx in indexes:
            if idx.isValid() and idx.column() == 0:
                path = self._item_from_index(idx).node_path()
                if path:
                    payload = json.dumps(
                        {"tab_id": self._tab_id, "path": list(path)},
                    ).encode("utf-8")
                    mime.setData(INI_NODE_MIME_TYPE, QByteArray(payload))
                    break
        return mime

    def _resolve_drop_target(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        parent: QModelIndex | QPersistentModelIndex,
    ) -> tuple[NodePath, NodePath, int] | None:
        """Validate MIME origin and schema rules, returning drop target coordinates."""
        if action != Qt.DropAction.MoveAction:
            return None
        decoded = _decode_mime_payload(data)
        if decoded is None:
            return None
        payload_tab_id, source_path = decoded
        if payload_tab_id != self._tab_id:
            return None

        if parent.isValid():
            parent_item = self._item_from_index(parent)
            if parent_item.kind != IniNodeKind.BLOCK:
                return None
            target_parent_path = parent_item.node_path()
        else:
            parent_item = self._tree_root
            target_parent_path = ()

        target_row = row if row >= 0 else len(parent_item.children)
        err = self._validator.validate_move(
            self._session.delimiters,
            self._session.active_group,
            self._tree_root,
            source_path,
            target_parent_path,
            target_row,
            start_level=self._session.start_level,
        )
        if err is not None:
            return None
        return source_path, target_parent_path, target_row

    def canDropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Reject foreign-tab drops and schema-invalid nesting targets."""
        return self._resolve_drop_target(data, action, row, parent) is not None

    def dropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """
        Emit `move_requested` for undo-stack execution and always return ``False``.

        Returning ``False`` prevents `QTreeView` from performing an implicit
        post-drop `removeRows()` call outside `QUndoStack`.
        """
        resolved = self._resolve_drop_target(data, action, row, parent)
        if resolved is None:
            return False
        source_path, target_parent_path, target_row = resolved
        self.move_requested.emit(source_path, target_parent_path, target_row)
        return False

    def edit_block_header(
        self,
        path: NodePath,
        *,
        property: str,
        delimiter: str,
        has_equals: bool,
        args: Sequence[str],
        comment: str = "",
        header_comment: str = "",
        end_token: str = "End",
        end_comment: str = "",
    ) -> None:
        """
        Update a block node header on the session and emit `dataChanged`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target block node.
        property : str
            Optional property prefix for structured values.
        delimiter : str
            Block delimiter keyword.
        has_equals : bool
            Whether ``=`` appears in the block header.
        args : Sequence[str]
            Positional header arguments.
        comment : str, default=""
            Optional preceding comment.
        header_comment : str, default=""
            Optional inline header comment.
        end_token : str, default="End"
            Closing block token.
        end_comment : str, default=""
            Optional inline comment on the closing token.

        Raises
        ------
        IniValidationError
            If `path` does not locate a block node.
        IniSecurityForgeError
            If updated header text violates SAGE buffer bounds.
        """
        self._session.edit_block_header(
            path,
            property=property,
            delimiter=delimiter,
            has_equals=has_equals,
            args=args,
            comment=comment,
            header_comment=header_comment,
            end_token=end_token,
            end_comment=end_comment,
        )
        _sync_item_fields(
            self.item_for_path(path),
            _resolve_tree_item(self._session.tree_root, path),
        )
        self._emit_row_changed(path)

    def edit_statement(
        self,
        path: NodePath,
        *,
        key: str,
        value: str = "",
        has_equals: bool = True,
        comment: str = "",
    ) -> None:
        """
        Update a statement node on the session and emit `dataChanged`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target statement node.
        key : str
            Non-empty property name or flag token.
        value : str, default=""
            Right-hand value text.
        has_equals : bool, default=True
            Whether to format the statement with ``=``.
        comment : str, default=""
            Optional inline comment.

        Raises
        ------
        IniValidationError
            If `path` does not locate a statement node or `key` is empty.
        """
        self._session.edit_statement(
            path,
            key=key,
            value=value,
            has_equals=has_equals,
            comment=comment,
        )
        _sync_item_fields(
            self.item_for_path(path),
            _resolve_tree_item(self._session.tree_root, path),
        )
        self._emit_row_changed(path)

    def edit_leaf(self, path: NodePath, snapshot: IniNodeSnapshot) -> None:
        """
        Update a leaf or script node from `snapshot` and emit `dataChanged`.

        Parameters
        ----------
        path : NodePath
            Index path locating the target leaf or script node.
        snapshot : IniNodeSnapshot
            Replacement field values matching the target node kind.

        Raises
        ------
        IniValidationError
            If `path` does not match `snapshot.kind`.
        IniSecurityForgeError
            If updated fields violate SAGE buffer bounds.
        """
        self._session.edit_leaf(path, snapshot)
        _sync_item_fields(
            self.item_for_path(path),
            _resolve_tree_item(self._session.tree_root, path),
        )
        self._emit_row_changed(path)

    def insert_node(
        self,
        parent_path: NodePath,
        row: int,
        snapshot: IniNodeSnapshot,
    ) -> NodePath:
        """
        Insert a node from `snapshot`, updating Qt row state only on success.

        Parameters
        ----------
        parent_path : NodePath
            Destination container path (``()`` for document root).
        row : int
            Zero-based insertion index inside `parent_path`.
        snapshot : IniNodeSnapshot
            Immutable node (and subtree) specification to insert.

        Returns
        -------
        NodePath
            Index path of the newly inserted node.

        Raises
        ------
        IniValidationError
            If `parent_path` is not a container or `row` is out of bounds.
        IniSecurityForgeError
            If the inserted subtree violates SAGE bounds.
        """
        parent_item = self.item_for_path(parent_path)
        if parent_path != () and parent_item.kind != IniNodeKind.BLOCK:
            raise IniValidationError(
                f"Parent path {parent_path} is not a container block.",
            )
        if row < 0 or row > len(parent_item.children):
            raise IniValidationError(
                f"Insert row {row} is out of bounds for parent {parent_path}.",
            )
        inserted_path = self._session.insert_node(parent_path, row, snapshot)
        new_item = _clone_tree_item(
            _resolve_tree_item(self._session.tree_root, inserted_path),
            parent=parent_item,
        )
        parent_idx = self.index_for_path(parent_path)
        self.beginInsertRows(parent_idx, row, row)
        parent_item.children.insert(row, new_item)
        self.endInsertRows()
        return inserted_path

    def remove_node(self, path: NodePath) -> IniNodeSnapshot:
        """
        Remove the node at `path`, updating Qt row state only on success.

        Parameters
        ----------
        path : NodePath
            Non-empty index path of the node to remove.

        Returns
        -------
        IniNodeSnapshot
            Captured immutable snapshot for undo re-insertion.

        Raises
        ------
        IniValidationError
            If `path` is empty or out of bounds.
        """
        if not path:
            raise IniValidationError("Cannot remove the document root.")
        parent_path = path[:-1]
        row = path[-1]
        parent_item = self.item_for_path(parent_path)
        if row < 0 or row >= len(parent_item.children):
            raise IniValidationError(
                f"Remove path {path} is out of bounds.",
            )
        removed = self._session.remove_node(path)
        parent_idx = self.index_for_path(parent_path)
        self.beginRemoveRows(parent_idx, row, row)
        del parent_item.children[row]
        self.endRemoveRows()
        return removed

    def move_node(
        self,
        source_path: NodePath,
        target_parent_path: NodePath,
        target_row: int,
    ) -> NodePath:
        """
        Move a node strictly inside `beginMoveRows`/`endMoveRows` after session success.

        Parameters
        ----------
        source_path : NodePath
            Current path of the node to move.
        target_parent_path : NodePath
            Destination parent container path (``()`` for root).
        target_row : int
            Pre-removal insertion index in `target_parent_path` (for same-parent
            downward moves, `target_row == final_row + 1`).

        Returns
        -------
        NodePath
            Final post-move `NodePath` of the moved node.

        Raises
        ------
        IniValidationError
            If paths, bounds, or nesting hierarchy are invalid.
        """
        if not source_path:
            raise IniValidationError("Cannot move the document root.")
        source_item = self.item_for_path(source_path)
        target_parent_item = self.item_for_path(target_parent_path)
        if target_parent_path != () and target_parent_item.kind != IniNodeKind.BLOCK:
            raise IniValidationError(
                f"Target parent {target_parent_path} is not a container block.",
            )
        if target_row < 0 or target_row > len(target_parent_item.children):
            raise IniValidationError(
                f"Move target row {target_row} is out of bounds.",
            )
        if (
            len(target_parent_path) >= len(source_path)
            and target_parent_path[: len(source_path)] == source_path
        ):
            raise IniValidationError(
                "Cannot move a block into itself or one of its descendants.",
            )

        source_parent_path = source_path[:-1]
        source_row = source_path[-1]
        same_parent = source_parent_path == target_parent_path
        if same_parent and target_row in (source_row, source_row + 1):
            return source_path

        moved_path = self._session.move_node(
            source_path,
            target_parent_path,
            target_row,
        )
        final_row = (
            target_row - 1 if (same_parent and target_row > source_row) else target_row
        )
        src_parent_idx = self.index_for_path(source_parent_path)
        dst_parent_idx = self.index_for_path(target_parent_path)
        started = self.beginMoveRows(
            src_parent_idx,
            source_row,
            source_row,
            dst_parent_idx,
            target_row,
        )
        if started:
            src_parent_item = self.item_for_path(source_parent_path)
            del src_parent_item.children[source_row]
            source_item.parent = target_parent_item
            target_parent_item.children.insert(final_row, source_item)
            self.endMoveRows()
        else:
            self.beginResetModel()
            self._tree_root = _clone_tree_item(self._session.tree_root)
            self.endResetModel()
        return moved_path

    def reset_from_session(self, session: IniDocumentSession) -> None:
        """
        Replace or refresh the backing session inside a full model reset.

        Parameters
        ----------
        session : IniDocumentSession
            Updated INI/INC document session to bind to this model.
        """
        self.beginResetModel()
        self._session = session
        self._tree_root = _clone_tree_item(session.tree_root)
        self.endResetModel()

    def _emit_row_changed(self, path: NodePath) -> None:
        """Emit `dataChanged` across all columns of `path`."""
        left = self.index_for_path(path, IniAstColumn.NAME)
        right = self.index_for_path(path, IniAstColumn.DETAIL)
        if left.isValid() and right.isValid():
            self.dataChanged.emit(left, right)


class IniAstFilterProxyModel(QSortFilterProxyModel):
    """
    Recursive case-insensitive search proxy for `IniAstModel`.

    Disables drag-and-drop while a non-empty filter query is active so filtered
    row indices cannot produce ambiguous reorder positions.

    Parameters
    ----------
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._search_query = ""
        self.setRecursiveFilteringEnabled(True)
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    @property
    def search_query(self) -> str:
        """Active case-folded search query string."""
        return self._search_query

    def set_search_query(self, query: str) -> None:
        """Update the search query and re-evaluate visible AST branches."""
        cleaned = query.strip().lower()
        if cleaned == self._search_query:
            return
        self.beginFilterChange()
        self._search_query = cleaned
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Accept rows whose label, detail, delimiter, property, or args match."""
        if not self._search_query:
            return True
        source = self.sourceModel()
        if not isinstance(source, IniAstModel):
            return True
        idx = source.index(source_row, IniAstColumn.NAME, source_parent)
        if not idx.isValid():
            return False
        item = source._item_from_index(idx)
        haystack = " ".join(
            (
                item.label,
                item.detail,
                item.property,
                item.delimiter,
                *item.args,
            ),
        ).lower()
        return self._search_query in haystack

    def flags(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> Qt.ItemFlag:
        """Strip drag/drop flags while a search filter is active."""
        base = super().flags(index)
        if self._search_query:
            return base & ~(
                Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled
            )
        return base

    def canDropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Reject all drops while a search filter is active."""
        if self._search_query:
            return False
        return super().canDropMimeData(data, action, row, column, parent)

    def dropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Reject all drops while a search filter is active."""
        if self._search_query:
            return False
        return super().dropMimeData(data, action, row, column, parent)

    def node_path_from_proxy_index(
        self,
        proxy_index: QModelIndex | QPersistentModelIndex,
    ) -> NodePath | None:
        """Map a proxy index back to its source `NodePath`, or ``None``."""
        if not proxy_index.isValid():
            return None
        source = self.sourceModel()
        if not isinstance(source, IniAstModel):
            return None
        src_index = self.mapToSource(proxy_index)
        return source.path_from_index(src_index)

    def proxy_index_for_path(self, path: NodePath) -> QModelIndex:
        """Map a source `NodePath` to its current proxy index."""
        source = self.sourceModel()
        if not isinstance(source, IniAstModel):
            return QModelIndex()
        return self.mapFromSource(source.index_for_path(path))


__all__ = [
    "INI_NODE_MIME_TYPE",
    "NODE_KIND_ROLE",
    "NODE_PATH_ROLE",
    "IniAstColumn",
    "IniAstFilterProxyModel",
    "IniAstModel",
]
