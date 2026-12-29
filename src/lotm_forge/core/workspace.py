"""
@file src/lotm_forge/core/workspace.py
@brief Pure-Python facade over lotm.workspace indexing, diagnostics, and tracing.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from lotm.lua import available_dialects
from lotm.workspace import (
    EXTERNAL_ENTRYPOINT_CLASSES as _LOTM_EXTERNAL_ENTRYPOINT_CLASSES,
)
from lotm.workspace import (
    REFERENCEABLE_CONSTRUCT_CLASSES as _LOTM_REFERENCEABLE_CONSTRUCT_CLASSES,
)
from lotm.workspace import (
    ConstructDefinition,
    DefineDefinition,
    DuplicateConstructDiagnostic,
    DuplicateDefineDiagnostic,
    DuplicateStrDiagnostic,
    IncludeReference,
    LoadLayer,
    OverlayShadowDiagnostic,
    StrDefinition,
    WorkspaceDiagnosticReport,
    WorkspaceEntry,
    WorkspaceIndex,
    WorkspaceProgress,
    WorkspaceSource,
    analyze_workspace,
    find_define_references,
    find_include_references,
    index_workspace,
    trace_construct_usage,
    trace_str_usage,
)
from lotm.workspace import (
    resolve_game_load_order as _lotm_resolve_game_load_order,
)

from .errors import (
    OperationCancelledError,
    WorkspaceError,
    raise_translated_workspace_error,
)
from .overlay import BigOverlaySession
from .paths import resolve_path
from .session import ArchiveEntryInfo, BigArchiveSession, PreviewPayload
from .tree_builder import TreeNode, build_archive_tree

REFERENCEABLE_CONSTRUCT_CLASSES: frozenset[str] = _LOTM_REFERENCEABLE_CONSTRUCT_CLASSES
EXTERNAL_ENTRYPOINT_CLASSES: frozenset[str] = _LOTM_EXTERNAL_ENTRYPOINT_CLASSES
AVAILABLE_LUA_DIALECTS: tuple[tuple[str, str], ...] = tuple(
    (info.version, info.display_name) for info in available_dialects()
)
DEFAULT_LUA_DIALECT: str = "4.0"

_STAGING_DIR_PREFIXES: tuple[str, ...] = (".lotm-forge-", ".lotm_stg_")
_ARCHIVE_LAYER_KINDS: frozenset[str] = frozenset(
    {"base_archive", "lang_archive", "mod_archive"},
)

type WorkspaceSourceKind = Literal["disk", "archive", "overlay"]


class ProblemCategory(StrEnum):
    """Diagnostic grouping categories surfaced in workspace problem views."""

    PARSE_ERROR = "parse_error"
    UNRESOLVED_INCLUDE = "unresolved_include"
    MISSING_CONSTRUCT_REF = "missing_construct_ref"
    MISSING_STR_REF = "missing_str_ref"
    MISSING_SCRIPT_REF = "missing_script_ref"
    SCRIPT_DIAGNOSTIC = "script_diagnostic"
    ORPHAN_INCLUDE = "orphan_include"
    ORPHAN_CONSTRUCT = "orphan_construct"
    ORPHAN_STR = "orphan_str"
    DUPLICATE_CONSTRUCT = "duplicate_construct"
    DUPLICATE_DEFINE = "duplicate_define"
    DUPLICATE_STR = "duplicate_str"
    OVERLAY_SHADOW = "overlay_shadow"


class ProblemSeverity(StrEnum):
    """Severity level attached to a `WorkspaceProblem` entry."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ReferenceRole(StrEnum):
    """Role played by a `ReferenceHit` in a symbol trace result."""

    DEFINITION = "definition"
    REFERENCE = "reference"


class SymbolKind(StrEnum):
    """Symbol classification exposed by the workspace symbol picker."""

    CONSTRUCT = "construct"
    DEFINE = "define"
    STR_KEY = "str_key"
    INCLUDE_FILE = "include_file"


@dataclass(frozen=True, slots=True)
class WorkspaceEntryInfo:
    """
    Immutable snapshot describing a workspace entry across disk or archives.

    Attributes
    ----------
    key : str
        Normalized case-folded lookup key.
    path : str
        Virtual or workspace-relative display path.
    extension : str
        Lowercase file extension including the leading dot.
    disk_path : pathlib.Path | None, default=None
        Backing filesystem path for disk entries, or ``None`` for archives.
    source_archive : pathlib.Path | None, default=None
        Winning archive path for archive/overlay entries.
    override_count : int, default=0
        Number of lower-priority overlay layers shadowed by this entry.
    """

    key: str
    path: str
    extension: str
    disk_path: Path | None = None
    source_archive: Path | None = None
    override_count: int = 0


@dataclass(frozen=True, slots=True)
class WorkspaceScopeOptions:
    """
    Immutable configuration governing workspace indexing and diagnostics scope.

    Attributes
    ----------
    virtual_root : str, default=""
        Optional ``#include`` virtual root directory or archive prefix.
    filter_pattern : str, default="*"
        Glob pattern restricting indexed/analyzed files.
    include_scripts : bool, default=True
        Whether to scan embedded and standalone Lua scripts.
    include_archives : bool, default=True
        Whether disk workspace directories automatically mount nested ``.big``
        archives underneath loose files.
    lua_dialect : str, default="4.0"
        Lua dialect version string passed to `lotm.workspace`.
    orphan_construct_classes : tuple[str, ...] | None, default=None
        Optional explicit allowlist of construct classes checked for orphans.
    exclude_construct_classes : tuple[str, ...], default=()
        Construct classes excluded from orphan reporting.
    """

    virtual_root: str = ""
    filter_pattern: str = "*"
    include_scripts: bool = True
    include_archives: bool = True
    lua_dialect: str = DEFAULT_LUA_DIALECT
    orphan_construct_classes: tuple[str, ...] | None = None
    exclude_construct_classes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkspaceProgressInfo:
    """
    Framework-agnostic telemetry snapshot for workspace indexing and analysis.

    Attributes
    ----------
    current_file : str
        Workspace-relative or virtual path currently being processed.
    files_processed : int
        Number of files processed so far in `phase`.
    total_files : int
        Total number of files expected in `phase`.
    phase : str
        Current phase identifier (``"indexing"``, ``"tracing"``, ``"analyzing"``).
    """

    current_file: str
    files_processed: int
    total_files: int
    phase: str

    @property
    def percent(self) -> float:
        """Overall completion percentage clamped to ``[0.0, 100.0]``."""
        if self.total_files <= 0:
            return 0.0
        ratio = (self.files_processed / self.total_files) * 100.0
        return max(0.0, min(100.0, ratio))


type WorkspaceProgressCallback = Callable[[WorkspaceProgressInfo], bool]


@dataclass(frozen=True, slots=True)
class ConstructDeclarationInfo:
    """Immutable snapshot of a single INI/INC construct declaration."""

    property: str
    delimiter: str
    args: tuple[str, ...]
    file_path: str
    line: int
    end_line: int
    node_path: tuple[int, ...]
    block_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PropertyOverrideInfo:
    """Immutable record of a property overridden across duplicate constructs."""

    key: str
    previous_value: str
    previous_file: str
    new_value: str
    new_file: str


@dataclass(frozen=True, slots=True)
class PatchedPropertyInfo:
    """Immutable record of a property added by a later duplicate declaration."""

    key: str
    value: str
    file_path: str


@dataclass(frozen=True, slots=True)
class PatchedChildBlockInfo:
    """Immutable record of a child block patched by a duplicate declaration."""

    label: str
    file_path: str


@dataclass(frozen=True, slots=True)
class DuplicateConstructInfo:
    """Immutable snapshot describing a SAGE duplicate construct patch chain."""

    namespace: str
    name: str
    declarations: tuple[ConstructDeclarationInfo, ...]
    same_file: bool
    cross_file: bool
    effective_properties: tuple[tuple[str, str], ...]
    overridden_properties: tuple[PropertyOverrideInfo, ...]
    added_properties: tuple[PatchedPropertyInfo, ...]
    patched_child_blocks: tuple[PatchedChildBlockInfo, ...]


@dataclass(frozen=True, slots=True)
class DefineSymbolInfo:
    """Immutable snapshot of a `#define` macro definition."""

    name: str
    value: str
    raw_text: str
    source_path: str
    line: int
    node_path: tuple[int, ...]
    block_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DuplicateDefineInfo:
    """Immutable snapshot describing duplicate `#define` macro definitions."""

    name: str
    definitions: tuple[DefineSymbolInfo, ...]
    effective_value: str
    value_changed: bool
    same_file: bool
    cross_file: bool


@dataclass(frozen=True, slots=True)
class StrDefinitionInfo:
    """Immutable snapshot of a `.str` localization key definition."""

    key: str
    category: str
    identifier: str
    text: str | None
    file_path: str
    line: int
    end_line: int
    entry_index: int


@dataclass(frozen=True, slots=True)
class DuplicateStrInfo:
    """Immutable snapshot describing duplicate `.str` key definitions."""

    key: str
    definitions: tuple[StrDefinitionInfo, ...]
    effective_text: str | None
    text_changed: bool
    same_file: bool
    cross_file: bool


@dataclass(frozen=True, slots=True)
class OverlayShadowInfo:
    """Immutable snapshot describing an entry shadowed by a higher overlay layer."""

    virtual_path: str
    winning_archive: Path | None
    override_count: int


type ProblemDetailPayload = (
    DuplicateConstructInfo
    | DuplicateDefineInfo
    | DuplicateStrInfo
    | OverlayShadowInfo
    | None
)


@dataclass(frozen=True, slots=True)
class WorkspaceProblem:
    """Immutable diagnostic row displayed in workspace problem views."""

    category: ProblemCategory
    severity: ProblemSeverity
    message: str
    file_path: str
    line: int | None = None
    column: int | None = None
    node_path: tuple[int, ...] | None = None
    entry_index: int | None = None
    block_path: tuple[str, ...] = ()
    symbol_name: str = ""
    detail_payload: ProblemDetailPayload = None


@dataclass(frozen=True, slots=True)
class IncludeEdgeInfo:
    """Immutable snapshot of a `#include` directive and its resolution status."""

    source_path: str
    raw_path: str
    clean_path: str
    resolved_path: str | None
    status: str
    error: str | None
    line: int
    node_path: tuple[int, ...]
    block_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReferenceHit:
    """Immutable definition or usage record returned by workspace tracing."""

    role: ReferenceRole
    symbol_name: str
    file_path: str
    context: str
    text: str
    property_key: str | None = None
    enclosing_construct: str | None = None
    line: int | None = None
    node_path: tuple[int, ...] | None = None
    entry_index: int | None = None
    block_path: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TraceReport:
    """Immutable result of tracing a construct, `.str` key, `#include`, or `#define`."""

    query_label: str
    query_kind: str
    hits: tuple[ReferenceHit, ...]


@dataclass(frozen=True, slots=True)
class WorkspaceSymbolItem:
    """Immutable symbol record powering the unified Find Symbol dialog."""

    kind: SymbolKind
    name: str
    qualifier: str
    file_path: str
    line: int | None = None
    node_path: tuple[int, ...] | None = None
    entry_index: int | None = None
    block_path: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkspaceAnalysisSnapshot:
    """
    Immutable snapshot of a completed workspace diagnostic and symbol pass.

    Attributes
    ----------
    problems : tuple[WorkspaceProblem, ...]
        All categorized diagnostics produced by `analyze_workspace`.
    duplicate_constructs : tuple[DuplicateConstructInfo, ...]
        Detailed SAGE duplicate construct patch chains.
    category_counts : tuple[tuple[ProblemCategory, int], ...]
        Ordered `(category, count)` summary pairs.
    symbols : tuple[WorkspaceSymbolItem, ...]
        Deterministically sorted symbol index entries for quick navigation.
    """

    problems: tuple[WorkspaceProblem, ...]
    duplicate_constructs: tuple[DuplicateConstructInfo, ...]
    category_counts: tuple[tuple[ProblemCategory, int], ...]
    symbols: tuple[WorkspaceSymbolItem, ...]

    def count_for(self, category: ProblemCategory) -> int:
        """
        Return the number of recorded problems belonging to `category`.

        Parameters
        ----------
        category : ProblemCategory
            Diagnostic category to query.

        Returns
        -------
        int
            Count of matching problems (``0`` if none).
        """
        for item_cat, count in self.category_counts:
            if item_cat == category:
                return count
        return 0


@dataclass(frozen=True, slots=True)
class LoadLayerInfo:
    """Immutable snapshot of a resolved SAGE launch command load layer."""

    kind: str
    path: Path
    priority: int
    entry_count: int


@dataclass(frozen=True, slots=True)
class ResolvedFileEntryInfo:
    """Immutable winning-layer and override-chain snapshot for a virtual file."""

    key: str
    path: str
    winning_layer: LoadLayerInfo
    layers: tuple[LoadLayerInfo, ...]
    override_count: int


@dataclass(frozen=True, slots=True)
class GameLoadOrderInfo:
    """Immutable snapshot returned by `resolve_game_load_order`."""

    executable: Path | None
    base_game_dir: Path
    mod_targets: tuple[Path, ...]
    layers: tuple[LoadLayerInfo, ...]
    entries: tuple[ResolvedFileEntryInfo, ...]

    def archive_paths(self) -> tuple[Path, ...]:
        """
        Return mounted `.big` archive layer paths in ascending priority order.

        Returns
        -------
        tuple[pathlib.Path, ...]
            Archive layer paths matching archive layer kinds or ``.big`` suffix.
        """
        return tuple(
            layer.path
            for layer in self.layers
            if layer.kind in _ARCHIVE_LAYER_KINDS or layer.path.suffix.lower() == ".big"
        )


class WorkspaceIndexHandle:
    """
    Opaque pure-Python handle wrapping a cached `lotm.workspace.WorkspaceIndex`.

    Keeps `lotm.workspace` types strictly encapsulated inside `lotm_forge.core`
    while exposing safe metadata and idempotent document release.

    Notes
    -----
    `WorkspaceIndexService.update_entry()` mutates the underlying native index
    in place, so callers must coordinate single-writer access per handle.
    """

    def __init__(
        self,
        index: WorkspaceIndex,
        *,
        source_kind: WorkspaceSourceKind,
        source_label: str,
        root_path: Path | None,
        lua_dialect: str,
    ) -> None:
        self._index = index
        self._source_kind: WorkspaceSourceKind = source_kind
        self._source_label = source_label
        self._root_path = root_path
        self._lua_dialect = lua_dialect

    @property
    def source_kind(self) -> WorkspaceSourceKind:
        """Origin kind of the indexed workspace (disk, archive, or overlay)."""
        return self._source_kind

    @property
    def source_label(self) -> str:
        """Human-readable label describing the indexed workspace."""
        return self._source_label

    @property
    def root_path(self) -> Path | None:
        """Backing directory or archive path, if available."""
        return self._root_path

    @property
    def lua_dialect(self) -> str:
        """Lua dialect version used when indexing this workspace."""
        return self._lua_dialect

    @property
    def disk_root(self) -> Path | None:
        """Resolved disk root directory reported by `lotm.workspace`, if any."""
        return self._index.disk_root

    @property
    def entry_count(self) -> int:
        """Total number of workspace entries currently tracked by the index."""
        return len(self._index.entries)

    @property
    def documents_released(self) -> bool:
        """Whether retained AST documents have been released."""
        return self._index.documents_released

    def release_documents(self) -> None:
        """Release retained AST documents idempotently to reclaim memory."""
        if not self._index.documents_released:
            self._index.release_documents()


def _to_entry_info(entry: WorkspaceEntry) -> WorkspaceEntryInfo:
    """Convert a native `WorkspaceEntry` to `WorkspaceEntryInfo`."""
    return WorkspaceEntryInfo(
        key=entry.key,
        path=entry.path,
        extension=entry.extension,
        disk_path=entry.disk_path,
        source_archive=entry.source_archive,
        override_count=entry.override_count,
    )


def _to_construct_decl(defn: ConstructDefinition) -> ConstructDeclarationInfo:
    """Convert a native `ConstructDefinition` to `ConstructDeclarationInfo`."""
    return ConstructDeclarationInfo(
        property=defn.property,
        delimiter=defn.delimiter,
        args=tuple(defn.args),
        file_path=defn.source_entry.path,
        line=defn.source_line,
        end_line=defn.source_end_line,
        node_path=tuple(defn.node_path),
        block_path=tuple(defn.block_path),
    )


def _to_define_info(defn: DefineDefinition) -> DefineSymbolInfo:
    """Convert a native `DefineDefinition` to `DefineSymbolInfo`."""
    return DefineSymbolInfo(
        name=defn.name,
        value=defn.value,
        raw_text=defn.raw_text,
        source_path=defn.source_entry.path,
        line=defn.source_line,
        node_path=tuple(defn.node_path),
        block_path=tuple(defn.block_path),
    )


def _to_str_def_info(defn: StrDefinition) -> StrDefinitionInfo:
    """Convert a native `StrDefinition` to `StrDefinitionInfo`."""
    return StrDefinitionInfo(
        key=defn.key,
        category=defn.category,
        identifier=defn.identifier,
        text=defn.text,
        file_path=defn.source_entry.path,
        line=defn.source_line,
        end_line=defn.source_end_line,
        entry_index=defn.entry_index,
    )


def _to_include_edge(ref: IncludeReference) -> IncludeEdgeInfo:
    """Convert a native `IncludeReference` to `IncludeEdgeInfo`."""
    return IncludeEdgeInfo(
        source_path=ref.source_entry.path,
        raw_path=ref.raw_path,
        clean_path=ref.clean_path,
        resolved_path=(
            ref.resolved_entry.path if ref.resolved_entry is not None else None
        ),
        status=str(ref.status),
        error=ref.error,
        line=ref.source_line,
        node_path=tuple(ref.node_path),
        block_path=tuple(ref.block_path),
    )


def _to_duplicate_construct(
    diag: DuplicateConstructDiagnostic,
) -> DuplicateConstructInfo:
    """Convert a native `DuplicateConstructDiagnostic` to `DuplicateConstructInfo`."""
    return DuplicateConstructInfo(
        namespace=diag.namespace,
        name=diag.name,
        declarations=tuple(_to_construct_decl(d) for d in diag.declarations),
        same_file=diag.same_file,
        cross_file=diag.cross_file,
        effective_properties=tuple(diag.effective_properties),
        overridden_properties=tuple(
            PropertyOverrideInfo(
                key=ov.key,
                previous_value=ov.previous_value,
                previous_file=ov.previous_source.path,
                new_value=ov.new_value,
                new_file=ov.new_source.path,
            )
            for ov in diag.overridden_properties
        ),
        added_properties=tuple(
            PatchedPropertyInfo(
                key=prop.key,
                value=prop.value,
                file_path=prop.source_entry.path,
            )
            for prop in diag.added_properties
        ),
        patched_child_blocks=tuple(
            PatchedChildBlockInfo(
                label=block.label,
                file_path=block.source_entry.path,
            )
            for block in diag.patched_child_blocks
        ),
    )


def _to_duplicate_define(diag: DuplicateDefineDiagnostic) -> DuplicateDefineInfo:
    """Convert a native `DuplicateDefineDiagnostic` to `DuplicateDefineInfo`."""
    return DuplicateDefineInfo(
        name=diag.name,
        definitions=tuple(_to_define_info(d) for d in diag.definitions),
        effective_value=diag.effective_value,
        value_changed=diag.value_changed,
        same_file=diag.same_file,
        cross_file=diag.cross_file,
    )


def _to_duplicate_str(diag: DuplicateStrDiagnostic) -> DuplicateStrInfo:
    """Convert a native `DuplicateStrDiagnostic` to `DuplicateStrInfo`."""
    return DuplicateStrInfo(
        key=diag.key,
        definitions=tuple(_to_str_def_info(d) for d in diag.definitions),
        effective_text=diag.effective_text,
        text_changed=diag.text_changed,
        same_file=diag.same_file,
        cross_file=diag.cross_file,
    )


def _to_overlay_shadow(diag: OverlayShadowDiagnostic) -> OverlayShadowInfo:
    """Convert a native `OverlayShadowDiagnostic` to `OverlayShadowInfo`."""
    return OverlayShadowInfo(
        virtual_path=diag.entry.path,
        winning_archive=diag.winning_archive,
        override_count=diag.override_count,
    )


def _to_load_layer(layer: LoadLayer) -> LoadLayerInfo:
    """Convert a native `LoadLayer` to `LoadLayerInfo`."""
    return LoadLayerInfo(
        kind=str(layer.kind),
        path=Path(layer.path),
        priority=layer.priority,
        entry_count=layer.entry_count,
    )


def _make_progress_bridge(
    progress_callback: WorkspaceProgressCallback | None,
) -> tuple[Callable[[WorkspaceProgress], bool | None] | None, list[bool]]:
    """Build a native progress callback bridge paired with a cancellation flag."""
    cancel_flag = [False]
    if progress_callback is None:
        return None, cancel_flag

    def _on_progress(report: WorkspaceProgress) -> bool:
        info = WorkspaceProgressInfo(
            current_file=report.current_file,
            files_processed=report.files_processed,
            total_files=report.total_files,
            phase=str(report.phase),
        )
        if not progress_callback(info):
            cancel_flag[0] = True
            return False
        return True

    return _on_progress, cancel_flag


def resolve_game_load_order(
    command: str | Sequence[str],
    *,
    base_game_dir: str | os.PathLike[str] | None = None,
) -> GameLoadOrderInfo:
    """
    Parse a SAGE game launch command into deterministic override layers.

    Parameters
    ----------
    command : str | Sequence[str]
        Windows launch command line or pre-split argument sequence.
    base_game_dir : str | os.PathLike[str] | None, default=None
        Optional explicit base game installation directory.

    Returns
    -------
    GameLoadOrderInfo
        Ordered layer records and effective per-virtual-path winners.

    Raises
    ------
    WorkspaceError
        If the launch command is invalid or a referenced directory/archive is
        missing.
    """
    try:
        native = _lotm_resolve_game_load_order(command, base_game_dir=base_game_dir)
    except Exception as exc:
        raise_translated_workspace_error(exc, "resolve game load order")

    layers = tuple(_to_load_layer(layer) for layer in native.layers)
    entries = tuple(
        ResolvedFileEntryInfo(
            key=entry.key,
            path=entry.path,
            winning_layer=_to_load_layer(entry.winning_layer),
            layers=tuple(_to_load_layer(layer) for layer in entry.layers),
            override_count=entry.override_count,
        )
        for entry in native.entries.values()
    )
    return GameLoadOrderInfo(
        executable=Path(native.executable) if native.executable is not None else None,
        base_game_dir=Path(native.base_game_dir),
        mod_targets=tuple(Path(target) for target in native.mod_targets),
        layers=layers,
        entries=entries,
    )


def _is_skipped_dir_name(name: str) -> bool:
    """Return True if a directory name belongs to internal staging prefixes."""
    lowered = name.lower()
    return any(lowered.startswith(prefix) for prefix in _STAGING_DIR_PREFIXES)


def _is_skipped_file_name(name: str) -> bool:
    """Return True if a filename is a hidden atomic temporary file."""
    return len(name) > 5 and name.startswith(".") and name.lower().endswith(".tmp")


def build_workspace_folder_tree(
    root_dir: str | os.PathLike[str],
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> TreeNode:
    """
    Scan a disk mod workspace directory into a sorted `TreeNode` hierarchy.

    Skips staging directories (``.lotm-forge-*``, ``.lotm_stg_*``), hidden
    atomic temp files (``.*.tmp``), symlinks, and Windows NTFS directory
    junctions so traversal never escapes `root_dir` or loops infinitely.

    Parameters
    ----------
    root_dir : str | os.PathLike[str]
        Root mod directory on disk.
    cancel_check : Callable[[], bool] | None, default=None
        Optional cooperative cancellation predicate returning ``True`` to abort.

    Returns
    -------
    TreeNode
        Invisible root directory node containing the scanned workspace tree.

    Raises
    ------
    OperationCancelledError
        If `cancel_check` returns ``True`` during scanning.
    WorkspaceError
        If `root_dir` does not exist, is not a directory, or cannot be scanned.
    """
    try:
        root = resolve_path(root_dir)
    except Exception as exc:
        raise_translated_workspace_error(exc, f"scan workspace '{root_dir}'")

    if not root.exists():
        raise WorkspaceError(f"Workspace directory not found: '{root}'.")
    if not root.is_dir():
        raise WorkspaceError(f"Workspace path is not a directory: '{root}'.")

    entries: list[ArchiveEntryInfo] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        if cancel_check is not None and cancel_check():
            raise OperationCancelledError("Cancelled scanning workspace folder.")
        current_dir, rel_prefix = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for dir_entry in it:
                    if cancel_check is not None and cancel_check():
                        raise OperationCancelledError(
                            "Cancelled scanning workspace folder.",
                        )
                    name = dir_entry.name
                    try:
                        if dir_entry.is_symlink() or dir_entry.is_junction():
                            continue
                        if dir_entry.is_dir(follow_symlinks=False):
                            if _is_skipped_dir_name(name):
                                continue
                            child_prefix = (
                                f"{rel_prefix}\\{name}" if rel_prefix else name
                            )
                            stack.append((Path(dir_entry.path), child_prefix))
                            continue
                        if _is_skipped_file_name(name):
                            continue
                        st = dir_entry.stat(follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        virtual_path = f"{rel_prefix}\\{name}" if rel_prefix else name
                        entries.append(
                            ArchiveEntryInfo(
                                name=virtual_path,
                                size=st.st_size,
                                offset=0,
                            ),
                        )
                    except OSError:
                        continue
        except OperationCancelledError:
            raise
        except OSError as exc:
            raise_translated_workspace_error(exc, f"scan workspace '{root.name}'")

    return build_archive_tree(entries)


def read_disk_preview(
    file_path: str | os.PathLike[str],
    max_bytes: int,
) -> PreviewPayload:
    """
    Read up to `max_bytes` from a regular disk file via a single file descriptor.

    Parameters
    ----------
    file_path : str | os.PathLike[str]
        Path to the regular file to preview.
    max_bytes : int
        Maximum prefix byte count to buffer in memory (must be non-negative).

    Returns
    -------
    PreviewPayload
        Buffered prefix bytes, full file size, and truncation flag.

    Raises
    ------
    WorkspaceError
        If `max_bytes` is negative, `file_path` is missing or not a regular
        file, or reading fails.
    """
    if max_bytes < 0:
        raise WorkspaceError("Preview byte limit must be non-negative.")

    path = Path(file_path)
    try:
        with path.open("rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise WorkspaceError(
                    f"Preview target is not a regular file: '{path}'.",
                    str(path),
                )
            data = b"" if max_bytes == 0 else handle.read(max_bytes)
    except WorkspaceError:
        raise
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise WorkspaceError(
            f"Preview file not found: '{path}'.",
            str(exc),
        ) from exc
    except PermissionError as exc:
        is_directory = False
        with contextlib.suppress(OSError):
            is_directory = path.is_dir()
        if is_directory:
            raise WorkspaceError(
                f"Preview target is not a regular file: '{path}'.",
                str(exc),
            ) from exc
        raise_translated_workspace_error(exc, f"preview '{path.name}'")
    except OSError as exc:
        raise_translated_workspace_error(exc, f"preview '{path.name}'")

    total_size = st.st_size
    return PreviewPayload(
        data=data,
        total_size=total_size,
        truncated=total_size > len(data),
    )


def _map_diagnostic_report(
    report: WorkspaceDiagnosticReport,
) -> tuple[list[WorkspaceProblem], list[DuplicateConstructInfo]]:
    """Convert all 13 diagnostic report tuples into `WorkspaceProblem` items."""
    problems: list[WorkspaceProblem] = []
    duplicate_constructs: list[DuplicateConstructInfo] = []

    for err in report.parse_errors:
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.PARSE_ERROR,
                severity=ProblemSeverity.ERROR,
                message=err.message,
                file_path=err.entry.path,
                line=err.line,
                column=err.column,
            ),
        )

    for inc in report.unresolved_includes:
        msg = (
            f"Unresolved #include '{inc.raw_path}'"
            if not inc.error
            else f"Unresolved #include '{inc.raw_path}': {inc.error}"
        )
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.UNRESOLVED_INCLUDE,
                severity=ProblemSeverity.ERROR,
                message=msg,
                file_path=inc.source_entry.path,
                line=inc.source_line or None,
                node_path=tuple(inc.node_path),
                block_path=tuple(inc.block_path),
                symbol_name=inc.clean_path or inc.raw_path,
            ),
        )

    for mref in report.missing_construct_references:
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.MISSING_CONSTRUCT_REF,
                severity=ProblemSeverity.WARNING,
                message=(
                    f"Missing {mref.expected_class} reference '{mref.target_name}'."
                ),
                file_path=mref.source_entry.path,
                line=mref.source_line or None,
                node_path=tuple(mref.node_path),
                block_path=tuple(mref.block_path),
                symbol_name=mref.target_name,
            ),
        )

    for sref in report.missing_str_references:
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.MISSING_STR_REF,
                severity=ProblemSeverity.WARNING,
                message=f"Missing .str key '{sref.key}'.",
                file_path=sref.source_entry.path,
                line=sref.source_line or None,
                node_path=tuple(sref.node_path),
                block_path=tuple(sref.block_path),
                symbol_name=sref.key,
            ),
        )

    for scref in report.missing_script_references:
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.MISSING_SCRIPT_REF,
                severity=ProblemSeverity.WARNING,
                message=(
                    f"Missing script {scref.expected_kind} reference "
                    f"'{scref.target_name}' in {scref.callee}()."
                ),
                file_path=scref.source_entry.path,
                line=scref.line or None,
                column=scref.column or None,
                block_path=tuple(scref.block_path),
                symbol_name=scref.target_name,
            ),
        )

    for sdiag in report.script_diagnostics:
        severity = (
            ProblemSeverity.ERROR
            if sdiag.severity == "error"
            else ProblemSeverity.WARNING
        )
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.SCRIPT_DIAGNOSTIC,
                severity=severity,
                message=sdiag.message,
                file_path=sdiag.source_entry.path,
                line=sdiag.line or None,
                column=sdiag.column or None,
                block_path=tuple(sdiag.block_path),
                symbol_name=sdiag.code,
            ),
        )

    for oinc in report.orphan_includes:
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.ORPHAN_INCLUDE,
                severity=ProblemSeverity.INFO,
                message=f"Orphan include file '{oinc.path}' is never included.",
                file_path=oinc.path,
                symbol_name=oinc.path,
            ),
        )

    for ocon in report.orphan_constructs:
        name = " ".join(ocon.args) or ocon.delimiter
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.ORPHAN_CONSTRUCT,
                severity=ProblemSeverity.INFO,
                message=f"Orphan {ocon.delimiter} '{name}' is never referenced.",
                file_path=ocon.source_entry.path,
                line=ocon.source_line or None,
                node_path=tuple(ocon.node_path),
                block_path=tuple(ocon.block_path),
                symbol_name=name,
            ),
        )

    for ostr in report.orphan_str_definitions:
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.ORPHAN_STR,
                severity=ProblemSeverity.INFO,
                message=f"Orphan .str key '{ostr.key}' is never referenced.",
                file_path=ostr.source_entry.path,
                line=ostr.source_line or None,
                entry_index=ostr.entry_index,
                symbol_name=ostr.key,
            ),
        )

    for dcon in report.duplicate_constructs:
        info = _to_duplicate_construct(dcon)
        duplicate_constructs.append(info)
        first = dcon.declarations[0]
        scope_label = "cross-file" if info.cross_file else "same-file"
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.DUPLICATE_CONSTRUCT,
                severity=ProblemSeverity.INFO,
                message=(
                    f"Duplicate {info.namespace} '{info.name}' "
                    f"({len(info.declarations)} declarations, {scope_label})."
                ),
                file_path=first.source_entry.path,
                line=first.source_line or None,
                node_path=tuple(first.node_path),
                block_path=tuple(first.block_path),
                symbol_name=info.name,
                detail_payload=info,
            ),
        )

    for ddef in report.duplicate_defines:
        def_info = _to_duplicate_define(ddef)
        first_def = ddef.definitions[0]
        severity = (
            ProblemSeverity.WARNING if def_info.value_changed else ProblemSeverity.INFO
        )
        msg = (
            f"Duplicate #define '{def_info.name}' "
            f"({len(def_info.definitions)} definitions"
            + (", value changed)." if def_info.value_changed else ").")
        )
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.DUPLICATE_DEFINE,
                severity=severity,
                message=msg,
                file_path=first_def.source_entry.path,
                line=first_def.source_line or None,
                node_path=tuple(first_def.node_path),
                block_path=tuple(first_def.block_path),
                symbol_name=def_info.name,
                detail_payload=def_info,
            ),
        )

    for dstr in report.duplicate_str_definitions:
        str_info = _to_duplicate_str(dstr)
        first_str = dstr.definitions[0]
        severity = (
            ProblemSeverity.WARNING if str_info.text_changed else ProblemSeverity.INFO
        )
        msg = (
            f"Duplicate .str key '{str_info.key}' "
            f"({len(str_info.definitions)} definitions"
            + (", text changed)." if str_info.text_changed else ").")
        )
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.DUPLICATE_STR,
                severity=severity,
                message=msg,
                file_path=first_str.source_entry.path,
                line=first_str.source_line or None,
                entry_index=first_str.entry_index,
                symbol_name=str_info.key,
                detail_payload=str_info,
            ),
        )

    for shadow in report.shadowed_entries:
        sh_info = _to_overlay_shadow(shadow)
        problems.append(
            WorkspaceProblem(
                category=ProblemCategory.OVERLAY_SHADOW,
                severity=ProblemSeverity.INFO,
                message=(
                    f"Overlay entry '{sh_info.virtual_path}' overrides "
                    f"{sh_info.override_count} earlier layer(s)."
                ),
                file_path=sh_info.virtual_path,
                symbol_name=sh_info.virtual_path,
                detail_payload=sh_info,
            ),
        )

    return problems, duplicate_constructs


class WorkspaceIndexService:
    """
    Pure-Python service orchestrating `lotm.workspace` indexing, diagnostics,
    incremental updates, and symbol tracing over opaque `WorkspaceIndexHandle`s.
    """

    def build_index(
        self,
        source: str | os.PathLike[str] | BigArchiveSession | BigOverlaySession,
        *,
        scope: WorkspaceScopeOptions | None = None,
        overrides: Mapping[str, bytes] | None = None,
        progress_callback: WorkspaceProgressCallback | None = None,
    ) -> WorkspaceIndexHandle:
        """
        Index a disk directory, `BigArchiveSession`, or `BigOverlaySession`.

        Borrowed archive and overlay handles remain open after this call.

        Parameters
        ----------
        source : str | os.PathLike[str] | BigArchiveSession | BigOverlaySession
            Workspace source to index.
        scope : WorkspaceScopeOptions | None, default=None
            Optional scope settings (defaults to `WorkspaceScopeOptions()`).
        overrides : Mapping[str, bytes] | None, default=None
            Optional in-memory staged byte overrides keyed by virtual path.
        progress_callback : WorkspaceProgressCallback | None, default=None
            Optional progress/cancellation callback; return ``False`` to abort.

        Returns
        -------
        WorkspaceIndexHandle
            Opaque cached handle ready for analysis, updates, and tracing.

        Raises
        ------
        OperationCancelledError
            If `progress_callback` returns ``False``.
        WorkspaceError
            If opening or indexing the workspace fails.
        """
        opts = scope if scope is not None else WorkspaceScopeOptions()
        native_cb, cancel_flag = _make_progress_bridge(progress_callback)
        source_kind: WorkspaceSourceKind
        source_label = (
            source.source_label
            if isinstance(source, (BigArchiveSession, BigOverlaySession))
            else str(source)
        )
        root_path: Path | None
        native_source: Path | object

        try:
            if isinstance(source, BigArchiveSession):
                source_kind = "archive"
                root_path = source.source_path
                native_source = source._require_archive()
            elif isinstance(source, BigOverlaySession):
                source_kind = "overlay"
                root_path = source.source_path
                native_source = source._require_overlay()
            else:
                resolved = resolve_path(source)
                source_kind = "disk"
                source_label = resolved.name or str(resolved)
                root_path = resolved
                native_source = resolved

            virtual_root = opts.virtual_root.strip() or None
            filter_pattern = opts.filter_pattern.strip() or "*"
            with WorkspaceSource(
                native_source,
                virtual_root=virtual_root,
                overrides=overrides,
                include_archives=opts.include_archives,
            ) as ws_source:
                index = index_workspace(
                    ws_source,
                    filter_pattern=filter_pattern,
                    lua_dialect=opts.lua_dialect,
                    progress_callback=native_cb,
                    retain_documents=True,
                )
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"index workspace '{source_label}'",
                was_cancelled=cancel_flag[0],
            )

        return WorkspaceIndexHandle(
            index,
            source_kind=source_kind,
            source_label=source_label,
            root_path=root_path,
            lua_dialect=opts.lua_dialect,
        )

    def update_entry(
        self,
        handle: WorkspaceIndexHandle,
        key: str,
        raw_bytes: bytes,
    ) -> None:
        """
        Incrementally update a single workspace entry in place.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle owning retained AST documents.
        key : str
            Virtual or workspace-relative path of the modified entry.
        raw_bytes : bytes
            New raw file bytes for `key`.

        Raises
        ------
        WorkspaceError
            If documents were released, `key` is invalid, or re-parsing fails.
        """
        try:
            handle._index.update_entry(key, raw_bytes)
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"update workspace entry '{key}'",
            )

    def analyze(
        self,
        handle: WorkspaceIndexHandle,
        *,
        scope: WorkspaceScopeOptions | None = None,
        progress_callback: WorkspaceProgressCallback | None = None,
    ) -> WorkspaceAnalysisSnapshot:
        """
        Run cross-file diagnostics and symbol collection over a cached index.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        scope : WorkspaceScopeOptions | None, default=None
            Optional scope settings controlling orphan/script/filter behavior.
        progress_callback : WorkspaceProgressCallback | None, default=None
            Optional progress/cancellation callback; return ``False`` to abort.

        Returns
        -------
        WorkspaceAnalysisSnapshot
            Immutable categorized problems, patch chains, counts, and symbols.

        Raises
        ------
        OperationCancelledError
            If `progress_callback` returns ``False``.
        WorkspaceError
            If analysis fails.
        """
        opts = scope if scope is not None else WorkspaceScopeOptions()
        native_cb, cancel_flag = _make_progress_bridge(progress_callback)
        filter_pattern = opts.filter_pattern.strip() or "*"
        try:
            report = analyze_workspace(
                handle._index,
                orphan_construct_classes=opts.orphan_construct_classes,
                exclude_construct_classes=opts.exclude_construct_classes,
                include_scripts=opts.include_scripts,
                filter_pattern=filter_pattern,
                lua_dialect=opts.lua_dialect,
                progress_callback=native_cb,
            )
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"analyze workspace '{handle.source_label}'",
                was_cancelled=cancel_flag[0],
            )

        problems, duplicate_constructs = _map_diagnostic_report(report)
        counts = Counter(problem.category for problem in problems)
        category_counts = tuple(
            (cat, counts[cat]) for cat in ProblemCategory if counts[cat] > 0
        )
        symbols = self.collect_symbols(handle)
        return WorkspaceAnalysisSnapshot(
            problems=tuple(problems),
            duplicate_constructs=tuple(duplicate_constructs),
            category_counts=category_counts,
            symbols=symbols,
        )

    def trace_construct(
        self,
        handle: WorkspaceIndexHandle,
        name: str,
        *,
        block_class: str | None = None,
        include_scripts: bool = True,
        progress_callback: WorkspaceProgressCallback | None = None,
    ) -> TraceReport:
        """
        Trace definitions and references of an INI construct across the workspace.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        name : str
            Construct identifier to trace.
        block_class : str | None, default=None
            Optional delimiter class filter (e.g., ``"Weapon"``).
        include_scripts : bool, default=True
            Whether to include matches inside scripts.
        progress_callback : WorkspaceProgressCallback | None, default=None
            Optional progress/cancellation callback.

        Returns
        -------
        TraceReport
            Definitions and usage sites for `name`.
        """
        native_cb, cancel_flag = _make_progress_bridge(progress_callback)
        try:
            result = trace_construct_usage(
                handle._index,
                name,
                block_class=block_class,
                include_scripts=include_scripts,
                progress_callback=native_cb,
            )
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"trace construct '{name}'",
                was_cancelled=cancel_flag[0],
            )

        hits: list[ReferenceHit] = []
        for defn in result.definitions:
            sym = " ".join(defn.args) or defn.delimiter
            hits.append(
                ReferenceHit(
                    role=ReferenceRole.DEFINITION,
                    symbol_name=sym,
                    file_path=defn.source_entry.path,
                    context="definition",
                    text=f"{defn.delimiter} {sym}".strip(),
                    line=defn.source_line or None,
                    node_path=tuple(defn.node_path),
                    block_path=tuple(defn.block_path),
                ),
            )
        for ref in result.references:
            hits.append(
                ReferenceHit(
                    role=ReferenceRole.REFERENCE,
                    symbol_name=ref.name,
                    file_path=ref.source_entry.path,
                    context=str(ref.context),
                    text=ref.text,
                    property_key=ref.property_key,
                    enclosing_construct=ref.enclosing_construct,
                    line=ref.source_line or None,
                    node_path=tuple(ref.node_path),
                    block_path=tuple(ref.block_path),
                ),
            )
        label = f"{block_class} {name}" if block_class else name
        return TraceReport(
            query_label=label,
            query_kind="construct",
            hits=tuple(hits),
        )

    def trace_str(
        self,
        handle: WorkspaceIndexHandle,
        key: str,
        *,
        include_scripts: bool = True,
        progress_callback: WorkspaceProgressCallback | None = None,
    ) -> TraceReport:
        """
        Trace definitions and references of a `.str` localization key.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        key : str
            Combined ``CATEGORY:Identifier`` key or category name.
        include_scripts : bool, default=True
            Whether to include matches inside scripts.
        progress_callback : WorkspaceProgressCallback | None, default=None
            Optional progress/cancellation callback.

        Returns
        -------
        TraceReport
            Definitions and usage sites for `key`.
        """
        native_cb, cancel_flag = _make_progress_bridge(progress_callback)
        try:
            result = trace_str_usage(
                handle._index,
                key,
                include_scripts=include_scripts,
                progress_callback=native_cb,
            )
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"trace STR key '{key}'",
                was_cancelled=cancel_flag[0],
            )

        hits: list[ReferenceHit] = []
        for defn in result.definitions:
            hits.append(
                ReferenceHit(
                    role=ReferenceRole.DEFINITION,
                    symbol_name=defn.key,
                    file_path=defn.source_entry.path,
                    context="definition",
                    text=defn.text or "",
                    line=defn.source_line or None,
                    entry_index=defn.entry_index,
                ),
            )
        for ref in result.references:
            hits.append(
                ReferenceHit(
                    role=ReferenceRole.REFERENCE,
                    symbol_name=ref.key,
                    file_path=ref.source_entry.path,
                    context=str(ref.context),
                    text=ref.text,
                    property_key=ref.property_key,
                    enclosing_construct=ref.enclosing_construct,
                    line=ref.source_line or None,
                    node_path=tuple(ref.node_path),
                    block_path=tuple(ref.block_path),
                ),
            )
        return TraceReport(
            query_label=result.key,
            query_kind="str_key",
            hits=tuple(hits),
        )

    def trace_include(
        self,
        handle: WorkspaceIndexHandle,
        target_inc: str,
        *,
        transitive: bool = False,
    ) -> TraceReport:
        """
        Find all `#include` directives targeting `target_inc`.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        target_inc : str
            Include filename or relative virtual path.
        transitive : bool, default=False
            Whether to include indirect callers through intermediate `.inc` files.

        Returns
        -------
        TraceReport
            Include reference hits across the workspace.
        """
        try:
            refs = find_include_references(
                handle._index,
                target_inc,
                transitive=transitive,
            )
        except Exception as exc:
            raise_translated_workspace_error(exc, f"trace #include '{target_inc}'")

        hits = tuple(
            ReferenceHit(
                role=ReferenceRole.REFERENCE,
                symbol_name=ref.clean_path or ref.raw_path,
                file_path=ref.source_entry.path,
                context=f"include:{ref.status}",
                text=f'#include "{ref.raw_path}"',
                line=ref.source_line or None,
                node_path=tuple(ref.node_path),
                block_path=tuple(ref.block_path),
            )
            for ref in refs
        )
        return TraceReport(
            query_label=target_inc,
            query_kind="include",
            hits=hits,
        )

    def trace_define(
        self,
        handle: WorkspaceIndexHandle,
        symbol: str,
        *,
        include_scripts: bool = True,
    ) -> TraceReport:
        """
        Trace definitions and usages of a `#define` macro symbol.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        symbol : str
            Macro symbol name to trace.
        include_scripts : bool, default=True
            Whether to include matches inside scripts.

        Returns
        -------
        TraceReport
            Definition and reference hits for `symbol`.
        """
        try:
            defs = handle._index.preprocessor.find_define_definitions(symbol)
            refs = find_define_references(
                handle._index,
                symbol,
                include_scripts=include_scripts,
            )
        except Exception as exc:
            raise_translated_workspace_error(exc, f"trace #define '{symbol}'")

        hits: list[ReferenceHit] = [
            ReferenceHit(
                role=ReferenceRole.DEFINITION,
                symbol_name=defn.name,
                file_path=defn.source_entry.path,
                context="definition",
                text=defn.raw_text,
                line=defn.source_line or None,
                node_path=tuple(defn.node_path),
                block_path=tuple(defn.block_path),
            )
            for defn in defs
        ]
        hits.extend(
            ReferenceHit(
                role=ReferenceRole.REFERENCE,
                symbol_name=ref.symbol,
                file_path=ref.source_entry.path,
                context=str(ref.context),
                text=ref.text,
                line=ref.source_line or None,
                node_path=tuple(ref.node_path),
                block_path=tuple(ref.block_path),
            )
            for ref in refs
        )
        return TraceReport(
            query_label=symbol,
            query_kind="define",
            hits=tuple(hits),
        )

    def list_includes_for(
        self,
        handle: WorkspaceIndexHandle,
        source_path: str,
        *,
        transitive: bool = False,
    ) -> tuple[IncludeEdgeInfo, ...]:
        """
        List `#include` edges declared by `source_path`.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        source_path : str
            Workspace-relative or virtual source file path.
        transitive : bool, default=False
            Whether to follow nested includes transitively.

        Returns
        -------
        tuple[IncludeEdgeInfo, ...]
            Ordered include edge snapshots.
        """
        try:
            refs = handle._index.preprocessor.get_includes_for(
                source_path,
                transitive=transitive,
            )
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"list #includes for '{source_path}'",
            )
        return tuple(_to_include_edge(ref) for ref in refs)

    def list_defines_for(
        self,
        handle: WorkspaceIndexHandle,
        source_path: str,
    ) -> tuple[DefineSymbolInfo, ...]:
        """
        List `#define` macros declared in `source_path`.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.
        source_path : str
            Workspace-relative or virtual source file path.

        Returns
        -------
        tuple[DefineSymbolInfo, ...]
            Ordered macro definition snapshots.
        """
        try:
            defs = handle._index.preprocessor.get_defines_for(source_path)
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"list #defines for '{source_path}'",
            )
        return tuple(_to_define_info(defn) for defn in defs)

    def list_entries(
        self,
        handle: WorkspaceIndexHandle,
    ) -> tuple[WorkspaceEntryInfo, ...]:
        """
        Return immutable entry snapshots for all entries tracked by `handle`.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.

        Returns
        -------
        tuple[WorkspaceEntryInfo, ...]
            Entry metadata snapshots.
        """
        try:
            return tuple(_to_entry_info(entry) for entry in handle._index.entries)
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"list entries for '{handle.source_label}'",
            )

    def collect_symbols(
        self,
        handle: WorkspaceIndexHandle,
    ) -> tuple[WorkspaceSymbolItem, ...]:
        """
        Collect all indexed constructs, `#define`s, `.str` keys, and `.inc` files.

        Parameters
        ----------
        handle : WorkspaceIndexHandle
            Cached workspace handle.

        Returns
        -------
        tuple[WorkspaceSymbolItem, ...]
            Deterministically sorted symbol items for quick lookup.
        """
        items: list[WorkspaceSymbolItem] = []
        try:
            for defn in handle._index.constructs:
                name = " ".join(defn.args) or defn.delimiter
                items.append(
                    WorkspaceSymbolItem(
                        kind=SymbolKind.CONSTRUCT,
                        name=name,
                        qualifier=defn.delimiter,
                        file_path=defn.source_entry.path,
                        line=defn.source_line or None,
                        node_path=tuple(defn.node_path),
                        block_path=tuple(defn.block_path),
                    ),
                )
            for mdef in handle._index.preprocessor.defines:
                items.append(
                    WorkspaceSymbolItem(
                        kind=SymbolKind.DEFINE,
                        name=mdef.name,
                        qualifier=mdef.value,
                        file_path=mdef.source_entry.path,
                        line=mdef.source_line or None,
                        node_path=tuple(mdef.node_path),
                        block_path=tuple(mdef.block_path),
                    ),
                )
            for sdef in handle._index.str_definitions:
                items.append(
                    WorkspaceSymbolItem(
                        kind=SymbolKind.STR_KEY,
                        name=sdef.key,
                        qualifier=sdef.category,
                        file_path=sdef.source_entry.path,
                        line=sdef.source_line or None,
                        entry_index=sdef.entry_index,
                    ),
                )
            for entry in handle._index.entries:
                if entry.extension.lower() == ".inc":
                    items.append(
                        WorkspaceSymbolItem(
                            kind=SymbolKind.INCLUDE_FILE,
                            name=Path(entry.path.replace("\\", "/")).name,
                            qualifier=entry.path,
                            file_path=entry.path,
                        ),
                    )
        except Exception as exc:
            raise_translated_workspace_error(
                exc,
                f"collect symbols for '{handle.source_label}'",
            )
        items.sort(
            key=lambda item: (
                item.kind.value,
                item.name.lower(),
                item.file_path.lower(),
                item.line or 0,
            ),
        )
        return tuple(items)


__all__ = [
    "AVAILABLE_LUA_DIALECTS",
    "DEFAULT_LUA_DIALECT",
    "EXTERNAL_ENTRYPOINT_CLASSES",
    "REFERENCEABLE_CONSTRUCT_CLASSES",
    "ConstructDeclarationInfo",
    "DefineSymbolInfo",
    "DuplicateConstructInfo",
    "DuplicateDefineInfo",
    "DuplicateStrInfo",
    "GameLoadOrderInfo",
    "IncludeEdgeInfo",
    "LoadLayerInfo",
    "OverlayShadowInfo",
    "PatchedChildBlockInfo",
    "PatchedPropertyInfo",
    "ProblemCategory",
    "ProblemDetailPayload",
    "ProblemSeverity",
    "PropertyOverrideInfo",
    "ReferenceHit",
    "ReferenceRole",
    "ResolvedFileEntryInfo",
    "StrDefinitionInfo",
    "SymbolKind",
    "TraceReport",
    "WorkspaceAnalysisSnapshot",
    "WorkspaceEntryInfo",
    "WorkspaceIndexHandle",
    "WorkspaceIndexService",
    "WorkspaceProblem",
    "WorkspaceProgressCallback",
    "WorkspaceProgressInfo",
    "WorkspaceScopeOptions",
    "WorkspaceSourceKind",
    "WorkspaceSymbolItem",
    "build_workspace_folder_tree",
    "read_disk_preview",
    "resolve_game_load_order",
]
