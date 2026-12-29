"""
@file src/lotm_forge/ui/views/workspace_tab.py
@brief Structural protocol unifying all MainWindow workspace tab widgets.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from PySide6.QtGui import QUndoStack

from lotm_forge.core.session import ArchiveSessionProtocol


@runtime_checkable
class WorkspaceTabProtocol(Protocol):
    """
    Common lifecycle and chrome contract implemented by all workspace tabs.

    Implemented by `ArchiveTab`, `OverlayTab`, `DiffTab`, `WorkspaceFolderTab`,
    `IniEditorTab`, and `StrEditorTab` so `MainWindow` can coordinate tab titles,
    themes, dirty state, undo stacks, and teardown uniformly.
    """

    @property
    def tab_title(self) -> str:
        """Short title displayed on the `QTabWidget` tab bar."""
        ...

    @property
    def tab_tooltip(self) -> str:
        """Detailed tooltip describing the workspace origin."""
        ...

    @property
    def is_dirty(self) -> bool:
        """Whether this tab currently has unsaved/unstaged modifications."""
        ...

    def owned_sessions(self) -> tuple[ArchiveSessionProtocol, ...]:
        """Return archive/overlay sessions owned by this tab for lease cleanup."""
        ...

    def cancel_pending_work(self) -> None:
        """Cooperatively cancel any in-flight background jobs started by this tab."""
        ...

    def undo_stack(self) -> QUndoStack | None:
        """Return this tab's `QUndoStack` if editable, or ``None``."""
        ...

    def set_theme(self, theme: str) -> None:
        """Update live theme-sensitive child widgets (e.g., syntax highlighters)."""
        ...


__all__ = ["WorkspaceTabProtocol"]
