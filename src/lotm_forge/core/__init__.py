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
    IniError,
    IniIOError,
    IniParseForgeError,
    IniSecurityForgeError,
    IniValidationError,
    OperationCancelledError,
    SettingsError,
    StrDocumentError,
    StrIOError,
    StrParseForgeError,
    StrSecurityForgeError,
    StrValidationError,
)
from .format_options import (
    FormatPreset,
    IniFormatOptionsSpec,
    StrFormatOptionsSpec,
)
from .ini_document import (
    MAX_INI_FILE_SIZE,
    IniDiagnosticInfo,
    IniDocumentSession,
    IniNodeKind,
    IniNodeSnapshot,
    IniPreviewSnapshot,
    IniTreeItem,
    build_ini_preview_snapshot,
)
from .ini_schema import (
    AllowedDelimiterSpec,
    IniSchemaValidator,
    NodePath,
    SchemaTreeNodeProtocol,
    parse_allowed_delimiter_token,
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
)
from .pipeline import (
    ArchiveOrigin,
    DiskOrigin,
    DocumentOrigin,
    StagedEntry,
    StagedPatchStore,
    export_staged_archive,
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
from .str_document import (
    MAX_STR_FILE_SIZE,
    StrDocumentSession,
    StrEntrySnapshot,
    StrPreviewSnapshot,
    build_str_preview_snapshot,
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
    "MAX_INI_FILE_SIZE",
    "MAX_PREVIEW_MAX_HEX_BYTES",
    "MAX_PREVIEW_MAX_TEXT_BYTES",
    "MAX_RECENT_FILES",
    "MAX_STR_FILE_SIZE",
    "MIN_PREVIEW_MAX_HEX_BYTES",
    "MIN_PREVIEW_MAX_TEXT_BYTES",
    "AllowedDelimiterSpec",
    "AppSettings",
    "ArchiveEntryInfo",
    "ArchiveError",
    "ArchiveFormatError",
    "ArchiveIOError",
    "ArchiveNotFoundError",
    "ArchiveOrigin",
    "ArchiveSecurityError",
    "ArchiveSessionProtocol",
    "ArchiveValidationError",
    "BigArchiveSession",
    "BigDiffService",
    "BigOverlaySession",
    "DiffEntryInfo",
    "DiffStatus",
    "DiffSummary",
    "DiskOrigin",
    "DocumentOrigin",
    "ForgeError",
    "FormatPreset",
    "IniDiagnosticInfo",
    "IniDocumentSession",
    "IniError",
    "IniFormatOptionsSpec",
    "IniIOError",
    "IniNodeKind",
    "IniNodeSnapshot",
    "IniParseForgeError",
    "IniPreviewSnapshot",
    "IniSchemaValidator",
    "IniSecurityForgeError",
    "IniTreeItem",
    "IniValidationError",
    "NodePath",
    "OperationCancelledError",
    "OverlaySessionProtocol",
    "OverwriteEntryInfo",
    "PreviewPayload",
    "ProgressCallback",
    "ProgressInfo",
    "SchemaTreeNodeProtocol",
    "SettingsError",
    "SettingsStore",
    "StagedEntry",
    "StagedPatchStore",
    "StrDocumentError",
    "StrDocumentSession",
    "StrEntrySnapshot",
    "StrFormatOptionsSpec",
    "StrIOError",
    "StrParseForgeError",
    "StrPreviewSnapshot",
    "StrSecurityForgeError",
    "StrValidationError",
    "TreeNode",
    "WritePathGuard",
    "WriteTargetKind",
    "build_archive_tree",
    "build_ini_preview_snapshot",
    "build_str_preview_snapshot",
    "compare_archives",
    "create_delta_patch",
    "export_staged_archive",
    "get_app_data_dir",
    "get_logs_dir",
    "is_path_inside",
    "is_same_or_nested_path",
    "iter_node_files",
    "normalize_path_key",
    "normalize_virtual_path",
    "normalized_path_parts",
    "pack_directory",
    "parse_allowed_delimiter_token",
    "resolve_path",
]
