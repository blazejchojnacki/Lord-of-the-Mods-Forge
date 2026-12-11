"""
@file src/lotm_forge/core/session.py
@brief Pure-Python archive session facade wrapping lotm.big with error translation.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Self

from lotm.big import (
    BigArchive,
    BigArchiveError,
    BigEntry,
    BigOverwriteEntry,
    ProgressReport,
    pack,
)

from .errors import (
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveValidationError,
    OperationCancelledError,
    raise_translated_archive_error,
)
from .paths import resolve_path


@dataclass(frozen=True, slots=True)
class ArchiveEntryInfo:
    """
    Immutable metadata snapshot for a single virtual archive entry.

    Attributes
    ----------
    name : str
        Original virtual path stored inside the archive (``\\``-delimited for BIG4).
    size : int
        Entry payload size in bytes.
    offset : int
        Byte offset within the physical archive file.
    source_archive : pathlib.Path | None, default=None
        Archive providing the winning entry in a `BigOverlay`, or ``None`` for
        single-archive sessions.
    override_count : int, default=0
        Number of earlier overlay archives overridden by this entry.
    """

    name: str
    size: int
    offset: int
    source_archive: Path | None = None
    override_count: int = 0

    @property
    def extension(self) -> str:
        """Lowercase file extension including the leading dot, or ``""`` if absent."""
        normalized = self.name.replace("\\", "/")
        filename = normalized.rsplit("/", maxsplit=1)[-1]
        dot_index = filename.rfind(".")
        if dot_index <= 0:
            return ""
        return filename[dot_index:].lower()


@dataclass(frozen=True, slots=True)
class OverwriteEntryInfo:
    """
    Immutable collision record for an extraction destination already on disk.

    Attributes
    ----------
    name : str
        Virtual path of the incoming archive entry.
    size : int
        Incoming entry payload size in bytes.
    offset : int
        Byte offset of the incoming entry within its source archive.
    target_path : pathlib.Path
        Canonical destination path on disk that would be overwritten.
    existing_size : int
        Size in bytes of the existing file on disk (``0`` if directory).
    is_directory : bool
        ``True`` if `target_path` is an existing directory collision.
    """

    name: str
    size: int
    offset: int
    target_path: Path
    existing_size: int
    is_directory: bool


@dataclass(frozen=True, slots=True)
class PreviewPayload:
    """
    Memory-capped byte payload returned for zero-disk entry previews.

    Attributes
    ----------
    data : bytes
        Raw entry bytes (truncated to the requested byte cap when larger).
    total_size : int
        Full entry size in bytes inside the archive.
    truncated : bool
        ``True`` if only a prefix of the entry was loaded.
    """

    data: bytes
    total_size: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class ProgressInfo:
    """
    Framework-agnostic progress telemetry for archive extraction and packing.

    Attributes
    ----------
    entry_name : str
        Virtual path of the entry currently being processed.
    bytes_transferred : int
        Bytes processed so far for the current entry.
    file_size : int
        Total size in bytes of the current entry.
    total_bytes_transferred : int
        Cumulative bytes processed across the whole operation.
    total_archive_size : int
        Total expected bytes across the whole operation.
    """

    entry_name: str
    bytes_transferred: int
    file_size: int
    total_bytes_transferred: int
    total_archive_size: int

    @property
    def percent(self) -> float:
        """Overall completion percentage clamped to ``[0.0, 100.0]``."""
        if self.total_archive_size <= 0:
            return 0.0
        ratio = (self.total_bytes_transferred / self.total_archive_size) * 100.0
        return max(0.0, min(100.0, ratio))


type ProgressCallback = Callable[[ProgressInfo], bool]


class ArchiveSessionProtocol(Protocol):
    """
    Read-side session interface shared by single archives and future overlay stacks.

    Notes
    -----
    Workers, tree models, and preview widgets depend on this protocol rather than
    concrete `lotm.big` types so future `BigOverlay` workspaces drop in cleanly.
    """

    @property
    def source_path(self) -> Path:
        """Filesystem path backing this session."""
        ...

    @property
    def source_label(self) -> str:
        """Short display label for tabs and window titles."""
        ...

    @property
    def closed(self) -> bool:
        """Whether the underlying archive handle has been closed."""
        ...

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        """Return archive entries matching an optional glob filter."""
        ...

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        """Read up to `max_bytes` from an entry directly into memory."""
        ...

    def close(self) -> None:
        """Release underlying native archive handles."""
        ...


def _entry_to_info(entry: BigEntry) -> ArchiveEntryInfo:
    """Convert a native BigEntry binding into a pure-Python ArchiveEntryInfo."""
    return ArchiveEntryInfo(
        name=entry.name,
        size=entry.size,
        offset=entry.offset,
    )


def _overwrite_to_info(entry: BigOverwriteEntry) -> OverwriteEntryInfo:
    """Convert a native BigOverwriteEntry into a pure-Python OverwriteEntryInfo."""
    return OverwriteEntryInfo(
        name=entry.name,
        size=entry.size,
        offset=entry.offset,
        target_path=Path(entry.target_path),
        existing_size=entry.existing_size,
        is_directory=entry.is_directory,
    )


def _report_to_info(report: ProgressReport) -> ProgressInfo:
    """Convert a native ProgressReport binding into a pure-Python ProgressInfo."""
    return ProgressInfo(
        entry_name=report.entry_name,
        bytes_transferred=report.bytes_transferred,
        file_size=report.file_size,
        total_bytes_transferred=report.total_bytes_transferred,
        total_archive_size=report.total_archive_size,
    )


class BigArchiveSession:
    """
    Facade over `lotm.big.BigArchive` providing safe previews and extraction.

    Parameters
    ----------
    file_path : str | os.PathLike[str]
        Path to an existing EA BIG4 ``.big`` archive file.

    Raises
    ------
    ArchiveNotFoundError
        If `file_path` does not exist or is not a regular file.
    ArchiveFormatError
        If the archive header or index table is malformed.
    ArchiveSecurityError
        If opening the archive violates `lotm` security invariants.
    ArchiveIOError
        If the file cannot be opened or read.

    Notes
    -----
    The underlying `lotm.big.BigArchive` is lock-free for concurrent reads once
    loaded, but the caller (such as `JobManager`) is responsible for ensuring
    `close()` is not called while background workers are still active.
    """

    def __init__(self, file_path: str | os.PathLike[str]) -> None:
        resolved_path = Path(file_path)
        if not resolved_path.is_file():
            raise ArchiveNotFoundError(
                f"Archive file not found: '{resolved_path}'.",
            )
        self._file_path = resolved_path
        self._archive: BigArchive | None = None
        try:
            self._archive = BigArchive(resolved_path)
        except Exception as exc:
            raise_translated_archive_error(exc, f"open '{resolved_path.name}'")

    @property
    def source_path(self) -> Path:
        """Filesystem path to the opened ``.big`` archive."""
        return self._file_path

    @property
    def source_label(self) -> str:
        """Filename displayed on workspace tabs."""
        return self._file_path.name

    @property
    def closed(self) -> bool:
        """Whether the underlying `BigArchive` handle is closed."""
        return self._archive is None or self._archive.closed

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: object = None,
        exc_val: object = None,
        exc_tb: object = None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close and release the underlying `BigArchive` handle idempotently."""
        if self._archive is not None:
            if not self._archive.closed:
                self._archive.close()
            self._archive = None

    def _require_archive(self) -> BigArchive:
        """Return the open native archive or raise ArchiveIOError when closed."""
        if self._archive is None or self._archive.closed:
            raise ArchiveIOError(
                f"Archive '{self._file_path.name}' is already closed.",
            )
        return self._archive

    def _resolve_entry(self, archive: BigArchive, entry_name: str) -> BigEntry:
        """Resolve a virtual entry and translate missing-entry errors."""
        try:
            return archive.resolve(entry_name)
        except BigArchiveError as exc:
            detail = str(exc)
            if type(exc) is BigArchiveError and "not found" in detail.lower():
                raise ArchiveNotFoundError(
                    f"Archive entry '{entry_name}' was not found in "
                    f"'{self._file_path.name}'.",
                    detail,
                ) from exc
            raise_translated_archive_error(exc, f"resolve '{entry_name}'")
        except Exception as exc:
            raise_translated_archive_error(exc, f"resolve '{entry_name}'")

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        """
        List indexed entries in the archive, optionally restricted by a glob pattern.

        Parameters
        ----------
        filter_pattern : str, default=""
            Optional glob pattern matching virtual entry paths.

        Returns
        -------
        list[ArchiveEntryInfo]
            Immutable metadata records for all matching entries.

        Raises
        ------
        ArchiveIOError
            If the session is closed or reading fails.
        """
        archive = self._require_archive()
        try:
            native_entries = archive.get_entries(filter_pattern)
        except Exception as exc:
            raise_translated_archive_error(exc, f"list '{self._file_path.name}'")
        return [_entry_to_info(entry) for entry in native_entries]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        """
        Read up to `max_bytes` of a virtual entry directly into memory.

        Parameters
        ----------
        entry_name : str
            Virtual archive path of the entry to inspect.
        max_bytes : int
            Maximum number of bytes to buffer in memory (must be non-negative).

        Returns
        -------
        PreviewPayload
            Buffered prefix bytes, full entry size, and truncation flag.

        Raises
        ------
        ArchiveValidationError
            If `max_bytes` is negative.
        ArchiveNotFoundError
            If `entry_name` does not exist in the archive.
        ArchiveIOError
            If the archive is closed or an I/O read fails.
        """
        if max_bytes < 0:
            raise ArchiveValidationError("Preview byte limit must be non-negative.")
        archive = self._require_archive()
        entry = self._resolve_entry(archive, entry_name)

        if max_bytes == 0:
            return PreviewPayload(
                data=b"",
                total_size=entry.size,
                truncated=entry.size > 0,
            )

        if entry.size <= max_bytes:
            try:
                data = archive.read_entry(entry)
            except Exception as exc:
                raise_translated_archive_error(exc, f"read '{entry_name}'")
            return PreviewPayload(
                data=data,
                total_size=entry.size,
                truncated=False,
            )

        chunks: list[bytes] = []
        collected = 0
        truncated = False

        def on_chunk(chunk: memoryview) -> bool:
            nonlocal collected, truncated
            remaining = max_bytes - collected
            if remaining <= 0:
                truncated = True
                return False
            if len(chunk) >= remaining:
                chunks.append(bytes(chunk[:remaining]))
                collected += remaining
                truncated = True
                return False
            chunks.append(bytes(chunk))
            collected += len(chunk)
            return True

        try:
            archive.stream_entry(entry, on_chunk)
        except BigArchiveError as exc:
            if not truncated:
                raise_translated_archive_error(exc, f"preview '{entry_name}'")
        except Exception as exc:
            raise_translated_archive_error(exc, f"preview '{entry_name}'")

        return PreviewPayload(
            data=b"".join(chunks),
            total_size=entry.size,
            truncated=True,
        )

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        """
        Inspect `output_dir` for existing files or directories that extraction
        would overwrite.

        Parameters
        ----------
        output_dir : str | os.PathLike[str]
            Destination directory to inspect. Returns an empty list if the
            directory does not yet exist.
        filter_pattern : str, default=""
            Optional glob filter restricting which entries are checked.

        Returns
        -------
        list[OverwriteEntryInfo]
            Collision records describing each conflicting destination path.

        Raises
        ------
        ArchiveValidationError
            If `output_dir` exists and is not a directory.
        ArchiveSecurityError
            If any matching entry fails `lotm` path security validation.
        ArchiveIOError
            If the archive is closed or filesystem inspection fails.
        """
        archive = self._require_archive()
        dest_path = Path(output_dir)
        try:
            native_overwrites = archive.find_overwrites(
                dest_path,
                filter_pattern=filter_pattern,
            )
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"check overwrites for '{self._file_path.name}'",
            )
        return [_overwrite_to_info(item) for item in native_overwrites]

    def extract(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
        progress_callback: ProgressCallback | None = None,
        create_directories: bool = True,
        safe_mode: bool = False,
    ) -> None:
        """
        Extract matching archive entries to a target directory preserving hierarchy.

        Parameters
        ----------
        output_dir : str | os.PathLike[str]
            Destination directory for extracted files.
        filter_pattern : str, default=""
            Optional glob filter restricting which entries are extracted.
        progress_callback : ProgressCallback | None, default=None
            Optional callback receiving `ProgressInfo`; return ``False`` to cancel.
        create_directories : bool, default=True
            If ``True``, creates `output_dir` automatically when missing.
        safe_mode : bool, default=False
            If ``True``, stages extracted files in a same-volume temporary
            directory and commits them transactionally with rollback on error
            or cancellation.

        Raises
        ------
        OperationCancelledError
            If `progress_callback` returns ``False``.
        ArchiveSecurityError
            If extraction triggers `lotm` Zip-Slip, ADS, symlink, or Zip-Bomb guards.
        ArchiveNotFoundError
            If `create_directories` is ``False`` and `output_dir` does not exist.
        ArchiveIOError
            If the archive is closed or disk writes fail.
        """
        archive = self._require_archive()
        dest_path = Path(output_dir)
        was_cancelled = False

        def on_progress(report: ProgressReport) -> bool:
            nonlocal was_cancelled
            if progress_callback is None:
                return True
            if not progress_callback(_report_to_info(report)):
                was_cancelled = True
                return False
            return True

        native_callback = on_progress if progress_callback is not None else None
        try:
            archive.extract_all(
                dest_path,
                progress_callback=native_callback,
                filter_pattern=filter_pattern,
                create_directories=create_directories,
                safe_mode=safe_mode,
            )
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"extract '{self._file_path.name}'",
                was_cancelled=was_cancelled,
            )

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        """
        Stream a single archive entry atomically to an explicit destination file path.

        Parameters
        ----------
        entry_name : str
            Virtual path of the entry inside the archive.
        destination_file : str | os.PathLike[str]
            Target file path on disk; its parent directory must already exist.
        progress_callback : ProgressCallback | None, default=None
            Optional callback receiving `ProgressInfo`; return ``False`` to cancel.

        Returns
        -------
        int
            Total number of bytes written to `destination_file`.

        Raises
        ------
        ArchiveNotFoundError
            If `entry_name` is not found or the target parent directory is missing.
        OperationCancelledError
            If `progress_callback` returns ``False``.
        ArchiveIOError
            If the archive is closed or filesystem I/O fails.
        """
        archive = self._require_archive()
        dest_path = Path(destination_file)
        if not dest_path.parent.is_dir():
            raise ArchiveNotFoundError(
                f"Destination directory does not exist: '{dest_path.parent}'.",
            )

        entry = self._resolve_entry(archive, entry_name)

        written = 0
        was_cancelled = False
        progress_emitted = False
        temp_path: Path | None = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=dest_path.parent,
                prefix=f".{dest_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                temp_path = Path(tmp_file.name)

                def on_chunk(chunk: memoryview) -> bool:
                    nonlocal progress_emitted, was_cancelled, written
                    tmp_file.write(chunk)
                    written += len(chunk)
                    if progress_callback is not None:
                        progress_emitted = True
                        info = ProgressInfo(
                            entry_name=entry.name,
                            bytes_transferred=written,
                            file_size=entry.size,
                            total_bytes_transferred=written,
                            total_archive_size=entry.size,
                        )
                        if not progress_callback(info):
                            was_cancelled = True
                            return False
                    return True

                archive.stream_entry(entry, on_chunk)
                if was_cancelled:
                    raise OperationCancelledError(
                        f"Cancelled extracting '{entry.name}'.",
                    )
                if (
                    entry.size == 0
                    and progress_callback is not None
                    and not progress_emitted
                ):
                    info = ProgressInfo(
                        entry_name=entry.name,
                        bytes_transferred=0,
                        file_size=0,
                        total_bytes_transferred=0,
                        total_archive_size=0,
                    )
                    if not progress_callback(info):
                        was_cancelled = True
                        raise OperationCancelledError(
                            f"Cancelled extracting '{entry.name}'.",
                        )
                tmp_file.flush()
            os.replace(temp_path, dest_path)
            temp_path = None
        except Exception as exc:
            if temp_path is not None:
                with contextlib.suppress(OSError):
                    temp_path.unlink(missing_ok=True)
            raise_translated_archive_error(
                exc,
                f"extract '{entry_name}'",
                was_cancelled=was_cancelled,
            )

        return written


def pack_directory(
    source_dir: str | os.PathLike[str],
    output_file: str | os.PathLike[str],
    *,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    """
    Pack a directory on disk into an EA BIG4 archive using `lotm.big.pack`.

    Parameters
    ----------
    source_dir : str | os.PathLike[str]
        Root directory whose files will be archived.
    output_file : str | os.PathLike[str]
        Destination ``.big`` file path.
    progress_callback : ProgressCallback | None, default=None
        Optional callback receiving `ProgressInfo`; return ``False`` to cancel.

    Returns
    -------
    pathlib.Path
        Resolved filesystem path of the created archive.

    Raises
    ------
    ArchiveNotFoundError
        If `source_dir` or the parent directory of `output_file` does not exist.
    ArchiveValidationError
        If `output_file` is inside `source_dir` or paths collide case-insensitively.
    ArchiveFormatError
        If a file or total archive exceeds the 4 GiB BIG4 limit.
    OperationCancelledError
        If `progress_callback` returns ``False``.
    ArchiveIOError
        If filesystem I/O fails during packing.
    """
    source_path = Path(source_dir)
    output_path = Path(output_file)
    was_cancelled = False

    def on_progress(report: ProgressReport) -> bool:
        nonlocal was_cancelled
        if progress_callback is None:
            return True
        if not progress_callback(_report_to_info(report)):
            was_cancelled = True
            return False
        return True

    native_callback = on_progress if progress_callback is not None else None
    try:
        pack(
            source_path,
            output_path,
            progress_callback=native_callback,
        )
    except Exception as exc:
        raise_translated_archive_error(
            exc,
            f"pack '{source_path.name}' into '{output_path.name}'",
            was_cancelled=was_cancelled,
        )

    return resolve_path(output_path)


__all__ = [
    "ArchiveEntryInfo",
    "ArchiveSessionProtocol",
    "BigArchiveSession",
    "OverwriteEntryInfo",
    "PreviewPayload",
    "ProgressCallback",
    "ProgressInfo",
    "pack_directory",
]
