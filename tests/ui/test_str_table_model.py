"""
@file tests/ui/test_str_table_model.py
@brief ModelTester, duplicate highlighting, and proxy filter tests for StrTableModel.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt
from PySide6.QtGui import QBrush
from pytestqt.modeltest import ModelTester

from lotm_forge.core.errors import StrValidationError
from lotm_forge.core.str_document import StrDocumentSession, StrEntrySnapshot
from lotm_forge.ui.models.str_table_model import (
    STR_DUPLICATE_ROLE,
    STR_SNAPSHOT_ROLE,
    StrColumn,
    StrFilterProxyModel,
    StrTableModel,
)


def _sample_str_session() -> StrDocumentSession:
    raw = (
        b'OBJECT:GondorSoldier\n"Gondor Soldier"\nEND\n'
        b'object:gondorsoldier\n"Duplicate Soldier"\nEND\n'
        b'CONTROLBAR:Recruit\n"Recruit troops\\nCost: 200"\nEND\n'
        b'MISC:Long\n"' + b"A" * 160 + b'"\nEND\n'
    )
    return StrDocumentSession.from_bytes("lotr.str", raw)


def _check_model(qtmodeltester: ModelTester, model: QAbstractItemModel) -> None:
    """Run Qt ModelTester on `model`."""
    qtmodeltester.check(model)  # type: ignore[no-untyped-call]


def test_str_table_model_passes_qtmodeltester_and_mutations(
    qtmodeltester: ModelTester,
) -> None:
    session = _sample_str_session()
    model = StrTableModel(session, theme="dark")
    _check_model(qtmodeltester, model)

    assert model.session is session
    assert model.rowCount() == 4
    assert model.columnCount() == 4
    assert model.duplicate_key_count == 1
    assert model.categories == ("CONTROLBAR", "MISC", "OBJECT", "object")
    assert model.headerData(0, Qt.Orientation.Horizontal) == "Category"
    assert model.headerData(0, Qt.Orientation.Vertical) is None

    # Duplicate rows carry warning ForegroundRole brush and tooltip.
    dup_idx = model.index(0, StrColumn.IDENTIFIER)
    assert dup_idx.data() == "GondorSoldier"
    assert dup_idx.data(STR_DUPLICATE_ROLE) is True
    assert isinstance(dup_idx.data(Qt.ItemDataRole.ForegroundRole), QBrush)
    assert "Duplicate key" in str(dup_idx.data(Qt.ItemDataRole.ToolTipRole))

    non_dup = model.index(2, StrColumn.TEXT_PREVIEW)
    assert non_dup.data(STR_DUPLICATE_ROLE) is False
    assert non_dup.data(Qt.ItemDataRole.ForegroundRole) is None
    assert isinstance(non_dup.data(STR_SNAPSHOT_ROLE), StrEntrySnapshot)
    assert str(model.index(3, StrColumn.TEXT_PREVIEW).data()).endswith("\u2026")

    # Theme switching updates warning contrast cleanly.
    model.set_theme("light")
    model.set_theme("light")
    assert isinstance(
        model.index(0, 0).data(Qt.ItemDataRole.ForegroundRole),
        QBrush,
    )

    # Edit clears duplicate warning.
    model.edit_entry(
        1,
        StrEntrySnapshot(
            category="OBJECT",
            identifier="TowerGuard",
            text="Tower Guard",
            comment="unit name",
        ),
    )
    assert model.duplicate_key_count == 0
    assert model.index(1, StrColumn.COMMENT).data() == "unit name"

    # Insert, move downward & upward, and remove strictly inside begin*/end*.
    inserted = model.insert_entry(
        1,
        StrEntrySnapshot(
            category="OBJECT",
            identifier="GondorSoldier",
            text="Dup Again",
        ),
    )
    assert inserted == 1
    assert model.duplicate_key_count == 1

    assert model.move_entry(0, 3) == 3
    assert model.move_entry(3, 0) == 0
    assert model.move_entry(1, 1) == 1

    removed = model.remove_entry(1)
    assert removed.identifier == "GondorSoldier"
    assert model.duplicate_key_count == 0

    # Reset after reload_from_bytes.
    session.reload_from_bytes(b'GUI:Ok\n"OK"\nEND\n', update_original=True)
    model.reset_from_session(session)
    assert model.rowCount() == 1
    assert model.entry_at(0).full_key == "GUI:Ok"

    # Bounds errors rejected cleanly.
    with pytest.raises(StrValidationError):
        model.entry_at(99)
    with pytest.raises(StrValidationError):
        model.edit_entry(99, StrEntrySnapshot(category="A", identifier="B", text="C"))
    with pytest.raises(StrValidationError):
        model.insert_entry(-1, StrEntrySnapshot(category="A", identifier="B", text="C"))
    with pytest.raises(StrValidationError):
        model.remove_entry(99)
    with pytest.raises(StrValidationError):
        model.move_entry(0, 99)


def test_str_filter_proxy_model_filters(qtmodeltester: ModelTester) -> None:
    model = StrTableModel(_sample_str_session())
    proxy = StrFilterProxyModel()
    proxy.setSourceModel(model)
    _check_model(qtmodeltester, proxy)

    assert proxy.rowCount() == 4
    assert proxy.source_row_from_proxy_index(QModelIndex()) == -1

    proxy.set_category_filter("CONTROLBAR")
    assert proxy.category_filter == "CONTROLBAR"
    assert proxy.rowCount() == 1
    assert proxy.source_row_from_proxy_index(proxy.index(0, 0)) == 2

    proxy.set_category_filter("")
    proxy.set_duplicates_only(True)
    assert proxy.duplicates_only is True
    assert proxy.rowCount() == 2

    proxy.set_duplicates_only(False)
    proxy.set_search_query("cost: 200")
    assert proxy.search_query == "cost: 200"
    assert proxy.rowCount() == 1

    # Failed insert_entry (raw newline) must not corrupt model or proxy state.
    proxy.set_search_query("")
    with pytest.raises(StrValidationError):
        model.insert_entry(
            0,
            StrEntrySnapshot(
                category="MISC",
                identifier="Bad",
                text="line1\nline2",
            ),
        )
    assert model.rowCount() == 4
    assert proxy.rowCount() == 4
