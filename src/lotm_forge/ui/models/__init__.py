"""
@file src/lotm_forge/ui/models/__init__.py
@brief Qt item models and filter/sort proxies for BIG archive workspaces.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from .archive_tree_model import (
    ArchiveColumn,
    ArchiveDataRole,
    ArchiveFilterProxyModel,
    ArchiveTreeModel,
    format_byte_size,
    format_node_type,
)
from .diff_table_model import (
    DiffColumn,
    DiffDataRole,
    DiffFilterProxyModel,
    DiffTableModel,
    format_signed_byte_delta,
)
from .ini_ast_model import (
    INI_NODE_MIME_TYPE,
    NODE_KIND_ROLE,
    NODE_PATH_ROLE,
    IniAstColumn,
    IniAstFilterProxyModel,
    IniAstModel,
)
from .str_table_model import (
    STR_DUPLICATE_ROLE,
    STR_SNAPSHOT_ROLE,
    StrColumn,
    StrFilterProxyModel,
    StrTableModel,
)

__all__ = [
    "INI_NODE_MIME_TYPE",
    "NODE_KIND_ROLE",
    "NODE_PATH_ROLE",
    "STR_DUPLICATE_ROLE",
    "STR_SNAPSHOT_ROLE",
    "ArchiveColumn",
    "ArchiveDataRole",
    "ArchiveFilterProxyModel",
    "ArchiveTreeModel",
    "DiffColumn",
    "DiffDataRole",
    "DiffFilterProxyModel",
    "DiffTableModel",
    "IniAstColumn",
    "IniAstFilterProxyModel",
    "IniAstModel",
    "StrColumn",
    "StrFilterProxyModel",
    "StrTableModel",
    "format_byte_size",
    "format_node_type",
    "format_signed_byte_delta",
]
