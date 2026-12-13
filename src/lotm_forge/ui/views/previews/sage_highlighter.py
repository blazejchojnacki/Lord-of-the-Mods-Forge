"""
@file src/lotm_forge/ui/views/previews/sage_highlighter.py
@brief Dual-theme Qt syntax highlighter for SAGE INI, INC, and STR files.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from PySide6.QtGui import (
    QColor,
    QFont,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextDocument,
)

_MAX_HIGHLIGHT_LINE_LEN = 8_192

_BLOCK_KEYWORDS: frozenset[str] = frozenset(
    {
        "addmodule",
        "animationstate",
        "armor",
        "audioevent",
        "behavior",
        "beginscript",
        "body",
        "childobject",
        "commandbutton",
        "commandset",
        "conditionstate",
        "defaultmodelconditionstate",
        "draw",
        "end",
        "endscript",
        "experiencelevel",
        "fxlist",
        "gamedata",
        "idleanimationstate",
        "inheritablemodule",
        "locomotor",
        "modelconditionstate",
        "modifierlist",
        "object",
        "objectcreationlist",
        "objectextend",
        "objectreskin",
        "playertemplate",
        "removemodule",
        "replacemodule",
        "science",
        "specialpower",
        "transitionstate",
        "upgrade",
        "weapon",
    },
)

_PREPROCESSOR_RE = re.compile(
    r"^\s*(#(?:include|define|ifdef|ifndef|else|endif))\b",
    re.IGNORECASE,
)
_STR_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+)\b")
_KEY_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.-]*)(\s*=)")
_FIRST_WORD_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.-]*)\b")
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?(?:0x[0-9A-Fa-f]+|\d+(?:\.\d+)?%?)")


@dataclass(frozen=True, slots=True)
class _HighlightPalette:
    """Theme-specific foreground colors for SAGE syntax highlighting."""

    comment: str
    preprocessor: str
    keyword: str
    property_key: str
    str_key: str
    string: str
    number: str


_DARK_PALETTE = _HighlightPalette(
    comment="#7F8C98",
    preprocessor="#C586C0",
    keyword="#569CD6",
    property_key="#9CDCFE",
    str_key="#4EC9B0",
    string="#CE9178",
    number="#B5CEA8",
)

_LIGHT_PALETTE = _HighlightPalette(
    comment="#5C6B73",
    preprocessor="#8B1E74",
    keyword="#0052A3",
    property_key="#0A5C5C",
    str_key="#0E6B47",
    string="#A31515",
    number="#166534",
)


def _make_format(
    color_hex: str, *, bold: bool = False, italic: bool = False
) -> QTextCharFormat:
    """Create a configured `QTextCharFormat` for syntax highlighting."""
    fmt = QTextCharFormat()
    fmt.setForeground(QColor(color_hex))
    if bold:
        fmt.setFontWeight(QFont.Weight.Bold)
    if italic:
        fmt.setFontItalic(True)
    return fmt


def _scan_strings_and_comment(text: str) -> tuple[list[tuple[int, int]], int | None]:
    """Locate quoted string spans and the start offset of any trailing comment."""
    strings: list[tuple[int, int]] = []
    comment_start: int | None = None
    in_quote = False
    quote_start = 0
    idx = 0
    length = len(text)

    while idx < length:
        ch = text[idx]
        if in_quote:
            if ch == "\\" and idx + 1 < length:
                idx += 2
                continue
            if ch == '"':
                strings.append((quote_start, idx - quote_start + 1))
                in_quote = False
            idx += 1
            continue

        if ch == '"':
            in_quote = True
            quote_start = idx
            idx += 1
            continue
        if ch == ";" or (ch == "/" and idx + 1 < length and text[idx + 1] == "/"):
            comment_start = idx
            break
        idx += 1

    if in_quote:
        strings.append((quote_start, length - quote_start))
    return strings, comment_start


class SageIniHighlighter(QSyntaxHighlighter):
    """
    Lightweight dual-theme syntax highlighter for BFME `.ini`, `.inc`, and `.str`.

    Parameters
    ----------
    parent : QTextDocument
        Qt text document to highlight.
    theme : str, default="dark"
        Initial theme name (``"dark"`` or ``"light"``).
    """

    def __init__(self, parent: QTextDocument, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self._theme = "light" if theme == "light" else "dark"
        self._comment_fmt = QTextCharFormat()
        self._preproc_fmt = QTextCharFormat()
        self._keyword_fmt = QTextCharFormat()
        self._key_fmt = QTextCharFormat()
        self._str_key_fmt = QTextCharFormat()
        self._string_fmt = QTextCharFormat()
        self._number_fmt = QTextCharFormat()
        self._rebuild_formats()

    @property
    def theme(self) -> str:
        """Currently active color theme (``'dark'`` or ``'light'``)."""
        return self._theme

    def set_theme(self, theme: str) -> None:
        """
        Switch syntax highlighting colors to match the active application theme.

        Parameters
        ----------
        theme : str
            Theme identifier (``"dark"`` or ``"light"``).
        """
        normalized = "light" if theme == "light" else "dark"
        if normalized == self._theme:
            return
        self._theme = normalized
        self._rebuild_formats()
        self.rehighlight()

    def _rebuild_formats(self) -> None:
        """Construct `QTextCharFormat` instances for the active palette."""
        palette = _LIGHT_PALETTE if self._theme == "light" else _DARK_PALETTE
        self._comment_fmt = _make_format(palette.comment, italic=True)
        self._preproc_fmt = _make_format(palette.preprocessor, bold=True)
        self._keyword_fmt = _make_format(palette.keyword, bold=True)
        self._key_fmt = _make_format(palette.property_key)
        self._str_key_fmt = _make_format(palette.str_key, bold=True)
        self._string_fmt = _make_format(palette.string)
        self._number_fmt = _make_format(palette.number)

    def highlightBlock(self, text: str) -> None:
        """Highlight a single text block in bounded linear time."""
        if not text:
            return
        sample = text[:_MAX_HIGHLIGHT_LINE_LEN]
        strings, comment_start = _scan_strings_and_comment(sample)
        code_end = comment_start if comment_start is not None else len(sample)
        code = sample[:code_end]

        preproc = _PREPROCESSOR_RE.match(code)
        if preproc is not None:
            self.setFormat(
                preproc.start(1),
                preproc.end(1) - preproc.start(1),
                self._preproc_fmt,
            )
        else:
            str_key = _STR_KEY_RE.match(code)
            if str_key is not None:
                self.setFormat(
                    str_key.start(1),
                    str_key.end(1) - str_key.start(1),
                    self._str_key_fmt,
                )
            else:
                first_word = _FIRST_WORD_RE.match(code)
                assign = _KEY_ASSIGN_RE.match(code)
                if (
                    first_word is not None
                    and first_word.group(1).lower() in _BLOCK_KEYWORDS
                ):
                    self.setFormat(
                        first_word.start(1),
                        first_word.end(1) - first_word.start(1),
                        self._keyword_fmt,
                    )
                elif assign is not None:
                    self.setFormat(
                        assign.start(1),
                        assign.end(1) - assign.start(1),
                        self._key_fmt,
                    )

        for num_match in _NUMBER_RE.finditer(code):
            self.setFormat(
                num_match.start(),
                num_match.end() - num_match.start(),
                self._number_fmt,
            )

        for start, count in strings:
            self.setFormat(start, count, self._string_fmt)

        if comment_start is not None:
            self.setFormat(comment_start, len(text) - comment_start, self._comment_fmt)


__all__ = ["SageIniHighlighter"]
