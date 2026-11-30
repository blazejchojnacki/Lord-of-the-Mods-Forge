"""
@file src/lotm_forge/core/__init__.py
@brief Pure-Python application core with zero Qt dependencies.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from lotm import __version__ as LOTM_VERSION

from .errors import (
    ArchiveError,
    ArchiveFormatError,
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveSecurityError,
    ArchiveValidationError,
    ForgeError,
    OperationCancelledError,
    SettingsError,
)
from .session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
    BigArchiveSession,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
    pack_directory,
)
from .settings import (
    DEFAULT_PREVIEW_MAX_HEX_BYTES,
    DEFAULT_PREVIEW_MAX_TEXT_BYTES,
    MAX_RECENT_FILES,
    AppSettings,
    SettingsStore,
    get_app_data_dir,
    get_logs_dir,
)
from .tree_builder import (
    TreeNode,
    build_archive_tree,
    iter_node_files,
    normalize_virtual_path,
)
from .write_guard import WritePathGuard, WriteTargetKind

__all__ = [
    "DEFAULT_PREVIEW_MAX_HEX_BYTES",
    "DEFAULT_PREVIEW_MAX_TEXT_BYTES",
    "LOTM_VERSION",
    "MAX_RECENT_FILES",
    "AppSettings",
    "ArchiveEntryInfo",
    "ArchiveError",
    "ArchiveFormatError",
    "ArchiveIOError",
    "ArchiveNotFoundError",
    "ArchiveSecurityError",
    "ArchiveSessionProtocol",
    "ArchiveValidationError",
    "BigArchiveSession",
    "ForgeError",
    "OperationCancelledError",
    "PreviewPayload",
    "ProgressCallback",
    "ProgressInfo",
    "SettingsError",
    "SettingsStore",
    "TreeNode",
    "WritePathGuard",
    "WriteTargetKind",
    "build_archive_tree",
    "get_app_data_dir",
    "get_logs_dir",
    "iter_node_files",
    "normalize_virtual_path",
    "pack_directory",
]
