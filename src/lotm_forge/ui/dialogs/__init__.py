"""
@file src/lotm_forge/ui/dialogs/__init__.py
@brief Modal configuration dialogs for Lord of the Mods Forge.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .compare_dialog import (
    CompareArchivesDialog,
    CompareRequest,
    validate_compare_paths,
)
from .export_patch_dialog import (
    ExportPatchDialog,
    ExportPatchRequest,
    validate_patch_output_path,
)
from .export_staged_patch_dialog import (
    ExportStagedPatchDialog,
    ExportStagedPatchRequest,
)
from .find_symbol_dialog import (
    FindSymbolDialog,
    FindSymbolResult,
    SymbolAction,
    score_symbol_match,
)
from .format_options_dialog import FormatOptionsDialog, FormatOptionsResult
from .overlay_dialog import (
    OverlayConfigDialog,
    OverlayRequest,
    validate_overlay_paths,
)
from .overwrite_conflict_dialog import OverwriteConflictDialog
from .pack_dialog import (
    PackDirectoryDialog,
    PackRequest,
    validate_pack_paths,
)
from .preferences_dialog import PreferencesDialog, PreferencesResult
from .resolve_load_order_dialog import (
    LoadOrderAction,
    ResolveLoadOrderDialog,
    ResolveLoadOrderDialogResult,
)
from .workspace_analysis_dialog import WorkspaceAnalysisDialog

__all__ = [
    "CompareArchivesDialog",
    "CompareRequest",
    "ExportPatchDialog",
    "ExportPatchRequest",
    "ExportStagedPatchDialog",
    "ExportStagedPatchRequest",
    "FindSymbolDialog",
    "FindSymbolResult",
    "FormatOptionsDialog",
    "FormatOptionsResult",
    "LoadOrderAction",
    "OverlayConfigDialog",
    "OverlayRequest",
    "OverwriteConflictDialog",
    "PackDirectoryDialog",
    "PackRequest",
    "PreferencesDialog",
    "PreferencesResult",
    "ResolveLoadOrderDialog",
    "ResolveLoadOrderDialogResult",
    "SymbolAction",
    "WorkspaceAnalysisDialog",
    "score_symbol_match",
    "validate_compare_paths",
    "validate_overlay_paths",
    "validate_pack_paths",
    "validate_patch_output_path",
]
