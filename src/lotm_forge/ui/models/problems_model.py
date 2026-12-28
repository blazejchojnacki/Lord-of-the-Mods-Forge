"""
@file src/lotm_forge/ui/models/problems_model.py
@brief QAbstractItemModel and recursive filter/sort proxy for workspace diagnostics.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import fnmatch
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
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
from PySide6.QtGui import QBrush, QColor

from lotm_forge.core.workspace import (
    ProblemCategory,
    ProblemSeverity,
    WorkspaceAnalysisSnapshot,
    WorkspaceProblem,
)

_INVALID_INDEX = QModelIndex()
_GLOB_CHARS = frozenset({"*", "?", "["})
_HEADERS = ("Severity", "Category", "Message", "File", "Line")

PROBLEM_CATEGORY_LABELS: dict[ProblemCategory, str] = {
    ProblemCategory.PARSE_ERROR: "Parse Errors",
    ProblemCategory.UNRESOLVED_INCLUDE: "Unresolved Includes",
    ProblemCategory.MISSING_CONSTRUCT_REF: "Missing Construct Refs",
    ProblemCategory.MISSING_STR_REF: "Missing .str Refs",
    ProblemCategory.MISSING_SCRIPT_REF: "Missing Script Refs",
    ProblemCategory.SCRIPT_DIAGNOSTIC: "Script Diagnostics",
    ProblemCategory.ORPHAN_INCLUDE: "Orphan Includes",
    ProblemCategory.ORPHAN_CONSTRUCT: "Orphan Constructs",
    ProblemCategory.ORPHAN_STR: "Orphan .str Keys",
    ProblemCategory.DUPLICATE_CONSTRUCT: "Duplicate Constructs",
    ProblemCategory.DUPLICATE_DEFINE: "Duplicate #define",
    ProblemCategory.DUPLICATE_STR: "Duplicate .str Keys",
    ProblemCategory.OVERLAY_SHADOW: "Overlay Shadows",
}

_CATEGORY_ORDER: tuple[ProblemCategory, ...] = tuple(PROBLEM_CATEGORY_LABELS.keys())
_SEVERITY_LABELS: dict[ProblemSeverity, str] = {
    ProblemSeverity.ERROR: "Error",
    ProblemSeverity.WARNING: "Warning",
    ProblemSeverity.INFO: "Info",
}
_SEVERITY_RANK: dict[ProblemSeverity, int] = {
    ProblemSeverity.ERROR: 0,
    ProblemSeverity.WARNING: 1,
    ProblemSeverity.INFO: 2,
}
_SEVERITY_COLORS_DARK: dict[ProblemSeverity, str] = {
    ProblemSeverity.ERROR: "#F87171",
    ProblemSeverity.WARNING: "#FBBF24",
    ProblemSeverity.INFO: "#60A5FA",
}
_SEVERITY_COLORS_LIGHT: dict[ProblemSeverity, str] = {
    ProblemSeverity.ERROR: "#B91C1C",
    ProblemSeverity.WARNING: "#B45309",
    ProblemSeverity.INFO: "#1D4ED8",
}


class ProblemColumn(IntEnum):
    """Column indices exposed by `ProblemsTreeModel`."""

    SEVERITY = 0
    CATEGORY = 1
    MESSAGE = 2
    FILE = 3
    LINE = 4


class ProblemDataRole(IntEnum):
    """Custom Qt item data roles exposed by `ProblemsTreeModel`."""

    PROBLEM = int(Qt.ItemDataRole.UserRole) + 1
    CATEGORY = int(Qt.ItemDataRole.UserRole) + 2
    SEVERITY = int(Qt.ItemDataRole.UserRole) + 3
    IS_GROUP = int(Qt.ItemDataRole.UserRole) + 4
    SORT = int(Qt.ItemDataRole.UserRole) + 5


def format_problem_category(category: ProblemCategory) -> str:
    """
    Return a human-readable label for a diagnostic `ProblemCategory`.

    Parameters
    ----------
    category : ProblemCategory
        Workspace diagnostic category.

    Returns
    -------
    str
        Display label suitable for tree rows and filter chips.
    """
    return PROBLEM_CATEGORY_LABELS.get(
        category,
        category.value.replace("_", " ").title(),
    )


def format_problem_severity(severity: ProblemSeverity) -> str:
    """
    Return a human-readable label for a diagnostic `ProblemSeverity`.

    Parameters
    ----------
    severity : ProblemSeverity
        Workspace diagnostic severity.

    Returns
    -------
    str
        Display label (``"Error"``, ``"Warning"``, or ``"Info"``).
    """
    return _SEVERITY_LABELS.get(severity, severity.value.title())


@dataclass(slots=True)
class _GroupNode:
    """Category header node inside a grouped `ProblemsTreeModel`."""

    category: ProblemCategory
    label: str
    severity: ProblemSeverity
    row: int
    children: list[_LeafNode]


@dataclass(slots=True)
class _LeafNode:
    """Leaf node wrapping a single `WorkspaceProblem` entry."""

    problem: WorkspaceProblem
    row: int
    parent: _GroupNode | None


def _highest_severity(problems: Sequence[WorkspaceProblem]) -> ProblemSeverity:
    """Return the most severe level present in `problems`."""
    best = ProblemSeverity.INFO
    best_rank = _SEVERITY_RANK[best]
    for problem in problems:
        rank = _SEVERITY_RANK[problem.severity]
        if rank < best_rank:
            best = problem.severity
            best_rank = rank
    return best


def _format_problem_tooltip(problem: WorkspaceProblem) -> str:
    """Build a multi-line tooltip summarizing a diagnostic item."""
    lines = [
        f"[{format_problem_severity(problem.severity)}] "
        f"{format_problem_category(problem.category)}",
        problem.message,
    ]
    location = problem.file_path
    if problem.line is not None:
        location = f"{location}:{problem.line}"
    lines.append(f"Location: {location}")
    if problem.block_path:
        lines.append(f"Block: {' / '.join(problem.block_path)}")
    return "\n".join(lines)


class ProblemsTreeModel(QAbstractItemModel):
    """
    Tree model displaying `WorkspaceProblem` entries grouped by category or flat.

    Parameters
    ----------
    problems : Sequence[WorkspaceProblem], default=()
        Initial diagnostic rows.
    grouped : bool, default=True
        When ``True``, nests diagnostics under category group headers.
    theme : str, default="dark"
        Active theme name governing severity badge contrast.
    parent : QObject | None, default=None
        Optional Qt parent object.
    """

    def __init__(
        self,
        problems: Sequence[WorkspaceProblem] = (),
        *,
        grouped: bool = True,
        theme: str = "dark",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._grouped = grouped
        self._theme = "light" if theme == "light" else "dark"
        self._problems: tuple[WorkspaceProblem, ...] = ()
        self._category_counts: dict[ProblemCategory, int] = {}
        self._groups: list[_GroupNode] = []
        self._flat_leaves: list[_LeafNode] = []
        if problems:
            self.set_problems(problems)

    @property
    def grouped(self) -> bool:
        """Whether problems are currently grouped under category header rows."""
        return self._grouped

    @property
    def problem_count(self) -> int:
        """Total number of diagnostic leaf rows currently stored in the model."""
        return len(self._problems)

    def category_count(self, category: ProblemCategory) -> int:
        """
        Return the number of diagnostics belonging to `category`.

        Parameters
        ----------
        category : ProblemCategory
            Diagnostic category to query.

        Returns
        -------
        int
            Matching problem count (``0`` if none).
        """
        return self._category_counts.get(category, 0)

    def set_snapshot(self, snapshot: WorkspaceAnalysisSnapshot | None) -> None:
        """
        Replace model contents from a `WorkspaceAnalysisSnapshot` or clear it.

        Parameters
        ----------
        snapshot : WorkspaceAnalysisSnapshot | None
            Completed analysis snapshot, or ``None`` to clear the model.
        """
        if snapshot is None:
            self.clear()
            return
        self.set_problems(snapshot.problems)

    def set_problems(self, problems: Sequence[WorkspaceProblem]) -> None:
        """
        Replace all diagnostic rows and rebuild the internal node hierarchy.

        Parameters
        ----------
        problems : Sequence[WorkspaceProblem]
            New diagnostic items to present.
        """
        # Keep old node objects alive until endResetModel() clears Qt indexes.
        _prev_groups = self._groups
        _prev_flat = self._flat_leaves
        self.beginResetModel()
        self._problems = tuple(problems)
        self._rebuild_nodes()
        self.endResetModel()
        del _prev_groups, _prev_flat

    def clear(self) -> None:
        """Remove all diagnostic rows from the model."""
        if not self._problems and not self._groups and not self._flat_leaves:
            return
        _prev_groups = self._groups
        _prev_flat = self._flat_leaves
        self.beginResetModel()
        self._problems = ()
        self._rebuild_nodes()
        self.endResetModel()
        del _prev_groups, _prev_flat

    def set_grouped(self, grouped: bool) -> None:
        """
        Toggle between category-grouped tree mode and flat list mode.

        Parameters
        ----------
        grouped : bool
            When ``True``, group rows under category headers.
        """
        if grouped == self._grouped:
            return
        _prev_groups = self._groups
        _prev_flat = self._flat_leaves
        self.beginResetModel()
        self._grouped = grouped
        self._rebuild_nodes()
        self.endResetModel()
        del _prev_groups, _prev_flat

    def set_theme(self, theme: str) -> None:
        """
        Update severity foreground colours for the active UI theme.

        Parameters
        ----------
        theme : str
            Theme identifier (``"dark"`` or ``"light"``).
        """
        normalized = "light" if theme == "light" else "dark"
        if normalized == self._theme:
            return
        self._theme = normalized
        top_count = len(self._groups) if self._grouped else len(self._flat_leaves)
        if top_count > 0:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(top_count - 1, len(_HEADERS) - 1),
                [Qt.ItemDataRole.ForegroundRole],
            )
            if self._grouped:
                for group in self._groups:
                    if group.children:
                        parent_idx = self.createIndex(group.row, 0, group)
                        self.dataChanged.emit(
                            self.index(0, 0, parent_idx),
                            self.index(
                                len(group.children) - 1,
                                len(_HEADERS) - 1,
                                parent_idx,
                            ),
                            [Qt.ItemDataRole.ForegroundRole],
                        )

    def problem_at(
        self,
        index: QModelIndex | QPersistentModelIndex,
    ) -> WorkspaceProblem | None:
        """
        Return the `WorkspaceProblem` backing `index`, or ``None`` for groups.

        Parameters
        ----------
        index : QModelIndex | QPersistentModelIndex
            Source model index.

        Returns
        -------
        WorkspaceProblem | None
            Diagnostic item if `index` refers to a leaf row, else ``None``.
        """
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, _LeafNode):
            return ptr.problem
        return None

    def _rebuild_nodes(self) -> None:
        """Rebuild cached group/flat node lists and category counts."""
        counts: Counter[ProblemCategory] = Counter()
        buckets: dict[ProblemCategory, list[WorkspaceProblem]] = {}
        for problem in self._problems:
            counts[problem.category] += 1
            buckets.setdefault(problem.category, []).append(problem)
        self._category_counts = dict(counts)
        self._groups = []
        self._flat_leaves = []

        if self._grouped:
            group_row = 0
            for category in _CATEGORY_ORDER:
                items = buckets.get(category)
                if not items:
                    continue
                group = _GroupNode(
                    category=category,
                    label=format_problem_category(category),
                    severity=_highest_severity(items),
                    row=group_row,
                    children=[],
                )
                for leaf_row, item in enumerate(items):
                    group.children.append(
                        _LeafNode(problem=item, row=leaf_row, parent=group),
                    )
                self._groups.append(group)
                group_row += 1
        else:
            for leaf_row, item in enumerate(self._problems):
                self._flat_leaves.append(
                    _LeafNode(problem=item, row=leaf_row, parent=None),
                )

    def _severity_color(self, severity: ProblemSeverity) -> QBrush:
        """Return a contrast-tuned foreground brush for `severity`."""
        palette = (
            _SEVERITY_COLORS_LIGHT if self._theme == "light" else _SEVERITY_COLORS_DARK
        )
        return QBrush(QColor(palette[severity]))

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return child row count for `parent`."""
        if parent.isValid() and parent.column() > 0:
            return 0
        if not parent.isValid():
            return len(self._groups) if self._grouped else len(self._flat_leaves)
        ptr = parent.internalPointer()
        if isinstance(ptr, _GroupNode):
            return len(ptr.children)
        return 0

    def columnCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> int:
        """Return fixed column count for valid root or group parents."""
        if parent.isValid() and parent.column() > 0:
            return 0
        if parent.isValid() and isinstance(parent.internalPointer(), _LeafNode):
            return 0
        return len(_HEADERS)

    def hasChildren(
        self,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> bool:
        """Return whether `parent` owns nested child rows."""
        if parent.isValid() and parent.column() > 0:
            return False
        if not parent.isValid():
            return bool(self._groups) if self._grouped else bool(self._flat_leaves)
        ptr = parent.internalPointer()
        return isinstance(ptr, _GroupNode) and bool(ptr.children)

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX,
    ) -> QModelIndex:
        """Create a model index referencing a category group or problem leaf."""
        if not self.hasIndex(row, column, parent):
            return _INVALID_INDEX
        if not parent.isValid():
            nodes: Sequence[_GroupNode | _LeafNode] = (
                self._groups if self._grouped else self._flat_leaves
            )
            if 0 <= row < len(nodes):
                return self.createIndex(row, column, nodes[row])
            return _INVALID_INDEX
        ptr = parent.internalPointer()
        if isinstance(ptr, _GroupNode) and 0 <= row < len(ptr.children):
            return self.createIndex(row, column, ptr.children[row])
        return _INVALID_INDEX

    @overload
    def parent(self) -> QObject | None: ...

    @overload
    def parent(self, child: QModelIndex | QPersistentModelIndex, /) -> QModelIndex: ...

    def parent(
        self,
        child: QModelIndex | QPersistentModelIndex | None = None,
    ) -> QModelIndex | QObject | None:
        """Return the parent index for a grouped leaf, or invalid index otherwise."""
        if child is None:
            return super().parent()
        if not child.isValid():
            return _INVALID_INDEX
        ptr = child.internalPointer()
        if isinstance(ptr, _LeafNode) and ptr.parent is not None:
            return self.createIndex(ptr.parent.row, 0, ptr.parent)
        return _INVALID_INDEX

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        """Return standard read-only selectable flags for valid items."""
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if isinstance(index.internalPointer(), _LeafNode):
            return base | Qt.ItemFlag.ItemNeverHasChildren
        return base

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> object:
        """Return column header labels and line alignment."""
        if orientation != Qt.Orientation.Horizontal:
            return None
        if not (0 <= section < len(_HEADERS)):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return _HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if section == ProblemColumn.LINE:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> object:
        """Return display, tooltip, styling, sort, and payload data for `index`."""
        if not index.isValid():
            return None
        col = index.column()
        if not (0 <= col < len(_HEADERS)):
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, _GroupNode):
            return self._group_data(ptr, col, role)
        if isinstance(ptr, _LeafNode):
            return self._leaf_data(ptr.problem, col, role)
        return None

    def _group_data(self, group: _GroupNode, col: int, role: int) -> object:
        """Serve item data for a category group row."""
        if role == ProblemDataRole.IS_GROUP:
            return True
        if role == ProblemDataRole.CATEGORY:
            return group.category
        if role == ProblemDataRole.SEVERITY:
            return group.severity
        if role == ProblemDataRole.PROBLEM:
            return None
        if role == ProblemDataRole.SORT:
            if col == ProblemColumn.SEVERITY:
                return _SEVERITY_RANK[group.severity]
            if col == ProblemColumn.LINE:
                return len(group.children)
            return group.label.casefold()
        if role == Qt.ItemDataRole.ForegroundRole and col == ProblemColumn.SEVERITY:
            return self._severity_color(group.severity)
        if role == Qt.ItemDataRole.DisplayRole:
            if col == ProblemColumn.SEVERITY:
                return format_problem_severity(group.severity)
            if col == ProblemColumn.CATEGORY:
                return f"{group.label} ({len(group.children)})"
            return ""
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{group.label}: {len(group.children)} item(s)"
        return None

    def _leaf_data(
        self,
        problem: WorkspaceProblem,
        col: int,
        role: int,
    ) -> object:
        """Serve item data for an individual `WorkspaceProblem` row."""
        if role == ProblemDataRole.IS_GROUP:
            return False
        if role == ProblemDataRole.PROBLEM:
            return problem
        if role == ProblemDataRole.CATEGORY:
            return problem.category
        if role == ProblemDataRole.SEVERITY:
            return problem.severity
        if role == ProblemDataRole.SORT:
            if col == ProblemColumn.SEVERITY:
                return _SEVERITY_RANK[problem.severity]
            if col == ProblemColumn.CATEGORY:
                return format_problem_category(problem.category).casefold()
            if col == ProblemColumn.MESSAGE:
                return problem.message.casefold()
            if col == ProblemColumn.FILE:
                return problem.file_path.casefold()
            return problem.line if problem.line is not None else -1
        if role == Qt.ItemDataRole.ForegroundRole and col == ProblemColumn.SEVERITY:
            return self._severity_color(problem.severity)
        if role == Qt.ItemDataRole.TextAlignmentRole and col == ProblemColumn.LINE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole:
            return _format_problem_tooltip(problem)
        if role == Qt.ItemDataRole.DisplayRole:
            if col == ProblemColumn.SEVERITY:
                return format_problem_severity(problem.severity)
            if col == ProblemColumn.CATEGORY:
                return format_problem_category(problem.category)
            if col == ProblemColumn.MESSAGE:
                return problem.message
            if col == ProblemColumn.FILE:
                return problem.file_path
            return str(problem.line) if problem.line is not None else ""
        return None


class ProblemsFilterProxyModel(QSortFilterProxyModel):
    """
    Recursive filter and sort proxy over `ProblemsTreeModel`.

    Filters by category set, severity set, and case-insensitive substring or
    glob query while hiding empty category header rows automatically.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._enabled_categories: frozenset[ProblemCategory] | None = None
        self._enabled_severities: frozenset[ProblemSeverity] | None = None
        self._raw_query: str = ""
        self._normalized_query: str = ""
        self._is_glob: bool = False
        self.setRecursiveFilteringEnabled(True)
        self.setSortRole(int(ProblemDataRole.SORT))
        self.setDynamicSortFilter(True)

    @property
    def search_query(self) -> str:
        """Current raw search filter text."""
        return self._raw_query

    @property
    def enabled_categories(self) -> frozenset[ProblemCategory] | None:
        """Active category allowlist, or ``None`` when all categories show."""
        return self._enabled_categories

    def set_enabled_categories(
        self,
        categories: Iterable[ProblemCategory] | None,
    ) -> None:
        """
        Restrict visible rows to `categories`, or show all when ``None``.

        Parameters
        ----------
        categories : Iterable[ProblemCategory] | None
            Allowed diagnostic categories, or ``None`` to clear the filter.
        """
        new_value = None if categories is None else frozenset(categories)
        if new_value == self._enabled_categories:
            return
        self.beginFilterChange()
        self._enabled_categories = new_value
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def toggle_category(self, category: ProblemCategory, enabled: bool) -> None:
        """
        Enable or disable a single `category` in the active filter set.

        Parameters
        ----------
        category : ProblemCategory
            Category to add or remove.
        enabled : bool
            Whether `category` should remain visible.
        """
        current = (
            set(_CATEGORY_ORDER)
            if self._enabled_categories is None
            else set(self._enabled_categories)
        )
        if enabled:
            current.add(category)
        else:
            current.discard(category)
        if current == set(_CATEGORY_ORDER):
            self.set_enabled_categories(None)
        else:
            self.set_enabled_categories(current)

    def set_enabled_severities(
        self,
        severities: Iterable[ProblemSeverity] | None,
    ) -> None:
        """
        Restrict visible rows to `severities`, or show all when ``None``.

        Parameters
        ----------
        severities : Iterable[ProblemSeverity] | None
            Allowed severities, or ``None`` to clear the filter.
        """
        new_value = None if severities is None else frozenset(severities)
        if new_value == self._enabled_severities:
            return
        self.beginFilterChange()
        self._enabled_severities = new_value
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

    def problem_from_proxy_index(
        self,
        proxy_index: QModelIndex | QPersistentModelIndex,
    ) -> WorkspaceProblem | None:
        """
        Map `proxy_index` back to its underlying `WorkspaceProblem`, if a leaf.

        Parameters
        ----------
        proxy_index : QModelIndex | QPersistentModelIndex
            Index belonging to this proxy model.

        Returns
        -------
        WorkspaceProblem | None
            Backing diagnostic, or ``None`` for invalid indices or group rows.
        """
        if not proxy_index.isValid():
            return None
        source_index = self.mapToSource(proxy_index)
        if not source_index.isValid():
            return None
        raw = source_index.data(ProblemDataRole.PROBLEM)
        return raw if isinstance(raw, WorkspaceProblem) else None

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """Accept leaf rows matching active filters; groups rely on recursion."""
        source_model = cast(QAbstractItemModel | None, self.sourceModel())
        if source_model is None:
            return False
        source_index = source_model.index(source_row, 0, source_parent)
        if not source_index.isValid():
            return False

        if bool(source_index.data(ProblemDataRole.IS_GROUP)):
            # Recursive filtering keeps group rows iff a child leaf matches.
            return False

        raw_problem = source_index.data(ProblemDataRole.PROBLEM)
        if not isinstance(raw_problem, WorkspaceProblem):
            return False

        if (
            self._enabled_categories is not None
            and raw_problem.category not in self._enabled_categories
        ):
            return False
        if (
            self._enabled_severities is not None
            and raw_problem.severity not in self._enabled_severities
        ):
            return False
        if not self._normalized_query:
            return True
        return self._matches_query(raw_problem)

    def _matches_query(self, problem: WorkspaceProblem) -> bool:
        """Return whether `problem` matches the current substring/glob query."""
        haystack_parts = (
            problem.message.casefold(),
            problem.file_path.replace("/", "\\").casefold(),
            problem.symbol_name.casefold(),
            format_problem_category(problem.category).casefold(),
            " ".join(problem.block_path).casefold(),
        )
        if self._is_glob:
            return any(
                fnmatch.fnmatchcase(part, self._normalized_query)
                for part in haystack_parts
            )
        return any(self._normalized_query in part for part in haystack_parts)


__all__ = [
    "PROBLEM_CATEGORY_LABELS",
    "ProblemColumn",
    "ProblemDataRole",
    "ProblemsFilterProxyModel",
    "ProblemsTreeModel",
    "format_problem_category",
    "format_problem_severity",
]
