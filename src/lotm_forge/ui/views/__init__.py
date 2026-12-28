"""
@file src/lotm_forge/ui/views/__init__.py
@brief Archive workspace views and pluggable entry preview registry.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .archive_tab import ArchiveTab
from .diff_tab import DiffTab, build_unified_text_diff
from .ini_editor_tab import IniEditorTab
from .overlay_tab import OverlayTab
from .preview_registry import (
    BasePreviewWidget,
    PreviewFactory,
    PreviewRegistration,
    PreviewRegistry,
)
from .previews import (
    DEFAULT_TEXT_EXTENSIONS,
    HexPreviewWidget,
    IniPreviewWidget,
    SageIniHighlighter,
    StrPreviewWidget,
    TextPreviewWidget,
    create_default_preview_registry,
    decode_preview_text,
    format_hex_dump,
)
from .str_editor_tab import StrEditorTab
from .workspace_folder_tab import WorkspaceFolderTab
from .workspace_tab import WorkspaceTabProtocol

__all__ = [
    "DEFAULT_TEXT_EXTENSIONS",
    "ArchiveTab",
    "BasePreviewWidget",
    "DiffTab",
    "HexPreviewWidget",
    "IniEditorTab",
    "IniPreviewWidget",
    "OverlayTab",
    "PreviewFactory",
    "PreviewRegistration",
    "PreviewRegistry",
    "SageIniHighlighter",
    "StrEditorTab",
    "StrPreviewWidget",
    "TextPreviewWidget",
    "WorkspaceFolderTab",
    "WorkspaceTabProtocol",
    "build_unified_text_diff",
    "create_default_preview_registry",
    "decode_preview_text",
    "format_hex_dump",
]
