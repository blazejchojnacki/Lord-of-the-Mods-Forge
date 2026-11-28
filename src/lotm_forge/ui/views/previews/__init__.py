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
    Create the standard `PreviewRegistry` with text and binary hex viewers.

    Parameters
    ----------
    max_text_bytes : int, default=DEFAULT_PREVIEW_MAX_TEXT_BYTES
        Memory cap in bytes for text previews.
    max_hex_bytes : int, default=DEFAULT_PREVIEW_MAX_HEX_BYTES
        Memory cap in bytes for fallback binary hex previews.

    Returns
    -------
    PreviewRegistry
        Configured preview registry ready for `ArchiveTab`.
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
    )
    registry = PreviewRegistry(fallback=hex_reg)
    registry.register(text_reg)
    return registry


__all__ = [
    "DEFAULT_TEXT_EXTENSIONS",
    "HexPreviewWidget",
    "TextPreviewWidget",
    "create_default_preview_registry",
    "decode_preview_text",
    "format_hex_dump",
]
