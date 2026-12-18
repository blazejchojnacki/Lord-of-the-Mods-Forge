"""
@file src/lotm_forge/ui/views/previews/str_preview.py
@brief Structured read-only `.str` localization preview widget with table toggle.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollBar,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.session import ArchiveEntryInfo, PreviewPayload
from lotm_forge.core.str_document import (
    StrEntrySnapshot,
    StrPreviewSnapshot,
    build_str_preview_snapshot,
)
from lotm_forge.ui.models.archive_tree_model import format_byte_size

from ..preview_registry import BasePreviewWidget
from .sage_highlighter import SageIniHighlighter
from .text_preview import decode_preview_text

STR_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".str"})
_MAX_PREVIEW_TABLE_ROWS = 1_000


def prepare_str_preview(
    entry: ArchiveEntryInfo,
    payload: PreviewPayload,
) -> StrPreviewSnapshot:
    """
    Build a `StrPreviewSnapshot` off the UI thread with safe fallback on parse error.

    Parameters
    ----------
    entry : ArchiveEntryInfo
        Metadata for the selected virtual archive entry.
    payload : PreviewPayload
        Memory-capped byte payload read from the archive session.

    Returns
    -------
    StrPreviewSnapshot
        Pre-parsed snapshot, or a raw-text fallback snapshot if parsing fails.
    """
    try:
        return build_str_preview_snapshot(
            entry.name,
            payload.data,
            truncated=payload.truncated,
        )
    except ForgeError:
        raw_text, encoding = decode_preview_text(payload.data)
        return StrPreviewSnapshot(
            file_name=entry.name,
            entry_count=0,
            total_top_level_items=0,
            category_counts=(),
            duplicate_keys=(),
            errors=(),
            source_encoding=encoding,
            formatted_text=raw_text,
            raw_text=raw_text,
            entries=(),
            truncated=payload.truncated,
        )


def _populate_entries_table(
    table: QTableWidget,
    entries: tuple[StrEntrySnapshot, ...],
) -> None:
    """Populate `table` with up to `_MAX_PREVIEW_TABLE_ROWS` localization entries."""
    shown = entries[:_MAX_PREVIEW_TABLE_ROWS]
    table.setRowCount(len(shown))
    for row, entry in enumerate(shown):
        table.setItem(row, 0, QTableWidgetItem(entry.category))
        table.setItem(row, 1, QTableWidgetItem(entry.identifier))
        table.setItem(row, 2, QTableWidgetItem(entry.text))


class StrPreviewWidget(BasePreviewWidget):
    """
    Structured read-only preview widget for SAGE `.str` localization entries.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_entry: ArchiveEntryInfo | None = None
        self._current_snapshot: StrPreviewSnapshot | None = None
        self._show_open_in_editor = True
        self._formatted_mode = False

        self._header_label = QLabel(self)
        self._header_label.setObjectName("previewHeaderLabel")
        self._header_label.setWordWrap(True)

        self._banner_label = QLabel(self)
        self._banner_label.setObjectName("previewTruncationBanner")
        self._banner_label.setWordWrap(True)
        self._banner_label.setVisible(False)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self._raw_btn = QPushButton("Raw", self)
        self._raw_btn.setCheckable(True)
        self._raw_btn.setChecked(True)
        self._raw_btn.clicked.connect(self._on_raw_clicked)

        self._formatted_btn = QPushButton("Formatted", self)
        self._formatted_btn.setCheckable(True)
        self._formatted_btn.setChecked(False)
        self._formatted_btn.clicked.connect(self._on_formatted_clicked)

        self._table_btn = QPushButton("Entries", self)
        self._table_btn.setCheckable(True)
        self._table_btn.setChecked(False)
        self._table_btn.toggled.connect(self._on_table_toggled)

        self._open_editor_btn = QPushButton("Open in Editor...", self)
        self._open_editor_btn.setObjectName("openInEditorButton")
        self._open_editor_btn.setEnabled(False)
        self._open_editor_btn.clicked.connect(self._on_open_in_editor_clicked)

        toolbar.addWidget(self._raw_btn)
        toolbar.addWidget(self._formatted_btn)
        toolbar.addWidget(self._table_btn)
        toolbar.addStretch(1)
        toolbar.addWidget(self._open_editor_btn)

        self._splitter = QSplitter(Qt.Orientation.Vertical, self)
        self._splitter.setChildrenCollapsible(False)

        self._entries_table = QTableWidget(0, 3, self._splitter)
        self._entries_table.setHorizontalHeaderLabels(
            ["Category", "Identifier", "Text"],
        )
        self._entries_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self._entries_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows,
        )
        self._entries_table.verticalHeader().setVisible(False)
        self._entries_table.horizontalHeader().setSectionResizeMode(
            2,
            QHeaderView.ResizeMode.Stretch,
        )
        self._entries_table.setVisible(False)

        self._editor = QPlainTextEdit(self._splitter)
        self._editor.setReadOnly(True)
        self._editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )
        self._highlighter = SageIniHighlighter(self._editor.document())

        self._splitter.addWidget(self._entries_table)
        self._splitter.addWidget(self._editor)
        self._splitter.setStretchFactor(0, 1)
        self._splitter.setStretchFactor(1, 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._header_label)
        layout.addWidget(self._banner_label)
        layout.addLayout(toolbar)
        layout.addWidget(self._splitter, stretch=1)

    @property
    def editor(self) -> QPlainTextEdit:
        """Underlying read-only highlighted text editor widget."""
        return self._editor

    @property
    def header_text(self) -> str:
        """Current structural summary header text."""
        return self._header_label.text()

    @property
    def preview_text(self) -> str:
        """Plain text currently shown inside the preview editor."""
        return self._editor.toPlainText()

    @property
    def truncation_banner_visible(self) -> bool:
        """Whether the truncation notice banner is currently visible."""
        return not self._banner_label.isHidden()

    @property
    def is_formatted_mode(self) -> bool:
        """Whether the preview is currently showing formatted STR output."""
        return self._formatted_mode

    @property
    def open_in_editor_visible(self) -> bool:
        """Whether the 'Open in Editor...' action button is visible."""
        return not self._open_editor_btn.isHidden()

    @property
    def open_in_editor_enabled(self) -> bool:
        """Whether the 'Open in Editor...' action button is enabled."""
        return self._open_editor_btn.isEnabled()

    @property
    def table_visible(self) -> bool:
        """Whether the collapsible entries table is currently visible."""
        return not self._entries_table.isHidden()

    @property
    def entry_count(self) -> int:
        """Number of parsed localization entries in the displayed snapshot."""
        if self._current_snapshot is None:
            return 0
        return self._current_snapshot.entry_count

    @property
    def duplicate_count(self) -> int:
        """Number of duplicate keys detected in the displayed snapshot."""
        if self._current_snapshot is None:
            return 0
        return len(self._current_snapshot.duplicate_keys)

    def set_theme(self, theme: str) -> None:
        """Update syntax highlighting colors for `theme`."""
        self._highlighter.set_theme(theme)

    def set_open_in_editor_visible(self, visible: bool) -> None:
        """Show or hide the 'Open in Editor...' button (hidden inside DiffTab)."""
        self._show_open_in_editor = visible
        self._open_editor_btn.setVisible(visible)

    def vertical_scroll_bar(self) -> QScrollBar | None:
        """Return the preview text editor's vertical scrollbar."""
        return self._editor.verticalScrollBar()

    def display_payload(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
    ) -> None:
        """Build a `StrPreviewSnapshot` synchronously and render it."""
        snapshot = prepare_str_preview(entry, payload)
        self.display_prepared(entry, payload, snapshot)

    def display_prepared(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
        prepared: object | None,
    ) -> None:
        """Render a pre-parsed `StrPreviewSnapshot` (or build one if absent)."""
        snapshot = (
            prepared
            if isinstance(prepared, StrPreviewSnapshot)
            else prepare_str_preview(entry, payload)
        )
        self._current_entry = entry
        self._current_snapshot = snapshot

        parts = [
            entry.name,
            format_byte_size(payload.total_size),
            snapshot.source_encoding,
        ]
        if not snapshot.truncated:
            entry_word = "entry" if snapshot.entry_count == 1 else "entries"
            cat_count = len(snapshot.category_counts)
            cat_word = "category" if cat_count == 1 else "categories"
            parts.append(
                f"{snapshot.entry_count} {entry_word} ({cat_count} {cat_word})"
            )
            if snapshot.duplicate_keys:
                dup_word = (
                    "duplicate" if len(snapshot.duplicate_keys) == 1 else "duplicates"
                )
                parts.append(f"{len(snapshot.duplicate_keys)} {dup_word}")
            if snapshot.errors:
                err_word = "warning" if len(snapshot.errors) == 1 else "warnings"
                parts.append(f"{len(snapshot.errors)} {err_word}")
        self._header_label.setText("  |  ".join(parts))

        if payload.truncated or snapshot.truncated:
            self._banner_label.setText(
                f"Preview truncated: showing first "
                f"{format_byte_size(len(payload.data))} "
                f"of {format_byte_size(payload.total_size)}. "
                "STR parsing skipped — open in editor to inspect full file.",
            )
            self._banner_label.setVisible(True)
            self._formatted_mode = False
            self._raw_btn.setChecked(True)
            self._formatted_btn.setChecked(False)
            self._formatted_btn.setEnabled(False)
            self._table_btn.setChecked(False)
            self._table_btn.setEnabled(False)
            self._entries_table.setRowCount(0)
            self._entries_table.setVisible(False)
        else:
            self._banner_label.clear()
            self._banner_label.setVisible(False)
            self._formatted_btn.setEnabled(True)
            self._table_btn.setEnabled(True)
            _populate_entries_table(self._entries_table, snapshot.entries)
            self._entries_table.setVisible(self._table_btn.isChecked())

        self._open_editor_btn.setVisible(self._show_open_in_editor)
        self._open_editor_btn.setEnabled(True)
        self._refresh_editor_text()

    def clear_preview(self) -> None:
        """Reset all displayed state, table rows, and text content."""
        self._current_entry = None
        self._current_snapshot = None
        self._formatted_mode = False
        self._raw_btn.setChecked(True)
        self._formatted_btn.setChecked(False)
        self._formatted_btn.setEnabled(False)
        self._table_btn.setChecked(False)
        self._table_btn.setEnabled(False)
        self._entries_table.setRowCount(0)
        self._entries_table.setVisible(False)
        self._open_editor_btn.setEnabled(False)
        self._header_label.clear()
        self._banner_label.clear()
        self._banner_label.setVisible(False)
        self._editor.clear()

    def _refresh_editor_text(self) -> None:
        """Update the highlighted editor buffer from the active snapshot mode."""
        if self._current_snapshot is None:
            self._editor.clear()
            return
        text = (
            self._current_snapshot.formatted_text
            if self._formatted_mode and not self._current_snapshot.truncated
            else self._current_snapshot.raw_text
        )
        self._editor.setPlainText(text)

    @Slot()
    def _on_raw_clicked(self) -> None:
        """Switch displayed text to raw decoded source."""
        self._formatted_mode = False
        self._raw_btn.setChecked(True)
        self._formatted_btn.setChecked(False)
        self._refresh_editor_text()

    @Slot()
    def _on_formatted_clicked(self) -> None:
        """Switch displayed text to formatted STR output when available."""
        if self._current_snapshot is None or self._current_snapshot.truncated:
            self._formatted_btn.setChecked(False)
            return
        self._formatted_mode = True
        self._raw_btn.setChecked(False)
        self._formatted_btn.setChecked(True)
        self._refresh_editor_text()

    @Slot(bool)
    def _on_table_toggled(self, checked: bool) -> None:
        """Show or hide the collapsible localization entries table."""
        can_show = (
            checked
            and self._current_snapshot is not None
            and not self._current_snapshot.truncated
        )
        self._entries_table.setVisible(can_show)

    @Slot()
    def _on_open_in_editor_clicked(self) -> None:
        """Emit `open_in_editor_requested` for the currently previewed entry."""
        if self._current_entry is not None:
            self.open_in_editor_requested.emit(self._current_entry)


__all__ = [
    "STR_PREVIEW_EXTENSIONS",
    "StrPreviewWidget",
    "prepare_str_preview",
]
