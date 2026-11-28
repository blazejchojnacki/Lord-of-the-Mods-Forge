"""
@file src/lotm_forge/ui/views/previews/hex_preview.py
@brief Fallback read-only hex and ASCII dump preview widget for binary entries.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from lotm_forge.core.session import ArchiveEntryInfo, PreviewPayload
from lotm_forge.ui.models.archive_tree_model import format_byte_size

from ..preview_registry import BasePreviewWidget


def format_hex_dump(data: bytes, bytes_per_row: int = 16) -> str:
    """
    Format raw bytes as a classic offset / hexadecimal / ASCII dump table.

    Parameters
    ----------
    data : bytes
        Byte buffer to render.
    bytes_per_row : int, default=16
        Number of bytes per output line (must be at least 1).

    Returns
    -------
    str
        Formatted multi-line hex dump, or an empty-file notice when `data` is empty.

    Raises
    ------
    ValueError
        If `bytes_per_row` is less than 1.

    Examples
    --------
    >>> format_hex_dump(b"BIG4", bytes_per_row=4)
    '00000000  42 49 47 34  |BIG4|'
    """
    if bytes_per_row < 1:
        raise ValueError("bytes_per_row must be at least 1.")
    if not data:
        return "(Empty file — 0 bytes)"

    midpoint = bytes_per_row // 2 if bytes_per_row >= 8 else 0
    hex_width = bytes_per_row * 3 - 1 + (1 if midpoint else 0)
    lines: list[str] = []

    for offset in range(0, len(data), bytes_per_row):
        chunk = data[offset : offset + bytes_per_row]
        hex_parts: list[str] = []
        for idx, byte_val in enumerate(chunk):
            if midpoint and idx == midpoint:
                hex_parts.append("")
            hex_parts.append(f"{byte_val:02X}")
        hex_col = " ".join(hex_parts).ljust(hex_width)
        ascii_col = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
        lines.append(f"{offset:08X}  {hex_col}  |{ascii_col}|")

    return "\n".join(lines)


class HexPreviewWidget(BasePreviewWidget):
    """
    Read-only hexadecimal and ASCII dump viewer for binary archive entries.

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
    def header_text(self) -> str:
        """Current metadata header text displayed above the hex dump."""
        return self._header_label.text()

    @property
    def preview_text(self) -> str:
        """Hex dump text currently shown inside the read-only editor."""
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
        """Render a binary entry's byte slice as a hex and ASCII dump."""
        self._header_label.setText(
            f"{entry.name}  |  {format_byte_size(payload.total_size)}  |  "
            f"Offset 0x{entry.offset:08X}  |  Binary (Hex)",
        )
        if payload.truncated:
            self._banner_label.setText(
                f"Hex preview capped at first {format_byte_size(len(payload.data))} "
                f"of {format_byte_size(payload.total_size)}.",
            )
            self._banner_label.setVisible(True)
        else:
            self._banner_label.clear()
            self._banner_label.setVisible(False)

        self._editor.setPlainText(format_hex_dump(payload.data))

    def clear_preview(self) -> None:
        """Clear displayed hex dump, header, and truncation notice."""
        self._header_label.clear()
        self._banner_label.clear()
        self._banner_label.setVisible(False)
        self._editor.clear()


__all__ = [
    "HexPreviewWidget",
    "format_hex_dump",
]
