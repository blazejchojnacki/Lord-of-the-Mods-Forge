"""
@file src/lotm_forge/core/__init__.py
@brief Pure-Python application core with zero Qt dependencies.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

from lotm import __version__ as LOTM_VERSION

from .diff import (
    BigDiffService,
    DiffEntryInfo,
    DiffStatus,
    DiffSummary,
    compare_archives,
    create_delta_patch,
)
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
from .overlay import (
    BigOverlaySession,
    OverlaySessionProtocol,
)
from .paths import (
    is_path_inside,
    is_same_or_nested_path,
    normalize_path_key,
    normalize_virtual_path,
    normalized_path_parts,
    resolve_path,
    validate_extract_target,
)
from .session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
    BigArchiveSession,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
    pack_directory,
)
from .settings import (
    DEFAULT_PREVIEW_MAX_HEX_BYTES,
    DEFAULT_PREVIEW_MAX_TEXT_BYTES,
    MAX_PREVIEW_MAX_HEX_BYTES,
    MAX_PREVIEW_MAX_TEXT_BYTES,
    MAX_RECENT_FILES,
    MIN_PREVIEW_MAX_HEX_BYTES,
    MIN_PREVIEW_MAX_TEXT_BYTES,
    AppSettings,
    SettingsStore,
    get_app_data_dir,
    get_logs_dir,
)
from .tree_builder import (
    TreeNode,
    build_archive_tree,
    iter_node_files,
)
from .write_guard import WritePathGuard, WriteTargetKind

__all__ = [
    "DEFAULT_PREVIEW_MAX_HEX_BYTES",
    "DEFAULT_PREVIEW_MAX_TEXT_BYTES",
    "LOTM_VERSION",
    "MAX_PREVIEW_MAX_HEX_BYTES",
    "MAX_PREVIEW_MAX_TEXT_BYTES",
    "MAX_RECENT_FILES",
    "MIN_PREVIEW_MAX_HEX_BYTES",
    "MIN_PREVIEW_MAX_TEXT_BYTES",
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
    "BigDiffService",
    "BigOverlaySession",
    "DiffEntryInfo",
    "DiffStatus",
    "DiffSummary",
    "ForgeError",
    "OperationCancelledError",
    "OverlaySessionProtocol",
    "OverwriteEntryInfo",
    "PreviewPayload",
    "ProgressCallback",
    "ProgressInfo",
    "SettingsError",
    "SettingsStore",
    "TreeNode",
    "WritePathGuard",
    "WriteTargetKind",
    "build_archive_tree",
    "compare_archives",
    "create_delta_patch",
    "get_app_data_dir",
    "get_logs_dir",
    "is_path_inside",
    "is_same_or_nested_path",
    "iter_node_files",
    "normalize_path_key",
    "normalize_virtual_path",
    "normalized_path_parts",
    "pack_directory",
    "resolve_path",
    "validate_extract_target",
]
