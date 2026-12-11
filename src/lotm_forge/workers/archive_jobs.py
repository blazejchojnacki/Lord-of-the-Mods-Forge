"""
@file src/lotm_forge/workers/archive_jobs.py
@brief Concrete background QRunnable jobs for opening, previewing, extracting,
       and packing BIG archives.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from lotm_forge.core.session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
    BigArchiveSession,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    pack_directory,
)
from lotm_forge.core.tree_builder import TreeNode, build_archive_tree

from .job_manager import DEFAULT_PROGRESS_INTERVAL_SEC, BaseJob, JobCategory


class ExtractableArchiveSession(ArchiveSessionProtocol, Protocol):
    """
    Archive session protocol supporting directory and single-entry extraction.
    """

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        """Inspect `output_dir` for existing paths that extraction would overwrite."""
        ...

    def extract(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
        create_directories: bool = True,
        safe_mode: bool = False,
    ) -> None:
        """Extract matching archive entries into `output_dir`."""
        ...

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        """Stream a single virtual entry atomically to `destination_file`."""
        ...


type SessionFactory = Callable[[Path], ExtractableArchiveSession]
type PreviewPrepareFn = Callable[[ArchiveEntryInfo, PreviewPayload], object]


class PackCallable(Protocol):
    """
    Callable protocol matching `lotm_forge.core.session.pack_directory`.
    """

    def __call__(
        self,
        source_dir: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        /,
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        """Pack `source_dir` into `output_file` and return the resolved path."""
        ...


@dataclass(frozen=True, slots=True)
class OpenArchiveResult:
    """
    Result emitted by `OpenArchiveJob` once an archive and its tree are loaded.

    Attributes
    ----------
    session : ExtractableArchiveSession
        Opened archive session ready to attach to a workspace tab.
    entries : list[ArchiveEntryInfo]
        Flat list of all indexed entries in the archive.
    tree_root : TreeNode
        Pre-built hierarchical folder/file tree for `ArchiveTreeModel`.
    """

    session: ExtractableArchiveSession
    entries: list[ArchiveEntryInfo]
    tree_root: TreeNode


@dataclass(frozen=True, slots=True)
class ReadPreviewResult:
    """
    Result emitted by `ReadPreviewJob` containing a memory-capped entry slice.

    Attributes
    ----------
    entry_name : str
        Virtual path of the previewed archive entry.
    payload : PreviewPayload
        Loaded bytes, full size, and truncation flag.
    prepared : object | None, default=None
        Optional viewer-specific pre-parsed payload computed off the UI thread.
    """

    entry_name: str
    payload: PreviewPayload
    prepared: object | None = None


@dataclass(frozen=True, slots=True)
class CheckOverwritesResult:
    """
    Result emitted by `CheckOverwritesJob` with detected destination collisions.

    Attributes
    ----------
    output_dir : pathlib.Path
        Destination directory scanned for overwrite conflicts.
    filter_pattern : str
        Glob filter evaluated during preflight (empty for full archive).
    conflicts : tuple[OverwriteEntryInfo, ...]
        Immutable collision records for existing files or directories.
    """

    output_dir: Path
    filter_pattern: str
    conflicts: tuple[OverwriteEntryInfo, ...]


@dataclass(frozen=True, slots=True)
class ExtractArchiveResult:
    """
    Result emitted by `ExtractArchiveJob` upon successful directory extraction.

    Attributes
    ----------
    output_dir : pathlib.Path
        Destination directory where files were extracted.
    filter_pattern : str
        Glob filter applied during extraction (empty for full archive).
    """

    output_dir: Path
    filter_pattern: str


@dataclass(frozen=True, slots=True)
class ExtractEntryResult:
    """
    Result emitted by `ExtractEntryJob` after writing a single entry to disk.

    Attributes
    ----------
    entry_name : str
        Virtual archive entry path that was extracted.
    destination_file : pathlib.Path
        Target file path written on disk.
    bytes_written : int
        Total number of bytes written.
    """

    entry_name: str
    destination_file: Path
    bytes_written: int


@dataclass(frozen=True, slots=True)
class PackDirectoryResult:
    """
    Result emitted by `PackDirectoryJob` after creating a BIG4 archive.

    Attributes
    ----------
    source_dir : pathlib.Path
        Source directory that was packed.
    output_file : pathlib.Path
        Resolved filesystem path of the packed ``.big`` archive.
    """

    source_dir: Path
    output_file: Path


class OpenArchiveJob(BaseJob):
    """
    Background job that opens a `.big` archive and builds its virtual tree.

    Parameters
    ----------
    file_path : str | os.PathLike[str]
        Path to the `.big` archive file to open.
    session_factory : SessionFactory | None, default=None
        Optional session constructor override (defaults to `BigArchiveSession`).
    """

    def __init__(
        self,
        file_path: str | os.PathLike[str],
        *,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self._file_path = Path(file_path)
        self._session_factory: SessionFactory = (
            session_factory if session_factory is not None else BigArchiveSession
        )
        super().__init__(f"open '{self._file_path.name}'")

    @property
    def file_path(self) -> Path:
        """Archive path targeted by this job."""
        return self._file_path

    def execute(self) -> OpenArchiveResult:
        """Open the archive, list entries, and construct the virtual folder tree."""
        session = self._session_factory(self._file_path)
        try:
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            entries = session.get_entries()
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
            tree_root = build_archive_tree(entries)
            self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        except BaseException:
            session.close()
            raise
        return OpenArchiveResult(
            session=session,
            entries=entries,
            tree_root=tree_root,
        )


class ReadPreviewJob(BaseJob):
    """
    Background job reading a memory-capped preview slice from an open session.

    Parameters
    ----------
    session : ArchiveSessionProtocol
        Open archive session to lease during the read.
    entry_name : str
        Virtual path of the entry to read.
    max_bytes : int
        Maximum number of bytes to buffer in memory.
    entry : ArchiveEntryInfo | None, default=None
        Optional metadata record passed to `prepare_fn`; synthesized if omitted.
    prepare_fn : PreviewPrepareFn | None, default=None
        Optional pure-Python callback preparing viewer data off the UI thread.
    """

    def __init__(
        self,
        session: ArchiveSessionProtocol,
        entry_name: str,
        max_bytes: int,
        *,
        entry: ArchiveEntryInfo | None = None,
        prepare_fn: PreviewPrepareFn | None = None,
    ) -> None:
        self._archive_session = session
        self._entry_name = entry_name
        self._max_bytes = max_bytes
        self._entry = entry
        self._prepare_fn = prepare_fn
        super().__init__(
            f"preview '{entry_name}'",
            session=session,
            category=JobCategory.BACKGROUND,
        )

    @property
    def entry_name(self) -> str:
        """Virtual archive entry path targeted for preview."""
        return self._entry_name

    def execute(self) -> ReadPreviewResult:
        """Read up to `max_bytes` from the leased session and optionally prepare it."""
        payload = self._archive_session.read_preview(
            self._entry_name,
            self._max_bytes,
        )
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
        return ReadPreviewResult(
            entry_name=self._entry_name,
            payload=payload,
            prepared=prepared,
        )


class CheckOverwritesJob(BaseJob):
    """
    Background preflight job scanning a destination directory for overwrites.

    Parameters
    ----------
    session : ExtractableArchiveSession
        Open archive or overlay session to lease during preflight inspection.
    output_dir : str | os.PathLike[str]
        Destination directory to check for existing files or directories.
    filter_pattern : str, default=""
        Optional glob pattern restricting which entries are evaluated.
    """

    def __init__(
        self,
        session: ExtractableArchiveSession,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> None:
        self._archive_session = session
        self._output_dir = Path(output_dir)
        self._filter_pattern = filter_pattern
        super().__init__(
            f"check overwrites for '{session.source_label}'",
            session=session,
            category=JobCategory.BACKGROUND,
        )

    def execute(self) -> CheckOverwritesResult:
        """Inspect `output_dir` for overwrite collisions against leased `session`."""
        conflicts = self._archive_session.find_overwrites(
            self._output_dir,
            filter_pattern=self._filter_pattern,
        )
        self.cancel_token.raise_if_cancelled(f"Cancelled {self.description}.")
        return CheckOverwritesResult(
            output_dir=self._output_dir,
            filter_pattern=self._filter_pattern,
            conflicts=tuple(conflicts),
        )


class ExtractArchiveJob(BaseJob):
    """
    Background job extracting all or filtered entries from an open session.

    Parameters
    ----------
    session : ExtractableArchiveSession
        Open archive session to lease during extraction.
    output_dir : str | os.PathLike[str]
        Destination directory for extracted files.
    filter_pattern : str, default=""
        Optional glob pattern restricting extracted entries.
    create_directories : bool, default=True
        Whether to create `output_dir` automatically if missing.
    safe_mode : bool, default=False
        Whether to stage files transactionally with rollback on error/cancel.
    progress_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum interval in seconds between emitted progress updates.
    clock : Callable[[], float] | None, default=None
        Optional monotonic clock override for deterministic throttling tests.
    """

    def __init__(
        self,
        session: ExtractableArchiveSession,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        create_directories: bool = True,
        safe_mode: bool = False,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._archive_session = session
        self._output_dir = Path(output_dir)
        self._filter_pattern = filter_pattern
        self._create_directories = create_directories
        self._safe_mode = safe_mode
        super().__init__(
            f"extract '{session.source_label}'",
            session=session,
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )

    def execute(self) -> ExtractArchiveResult:
        """Extract matching entries with throttled progress and cancellation."""
        self._archive_session.extract(
            self._output_dir,
            filter_pattern=self._filter_pattern,
            progress_callback=self.make_progress_callback(),
            create_directories=self._create_directories,
            safe_mode=self._safe_mode,
        )
        return ExtractArchiveResult(
            output_dir=self._output_dir,
            filter_pattern=self._filter_pattern,
        )


class ExtractEntryJob(BaseJob):
    """
    Background job streaming a single archive entry atomically to disk.

    Parameters
    ----------
    session : ExtractableArchiveSession
        Open archive session to lease during extraction.
    entry_name : str
        Virtual path of the entry to extract.
    destination_file : str | os.PathLike[str]
        Target file path on disk.
    progress_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum interval in seconds between emitted progress updates.
    clock : Callable[[], float] | None, default=None
        Optional monotonic clock override for deterministic throttling tests.
    """

    def __init__(
        self,
        session: ExtractableArchiveSession,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._archive_session = session
        self._entry_name = entry_name
        self._destination_file = Path(destination_file)
        super().__init__(
            f"extract '{entry_name}'",
            session=session,
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )

    def execute(self) -> ExtractEntryResult:
        """Stream the entry to disk with throttled progress and cancellation."""
        bytes_written = self._archive_session.extract_entry_to_file(
            self._entry_name,
            self._destination_file,
            progress_callback=self.make_progress_callback(),
        )
        return ExtractEntryResult(
            entry_name=self._entry_name,
            destination_file=self._destination_file,
            bytes_written=bytes_written,
        )


class PackDirectoryJob(BaseJob):
    """
    Background job packing a directory into an EA BIG4 archive.

    Parameters
    ----------
    source_dir : str | os.PathLike[str]
        Directory containing files to pack.
    output_file : str | os.PathLike[str]
        Destination ``.big`` archive file path.
    pack_fn : PackCallable | None, default=None
        Optional packer function override (defaults to `pack_directory`).
    progress_interval_sec : float, default=DEFAULT_PROGRESS_INTERVAL_SEC
        Minimum interval in seconds between emitted progress updates.
    clock : Callable[[], float] | None, default=None
        Optional monotonic clock override for deterministic throttling tests.
    """

    def __init__(
        self,
        source_dir: str | os.PathLike[str],
        output_file: str | os.PathLike[str],
        *,
        pack_fn: PackCallable | None = None,
        progress_interval_sec: float = DEFAULT_PROGRESS_INTERVAL_SEC,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._source_dir = Path(source_dir)
        self._output_file = Path(output_file)
        self._pack_fn: PackCallable = pack_fn if pack_fn is not None else pack_directory
        super().__init__(
            f"pack '{self._source_dir.name}' into '{self._output_file.name}'",
            progress_interval_sec=progress_interval_sec,
            clock=clock,
        )

    def execute(self) -> PackDirectoryResult:
        """Pack the directory with throttled progress and cooperative cancellation."""
        resolved_output = self._pack_fn(
            self._source_dir,
            self._output_file,
            progress_callback=self.make_progress_callback(),
        )
        return PackDirectoryResult(
            source_dir=self._source_dir,
            output_file=resolved_output,
        )


__all__ = [
    "CheckOverwritesJob",
    "CheckOverwritesResult",
    "ExtractArchiveJob",
    "ExtractArchiveResult",
    "ExtractEntryJob",
    "ExtractEntryResult",
    "ExtractableArchiveSession",
    "OpenArchiveJob",
    "OpenArchiveResult",
    "PackCallable",
    "PackDirectoryJob",
    "PackDirectoryResult",
    "PreviewPrepareFn",
    "ReadPreviewJob",
    "ReadPreviewResult",
    "SessionFactory",
]
