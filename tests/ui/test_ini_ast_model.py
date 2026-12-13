"""
@file tests/ui/test_ini_ast_model.py
@brief ModelTester, drag-drop MIME isolation, schema validation, and proxy tests
       for IniAstModel and IniAstFilterProxyModel.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import json

import pytest
from PySide6.QtCore import (
    QAbstractItemModel,
    QByteArray,
    QMimeData,
    QModelIndex,
    Qt,
)
from pytestqt.modeltest import ModelTester

from lotm_forge.core.errors import IniValidationError
from lotm_forge.core.ini_document import (
    IniDocumentSession,
    IniNodeKind,
    IniNodeSnapshot,
)
from lotm_forge.ui.models.ini_ast_model import (
    INI_NODE_MIME_TYPE,
    NODE_KIND_ROLE,
    NODE_PATH_ROLE,
    IniAstColumn,
    IniAstFilterProxyModel,
    IniAstModel,
)


def _sample_ini_session() -> IniDocumentSession:
    raw = (
        b"Object FirstUnit\n"
        b"    DisplayName = OBJECT:First\n"
        b"    Body = ActiveBody ModuleTag_01\n"
        b"        MaxHealth = 200\n"
        b"    End\n"
        b"    Draw = W3DModelDraw ModuleTag_02\n"
        b"        DefaultModelConditionState\n"
        b"            Model = UnitA\n"
        b"        End\n"
        b"    End\n"
        b"End\n"
        b"Object SecondUnit\n"
        b"    DisplayName = OBJECT:Second\n"
        b"End\n"
    )
    return IniDocumentSession.from_bytes("units.ini", raw)


def _check_model(qtmodeltester: ModelTester, model: QAbstractItemModel) -> None:
    """Run Qt ModelTester on `model`."""
    qtmodeltester.check(model)  # type: ignore[no-untyped-call]


def test_ini_ast_model_passes_qtmodeltester_across_all_mutations(
    qtmodeltester: ModelTester,
) -> None:
    session = _sample_ini_session()
    model = IniAstModel(session, tab_id="tab-alpha")
    _check_model(qtmodeltester, model)

    assert model.session is session
    assert model.tab_id == "tab-alpha"
    assert model.rowCount() == 2
    assert model.columnCount() == 2
    assert model.headerData(0, Qt.Orientation.Horizontal) == "Node"
    assert model.headerData(1, Qt.Orientation.Horizontal) == "Detail"
    assert model.headerData(0, Qt.Orientation.Vertical) is None

    first_idx = model.index_for_path((0,))
    assert first_idx.data() == "Object FirstUnit"
    assert first_idx.data(NODE_PATH_ROLE) == (0,)
    assert first_idx.data(NODE_KIND_ROLE) == IniNodeKind.BLOCK
    assert model.path_from_index(first_idx) == (0,)
    assert model.path_from_index(QModelIndex()) is None
    assert "block" in str(first_idx.data(Qt.ItemDataRole.ToolTipRole))

    # Edits emit dataChanged without breaking model tester.
    model.edit_block_header(
        (0,),
        property="",
        delimiter="Object",
        has_equals=False,
        args=("RenamedFirst",),
    )
    assert model.index_for_path((0,)).data() == "Object RenamedFirst"

    model.edit_statement((0, 0), key="DisplayName", value="OBJECT:Renamed")
    assert model.index_for_path((0, 0), IniAstColumn.DETAIL).data() == "OBJECT:Renamed"

    # Insert & remove leaf + block strictly inside begin*/end*.
    inserted_comment = model.insert_node(
        (0,),
        1,
        IniNodeSnapshot(IniNodeKind.COMMENT, text="; note"),
    )
    assert inserted_comment == (0, 1)
    model.edit_leaf((0, 1), IniNodeSnapshot(IniNodeKind.COMMENT, text="; updated"))
    removed = model.remove_node((0, 1))
    assert removed.text == "; updated"

    # Same-parent downward & upward moves (testing beginMoveRows pre-removal index).
    moved_down = model.move_node((0, 0), (0,), 3)
    assert moved_down == (0, 2)
    moved_up = model.move_node((0, 2), (0,), 0)
    assert moved_up == (0, 0)
    # Same-parent no-op returns unchanged path without asserting.
    assert model.move_node((0, 0), (0,), 0) == (0, 0)
    assert model.move_node((0, 0), (0,), 1) == (0, 0)

    # Cross-parent move (Body from FirstUnit into SecondUnit) + move back.
    cross = model.move_node((0, 1), (1,), 1)
    assert cross == (1, 1)
    back = model.move_node((1, 1), (0,), 1)
    assert back == (0, 1)

    # Reset after reload_from_bytes.
    session.reload_from_bytes(b"Object Reloaded\nEnd\n", update_original=True)
    model.reset_from_session(session)
    assert model.rowCount() == 1
    assert model.index_for_path((0,)).data() == "Object Reloaded"

    # Validation rejections before model mutation.
    with pytest.raises(IniValidationError):
        model.item_for_path((99,))
    with pytest.raises(IniValidationError):
        model.insert_node((), 99, IniNodeSnapshot(IniNodeKind.COMMENT, text=";"))
    with pytest.raises(IniValidationError):
        model.remove_node(())
    with pytest.raises(IniValidationError):
        model.move_node((), (), 0)
    with pytest.raises(IniValidationError):
        model.move_node((0,), (0,), 0)


def test_ini_ast_model_mime_isolation_schema_drop_and_proxy(
    qtmodeltester: ModelTester,
) -> None:
    session_a = _sample_ini_session()
    session_b = _sample_ini_session()
    model_a = IniAstModel(session_a, tab_id="tab-A")
    model_b = IniAstModel(session_b, tab_id="tab-B")

    proxy = IniAstFilterProxyModel()
    proxy.setSourceModel(model_a)
    _check_model(qtmodeltester, proxy)

    # Valid intra-tab MIME for moving Body (0, 1) into SecondUnit (1,).
    body_idx = model_a.index_for_path((0, 1))
    second_idx = model_a.index_for_path((1,))
    mime = model_a.mimeData([body_idx])
    assert mime.hasFormat(INI_NODE_MIME_TYPE)

    assert (
        model_a.canDropMimeData(
            mime,
            Qt.DropAction.MoveAction,
            1,
            0,
            second_idx,
        )
        is True
    )
    # CopyAction rejected (MoveAction only).
    assert (
        model_a.canDropMimeData(
            mime,
            Qt.DropAction.CopyAction,
            1,
            0,
            second_idx,
        )
        is False
    )
    # Cross-tab drop rejected via tab_id mismatch.
    assert (
        model_b.canDropMimeData(
            mime,
            Qt.DropAction.MoveAction,
            1,
            0,
            model_b.index_for_path((1,)),
        )
        is False
    )
    # Schema-invalid drop (Body to root) rejected.
    assert (
        model_a.canDropMimeData(
            mime,
            Qt.DropAction.MoveAction,
            0,
            0,
            QModelIndex(),
        )
        is False
    )
    # Malformed MIME rejected.
    bad_mime = QMimeData()
    bad_mime.setData(INI_NODE_MIME_TYPE, QByteArray(b"{bad-json"))
    assert (
        model_a.canDropMimeData(
            bad_mime,
            Qt.DropAction.MoveAction,
            0,
            0,
            second_idx,
        )
        is False
    )
    bad_shape = QMimeData()
    bad_shape.setData(
        INI_NODE_MIME_TYPE,
        QByteArray(json.dumps({"tab_id": "tab-A", "path": [True]}).encode("utf-8")),
    )
    assert (
        model_a.canDropMimeData(
            bad_shape,
            Qt.DropAction.MoveAction,
            0,
            0,
            second_idx,
        )
        is False
    )

    # dropMimeData emits move_requested and returns False so Qt never calls removeRows.
    drop_events: list[tuple[object, object, int]] = []
    model_a.move_requested.connect(
        lambda src, dst_p, dst_r: drop_events.append((src, dst_p, dst_r))
    )
    dropped = model_a.dropMimeData(
        mime,
        Qt.DropAction.MoveAction,
        -1,
        0,
        second_idx,
    )
    assert dropped is False
    assert drop_events == [((0, 1), (1,), 1)]

    # Proxy search filters recursively and disables drag/drop while non-empty.
    proxy.set_search_query("MaxHealth")
    assert proxy.search_query == "maxhealth"
    assert proxy.rowCount() == 1
    root_proxy_idx = proxy.index(0, 0)
    assert proxy.node_path_from_proxy_index(root_proxy_idx) == (0,)
    assert proxy.proxy_index_for_path((0, 1, 0)).isValid()
    assert not (proxy.flags(root_proxy_idx) & Qt.ItemFlag.ItemIsDragEnabled)
    assert (
        proxy.canDropMimeData(
            mime,
            Qt.DropAction.MoveAction,
            0,
            0,
            root_proxy_idx,
        )
        is False
    )
    assert (
        proxy.dropMimeData(
            mime,
            Qt.DropAction.MoveAction,
            0,
            0,
            root_proxy_idx,
        )
        is False
    )

    # Clearing search restores all rows and drag/drop flags.
    proxy.set_search_query("")
    assert proxy.rowCount() == 2
    assert bool(proxy.flags(proxy.index(0, 0)) & Qt.ItemFlag.ItemIsDragEnabled)

    # Failed session mutation leaves model and proxy consistent under qtmodeltester.
    prior_count = model_a.rowCount()
    with pytest.raises(IniValidationError):
        model_a.insert_node(
            (0, 0),
            0,
            IniNodeSnapshot(IniNodeKind.COMMENT, text="; invalid parent"),
        )
    assert model_a.rowCount() == prior_count
    assert proxy.rowCount() == prior_count
