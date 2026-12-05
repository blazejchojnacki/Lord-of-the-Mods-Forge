"""
@file src/lotm_forge/ui/dialogs/__init__.py
@brief Modal configuration dialogs for Lord of the Mods Forge.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .overlay_dialog import (
    OverlayConfigDialog,
    OverlayRequest,
    validate_overlay_paths,
)
from .pack_dialog import (
    PackDirectoryDialog,
    PackRequest,
    validate_pack_paths,
)
from .preferences_dialog import PreferencesDialog, PreferencesResult

__all__ = [
    "OverlayConfigDialog",
    "OverlayRequest",
    "PackDirectoryDialog",
    "PackRequest",
    "PreferencesDialog",
    "PreferencesResult",
    "validate_overlay_paths",
    "validate_pack_paths",
]
