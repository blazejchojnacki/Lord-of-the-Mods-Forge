"""
@file src/lotm_forge/ui/controllers/__init__.py
@brief Workflow controllers decoupling MainWindow chrome from domain jobs.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .archive_controller import ArchiveController
from .diff_controller import DiffController
from .editor_controller import EditorController
from .overlay_controller import OverlayController
from .workspace_controller import WorkspaceController, WorkspaceTab

__all__ = [
    "ArchiveController",
    "DiffController",
    "EditorController",
    "OverlayController",
    "WorkspaceController",
    "WorkspaceTab",
]
