"""
@file src/lotm_forge/ui/views/previews/text_preview.py
@brief Zero-disk read-only text preview widget with encoding fallback.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QLabel,
    QPlainTextEdit,
    QScrollBar,
    QVBoxLayout,
    QWidget,
)

from lotm_forge.core.session import ArchiveEntryInfo, PreviewPayload
from lotm_forge.ui.models.archive_tree_model import format_byte_size

from ..preview_registry import BasePreviewWidget

DEFAULT_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".cfg",
        ".csv",
        ".fx",
        ".glsl",
        ".hlsl",
        ".inc",
        ".ini",
        ".json",
        ".log",
        ".lua",
        ".md",
        ".py",
        ".str",
        ".txt",
        ".wnd",
        ".xml",
    },
)


def decode_preview_text(data: bytes) -> tuple[str, str]:
    """
    Decode archive entry bytes into text using SAGE-friendly encoding fallbacks.

    Parameters
    ----------
    data : bytes
        Raw entry bytes to decode.

    Returns
    -------
    tuple[str, str]
        Pair of ``(decoded_text, encoding_label)`` with embedded NUL bytes
        replaced by ``U+FFFD`` so Qt text controls never truncate content.

    Examples
    --------
    >>> decode_preview_text(b"Damage = 50")
    ('Damage = 50', 'UTF-8')
    """
    if data.startswith(b"\xef\xbb\xbf"):
        text = data.decode("utf-8-sig", errors="replace")
        return text.replace("\x00", "\ufffd"), "UTF-8 (BOM)"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
        return text.replace("\x00", "\ufffd"), "UTF-16"

    try:
        text = data.decode("utf-8")
        return text.replace("\x00", "\ufffd"), "UTF-8"
    except UnicodeDecodeError:
        pass

    try:
        text = data.decode("cp1252")
        return text.replace("\x00", "\ufffd"), "Windows-1252"
    except UnicodeDecodeError:
        text = data.decode("latin-1")
        return text.replace("\x00", "\ufffd"), "Latin-1"


class TextPreviewWidget(BasePreviewWidget):
    """
    Read-only monospace text viewer for `.ini`, `.inc`, `.str`, and text entries.

    Parameters
    ----------
    parent : QWidget | None, default=None
        Optional parent widget.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._header_label = QLabel(self)
        self._header_label.setObjectName("previewHeaderLabel")
        self._header_label.setWordWrap(True)

        self._banner_label = QLabel(self)
        self._banner_label.setObjectName("previewTruncationBanner")
        self._banner_label.setWordWrap(True)
        self._banner_label.setVisible(False)

        self._editor = QPlainTextEdit(self)
        self._editor.setReadOnly(True)
        self._editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont),
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._header_label)
        layout.addWidget(self._banner_label)
        layout.addWidget(self._editor, stretch=1)

    @property
    def editor(self) -> QPlainTextEdit:
        """Underlying read-only text editor widget."""
        return self._editor

    @property
    def header_text(self) -> str:
        """Current metadata header text displayed above the preview."""
        return self._header_label.text()

    @property
    def preview_text(self) -> str:
        """Plain text currently shown inside the read-only editor."""
        return self._editor.toPlainText()

    @property
    def truncation_banner_visible(self) -> bool:
        """Whether the truncation notice banner is currently visible."""
        return not self._banner_label.isHidden()

    def display_payload(
        self,
        entry: ArchiveEntryInfo,
        payload: PreviewPayload,
    ) -> None:
        """Decode and display a text entry payload."""
        text, encoding = decode_preview_text(payload.data)
        self._header_label.setText(
            f"{entry.name}  |  {format_byte_size(payload.total_size)}  |  {encoding}",
        )
        if payload.truncated:
            self._banner_label.setText(
                f"Preview truncated: showing first "
                f"{format_byte_size(len(payload.data))} "
                f"of {format_byte_size(payload.total_size)}.",
            )
            self._banner_label.setVisible(True)
        else:
            self._banner_label.clear()
            self._banner_label.setVisible(False)

        self._editor.setPlainText(text)

    def vertical_scroll_bar(self) -> QScrollBar | None:
        """Return the text editor's vertical scrollbar for diff sync scrolling."""
        return self._editor.verticalScrollBar()

    def clear_preview(self) -> None:
        """Clear displayed text, header, and truncation notice."""
        self._header_label.clear()
        self._banner_label.clear()
        self._banner_label.setVisible(False)
        self._editor.clear()


__all__ = [
    "DEFAULT_TEXT_EXTENSIONS",
    "TextPreviewWidget",
    "decode_preview_text",
]
