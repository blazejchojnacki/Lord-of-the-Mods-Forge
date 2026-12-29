"""
@file src/lotm_forge/workers/workspace_jobs.py
@brief Background QRunnable jobs for workspace scanning, indexing, and tracing.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lotm_forge.core.errors import ArchiveNotFoundError, WorkspaceError
from lotm_forge.core.ini_document import MAX_INI_FILE_SIZE
from lotm_forge.core.overlay import BigOverlaySession
from lotm_forge.core.session import (
    ArchiveEntryInfo,
    BigArchiveSession,
    PreviewPayload,
    ProgressInfo,
)
from lotm_forge.core.str_document import MAX_STR_FILE_SIZE
from lotm_forge.core.tree_builder import TreeNode
from lotm_forge.core.workspace import (
    GameLoadOrderInfo,
    TraceReport,
    WorkspaceAnalysisSnapshot,
    WorkspaceIndexHandle,
    WorkspaceIndexService,
    WorkspaceProgressCallback,
    WorkspaceProgressInfo,
    WorkspaceScopeOptions,
    build_workspace_folder_tree,
    read_disk_preview,
    resolve_game_load_order,
)

from .archive_jobs import PreviewPrepareFn
from .job_manager import BaseJob, JobCategory

type TraceKind = Literal["construct", "str", "include", "define"]
type WorkspaceJobSource = Path | BigArchiveSession | BigOverlaySession

_MAX_RESTORE_ENTRY_BYTES = max(MAX_INI_FILE_SIZE, MAX_STR_FILE_SIZE)


def _workspace_progress_to_info(info: WorkspaceProgressInfo) -> ProgressInfo:
    """Adapt `WorkspaceProgressInfo` to `ProgressInfo` for throttled Qt signals."""
    label = f"{info.phase}: {info.current_file}" if info.current_file else info.phase
    return ProgressInfo(
        entry_name=label,
        bytes_transferred=info.files_processed,
        file_size=info.total_files,
        total_bytes_transferred=info.files_processed,
        total_archive_size=info.total_files,
    )


def _make_workspace_progress_callback(job: BaseJob) -> WorkspaceProgressCallback:
    """Build a `WorkspaceProgressCallback` wired to `job`'s cancel token/throttler."""

    def _on_progress(info: WorkspaceProgressInfo) -> bool:
        if job.cancel_token.is_cancelled:
            return False
        job.emit_progress(_workspace_progress_to_info(info))
        return True

    return _on_progress


@dataclass(frozen=True, slots=True)
class ScanWorkspaceFolderResult:
    """Result emitted by `ScanWorkspaceFolderJob` after scanning a mod folder."""

    root_dir: Path
    tree_root: TreeNode


@dataclass(frozen=True, slots=True)
class ReadDiskPreviewResult:
    """Result emitted by `ReadDiskPreviewJob` after reading a bounded prefix."""

    file_path: Path
    entry_name: str
    payload: PreviewPayload
    prepared: object | None = None


@dataclass(frozen=True, slots=True)
class IndexWorkspaceResult:
    """Result emitted by `IndexWorkspaceJob` with cached handle and analysis."""

    workspace_id: str
    generation: int
    index: WorkspaceIndexHandle
    analysis: WorkspaceAnalysisSnapshot


@dataclass(frozen=True, slots=True)
class UpdateWorkspaceEntryResult:
    """Result emitted by `UpdateWorkspaceEntryJob` after an incremental update."""

    workspace_id: str
    generation: int
    analysis: WorkspaceAnalysisSnapshot | None
    needs_full_reindex: bool = False


@dataclass(frozen=True, slots=True)
class AnalyzeWorkspaceResult:
    """Result emitted by `AnalyzeWorkspaceJob` with refreshed diagnostics."""

    workspace_id: str
    generation: int
    analysis: WorkspaceAnalysisSnapshot


@dataclass(frozen=True, slots=True)
class TraceUsageResult:
    """Result emitted by `TraceUsageJob` with symbol trace hits."""

    workspace_id: str
    generation: int
    report: TraceReport


@dataclass(frozen=True, slots=True)
class ResolveGameLoadOrderResult:
    """Result emitted by `ResolveGameLoadOrderJob` with resolved layers."""

    command: str | tuple[str, ...]
    load_order: GameLoadOrderInfo


class ScanWorkspaceFolderJob(BaseJob):
    """
    Background job scanning a disk mod workspace directory into a `TreeNode`.

    Parameters
    ----------
    root_dir : str | os.PathLike[str]
        Root mod directory on disk to scan.
    """

    def __init__(self, root_dir: str | os.PathLike[str]) -> None:
        self._root_dir = Path(root_dir)
        super().__init__(
            f"scan workspace '{self._root_dir.name or self._root_dir}'",
            category=JobCategory.USER,
        )

    @property
    def root_dir(self) -> Path:
        """Mod workspace directory targeted by this scan job."""
        return self._root_dir

    def execute(self) -> ScanWorkspaceFolderResult:
        """Scan the directory off the UI thread with cooperative cancellation."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        tree_root = build_workspace_folder_tree(
            self._root_dir,
            cancel_check=lambda: self.cancel_token.is_cancelled,
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return ScanWorkspaceFolderResult(
            root_dir=self._root_dir,
            tree_root=tree_root,
        )


class ReadDiskPreviewJob(BaseJob):
    """
    Background job reading a bounded disk preview prefix and preparing viewers.

    Parameters
    ----------
    file_path : str | os.PathLike[str]
        Regular file on disk to inspect.
    entry_name : str
        Relative virtual display name passed to `prepare_fn`.
    max_bytes : int
        Maximum prefix byte count to buffer in memory.
    entry : ArchiveEntryInfo | None, default=None
        Optional metadata record passed to `prepare_fn`; synthesized if omitted.
    prepare_fn : PreviewPrepareFn | None, default=None
        Optional pure-Python callback preparing viewer payloads off-thread.
    """

    def __init__(
        self,
        file_path: str | os.PathLike[str],
        entry_name: str,
        max_bytes: int,
        *,
        entry: ArchiveEntryInfo | None = None,
        prepare_fn: PreviewPrepareFn | None = None,
    ) -> None:
        self._file_path = Path(file_path)
        self._entry_name = entry_name
        self._max_bytes = max_bytes
        self._entry = entry
        self._prepare_fn = prepare_fn
        super().__init__(
            f"preview '{entry_name}'",
            category=JobCategory.BACKGROUND,
        )

    @property
    def entry_name(self) -> str:
        """Relative virtual entry name targeted for preview."""
        return self._entry_name

    def execute(self) -> ReadDiskPreviewResult:
        """Read up to `max_bytes` from disk and optionally run `prepare_fn`."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        payload = read_disk_preview(self._file_path, self._max_bytes)
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        prepared: object | None = None
        if self._prepare_fn is not None:
            entry_info = (
                self._entry
                if self._entry is not None
                else ArchiveEntryInfo(
                    name=self._entry_name,
                    size=payload.total_size,
                    offset=0,
                )
            )
            prepared = self._prepare_fn(entry_info, payload)
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return ReadDiskPreviewResult(
            file_path=self._file_path,
            entry_name=self._entry_name,
            payload=payload,
            prepared=prepared,
        )


class IndexWorkspaceJob(BaseJob):
    """
    Background job indexing and analyzing a disk, archive, or overlay workspace.

    When `source` is a `BigArchiveSession` or `BigOverlaySession`, `JobManager`
    holds a session lease strictly for the duration of the indexing pass.

    Parameters
    ----------
    workspace_id : str
        Stable identifier of the owning workspace tab.
    generation : int
        Monotonic generation number guarding stale result application.
    source : WorkspaceJobSource
        Disk directory, `BigArchiveSession`, or `BigOverlaySession` to index.
    scope : WorkspaceScopeOptions | None, default=None
        Optional indexing and diagnostics scope configuration.
    overrides : Mapping[str, bytes] | None, default=None
        Optional in-memory staged byte overrides snapshotted at construction.
    service : WorkspaceIndexService | None, default=None
        Optional service instance override (defaults to `WorkspaceIndexService()`).
    """

    def __init__(
        self,
        workspace_id: str,
        generation: int,
        source: WorkspaceJobSource,
        *,
        scope: WorkspaceScopeOptions | None = None,
        overrides: Mapping[str, bytes] | None = None,
        service: WorkspaceIndexService | None = None,
    ) -> None:
        self._workspace_id = workspace_id
        self._generation = generation
        self._source = source
        self._scope = scope if scope is not None else WorkspaceScopeOptions()
        self._overrides = dict(overrides) if overrides is not None else None
        self._service = service if service is not None else WorkspaceIndexService()
        leased_session: BigArchiveSession | BigOverlaySession | None
        if isinstance(source, (BigArchiveSession, BigOverlaySession)):
            leased_session = source
            label = source.source_label
        else:
            leased_session = None
            label = source.name or str(source)
        super().__init__(
            f"index workspace '{label}'",
            session=leased_session,
            category=JobCategory.USER,
        )

    @property
    def workspace_id(self) -> str:
        """Identifier of the target workspace."""
        return self._workspace_id

    @property
    def generation(self) -> int:
        """Monotonic generation captured at job creation."""
        return self._generation

    def execute(self) -> IndexWorkspaceResult:
        """Build the cached index, analyze diagnostics, and release on abort."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        progress_cb = _make_workspace_progress_callback(self)
        handle = self._service.build_index(
            self._source,
            scope=self._scope,
            overrides=self._overrides,
            progress_callback=progress_cb,
        )
        try:
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            analysis = self._service.analyze(
                handle,
                scope=self._scope,
                progress_callback=progress_cb,
            )
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        except BaseException:
            handle.release_documents()
            raise
        return IndexWorkspaceResult(
            workspace_id=self._workspace_id,
            generation=self._generation,
            index=handle,
            analysis=analysis,
        )


class UpdateWorkspaceEntryJob(BaseJob):
    """
    Background job applying an incremental entry update or unstage restoration.

    When `raw_bytes` is ``None``, the job re-reads original bytes from the
    leased `archive_session` if available. Missing base entries, truncated
    payloads, or absent sessions signal ``needs_full_reindex=True``.

    Parameters
    ----------
    workspace_id : str
        Stable identifier of the owning workspace tab.
    generation : int
        Monotonic generation number guarding stale result application.
    handle : WorkspaceIndexHandle
        Cached workspace handle owning retained AST documents.
    entry_key : str
        Virtual or workspace-relative path of the modified entry.
    raw_bytes : bytes | None
        Updated file bytes, or ``None`` to restore original archive bytes.
    scope : WorkspaceScopeOptions | None, default=None
        Optional diagnostics scope configuration.
    archive_session : BigArchiveSession | BigOverlaySession | None, default=None
        Session leased only when restoring unstaged archive/overlay bytes.
    service : WorkspaceIndexService | None, default=None
        Optional service instance override.

    Notes
    -----
    `WorkspaceIndexService.update_entry()` mutates the underlying native index
    in place. Callers must serialize this job against any concurrent read or
    write (`AnalyzeWorkspaceJob`, `TraceUsageJob`, or another update) targeting
    the same `WorkspaceIndexHandle`.
    """

    def __init__(
        self,
        workspace_id: str,
        generation: int,
        handle: WorkspaceIndexHandle,
        entry_key: str,
        raw_bytes: bytes | None,
        *,
        scope: WorkspaceScopeOptions | None = None,
        archive_session: BigArchiveSession | BigOverlaySession | None = None,
        service: WorkspaceIndexService | None = None,
    ) -> None:
        self._workspace_id = workspace_id
        self._generation = generation
        self._handle = handle
        self._entry_key = entry_key
        self._raw_bytes = bytes(raw_bytes) if raw_bytes is not None else None
        self._scope = scope if scope is not None else WorkspaceScopeOptions()
        leased_session = archive_session if self._raw_bytes is None else None
        self._archive_session = leased_session
        self._service = service if service is not None else WorkspaceIndexService()
        super().__init__(
            f"update workspace entry '{entry_key}'",
            session=leased_session,
            category=JobCategory.BACKGROUND,
        )

    @property
    def workspace_id(self) -> str:
        """Identifier of the target workspace."""
        return self._workspace_id

    @property
    def generation(self) -> int:
        """Monotonic generation captured at job creation."""
        return self._generation

    def execute(self) -> UpdateWorkspaceEntryResult:
        """Apply the incremental entry update and refresh diagnostics."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        if self._raw_bytes is None:
            if self._archive_session is None:
                return UpdateWorkspaceEntryResult(
                    workspace_id=self._workspace_id,
                    generation=self._generation,
                    analysis=None,
                    needs_full_reindex=True,
                )
            try:
                payload = self._archive_session.read_preview(
                    self._entry_key,
                    _MAX_RESTORE_ENTRY_BYTES,
                )
            except ArchiveNotFoundError:
                return UpdateWorkspaceEntryResult(
                    workspace_id=self._workspace_id,
                    generation=self._generation,
                    analysis=None,
                    needs_full_reindex=True,
                )
            if payload.truncated:
                return UpdateWorkspaceEntryResult(
                    workspace_id=self._workspace_id,
                    generation=self._generation,
                    analysis=None,
                    needs_full_reindex=True,
                )
            target_bytes = payload.data
        else:
            target_bytes = self._raw_bytes

        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        self._service.update_entry(self._handle, self._entry_key, target_bytes)
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        analysis = self._service.analyze(
            self._handle,
            scope=self._scope,
            progress_callback=_make_workspace_progress_callback(self),
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return UpdateWorkspaceEntryResult(
            workspace_id=self._workspace_id,
            generation=self._generation,
            analysis=analysis,
            needs_full_reindex=False,
        )


class AnalyzeWorkspaceJob(BaseJob):
    """
    Background job re-running diagnostics over a cached `WorkspaceIndexHandle`.

    Parameters
    ----------
    workspace_id : str
        Stable identifier of the owning workspace tab.
    generation : int
        Monotonic generation number guarding stale result application.
    handle : WorkspaceIndexHandle
        Cached workspace handle.
    scope : WorkspaceScopeOptions | None, default=None
        Updated diagnostics scope configuration.
    service : WorkspaceIndexService | None, default=None
        Optional service instance override.
    """

    def __init__(
        self,
        workspace_id: str,
        generation: int,
        handle: WorkspaceIndexHandle,
        *,
        scope: WorkspaceScopeOptions | None = None,
        service: WorkspaceIndexService | None = None,
    ) -> None:
        self._workspace_id = workspace_id
        self._generation = generation
        self._handle = handle
        self._scope = scope if scope is not None else WorkspaceScopeOptions()
        self._service = service if service is not None else WorkspaceIndexService()
        super().__init__(
            f"analyze workspace '{handle.source_label}'",
            category=JobCategory.USER,
        )

    @property
    def workspace_id(self) -> str:
        """Identifier of the target workspace."""
        return self._workspace_id

    @property
    def generation(self) -> int:
        """Monotonic generation captured at job creation."""
        return self._generation

    def execute(self) -> AnalyzeWorkspaceResult:
        """Run workspace analysis off the UI thread with cooperative cancellation."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        analysis = self._service.analyze(
            self._handle,
            scope=self._scope,
            progress_callback=_make_workspace_progress_callback(self),
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return AnalyzeWorkspaceResult(
            workspace_id=self._workspace_id,
            generation=self._generation,
            analysis=analysis,
        )


class TraceUsageJob(BaseJob):
    """
    Background job tracing constructs, `.str` keys, `#include`s, or `#define`s.

    Parameters
    ----------
    workspace_id : str
        Stable identifier of the owning workspace tab.
    generation : int
        Monotonic generation number guarding stale result application.
    handle : WorkspaceIndexHandle
        Cached workspace handle.
    kind : TraceKind
        Trace kind (``"construct"``, ``"str"``, ``"include"``, or ``"define"``).
    query : str
        Target construct name, `.str` key, `.inc` path, or macro symbol.
    block_class : str | None, default=None
        Optional construct delimiter class filter for ``"construct"`` traces.
    include_scripts : bool, default=True
        Whether to scan embedded and standalone scripts.
    transitive : bool, default=False
        Whether to resolve indirect callers for ``"include"`` traces.
    service : WorkspaceIndexService | None, default=None
        Optional service instance override.
    """

    def __init__(
        self,
        workspace_id: str,
        generation: int,
        handle: WorkspaceIndexHandle,
        kind: TraceKind,
        query: str,
        *,
        block_class: str | None = None,
        include_scripts: bool = True,
        transitive: bool = False,
        service: WorkspaceIndexService | None = None,
    ) -> None:
        self._workspace_id = workspace_id
        self._generation = generation
        self._handle = handle
        self._kind: TraceKind = kind
        self._query = query
        self._block_class = block_class
        self._include_scripts = include_scripts
        self._transitive = transitive
        self._service = service if service is not None else WorkspaceIndexService()
        super().__init__(
            f"trace {kind} '{query}'",
            category=JobCategory.USER,
        )

    @property
    def workspace_id(self) -> str:
        """Identifier of the target workspace."""
        return self._workspace_id

    @property
    def generation(self) -> int:
        """Monotonic generation captured at job creation."""
        return self._generation

    def execute(self) -> TraceUsageResult:
        """Dispatch the requested trace query over the cached workspace index."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        progress_cb = _make_workspace_progress_callback(self)
        if self._kind == "construct":
            report = self._service.trace_construct(
                self._handle,
                self._query,
                block_class=self._block_class,
                include_scripts=self._include_scripts,
                progress_callback=progress_cb,
            )
        elif self._kind == "str":
            report = self._service.trace_str(
                self._handle,
                self._query,
                include_scripts=self._include_scripts,
                progress_callback=progress_cb,
            )
        elif self._kind == "include":
            report = self._service.trace_include(
                self._handle,
                self._query,
                transitive=self._transitive,
            )
        elif self._kind == "define":
            report = self._service.trace_define(
                self._handle,
                self._query,
                include_scripts=self._include_scripts,
            )
        else:
            raise WorkspaceError(f"Unsupported trace kind: '{self._kind}'.")
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return TraceUsageResult(
            workspace_id=self._workspace_id,
            generation=self._generation,
            report=report,
        )


class ResolveGameLoadOrderJob(BaseJob):
    """
    Background job parsing a SAGE launch command into resolved override layers.

    Parameters
    ----------
    command : str | Sequence[str]
        Windows launch command line or pre-split argument sequence.
    base_game_dir : str | os.PathLike[str] | None, default=None
        Optional explicit base game installation directory.
    """

    def __init__(
        self,
        command: str | Sequence[str],
        *,
        base_game_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self._command: str | tuple[str, ...] = (
            command if isinstance(command, str) else tuple(command)
        )
        self._base_game_dir = Path(base_game_dir) if base_game_dir is not None else None
        super().__init__(
            "resolve game load order",
            category=JobCategory.USER,
        )

    def execute(self) -> ResolveGameLoadOrderResult:
        """Resolve launch command layers off the UI thread."""
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        load_order = resolve_game_load_order(
            self._command,
            base_game_dir=self._base_game_dir,
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return ResolveGameLoadOrderResult(
            command=self._command,
            load_order=load_order,
        )


__all__ = [
    "AnalyzeWorkspaceJob",
    "AnalyzeWorkspaceResult",
    "IndexWorkspaceJob",
    "IndexWorkspaceResult",
    "ReadDiskPreviewJob",
    "ReadDiskPreviewResult",
    "ResolveGameLoadOrderJob",
    "ResolveGameLoadOrderResult",
    "ScanWorkspaceFolderJob",
    "ScanWorkspaceFolderResult",
    "TraceKind",
    "TraceUsageJob",
    "TraceUsageResult",
    "UpdateWorkspaceEntryJob",
    "UpdateWorkspaceEntryResult",
    "WorkspaceJobSource",
]
