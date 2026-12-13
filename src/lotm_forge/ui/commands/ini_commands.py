"""
@file src/lotm_forge/ui/commands/ini_commands.py
@brief QUndoCommand subclasses for Path/row-addressed INI/INC and STR editing.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtGui import QUndoCommand

from lotm_forge.core.ini_document import IniNodeSnapshot
from lotm_forge.core.ini_schema import NodePath
from lotm_forge.core.str_document import StrEntrySnapshot
from lotm_forge.ui.models.ini_ast_model import IniAstModel
from lotm_forge.ui.models.str_table_model import StrTableModel

type DocumentTableOrTreeModel = IniAstModel | StrTableModel


class EditBlockHeaderCommand(QUndoCommand):
    """
    Undoable command editing a `ConstructLevel` block header at `path`.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    path : NodePath
        Path to the block node being modified.
    before : IniNodeSnapshot
        Immutable pre-edit block header snapshot.
    after : IniNodeSnapshot
        Immutable post-edit block header snapshot.
    text : str, default="Edit Block Header"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        path: NodePath,
        before: IniNodeSnapshot,
        after: IniNodeSnapshot,
        text: str = "Edit Block Header",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._path = path
        self._before = before
        self._after = after

    def _apply(self, snapshot: IniNodeSnapshot) -> None:
        """Apply block header attributes from `snapshot`."""
        self._model.edit_block_header(
            self._path,
            property=snapshot.property,
            delimiter=snapshot.delimiter,
            has_equals=snapshot.has_equals,
            args=snapshot.args,
            comment=snapshot.comment,
            header_comment=snapshot.header_comment,
            end_token=snapshot.end_token,
            end_comment=snapshot.end_comment,
        )

    def redo(self) -> None:
        """Apply the updated block header fields."""
        self._apply(self._after)

    def undo(self) -> None:
        """Restore the prior block header fields."""
        self._apply(self._before)


class EditStatementCommand(QUndoCommand):
    """
    Undoable command editing a `StatementNode` at `path`.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    path : NodePath
        Path to the statement node being modified.
    before : IniNodeSnapshot
        Immutable pre-edit statement snapshot.
    after : IniNodeSnapshot
        Immutable post-edit statement snapshot.
    text : str, default="Edit Property"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        path: NodePath,
        before: IniNodeSnapshot,
        after: IniNodeSnapshot,
        text: str = "Edit Property",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._path = path
        self._before = before
        self._after = after

    def _apply(self, snapshot: IniNodeSnapshot) -> None:
        """Apply statement fields from `snapshot`."""
        self._model.edit_statement(
            self._path,
            key=snapshot.key,
            value=snapshot.value,
            has_equals=snapshot.has_equals,
            comment=snapshot.comment,
        )

    def redo(self) -> None:
        """Apply the updated statement."""
        self._apply(self._after)

    def undo(self) -> None:
        """Restore the prior statement."""
        self._apply(self._before)


class EditLeafNodeCommand(QUndoCommand):
    """
    Undoable command editing an include, define, comment, or script node at `path`.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    path : NodePath
        Path to the leaf or script node being modified.
    before : IniNodeSnapshot
        Immutable pre-edit snapshot.
    after : IniNodeSnapshot
        Immutable post-edit snapshot.
    text : str, default="Edit Node"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        path: NodePath,
        before: IniNodeSnapshot,
        after: IniNodeSnapshot,
        text: str = "Edit Node",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._path = path
        self._before = before
        self._after = after

    def redo(self) -> None:
        """Apply the updated leaf snapshot."""
        self._model.edit_leaf(self._path, self._after)

    def undo(self) -> None:
        """Restore the prior leaf snapshot."""
        self._model.edit_leaf(self._path, self._before)


class InsertNodeCommand(QUndoCommand):
    """
    Undoable command inserting an INI AST node subtree at `(parent_path, row)`.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    parent_path : NodePath
        Destination parent container path (``()`` for root).
    row : int
        Zero-based insertion row index inside `parent_path`.
    snapshot : IniNodeSnapshot
        Immutable node/subtree specification to insert.
    text : str, default="Insert Node"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        parent_path: NodePath,
        row: int,
        snapshot: IniNodeSnapshot,
        text: str = "Insert Node",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._parent_path = parent_path
        self._row = row
        self._snapshot = snapshot
        self._inserted_path: NodePath = (*parent_path, row)

    @property
    def inserted_path(self) -> NodePath:
        """Path of the node inserted by `redo()`."""
        return self._inserted_path

    def redo(self) -> None:
        """Materialize and insert the snapshot node."""
        self._inserted_path = self._model.insert_node(
            self._parent_path,
            self._row,
            self._snapshot,
        )

    def undo(self) -> None:
        """Remove the previously inserted node."""
        self._model.remove_node(self._inserted_path)


class RemoveNodeCommand(QUndoCommand):
    """
    Undoable command removing an INI AST node subtree at `path`.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    path : NodePath
        Non-empty index path of the node to remove.
    text : str, default="Delete Node"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        path: NodePath,
        text: str = "Delete Node",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._path = path
        self._parent_path: NodePath = path[:-1]
        self._row = path[-1]
        self._captured: IniNodeSnapshot | None = None

    def redo(self) -> None:
        """Remove the node at `path` and retain its immutable snapshot for undo."""
        self._captured = self._model.remove_node(self._path)

    def undo(self) -> None:
        """Re-insert the captured node subtree at its original location."""
        if self._captured is not None:
            self._model.insert_node(self._parent_path, self._row, self._captured)


class MoveNodeCommand(QUndoCommand):
    """
    Undoable command moving an INI AST node by `NodePath` and pre-removal row.

    Resolves both `moved_path` and `undo_parent_path` strictly as immutable
    `NodePath` tuples so post-save `StableVector` reloads never invalidate undo.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    source_path : NodePath
        Current path of the node to move.
    target_parent_path : NodePath
        Destination parent container path (``()`` for root).
    target_row : int
        Pre-removal insertion index in `target_parent_path`.
    text : str, default="Move Node"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        source_path: NodePath,
        target_parent_path: NodePath,
        target_row: int,
        text: str = "Move Node",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._source_path = source_path
        self._target_parent_path = target_parent_path
        self._target_row = target_row
        self._orig_parent_path: NodePath = source_path[:-1]
        self._orig_row = source_path[-1]
        self._moved_path: NodePath = source_path
        self._undo_parent_path: NodePath = self._orig_parent_path

    @property
    def moved_path(self) -> NodePath:
        """Post-move `NodePath` computed when `redo()` executes."""
        return self._moved_path

    def redo(self) -> None:
        """Execute the move and record exact immutable paths for inverse undo."""
        orig_parent_item = self._model.item_for_path(self._orig_parent_path)
        self._moved_path = self._model.move_node(
            self._source_path,
            self._target_parent_path,
            self._target_row,
        )
        self._undo_parent_path = orig_parent_item.node_path()

    def undo(self) -> None:
        """Invert the move using pre-removal Qt row semantics."""
        moved_parent_path = self._moved_path[:-1]
        moved_row = self._moved_path[-1]
        if moved_parent_path == self._undo_parent_path:
            undo_target_row = (
                self._orig_row + 1 if self._orig_row > moved_row else self._orig_row
            )
        else:
            undo_target_row = self._orig_row
        self._model.move_node(
            self._moved_path,
            self._undo_parent_path,
            undo_target_row,
        )


class _SnapshotReloadCommand(QUndoCommand):
    """Shared base for synchronous byte-snapshot undo commands (Format/Repair)."""

    def __init__(
        self,
        model: DocumentTableOrTreeModel,
        before_bytes: bytes,
        after_bytes: bytes,
        text: str,
    ) -> None:
        super().__init__(text)
        self._model = model
        self._before_bytes = bytes(before_bytes)
        self._after_bytes = bytes(after_bytes)

    def _reload(self, payload: bytes) -> None:
        """Re-parse `payload` on the active session and reset the Qt model."""
        if isinstance(self._model, IniAstModel):
            ini_session = self._model.session
            ini_session.reload_from_bytes(payload, update_original=False)
            self._model.reset_from_session(ini_session)
            return
        str_session = self._model.session
        str_session.reload_from_bytes(payload, update_original=False)
        self._model.reset_from_session(str_session)

    def redo(self) -> None:
        """Apply the post-operation byte snapshot."""
        self._reload(self._after_bytes)

    def undo(self) -> None:
        """Restore the pre-operation byte snapshot."""
        self._reload(self._before_bytes)


class RepairDocumentCommand(_SnapshotReloadCommand):
    """
    Synchronous snapshot undo command for `ConstructFile.repair(...)`.

    Parameters
    ----------
    model : IniAstModel
        Target INI AST Qt model.
    before_bytes : bytes
        Serialized document bytes captured before running `repair()`.
    after_bytes : bytes
        Serialized document bytes captured after running `repair()`.
    text : str, default="Repair Document"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: IniAstModel,
        before_bytes: bytes,
        after_bytes: bytes,
        text: str = "Repair Document",
    ) -> None:
        super().__init__(model, before_bytes, after_bytes, text)


class FormatDocumentCommand(_SnapshotReloadCommand):
    """
    Synchronous snapshot undo command for off-thread `FormatIniJob`/`FormatStrJob`.

    Parameters
    ----------
    model : IniAstModel | StrTableModel
        Target INI or STR Qt model.
    before_bytes : bytes
        Serialized document bytes captured before formatting.
    after_bytes : bytes
        Formatted bytes computed off-thread by `FormatIniJob` or `FormatStrJob`.
    text : str, default="Format Document"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: DocumentTableOrTreeModel,
        before_bytes: bytes,
        after_bytes: bytes,
        text: str = "Format Document",
    ) -> None:
        super().__init__(model, before_bytes, after_bytes, text)


class EditStrEntryCommand(QUndoCommand):
    """
    Undoable command editing a `.str` localization entry at `row`.

    Parameters
    ----------
    model : StrTableModel
        Target STR table model.
    row : int
        Zero-based source row index of the edited entry.
    before : StrEntrySnapshot
        Immutable pre-edit entry snapshot.
    after : StrEntrySnapshot
        Immutable post-edit entry snapshot.
    text : str, default="Edit String Entry"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: StrTableModel,
        row: int,
        before: StrEntrySnapshot,
        after: StrEntrySnapshot,
        text: str = "Edit String Entry",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._row = row
        self._before = before
        self._after = after

    def redo(self) -> None:
        """Apply the updated STR entry snapshot."""
        self._model.edit_entry(self._row, self._after)

    def undo(self) -> None:
        """Restore the prior STR entry snapshot."""
        self._model.edit_entry(self._row, self._before)


class InsertStrEntryCommand(QUndoCommand):
    """
    Undoable command inserting a `.str` localization entry at `row`.

    Parameters
    ----------
    model : StrTableModel
        Target STR table model.
    row : int
        Zero-based insertion row index.
    snapshot : StrEntrySnapshot
        Immutable entry data to insert.
    text : str, default="Insert String Entry"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: StrTableModel,
        row: int,
        snapshot: StrEntrySnapshot,
        text: str = "Insert String Entry",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._row = row
        self._snapshot = snapshot
        self._inserted_row = row

    @property
    def inserted_row(self) -> int:
        """Row index where the entry was inserted."""
        return self._inserted_row

    def redo(self) -> None:
        """Insert the localization entry at `row`."""
        self._inserted_row = self._model.insert_entry(self._row, self._snapshot)

    def undo(self) -> None:
        """Remove the inserted localization entry."""
        self._model.remove_entry(self._inserted_row)


class RemoveStrEntryCommand(QUndoCommand):
    """
    Undoable command removing a `.str` localization entry at `row`.

    Parameters
    ----------
    model : StrTableModel
        Target STR table model.
    row : int
        Zero-based row index of the entry to remove.
    text : str, default="Delete String Entry"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: StrTableModel,
        row: int,
        text: str = "Delete String Entry",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._row = row
        self._captured: StrEntrySnapshot | None = None

    def redo(self) -> None:
        """Remove the localization entry and retain its snapshot for undo."""
        self._captured = self._model.remove_entry(self._row)

    def undo(self) -> None:
        """Re-insert the removed localization entry at `row`."""
        if self._captured is not None:
            self._model.insert_entry(self._row, self._captured)


class MoveStrEntryCommand(QUndoCommand):
    """
    Undoable command reordering a `.str` entry from `source_row` to `target_row`.

    Parameters
    ----------
    model : StrTableModel
        Target STR table model.
    source_row : int
        Original zero-based row index.
    target_row : int
        Destination zero-based final row index.
    text : str, default="Move String Entry"
        Command label displayed in Edit -> Undo / Redo actions.
    """

    def __init__(
        self,
        model: StrTableModel,
        source_row: int,
        target_row: int,
        text: str = "Move String Entry",
    ) -> None:
        super().__init__(text)
        self._model = model
        self._source_row = source_row
        self._target_row = target_row

    def redo(self) -> None:
        """Move the entry from `source_row` to `target_row`."""
        self._model.move_entry(self._source_row, self._target_row)

    def undo(self) -> None:
        """Move the entry back from `target_row` to `source_row`."""
        self._model.move_entry(self._target_row, self._source_row)


__all__ = [
    "DocumentTableOrTreeModel",
    "EditBlockHeaderCommand",
    "EditLeafNodeCommand",
    "EditStatementCommand",
    "EditStrEntryCommand",
    "FormatDocumentCommand",
    "InsertNodeCommand",
    "InsertStrEntryCommand",
    "MoveNodeCommand",
    "MoveStrEntryCommand",
    "RemoveNodeCommand",
    "RemoveStrEntryCommand",
    "RepairDocumentCommand",
]
