"""
@file src/lotm_forge/ui/views/previews/ini_preview.py
@brief Structured read-only INI/INC preview widget with outline and highlighting.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollBar,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.errors import ForgeError
from lotm_forge.core.ini_document import (
    IniNodeKind,
    IniPreviewSnapshot,
    IniTreeItem,
    build_ini_preview_snapshot,
)
from lotm_forge.core.session import ArchiveEntryInfo, PreviewPayload
from lotm_forge.ui.models.archive_tree_model import format_byte_size

from ..preview_registry import BasePreviewWidget
from .sage_highlighter import SageIniHighlighter
from .text_preview import decode_preview_text

INI_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".ini", ".inc"})
_MAX_OUTLINE_ITEMS = 2_000


def prepare_ini_preview(
    entry: ArchiveEntryInfo,
    payload: PreviewPayload,
) -> IniPreviewSnapshot:
    """
    Build an `IniPreviewSnapshot` off the UI thread with safe fallback on parse error.

    Parameters
    ----------
    entry : ArchiveEntryInfo
        Metadata for the selected virtual archive entry.
    payload : PreviewPayload
        Memory-capped byte payload read from the archive session.

    Returns
    -------
    IniPreviewSnapshot
        Pre-parsed snapshot, or a raw-text fallback snapshot if parsing fails.
    """
    try:
        return build_ini_preview_snapshot(
            entry.name,
            payload.data,
            truncated=payload.truncated,
        )
    except ForgeError:
        raw_text, encoding = decode_preview_text(payload.data)
        return IniPreviewSnapshot(
            file_name=entry.name,
            schemas=(),
            start_level=0,
            block_count=0,
            include_count=0,
            define_count=0,
            script_count=0,
            diagnostics=(),
            source_encoding=encoding,
            formatted_text=raw_text,
            raw_text=raw_text,
            tree_root=IniTreeItem(
                kind=IniNodeKind.BLOCK,
                label=entry.name,
            ),
            truncated=payload.truncated,
        )


def _populate_outline_tree(
    tree_widget: QTreeWidget,
    root: IniTreeItem,
) -> None:
    """Populate `tree_widget` with up to `_MAX_OUTLINE_ITEMS` mirror tree nodes."""
    tree_widget.clear()
    added = 0
    stack: list[tuple[IniTreeItem, QTreeWidgetItem | None]] = [
        (child, None) for child in reversed(root.children)
    ]
    while stack and added < _MAX_OUTLINE_ITEMS:
        node, parent_widget = stack.pop()
        if node.kind == IniNodeKind.COMMENT:
            continue
        item = QTreeWidgetItem([node.label])
        if parent_widget is None:
            tree_widget.addTopLevelItem(item)
        else:
            parent_widget.addChild(item)
        added += 1
        if node.children:
            for child in reversed(node.children):
                stack.append((child, item))
    tree_widget.expandToDepth(1)


class IniPreviewWidget(BasePreviewWidget):
    """
    Structured read-only preview widget for SAGE `.ini` and `.inc` archive entries.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_entry: ArchiveEntryInfo | None = None
        self._current_snapshot: IniPreviewSnapshot | None = None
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

        self._outline_btn = QPushButton("Outline", self)
        self._outline_btn.setCheckable(True)
        self._outline_btn.setChecked(False)
        self._outline_btn.toggled.connect(self._on_outline_toggled)

        self._open_editor_btn = QPushButton("Open in Editor...", self)
        self._open_editor_btn.setObjectName("openInEditorButton")
        self._open_editor_btn.setEnabled(False)
        self._open_editor_btn.clicked.connect(self._on_open_in_editor_clicked)

        toolbar.addWidget(self._raw_btn)
        toolbar.addWidget(self._formatted_btn)
        toolbar.addWidget(self._outline_btn)
        toolbar.addStretch(1)
        toolbar.addWidget(self._open_editor_btn)

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setChildrenCollapsible(False)

        self._outline_tree = QTreeWidget(self._splitter)
        self._outline_tree.setHeaderHidden(True)
        self._outline_tree.setVisible(False)

        self._editor = QPlainTextEdit(self._splitter)
        self._editor.setReadOnly(True)
        self._editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )
        self._highlighter = SageIniHighlighter(self._editor.document())

        self._splitter.addWidget(self._outline_tree)
        self._splitter.addWidget(self._editor)
        self._splitter.setStretchFactor(0, 1)
        self._splitter.setStretchFactor(1, 3)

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
        """Whether the preview is currently showing formatted AST output."""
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
    def outline_visible(self) -> bool:
        """Whether the collapsible outline tree pane is currently visible."""
        return not self._outline_tree.isHidden()

    @property
    def diagnostic_count(self) -> int:
        """Number of diagnostics reported in the displayed snapshot."""
        if self._current_snapshot is None:
            return 0
        return len(self._current_snapshot.diagnostics)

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
        """Build an `IniPreviewSnapshot` synchronously and render it."""
        snapshot = prepare_ini_preview(entry, payload)
        self.display_prepared(entry, payload, snapshot)

    def display_prepared(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
        prepared: object | None,
    ) -> None:
        """Render a pre-parsed `IniPreviewSnapshot` (or build one if absent)."""
        snapshot = (
            prepared
            if isinstance(prepared, IniPreviewSnapshot)
            else prepare_ini_preview(entry, payload)
        )
        self._current_entry = entry
        self._current_snapshot = snapshot

        parts = [
            entry.name,
            format_byte_size(payload.total_size),
            snapshot.source_encoding,
        ]
        if not snapshot.truncated:
            if snapshot.schemas:
                parts.append(f"Schema: {', '.join(snapshot.schemas)}")
            block_word = "block" if snapshot.block_count == 1 else "blocks"
            counts = [f"{snapshot.block_count} {block_word}"]
            if snapshot.include_count:
                counts.append(f"{snapshot.include_count} #include")
            if snapshot.define_count:
                counts.append(f"{snapshot.define_count} #define")
            if snapshot.script_count:
                script_word = "script" if snapshot.script_count == 1 else "scripts"
                counts.append(f"{snapshot.script_count} {script_word}")
            parts.append(", ".join(counts))
            if snapshot.diagnostics:
                diag_word = (
                    "diagnostic" if len(snapshot.diagnostics) == 1 else "diagnostics"
                )
                parts.append(f"{len(snapshot.diagnostics)} {diag_word}")
        self._header_label.setText("  |  ".join(parts))

        if payload.truncated or snapshot.truncated:
            self._banner_label.setText(
                f"Preview truncated: showing first "
                f"{format_byte_size(len(payload.data))} "
                f"of {format_byte_size(payload.total_size)}. "
                "AST parsing skipped — open in editor to inspect full file.",
            )
            self._banner_label.setVisible(True)
            self._formatted_mode = False
            self._raw_btn.setChecked(True)
            self._formatted_btn.setChecked(False)
            self._formatted_btn.setEnabled(False)
            self._outline_btn.setChecked(False)
            self._outline_btn.setEnabled(False)
            self._outline_tree.clear()
            self._outline_tree.setVisible(False)
        else:
            self._banner_label.clear()
            self._banner_label.setVisible(False)
            self._formatted_btn.setEnabled(True)
            self._outline_btn.setEnabled(True)
            _populate_outline_tree(self._outline_tree, snapshot.tree_root)
            self._outline_tree.setVisible(self._outline_btn.isChecked())

        self._open_editor_btn.setVisible(self._show_open_in_editor)
        self._open_editor_btn.setEnabled(True)
        self._refresh_editor_text()

    def clear_preview(self) -> None:
        """Reset all displayed state, outline items, and text content."""
        self._current_entry = None
        self._current_snapshot = None
        self._formatted_mode = False
        self._raw_btn.setChecked(True)
        self._formatted_btn.setChecked(False)
        self._formatted_btn.setEnabled(False)
        self._outline_btn.setChecked(False)
        self._outline_btn.setEnabled(False)
        self._outline_tree.clear()
        self._outline_tree.setVisible(False)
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
        """Switch displayed text to formatted AST output when available."""
        if self._current_snapshot is None or self._current_snapshot.truncated:
            self._formatted_btn.setChecked(False)
            return
        self._formatted_mode = True
        self._raw_btn.setChecked(False)
        self._formatted_btn.setChecked(True)
        self._refresh_editor_text()

    @Slot(bool)
    def _on_outline_toggled(self, checked: bool) -> None:
        """Show or hide the collapsible structural outline tree."""
        can_show = (
            checked
            and self._current_snapshot is not None
            and not self._current_snapshot.truncated
        )
        self._outline_tree.setVisible(can_show)

    @Slot()
    def _on_open_in_editor_clicked(self) -> None:
        """Emit `open_in_editor_requested` for the currently previewed entry."""
        if self._current_entry is not None:
            self.open_in_editor_requested.emit(self._current_entry)


__all__ = [
    "INI_PREVIEW_EXTENSIONS",
    "IniPreviewWidget",
    "prepare_ini_preview",
]
