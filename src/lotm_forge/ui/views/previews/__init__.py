"""
@file src/lotm_forge/ui/views/previews/__init__.py
@brief Built-in entry preview widgets and default PreviewRegistry factory.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from lotm_forge.core.settings import (
    DEFAULT_PREVIEW_MAX_HEX_BYTES,
    DEFAULT_PREVIEW_MAX_TEXT_BYTES,
)

from ..preview_registry import PreviewRegistration, PreviewRegistry
from .hex_preview import HexPreviewWidget, format_hex_dump
from .ini_preview import (
    INI_PREVIEW_EXTENSIONS,
    IniPreviewWidget,
    prepare_ini_preview,
)
from .sage_highlighter import SageIniHighlighter
from .str_preview import (
    STR_PREVIEW_EXTENSIONS,
    StrPreviewWidget,
    prepare_str_preview,
)
from .text_preview import (
    DEFAULT_TEXT_EXTENSIONS,
    TextPreviewWidget,
    decode_preview_text,
)


def create_default_preview_registry(
    *,
    max_text_bytes: int = DEFAULT_PREVIEW_MAX_TEXT_BYTES,
    max_hex_bytes: int = DEFAULT_PREVIEW_MAX_HEX_BYTES,
) -> PreviewRegistry:
    """
    Create the standard `PreviewRegistry` with INI/INC, STR, text, and hex viewers.

    Parameters
    ----------
    max_text_bytes : int, default=DEFAULT_PREVIEW_MAX_TEXT_BYTES
        Memory cap in bytes for text, INI/INC, and STR previews.
    max_hex_bytes : int, default=DEFAULT_PREVIEW_MAX_HEX_BYTES
        Memory cap in bytes for fallback binary hex previews.

    Returns
    -------
    PreviewRegistry
        Configured preview registry ready for `ArchiveTab` and `DiffTab`.
    """
    hex_reg = PreviewRegistration(
        viewer_id="hex",
        display_name="Hex Viewer",
        extensions=frozenset(),
        max_bytes=max_hex_bytes,
        factory=HexPreviewWidget,
        priority=0,
    )
    text_reg = PreviewRegistration(
        viewer_id="text",
        display_name="Text Viewer",
        extensions=DEFAULT_TEXT_EXTENSIONS,
        max_bytes=max_text_bytes,
        factory=TextPreviewWidget,
        priority=0,
        supports_text_diff=True,
        uses_text_limit=True,
    )
    ini_reg = PreviewRegistration(
        viewer_id="ini",
        display_name="INI/INC Viewer",
        extensions=INI_PREVIEW_EXTENSIONS,
        max_bytes=max_text_bytes,
        factory=IniPreviewWidget,
        priority=10,
        supports_text_diff=True,
        uses_text_limit=True,
        prepare_preview=prepare_ini_preview,
    )
    str_reg = PreviewRegistration(
        viewer_id="str",
        display_name="STR Localization Viewer",
        extensions=STR_PREVIEW_EXTENSIONS,
        max_bytes=max_text_bytes,
        factory=StrPreviewWidget,
        priority=10,
        supports_text_diff=True,
        uses_text_limit=True,
        prepare_preview=prepare_str_preview,
    )
    registry = PreviewRegistry(fallback=hex_reg)
    registry.register(text_reg)
    registry.register(ini_reg)
    registry.register(str_reg)
    return registry


__all__ = [
    "DEFAULT_TEXT_EXTENSIONS",
    "INI_PREVIEW_EXTENSIONS",
    "STR_PREVIEW_EXTENSIONS",
    "HexPreviewWidget",
    "IniPreviewWidget",
    "SageIniHighlighter",
    "StrPreviewWidget",
    "TextPreviewWidget",
    "create_default_preview_registry",
    "decode_preview_text",
    "format_hex_dump",
    "prepare_ini_preview",
    "prepare_str_preview",
]
