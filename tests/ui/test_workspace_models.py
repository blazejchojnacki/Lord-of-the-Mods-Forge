"""
@file tests/ui/test_workspace_models.py
@brief qtmodeltester and branch tests for Problems and References Qt models.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt
from pytestqt.modeltest import ModelTester

from lotm_forge.core.workspace import (
    ProblemCategory,
    ProblemSeverity,
    ReferenceHit,
    ReferenceRole,
    TraceReport,
    WorkspaceAnalysisSnapshot,
    WorkspaceProblem,
)
from lotm_forge.ui.models import (
    PROBLEM_CATEGORY_LABELS,
    ProblemColumn,
    ProblemDataRole,
    ProblemsFilterProxyModel,
    ProblemsTreeModel,
    ReferenceColumn,
    ReferenceDataRole,
    ReferencesFilterProxyModel,
    ReferencesTableModel,
    format_problem_category,
    format_problem_severity,
)


def _check_model(qtmodeltester: ModelTester, model: QAbstractItemModel) -> None:
    """Run Qt's C++ ModelTester on `model`."""
    qtmodeltester.check(model)  # type: ignore[no-untyped-call]


def _sample_problems() -> tuple[WorkspaceProblem, ...]:
    """Return one problem covering every ProblemCategory including scripts."""
    items = [
        WorkspaceProblem(
            category=cat,
            severity=(
                ProblemSeverity.ERROR
                if cat == ProblemCategory.PARSE_ERROR
                else ProblemSeverity.WARNING
                if cat
                in {
                    ProblemCategory.MISSING_SCRIPT_REF,
                    ProblemCategory.SCRIPT_DIAGNOSTIC,
                }
                else ProblemSeverity.INFO
            ),
            message=f"Sample message for {cat.value}",
            file_path=f"data\\ini\\{cat.value}.ini",
            line=idx + 1 if idx % 2 == 0 else None,
            block_path=("Object", "TestUnit") if idx % 2 == 0 else (),
            symbol_name=f"Sym_{cat.value}",
        )
        for idx, cat in enumerate(ProblemCategory)
    ]
    return tuple(items)


def test_problems_tree_model_grouped_flat_and_modeltester(
    qtmodeltester: ModelTester,
) -> None:
    model = ProblemsTreeModel()
    _check_model(qtmodeltester, model)
    assert model.problem_count == 0
    assert model.rowCount() == 0
    assert model.hasChildren() is False
    model.clear()  # No-op when already empty.

    problems = _sample_problems()
    assert len(PROBLEM_CATEGORY_LABELS) == len(ProblemCategory) == 13
    snapshot = WorkspaceAnalysisSnapshot(
        problems=problems,
        duplicate_constructs=(),
        category_counts=tuple((cat, 1) for cat in ProblemCategory),
        symbols=(),
    )
    model.set_snapshot(snapshot)
    _check_model(qtmodeltester, model)

    assert model.grouped is True
    assert model.problem_count == 13
    assert model.rowCount() == 13
    assert model.category_count(ProblemCategory.MISSING_SCRIPT_REF) == 1
    assert model.category_count(ProblemCategory.SCRIPT_DIAGNOSTIC) == 1
    assert format_problem_category(ProblemCategory.MISSING_SCRIPT_REF) == (
        "Missing Script Refs"
    )
    assert format_problem_category(ProblemCategory.SCRIPT_DIAGNOSTIC) == (
        "Script Diagnostics"
    )
    assert format_problem_severity(ProblemSeverity.ERROR) == "Error"

    # Verify group index and leaf parent round-trip.
    group_idx = model.index(0, ProblemColumn.SEVERITY)
    assert group_idx.isValid()
    assert model.hasChildren(group_idx) is True
    assert model.data(group_idx, ProblemDataRole.IS_GROUP) is True
    assert model.data(group_idx, ProblemDataRole.PROBLEM) is None
    assert model.problem_at(group_idx) is None
    assert model.problem_at(QModelIndex()) is None
    assert model.rowCount(model.index(0, ProblemColumn.CATEGORY)) == 0
    assert model.columnCount(model.index(0, ProblemColumn.CATEGORY)) == 0
    assert model.hasChildren(model.index(0, ProblemColumn.CATEGORY)) is False
    assert model.index(0, 0, model.index(0, ProblemColumn.CATEGORY)).isValid() is False
    assert model.index(99, 0).isValid() is False
    assert model.parent(QModelIndex()).isValid() is False
    assert model.parent(group_idx).isValid() is False
    assert model.flags(QModelIndex()) == Qt.ItemFlag.NoItemFlags
    assert model.flags(group_idx) & Qt.ItemFlag.ItemIsEnabled
    assert model.data(QModelIndex()) is None
    assert (
        model.data(group_idx, ProblemDataRole.CATEGORY) == ProblemCategory.PARSE_ERROR
    )
    assert model.data(group_idx, ProblemDataRole.SEVERITY) == ProblemSeverity.ERROR
    assert model.data(group_idx, ProblemDataRole.SORT) == 0
    assert model.data(model.index(0, ProblemColumn.LINE), ProblemDataRole.SORT) == 1
    assert (
        model.data(model.index(0, ProblemColumn.MESSAGE), ProblemDataRole.SORT)
        == "parse errors"
    )
    assert model.data(group_idx, Qt.ItemDataRole.ForegroundRole) is not None
    assert "Parse Errors" in str(
        model.data(model.index(0, ProblemColumn.CATEGORY), Qt.ItemDataRole.DisplayRole),
    )
    assert (
        model.data(model.index(0, ProblemColumn.LINE), Qt.ItemDataRole.DisplayRole)
        == ""
    )
    assert "item(s)" in str(model.data(group_idx, Qt.ItemDataRole.ToolTipRole))
    assert model.headerData(0, Qt.Orientation.Vertical) is None
    assert model.headerData(99, Qt.Orientation.Horizontal) is None
    assert (
        model.headerData(
            ProblemColumn.LINE,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        is not None
    )
    assert (
        model.headerData(
            ProblemColumn.MESSAGE,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        is not None
    )

    leaf_idx = model.index(0, ProblemColumn.MESSAGE, group_idx)
    assert leaf_idx.isValid()
    assert model.parent(leaf_idx) == group_idx
    assert model.flags(leaf_idx) & Qt.ItemFlag.ItemNeverHasChildren
    assert model.columnCount(leaf_idx) == 0
    assert model.rowCount(leaf_idx) == 0
    assert model.problem_at(leaf_idx) == problems[0]
    assert model.data(leaf_idx, ProblemDataRole.IS_GROUP) is False
    assert model.data(leaf_idx, ProblemDataRole.CATEGORY) == ProblemCategory.PARSE_ERROR
    assert model.data(leaf_idx, ProblemDataRole.SEVERITY) == ProblemSeverity.ERROR
    assert model.data(leaf_idx, ProblemDataRole.SORT) == problems[0].message.casefold()
    assert (
        model.data(
            model.index(0, ProblemColumn.SEVERITY, group_idx), ProblemDataRole.SORT
        )
        == 0
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.CATEGORY, group_idx), ProblemDataRole.SORT
        )
        == "parse errors"
    )
    assert (
        model.data(model.index(0, ProblemColumn.FILE, group_idx), ProblemDataRole.SORT)
        == problems[0].file_path.casefold()
    )
    assert (
        model.data(model.index(0, ProblemColumn.LINE, group_idx), ProblemDataRole.SORT)
        == 1
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.SEVERITY, group_idx),
            Qt.ItemDataRole.ForegroundRole,
        )
        is not None
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.SEVERITY, group_idx),
            Qt.ItemDataRole.DisplayRole,
        )
        == "Error"
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.CATEGORY, group_idx),
            Qt.ItemDataRole.DisplayRole,
        )
        == "Parse Errors"
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.FILE, group_idx), Qt.ItemDataRole.DisplayRole
        )
        == problems[0].file_path
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.LINE, group_idx), Qt.ItemDataRole.DisplayRole
        )
        == "1"
    )
    assert (
        model.data(
            model.index(0, ProblemColumn.LINE, group_idx),
            Qt.ItemDataRole.TextAlignmentRole,
        )
        is not None
    )
    assert "Block:" in str(model.data(leaf_idx, Qt.ItemDataRole.ToolTipRole))

    # Theme change emits dataChanged for light palette; repeat is no-op.
    model.set_theme("light")
    model.set_theme("light")
    assert (
        model.data(
            model.index(0, ProblemColumn.SEVERITY, group_idx),
            Qt.ItemDataRole.ForegroundRole,
        )
        is not None
    )

    # Switch to flat layout and verify via qtmodeltester.
    model.set_grouped(False)
    model.set_grouped(False)  # No-op.
    _check_model(qtmodeltester, model)
    assert model.grouped is False
    assert model.rowCount() == 13
    assert model.parent(model.index(0, 0)).isValid() is False

    model.set_theme("dark")
    model.set_snapshot(None)
    _check_model(qtmodeltester, model)
    assert model.problem_count == 0


def test_problems_filter_proxy_filters_categories_severities_and_globs(
    qtmodeltester: ModelTester,
) -> None:
    model = ProblemsTreeModel(_sample_problems(), grouped=True)
    proxy = ProblemsFilterProxyModel()
    proxy.setSourceModel(model)
    _check_model(qtmodeltester, proxy)

    assert proxy.rowCount() == 13
    assert proxy.enabled_categories is None
    assert proxy.search_query == ""
    assert proxy.problem_from_proxy_index(QModelIndex()) is None
    assert proxy.problem_from_proxy_index(proxy.index(0, 0)) is None

    # Category filter hides empty group headers automatically.
    proxy.set_enabled_categories([ProblemCategory.MISSING_SCRIPT_REF])
    proxy.set_enabled_categories([ProblemCategory.MISSING_SCRIPT_REF])  # No-op.
    assert proxy.rowCount() == 1
    leaf = proxy.index(0, 0, proxy.index(0, 0))
    leaf_problem = proxy.problem_from_proxy_index(leaf)
    assert leaf_problem is not None
    assert leaf_problem.category == ProblemCategory.MISSING_SCRIPT_REF

    # Toggle category off and back on.
    proxy.toggle_category(ProblemCategory.MISSING_SCRIPT_REF, False)
    assert proxy.rowCount() == 0
    proxy.set_enabled_categories(None)
    assert proxy.rowCount() == 13

    # Severity filter.
    proxy.set_enabled_severities([ProblemSeverity.ERROR])
    proxy.set_enabled_severities([ProblemSeverity.ERROR])  # No-op.
    assert proxy.rowCount() == 1
    proxy.set_enabled_severities(None)

    # Substring query (normalizes forward slashes) and glob query.
    proxy.set_search_query("data/ini/script_diagnostic")
    proxy.set_search_query("data/ini/script_diagnostic")  # No-op.
    assert proxy.rowCount() == 1
    proxy.set_search_query("*orphan_str*")
    assert proxy.rowCount() == 1
    proxy.set_search_query("")
    assert proxy.rowCount() == 13


def test_references_table_model_and_proxy(qtmodeltester: ModelTester) -> None:
    model = ReferencesTableModel()
    _check_model(qtmodeltester, model)
    assert model.report is None
    assert model.hit_count == 0
    assert model.hit_at(0) is None
    model.clear()

    long_snippet = "A" * 180 + "\r\n" + "B" * 20
    hits = (
        ReferenceHit(
            role=ReferenceRole.DEFINITION,
            symbol_name="MyWeapon",
            file_path="data\\ini\\weapon.ini",
            context="definition",
            text=long_snippet,
            property_key=None,
            enclosing_construct=None,
            line=10,
            node_path=(0,),
            block_path=("Weapon", "MyWeapon"),
        ),
        ReferenceHit(
            role=ReferenceRole.REFERENCE,
            symbol_name="MyWeapon",
            file_path="data\\ini\\object.ini",
            context="property",
            text="Weapon = PRIMARY MyWeapon",
            property_key="Weapon",
            enclosing_construct="Object Hero",
            line=None,
            node_path=(1, 0),
            block_path=("Object", "Hero"),
        ),
    )
    report = TraceReport(query_label="MyWeapon", query_kind="construct", hits=hits)
    model.set_report(report)
    _check_model(qtmodeltester, model)

    assert model.report == report
    assert model.hit_count == 2
    assert model.rowCount(model.index(0, 0)) == 0
    assert model.columnCount(model.index(0, 0)) == 0
    assert model.hit_at(0) == hits[0]
    assert model.hit_at(99) is None
    assert model.data(QModelIndex()) is None
    assert model.data(model.index(0, 99)) is None
    assert model.headerData(0, Qt.Orientation.Vertical) is None
    assert model.headerData(99, Qt.Orientation.Horizontal) is None
    assert (
        model.headerData(
            ReferenceColumn.LINE,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        is not None
    )
    assert (
        model.headerData(
            ReferenceColumn.FILE,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.TextAlignmentRole,
        )
        is not None
    )
    assert (
        model.data(model.index(0, ReferenceColumn.ROLE), Qt.ItemDataRole.DisplayRole)
        == "Definition"
    )
    assert (
        model.data(model.index(1, ReferenceColumn.ROLE), Qt.ItemDataRole.DisplayRole)
        == "Reference"
    )
    assert (
        model.data(model.index(0, ReferenceColumn.FILE), Qt.ItemDataRole.DisplayRole)
        == hits[0].file_path
    )
    assert (
        model.data(model.index(0, ReferenceColumn.LINE), Qt.ItemDataRole.DisplayRole)
        == "10"
    )
    assert (
        model.data(model.index(1, ReferenceColumn.LINE), Qt.ItemDataRole.DisplayRole)
        == ""
    )
    assert (
        model.data(model.index(0, ReferenceColumn.CONTEXT), Qt.ItemDataRole.DisplayRole)
        == "definition"
    )
    assert (
        model.data(
            model.index(1, ReferenceColumn.ENCLOSING_CONSTRUCT),
            Qt.ItemDataRole.DisplayRole,
        )
        == "Object Hero"
    )
    assert (
        model.data(
            model.index(0, ReferenceColumn.BLOCK_PATH), Qt.ItemDataRole.DisplayRole
        )
        == "Weapon / MyWeapon"
    )
    snippet = str(
        model.data(model.index(0, ReferenceColumn.SNIPPET), Qt.ItemDataRole.DisplayRole)
    )
    assert snippet.endswith("\u2026")
    assert "\n" not in snippet
    assert (
        model.data(model.index(0, ReferenceColumn.ROLE), Qt.ItemDataRole.ForegroundRole)
        is not None
    )
    assert (
        model.data(
            model.index(0, ReferenceColumn.LINE), Qt.ItemDataRole.TextAlignmentRole
        )
        is not None
    )
    assert "Enclosing:" in str(
        model.data(model.index(1, ReferenceColumn.FILE), Qt.ItemDataRole.ToolTipRole)
    )
    assert (
        model.data(model.index(0, ReferenceColumn.ROLE), ReferenceDataRole.ROLE)
        == ReferenceRole.DEFINITION
    )
    for col in ReferenceColumn:
        assert model.data(model.index(0, col), ReferenceDataRole.SORT) is not None
    assert (
        model.data(model.index(1, ReferenceColumn.LINE), ReferenceDataRole.SORT) == -1
    )

    model.set_theme("light")
    model.set_theme("light")

    proxy = ReferencesFilterProxyModel()
    proxy.setSourceModel(model)
    _check_model(qtmodeltester, proxy)
    assert proxy.show_definitions is True
    assert proxy.show_references is True
    assert proxy.search_query == ""
    assert proxy.hit_from_proxy_index(QModelIndex()) is None
    assert proxy.hit_from_proxy_index(proxy.index(0, 0)) == hits[0]

    proxy.set_show_definitions(False)
    proxy.set_show_definitions(False)
    assert proxy.rowCount() == 1
    assert proxy.hit_from_proxy_index(proxy.index(0, 0)) == hits[1]

    proxy.set_show_references(False)
    proxy.set_show_references(False)
    assert proxy.rowCount() == 0

    proxy.set_show_definitions(True)
    proxy.set_show_references(True)
    proxy.set_search_query("data/ini/weapon")
    proxy.set_search_query("data/ini/weapon")
    assert proxy.rowCount() == 1
    proxy.set_search_query("*object*")
    assert proxy.rowCount() == 1
    proxy.set_search_query("")
    assert proxy.rowCount() == 2

    # Additional edge-case checks for sorting/missing rows.
    assert model.parent() is None
    proxy.set_search_query("no_such_reference_token")
    assert proxy.rowCount() == 0

    model.set_hits(hits[:1])
    assert model.report is None
    assert model.hit_count == 1
    model.clear()
    assert model.hit_count == 0


def test_problems_model_extra_branches() -> None:
    model = ProblemsTreeModel(_sample_problems(), grouped=True)
    assert model.parent() is None
    assert model.data(model.index(0, 0), Qt.ItemDataRole.UserRole + 999) is None
    assert model.data(model.index(0, 99)) is None
    proxy = ProblemsFilterProxyModel()
    assert proxy.filterAcceptsRow(0, QModelIndex()) is False
    proxy.setSourceModel(model)
    assert proxy.filterAcceptsRow(999, QModelIndex()) is False
    proxy.set_search_query("data/ini/missing")
    assert proxy.rowCount() == 3
    ref_proxy = ReferencesFilterProxyModel()
    assert ref_proxy.filterAcceptsRow(0, QModelIndex()) is False
    ref_proxy.setSourceModel(ReferencesTableModel())
    assert ref_proxy.filterAcceptsRow(0, QModelIndex()) is False


def test_numeric_line_and_role_proxy_sorting() -> None:
    problems = (
        WorkspaceProblem(
            category=ProblemCategory.PARSE_ERROR,
            severity=ProblemSeverity.INFO,
            message="Line 10",
            file_path="a.ini",
            line=10,
        ),
        WorkspaceProblem(
            category=ProblemCategory.PARSE_ERROR,
            severity=ProblemSeverity.ERROR,
            message="Line 2",
            file_path="a.ini",
            line=2,
        ),
        WorkspaceProblem(
            category=ProblemCategory.PARSE_ERROR,
            severity=ProblemSeverity.WARNING,
            message="No line",
            file_path="a.ini",
            line=None,
        ),
    )
    prob_model = ProblemsTreeModel(problems, grouped=False)
    prob_proxy = ProblemsFilterProxyModel()
    prob_proxy.setSourceModel(prob_model)

    prob_proxy.sort(ProblemColumn.LINE, Qt.SortOrder.AscendingOrder)
    sorted_problems = [
        prob
        for r in range(prob_proxy.rowCount())
        if (prob := prob_proxy.problem_from_proxy_index(prob_proxy.index(r, 0)))
        is not None
    ]
    assert [p.line for p in sorted_problems] == [None, 2, 10]

    prob_proxy.sort(ProblemColumn.SEVERITY, Qt.SortOrder.AscendingOrder)
    sorted_by_sev = [
        prob
        for r in range(prob_proxy.rowCount())
        if (prob := prob_proxy.problem_from_proxy_index(prob_proxy.index(r, 0)))
        is not None
    ]
    assert [p.severity for p in sorted_by_sev] == [
        ProblemSeverity.ERROR,
        ProblemSeverity.WARNING,
        ProblemSeverity.INFO,
    ]

    hits = (
        ReferenceHit(
            role=ReferenceRole.REFERENCE,
            symbol_name="S",
            file_path="z.ini",
            context="property",
            text="t",
            line=10,
        ),
        ReferenceHit(
            role=ReferenceRole.DEFINITION,
            symbol_name="S",
            file_path="b.ini",
            context="definition",
            text="t",
            line=None,
        ),
        ReferenceHit(
            role=ReferenceRole.REFERENCE,
            symbol_name="S",
            file_path="a.ini",
            context="property",
            text="t",
            line=2,
        ),
    )
    ref_model = ReferencesTableModel(
        TraceReport(query_label="S", query_kind="construct", hits=hits),
    )
    ref_proxy = ReferencesFilterProxyModel()
    ref_proxy.setSourceModel(ref_model)

    ref_proxy.sort(ReferenceColumn.LINE, Qt.SortOrder.AscendingOrder)
    sorted_hits_line = [
        hit
        for r in range(ref_proxy.rowCount())
        if (hit := ref_proxy.hit_from_proxy_index(ref_proxy.index(r, 0))) is not None
    ]
    assert [h.line for h in sorted_hits_line] == [None, 2, 10]

    ref_proxy.sort(ReferenceColumn.ROLE, Qt.SortOrder.AscendingOrder)
    sorted_hits_role = [
        hit
        for r in range(ref_proxy.rowCount())
        if (hit := ref_proxy.hit_from_proxy_index(ref_proxy.index(r, 0))) is not None
    ]
    assert [h.role for h in sorted_hits_role] == [
        ReferenceRole.DEFINITION,
        ReferenceRole.REFERENCE,
        ReferenceRole.REFERENCE,
    ]
