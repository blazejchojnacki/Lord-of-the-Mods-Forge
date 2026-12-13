"""
@file tests/ui/test_ini_commands.py
@brief QUndoStack tests for all INI/INC and STR undo commands, including
       post-save StableVector reloads and downward/cross-parent move inversions.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractItemModel
from PySide6.QtGui import QUndoStack
from pytestqt.modeltest import ModelTester

from lotm_forge.core.format_options import (
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from lotm_forge.core.ini_document import (
    IniDocumentSession,
    IniNodeKind,
    IniNodeSnapshot,
)
from lotm_forge.core.str_document import StrDocumentSession, StrEntrySnapshot
from lotm_forge.ui.commands.ini_commands import (
    EditBlockHeaderCommand,
    EditLeafNodeCommand,
    EditStatementCommand,
    EditStrEntryCommand,
    FormatDocumentCommand,
    InsertNodeCommand,
    InsertStrEntryCommand,
    MoveNodeCommand,
    MoveStrEntryCommand,
    RemoveNodeCommand,
    RemoveStrEntryCommand,
    RepairDocumentCommand,
)
from lotm_forge.ui.models.ini_ast_model import IniAstModel
from lotm_forge.ui.models.str_table_model import StrTableModel


def _check_model(qtmodeltester: ModelTester, model: QAbstractItemModel) -> None:
    """Attach Qt ModelTester to verify all subsequent signals on `model`."""
    qtmodeltester.check(model)  # type: ignore[no-untyped-call]


def test_ini_commands_edit_insert_remove_and_post_save_reload_undo_redo(
    qtmodeltester: ModelTester,
) -> None:
    raw = (
        b"; initial comment\n"
        b"\n"
        b"Object HeroA\n"
        b"    DisplayName = OBJECT:HeroA\n"
        b"    Body = ActiveBody ModuleTag_01\n"
        b"        MaxHealth = 200\n"
        b"    End\n"
        b"End\n"
    )
    session = IniDocumentSession.from_bytes("hero.ini", raw)
    model = IniAstModel(session)
    _check_model(qtmodeltester, model)
    stack = QUndoStack()

    # Edit block header.
    before_blk = session.snapshot_at((1,))
    after_blk = IniNodeSnapshot(
        IniNodeKind.BLOCK,
        property=before_blk.property,
        delimiter="Object",
        has_equals=False,
        args=("KingAragorn",),
        end_token="End",
    )
    stack.push(EditBlockHeaderCommand(model, (1,), before_blk, after_blk))
    assert session.snapshot_at((1,)).args == ("KingAragorn",)

    # Edit statement.
    before_stmt = session.snapshot_at((1, 0))
    after_stmt = IniNodeSnapshot(
        IniNodeKind.STATEMENT,
        key="DisplayName",
        value="OBJECT:Aragorn",
        has_equals=True,
    )
    stack.push(EditStatementCommand(model, (1, 0), before_stmt, after_stmt))
    assert session.snapshot_at((1, 0)).value == "OBJECT:Aragorn"

    # Edit leaf comment.
    before_cmt = session.snapshot_at((0,))
    after_cmt = IniNodeSnapshot(IniNodeKind.COMMENT, text="; edited comment")
    stack.push(EditLeafNodeCommand(model, (0,), before_cmt, after_cmt))
    assert session.snapshot_at((0,)).text == "; edited comment"

    # Insert & remove node.
    ins_cmd = InsertNodeCommand(
        model,
        (1,),
        1,
        IniNodeSnapshot(IniNodeKind.STATEMENT, key="BuildCost", value="500"),
    )
    stack.push(ins_cmd)
    assert ins_cmd.inserted_path == (1, 1)
    assert session.snapshot_at((1, 1)).key == "BuildCost"

    stack.push(RemoveNodeCommand(model, (1, 1)))
    assert session.snapshot_at((1, 1)).delimiter == "Body"

    # Simulate Save -> StableVector reload replacing the underlying ConstructFile.
    saved_bytes, _warn = session.serialize_bytes()
    session.reload_from_bytes(saved_bytes, update_original=True)
    model.reset_from_session(session)

    # Full undo across every command AFTER StableVector reload must succeed cleanly!
    while stack.canUndo():
        stack.undo()
    assert session.snapshot_at((0,)).text == "; initial comment"
    assert session.snapshot_at((1,)).args == ("HeroA",)
    assert session.snapshot_at((1, 0)).value == "OBJECT:HeroA"

    # Full redo back to saved state must also succeed cleanly.
    while stack.canRedo():
        stack.redo()
    assert session.snapshot_at((0,)).text == "; edited comment"
    assert session.snapshot_at((1,)).args == ("KingAragorn",)
    assert session.snapshot_at((1, 0)).value == "OBJECT:Aragorn"


def test_move_node_command_same_parent_and_cross_parent_ancestor_shift(
    qtmodeltester: ModelTester,
) -> None:
    raw = (
        b"Object Obj0\n"
        b"    KeyA = 1\n"
        b"    KeyB = 2\n"
        b"    KeyC = 3\n"
        b"    KeyD = 4\n"
        b"End\n"
        b"Object Obj1\n"
        b"    TopStat = 77\n"
        b"    Body = ActiveBody ModuleTag_01\n"
        b"        MaxHealth = 100\n"
        b"    End\n"
        b"End\n"
    )
    session = IniDocumentSession.from_bytes("move.ini", raw)
    model = IniAstModel(session)
    _check_model(qtmodeltester, model)
    stack = QUndoStack()

    # Same-parent downward move: KeyA (0) -> pre-removal row 3 (final row 2).
    down_cmd = MoveNodeCommand(model, (0, 0), (0,), 3)
    stack.push(down_cmd)
    assert down_cmd.moved_path == (0, 2)
    assert [c.label for c in session.tree_root.children[0].children] == [
        "KeyB = 2",
        "KeyC = 3",
        "KeyA = 1",
        "KeyD = 4",
    ]
    stack.undo()
    assert [c.label for c in session.tree_root.children[0].children] == [
        "KeyA = 1",
        "KeyB = 2",
        "KeyC = 3",
        "KeyD = 4",
    ]

    # Same-parent upward move: KeyD (3) -> row 1.
    up_cmd = MoveNodeCommand(model, (0, 3), (0,), 1)
    stack.push(up_cmd)
    assert up_cmd.moved_path == (0, 1)
    assert [c.label for c in session.tree_root.children[0].children] == [
        "KeyA = 1",
        "KeyD = 4",
        "KeyB = 2",
        "KeyC = 3",
    ]
    stack.undo()
    assert [c.label for c in session.tree_root.children[0].children] == [
        "KeyA = 1",
        "KeyB = 2",
        "KeyC = 3",
        "KeyD = 4",
    ]

    # Cross-parent move shifting Obj1 (1 -> 2), then reload_from_bytes before
    # undo to prove immutable NodePath undo works cleanly.
    cross_cmd = MoveNodeCommand(model, (1, 0), (), 0)
    stack.push(cross_cmd)
    assert cross_cmd.moved_path == (0,)
    assert len(session.tree_root.children) == 3
    reloaded_bytes, _ = session.serialize_bytes()
    session.reload_from_bytes(reloaded_bytes)
    model.reset_from_session(session)

    stack.undo()
    assert len(session.tree_root.children) == 2
    assert session.snapshot_at((1, 0)).key == "TopStat"


def test_repair_and_format_snapshot_commands(
    qtmodeltester: ModelTester,
) -> None:
    broken = b"Object Unclosed\nMaxHealth=100\n"
    session = IniDocumentSession.from_bytes("repair.ini", broken)
    model = IniAstModel(session)
    _check_model(qtmodeltester, model)
    stack = QUndoStack()

    before_bytes, _ = session.serialize_bytes()
    session.repair(unsafe=False)
    after_repair, _ = session.serialize_bytes()
    session.reload_from_bytes(before_bytes)
    model.reset_from_session(session)

    stack.push(RepairDocumentCommand(model, before_bytes, after_repair))
    assert "End" in session.render()
    stack.undo()
    assert "End" not in session.render()
    stack.redo()
    assert "End" in session.render()

    formatted_bytes, _ = session.serialize_bytes(IniFormatOptionsSpec.canonical())
    stack.push(FormatDocumentCommand(model, after_repair, formatted_bytes))
    assert "MaxHealth = 100" in session.render()
    stack.undo()
    assert "MaxHealth=100" in session.render()


def test_str_commands_and_post_save_reload_undo_redo(
    qtmodeltester: ModelTester,
) -> None:
    raw = b'OBJECT:A\n"Alpha"\nEND\nOBJECT:B\n"Beta"\nEND\nOBJECT:C\n"Gamma"\nEND\n'
    session = StrDocumentSession.from_bytes("lotr.str", raw)
    model = StrTableModel(session)
    _check_model(qtmodeltester, model)
    stack = QUndoStack()

    before = model.entry_at(0)
    after = StrEntrySnapshot(category="OBJECT", identifier="A", text="Alpha Edited")
    stack.push(EditStrEntryCommand(model, 0, before, after))
    assert model.entry_at(0).text == "Alpha Edited"

    ins_cmd = InsertStrEntryCommand(
        model,
        1,
        StrEntrySnapshot(category="MISC", identifier="Added", text="Added Text"),
    )
    stack.push(ins_cmd)
    assert ins_cmd.inserted_row == 1
    assert model.rowCount() == 4

    stack.push(MoveStrEntryCommand(model, 0, 3))
    assert model.entry_at(3).identifier == "A"

    stack.push(RemoveStrEntryCommand(model, 1))
    assert model.rowCount() == 3

    # FormatDocumentCommand works on StrTableModel too.
    pre_fmt, _ = session.serialize_bytes()
    post_fmt, _ = session.serialize_bytes(StrFormatOptionsSpec.canonical())
    stack.push(FormatDocumentCommand(model, pre_fmt, post_fmt))

    # Reload to simulate post-save fresh StrDocument, then undo/redo entire stack.
    session.reload_from_bytes(post_fmt, update_original=True)
    model.reset_from_session(session)

    while stack.canUndo():
        stack.undo()
    assert [e.identifier for e in session.entries] == ["A", "B", "C"]
    assert session.entries[0].text == "Alpha"

    while stack.canRedo():
        stack.redo()
    assert model.rowCount() == 3
