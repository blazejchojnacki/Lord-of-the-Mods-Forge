"""
@file src/lotm_forge/ui/dialogs/find_symbol_dialog.py
@brief Unified live-filtering symbol picker for workspace navigation.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import QEvent, QObject, Qt, Slot
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.workspace import SymbolKind, WorkspaceSymbolItem

_KIND_LABELS: dict[SymbolKind, str] = {
    SymbolKind.CONSTRUCT: "Construct",
    SymbolKind.DEFINE: "#define",
    SymbolKind.STR_KEY: ".str Key",
    SymbolKind.INCLUDE_FILE: ".inc File",
}
_KIND_CHIP_SPECS: tuple[tuple[str, SymbolKind | None], ...] = (
    ("All", None),
    ("Constructs", SymbolKind.CONSTRUCT),
    ("#define", SymbolKind.DEFINE),
    (".str Keys", SymbolKind.STR_KEY),
    (".inc Files", SymbolKind.INCLUDE_FILE),
)
_MAX_DISPLAYED_RESULTS = 500


class SymbolAction(StrEnum):
    """Requested action returned when accepting `FindSymbolDialog`."""

    GO_TO_DEFINITION = "go_to_definition"
    FIND_REFERENCES = "find_references"


@dataclass(frozen=True, slots=True)
class FindSymbolResult:
    """
    Selection and action returned by `FindSymbolDialog`.

    Attributes
    ----------
    symbol : WorkspaceSymbolItem
        Chosen workspace symbol record.
    action : SymbolAction
        Whether to jump to the definition or trace all references.
    """

    symbol: WorkspaceSymbolItem
    action: SymbolAction


def score_symbol_match(
    item: WorkspaceSymbolItem,
    query: str,
) -> tuple[int, str, str] | None:
    """
    Score how closely `item` matches `query` for deterministic ranking.

    Parameters
    ----------
    item : WorkspaceSymbolItem
        Indexed symbol candidate.
    query : str
        Raw user search string.

    Returns
    -------
    tuple[int, str, str] | None
        Sortable ``(tier, name_key, file_key)`` tuple where lower tiers rank
        higher (0 exact, 1 prefix, 2 substring in name, 3 qualifier/path), or
        ``None`` when `item` does not match.
    """
    needle = query.strip().casefold()
    name_key = item.name.casefold()
    file_key = item.file_path.casefold()
    if not needle:
        return (0, name_key, file_key)
    if name_key == needle:
        return (0, name_key, file_key)
    if name_key.startswith(needle):
        return (1, name_key, file_key)
    if needle in name_key:
        return (2, name_key, file_key)
    qualifier_key = item.qualifier.casefold()
    if needle in qualifier_key or needle in file_key:
        return (3, name_key, file_key)
    return None


def _format_symbol_row(item: WorkspaceSymbolItem) -> str:
    """Format a `WorkspaceSymbolItem` for display in the picker list."""
    kind_label = _KIND_LABELS.get(item.kind, item.kind.value)
    qualifier = f" ({item.qualifier})" if item.qualifier else ""
    location = (
        f"{item.file_path}:{item.line}" if item.line is not None else item.file_path
    )
    return f"[{kind_label}] {item.name}{qualifier} — {location}"


class FindSymbolDialog(QDialog):
    """
    Modal quick-pick dialog filtering indexed workspace symbols live.

    Parameters
    ----------
    symbols : Sequence[WorkspaceSymbolItem]
        All indexed symbol items for the active workspace.
    initial_query : str, default=""
        Optional initial filter text.
    initial_kind : SymbolKind | None, default=None
        Optional initial symbol kind filter (`None` shows all kinds).
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(
        self,
        symbols: Sequence[WorkspaceSymbolItem],
        *,
        initial_query: str = "",
        initial_kind: SymbolKind | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find Symbol / References")
        self.resize(680, 460)

        self._symbols: tuple[WorkspaceSymbolItem, ...] = tuple(symbols)
        self._active_kind: SymbolKind | None = initial_kind
        self._chosen_action: SymbolAction = SymbolAction.GO_TO_DEFINITION
        self._kind_buttons: dict[SymbolKind | None, QPushButton] = {}

        self._build_ui()
        self.set_kind_filter(initial_kind)
        if initial_query:
            self._search_input.setText(initial_query)
        else:
            self._refresh_results()
        self._search_input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    @property
    def search_input(self) -> QLineEdit:
        """Symbol filter `QLineEdit` input."""
        return self._search_input

    @property
    def results_list(self) -> QListWidget:
        """Filtered symbol candidates `QListWidget`."""
        return self._results_list

    @property
    def count_label(self) -> QLabel:
        """Result count summary label."""
        return self._count_label

    @property
    def go_to_definition_button(self) -> QPushButton:
        """Accept button triggering `SymbolAction.GO_TO_DEFINITION`."""
        return self._goto_button

    @property
    def find_references_button(self) -> QPushButton:
        """Accept button triggering `SymbolAction.FIND_REFERENCES`."""
        return self._refs_button

    @property
    def visible_count(self) -> int:
        """Number of symbol rows currently displayed in the list."""
        return self._results_list.count()

    def kind_button(self, kind: SymbolKind | None) -> QPushButton:
        """
        Return the filter chip button for `kind` (``None`` for **All**).

        Parameters
        ----------
        kind : SymbolKind | None
            Symbol kind key.

        Returns
        -------
        QPushButton
            Checkable kind filter chip.
        """
        return self._kind_buttons[kind]

    def set_kind_filter(self, kind: SymbolKind | None) -> None:
        """
        Select the active symbol kind filter and refresh visible candidates.

        Parameters
        ----------
        kind : SymbolKind | None
            Symbol kind to show, or ``None`` to show all kinds.
        """
        self._active_kind = kind
        button = self._kind_buttons.get(kind)
        if button is not None:
            button.blockSignals(True)
            try:
                button.setChecked(True)
            finally:
                button.blockSignals(False)
        self._refresh_results()

    def selected_symbol(self) -> WorkspaceSymbolItem | None:
        """
        Return the currently selected `WorkspaceSymbolItem`, or ``None``.

        Returns
        -------
        WorkspaceSymbolItem | None
            Selected symbol record, or ``None`` when the list is empty/unselected.
        """
        item: QListWidgetItem | None = self._results_list.currentItem()
        if item is None:
            return None
        raw = item.data(Qt.ItemDataRole.UserRole)
        return raw if isinstance(raw, WorkspaceSymbolItem) else None

    def selected_result(self) -> FindSymbolResult | None:
        """
        Return the chosen `FindSymbolResult` when a symbol is selected.

        Returns
        -------
        FindSymbolResult | None
            Selected symbol paired with the chosen `SymbolAction`, or ``None``.
        """
        symbol = self.selected_symbol()
        if symbol is None:
            return None
        return FindSymbolResult(symbol=symbol, action=self._chosen_action)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Allow Up/Down navigation in the results list from the search box."""
        if (
            watched is self._search_input
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
        ):
            count = self._results_list.count()
            if count > 0:
                if event.key() == Qt.Key.Key_Down:
                    next_row = min(count - 1, self._results_list.currentRow() + 1)
                    self._results_list.setCurrentRow(next_row)
                    return True
                if event.key() == Qt.Key.Key_Up:
                    prev_row = max(0, self._results_list.currentRow() - 1)
                    self._results_list.setCurrentRow(prev_row)
                    return True
        return super().eventFilter(watched, event)

    def _build_ui(self) -> None:
        """Build the search box, kind filter chips, results list, and buttons."""
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(8)

        self._search_input = QLineEdit(self)
        self._search_input.setPlaceholderText(
            "Type a construct, #define, .str key, or .inc filename...",
        )
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_query_changed)
        self._search_input.installEventFilter(self)
        root_layout.addWidget(self._search_input)

        chips_row = QHBoxLayout()
        chips_row.setContentsMargins(0, 0, 0, 0)
        chips_row.setSpacing(4)
        self._kind_group = QButtonGroup(self)
        self._kind_group.setExclusive(True)
        for label, kind in _KIND_CHIP_SPECS:
            btn = QPushButton(label, self)
            btn.setObjectName("problemChipButton")
            btn.setCheckable(True)
            btn.clicked.connect(
                lambda _checked=False, target=kind: self.set_kind_filter(target),
            )
            self._kind_group.addButton(btn)
            self._kind_buttons[kind] = btn
            chips_row.addWidget(btn)
        chips_row.addStretch(1)
        self._count_label = QLabel("0 symbol(s)", self)
        chips_row.addWidget(self._count_label)
        root_layout.addLayout(chips_row)

        self._results_list = QListWidget(self)
        self._results_list.setAlternatingRowColors(True)
        self._results_list.currentRowChanged.connect(self._on_selection_changed)
        self._results_list.itemDoubleClicked.connect(self._on_item_double_clicked)
        root_layout.addWidget(self._results_list, stretch=1)

        buttons_row = QHBoxLayout()
        buttons_row.setContentsMargins(0, 0, 0, 0)
        buttons_row.addStretch(1)

        self._goto_button = QPushButton("Go to Definition", self)
        self._goto_button.setDefault(True)
        self._goto_button.clicked.connect(self._on_goto_clicked)

        self._refs_button = QPushButton("Find All References", self)
        self._refs_button.clicked.connect(self._on_refs_clicked)

        cancel_button = QPushButton("Cancel", self)
        cancel_button.clicked.connect(self.reject)

        buttons_row.addWidget(self._goto_button)
        buttons_row.addWidget(self._refs_button)
        buttons_row.addWidget(cancel_button)
        root_layout.addLayout(buttons_row)

    def _refresh_results(self) -> None:
        """Re-score, sort, and populate matching symbol rows."""
        query = self._search_input.text()
        ranked: list[tuple[tuple[int, str, str], WorkspaceSymbolItem]] = []
        for item in self._symbols:
            if self._active_kind is not None and item.kind != self._active_kind:
                continue
            score = score_symbol_match(item, query)
            if score is not None:
                ranked.append((score, item))

        ranked.sort(key=lambda pair: (pair[0], pair[1].kind.value))
        total = len(ranked)
        displayed = ranked[:_MAX_DISPLAYED_RESULTS]

        self._results_list.clear()
        for _score, item in displayed:
            row_item = QListWidgetItem(_format_symbol_row(item))
            row_item.setData(Qt.ItemDataRole.UserRole, item)
            self._results_list.addItem(row_item)

        if displayed:
            self._results_list.setCurrentRow(0)
        self._update_action_buttons()

        if total > len(displayed):
            self._count_label.setText(
                f"Showing {len(displayed)} of {total} symbol(s)",
            )
        else:
            self._count_label.setText(f"{total} symbol(s)")

    def _update_action_buttons(self) -> None:
        """Enable accept buttons only when a valid symbol row is selected."""
        has_selection = self.selected_symbol() is not None
        self._goto_button.setEnabled(has_selection)
        self._refs_button.setEnabled(has_selection)

    @Slot(str)
    def _on_query_changed(self, _text: str) -> None:
        """Refresh symbol candidates on each keystroke."""
        self._refresh_results()

    @Slot(int)
    def _on_selection_changed(self, _row: int) -> None:
        """Toggle accept buttons when list selection changes."""
        self._update_action_buttons()

    @Slot()
    def _on_goto_clicked(self) -> None:
        """Accept the dialog requesting jump-to-definition."""
        if self.selected_symbol() is None:
            return
        self._chosen_action = SymbolAction.GO_TO_DEFINITION
        self.accept()

    @Slot()
    def _on_refs_clicked(self) -> None:
        """Accept the dialog requesting a full reference trace."""
        if self.selected_symbol() is None:
            return
        self._chosen_action = SymbolAction.FIND_REFERENCES
        self.accept()

    @Slot(QListWidgetItem)
    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        """Double-clicking a symbol immediately jumps to its definition."""
        self._results_list.setCurrentItem(item)
        self._on_goto_clicked()


__all__ = [
    "FindSymbolDialog",
    "FindSymbolResult",
    "SymbolAction",
    "score_symbol_match",
]
