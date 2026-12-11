"""
@file src/lotm_forge/core/overlay.py
@brief Pure-Python SAGE load-order overlay session wrapping lotm.big.BigOverlay.

Copyright (c) 2026 Błażej Chojnacki <blazej.chojnacki@outlook.com>
Part of the Lord of the Mods Forge (lotm-forge) project.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, Self

from lotm.big import (
    BigEntryNotFoundError,
    BigOverlay,
    BigOverlayEntry,
    ProgressReport,
)

from .errors import (
    ArchiveIOError,
    ArchiveNotFoundError,
    ArchiveValidationError,
    OperationCancelledError,
    raise_translated_archive_error,
)
from .paths import resolve_path
from .session import (
    ArchiveEntryInfo,
    ArchiveSessionProtocol,
    OverwriteEntryInfo,
    PreviewPayload,
    ProgressCallback,
    ProgressInfo,
    _overwrite_to_info,
    _report_to_info,
)


class OverlaySessionProtocol(ArchiveSessionProtocol, Protocol):
    """
    Protocol for multi-archive SAGE load-order overlay sessions.
    """

    @property
    def mounted_archives(self) -> tuple[Path, ...]:
        """Mounted `.big` archive paths ordered from base to highest-priority."""
        ...

    @property
    def source_dir(self) -> Path | None:
        """Backing directory if opened via `from_directory`, otherwise ``None``."""
        ...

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
        """Extract winning overlay entries matching `filter_pattern` to `output_dir`."""
        ...

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        """Stream a single winning virtual entry atomically to `destination_file`."""
        ...

    def resolve_override_chain(
        self,
        entry_name: str,
    ) -> tuple[ArchiveEntryInfo, ...]:
        """Return the full load-order override chain (base first, winner last)."""
        ...


def _overlay_entry_to_info(entry: BigOverlayEntry) -> ArchiveEntryInfo:
    """Convert a native BigOverlayEntry into a pure-Python ArchiveEntryInfo."""
    return ArchiveEntryInfo(
        name=entry.name,
        size=entry.size,
        offset=entry.offset,
        source_archive=Path(entry.source_archive),
        override_count=entry.override_count,
    )


def _format_overlay_label(
    archive_count: int,
    *,
    source_dir: Path | None = None,
    first_archive: Path | None = None,
) -> str:
    """Build a concise human-readable tab label for an overlay session."""
    if source_dir is not None:
        if archive_count == 0:
            return f"Overlay: {source_dir.name} (empty)"
        noun = "archive" if archive_count == 1 else "archives"
        return f"Overlay: {source_dir.name} ({archive_count} {noun})"
    if archive_count == 1 and first_archive is not None:
        return f"Overlay: {first_archive.name}"
    return f"Overlay ({archive_count} archives)"


class BigOverlaySession:
    """
    Facade over `lotm.big.BigOverlay` supporting previews, overwrite scans,
    and winning-entry extraction with optional transactional `safe_mode`.

    Notes
    -----
    Construct instances via `from_directory` or `from_archives`. Because
    `lotm.big.BigOverlay` handles are lock-free, coordinate concurrent worker
    access and deferred closing via `JobManager` leases and `WritePathGuard`.
    """

    def __init__(
        self,
        overlay: BigOverlay,
        *,
        source_path: Path,
        source_dir: Path | None,
        label: str,
    ) -> None:
        self._overlay: BigOverlay | None = overlay
        self._source_path = source_path
        self._source_dir = source_dir
        self._label = label
        try:
            self._mounted_archives = tuple(
                resolve_path(path) for path in overlay.mounted_archives
            )
        except BaseException:
            if not overlay.closed:
                overlay.close()
            self._overlay = None
            raise

    @classmethod
    def from_directory(
        cls,
        dir_path: str | os.PathLike[str],
    ) -> BigOverlaySession:
        """
        Mount all `.big` archives in `dir_path` in alphabetical SAGE load order.

        Parameters
        ----------
        dir_path : str | os.PathLike[str]
            Existing directory containing `.big` archive files.

        Returns
        -------
        BigOverlaySession
            Opened overlay session over the directory's archives.

        Raises
        ------
        ArchiveNotFoundError
            If `dir_path` does not exist or is not a directory.
        ArchiveFormatError
            If any `.big` archive header in `dir_path` is malformed.
        ArchiveIOError
            If scanning or opening any archive fails.
        """
        resolved_dir = resolve_path(dir_path)
        if not resolved_dir.is_dir():
            raise ArchiveNotFoundError(
                f"Overlay directory not found: '{resolved_dir}'.",
            )
        try:
            overlay = BigOverlay.from_directory(resolved_dir)
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"open overlay directory '{resolved_dir.name}'",
            )

        count = len(overlay.mounted_archives)
        return cls(
            overlay,
            source_path=resolved_dir,
            source_dir=resolved_dir,
            label=_format_overlay_label(count, source_dir=resolved_dir),
        )

    @classmethod
    def from_archives(
        cls,
        archive_paths: Sequence[str | os.PathLike[str]],
    ) -> BigOverlaySession:
        """
        Mount an explicit ordered sequence of `.big` archives (last archive wins).

        Parameters
        ----------
        archive_paths : Sequence[str | os.PathLike[str]]
            Non-empty ordered sequence of `.big` archive file paths.

        Returns
        -------
        BigOverlaySession
            Opened overlay session reflecting the requested load order.

        Raises
        ------
        ArchiveValidationError
            If `archive_paths` is empty.
        ArchiveNotFoundError
            If any path does not exist or is not a regular file.
        ArchiveFormatError
            If any mounted archive header is malformed.
        ArchiveIOError
            If opening any archive fails.
        """
        if not archive_paths:
            raise ArchiveValidationError(
                "Select at least one .big archive to open an overlay.",
            )

        resolved_paths: list[Path] = []
        for raw_path in archive_paths:
            resolved = resolve_path(raw_path)
            if not resolved.is_file():
                raise ArchiveNotFoundError(
                    f"Overlay archive not found: '{resolved}'.",
                )
            resolved_paths.append(resolved)

        try:
            overlay = BigOverlay.from_archives(resolved_paths)
        except Exception as exc:
            raise_translated_archive_error(exc, "open custom overlay")

        return cls(
            overlay,
            source_path=resolved_paths[0].parent,
            source_dir=None,
            label=_format_overlay_label(
                len(resolved_paths),
                first_archive=resolved_paths[0],
            ),
        )

    @property
    def source_path(self) -> Path:
        """Directory backing this overlay (or first archive's parent directory)."""
        return self._source_path

    @property
    def source_dir(self) -> Path | None:
        """Explicit directory if opened via `from_directory`, otherwise ``None``."""
        return self._source_dir

    @property
    def source_label(self) -> str:
        """Short display label for tabs and window titles."""
        return self._label

    @property
    def mounted_archives(self) -> tuple[Path, ...]:
        """Mounted `.big` archive paths ordered from base to highest priority."""
        return self._mounted_archives

    @property
    def closed(self) -> bool:
        """Whether the underlying `BigOverlay` handle is closed."""
        return self._overlay is None or self._overlay.closed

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
        """Close and release the underlying `BigOverlay` handle idempotently."""
        if self._overlay is not None:
            if not self._overlay.closed:
                self._overlay.close()
            self._overlay = None

    def _require_overlay(self) -> BigOverlay:
        """Return the active native overlay or raise ArchiveIOError when closed."""
        if self._overlay is None or self._overlay.closed:
            raise ArchiveIOError(
                f"Overlay '{self._label}' is already closed.",
            )
        return self._overlay

    def _resolve_entry(
        self,
        overlay: BigOverlay,
        entry_name: str,
    ) -> BigOverlayEntry:
        """Resolve a winning virtual entry and translate missing-entry errors."""
        try:
            return overlay.resolve(entry_name)
        except BigEntryNotFoundError as exc:
            raise ArchiveNotFoundError(
                f"Archive entry '{entry_name}' was not found in '{self._label}'.",
                str(exc),
            ) from exc
        except Exception as exc:
            raise_translated_archive_error(exc, f"resolve '{entry_name}'")

    def resolve_override_chain(
        self,
        entry_name: str,
    ) -> tuple[ArchiveEntryInfo, ...]:
        """
        Return the full load-order override chain for `entry_name`.

        Parameters
        ----------
        entry_name : str
            Virtual archive path to inspect across mounted overlay layers.

        Returns
        -------
        tuple[ArchiveEntryInfo, ...]
            Override chain ordered from base archive (oldest) to winning archive
            (newest).

        Raises
        ------
        ArchiveNotFoundError
            If `entry_name` does not exist in any mounted archive.
        ArchiveIOError
            If the overlay session is closed or lookup fails.
        """
        overlay = self._require_overlay()
        try:
            chain = overlay.resolve_all(entry_name)
        except BigEntryNotFoundError as exc:
            raise ArchiveNotFoundError(
                f"Archive entry '{entry_name}' was not found in '{self._label}'.",
                str(exc),
            ) from exc
        except Exception as exc:
            raise_translated_archive_error(
                exc, f"resolve override chain '{entry_name}'"
            )
        return tuple(_overlay_entry_to_info(entry) for entry in chain)

    def get_entries(self, filter_pattern: str = "") -> list[ArchiveEntryInfo]:
        """
        Return all winning effective entries across the overlay load order.

        Parameters
        ----------
        filter_pattern : str, default=""
            Optional glob pattern matching virtual entry paths.

        Returns
        -------
        list[ArchiveEntryInfo]
            Winning entry snapshots including `source_archive` and `override_count`.

        Raises
        ------
        ArchiveIOError
            If the overlay session is closed or reading fails.
        """
        overlay = self._require_overlay()
        try:
            native_entries = overlay.get_entries(filter_pattern)
        except Exception as exc:
            raise_translated_archive_error(exc, f"list '{self._label}'")
        return [_overlay_entry_to_info(entry) for entry in native_entries]

    def read_preview(self, entry_name: str, max_bytes: int) -> PreviewPayload:
        """
        Read up to `max_bytes` from the winning overlay entry into memory.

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
            If `entry_name` does not exist in the overlay.
        ArchiveIOError
            If the overlay session is closed or reading fails.
        """
        if max_bytes < 0:
            raise ArchiveValidationError("Preview byte limit must be non-negative.")
        overlay = self._require_overlay()
        entry = self._resolve_entry(overlay, entry_name)

        if max_bytes == 0:
            return PreviewPayload(
                data=b"",
                total_size=entry.size,
                truncated=entry.size > 0,
            )

        try:
            data = overlay.read_entry(entry.name, max_bytes=max_bytes)
        except Exception as exc:
            raise_translated_archive_error(exc, f"preview '{entry_name}'")

        return PreviewPayload(
            data=data,
            total_size=entry.size,
            truncated=entry.size > max_bytes,
        )

    def find_overwrites(
        self,
        output_dir: str | os.PathLike[str],
        *,
        filter_pattern: str = "",
    ) -> list[OverwriteEntryInfo]:
        """
        Scan `output_dir` for existing files or directories colliding with winning
        overlay entries.

        Parameters
        ----------
        output_dir : str | os.PathLike[str]
            Destination directory to inspect.
        filter_pattern : str, default=""
            Optional glob pattern restricting which winning entries are checked.

        Returns
        -------
        list[OverwriteEntryInfo]
            Collision records for every existing destination path.

        Raises
        ------
        ArchiveValidationError
            If `output_dir` exists and is not a directory.
        ArchiveSecurityError
            If any matching entry fails `lotm` path security validation.
        ArchiveIOError
            If the overlay session is closed or filesystem inspection fails.
        """
        overlay = self._require_overlay()
        dest_dir = Path(output_dir)
        try:
            native_overwrites = overlay.find_overwrites(
                dest_dir,
                filter_pattern=filter_pattern,
            )
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"check overwrites for '{self._label}'",
            )
        return [_overwrite_to_info(item) for item in native_overwrites]

    def extract_entry_to_file(
        self,
        entry_name: str,
        destination_file: str | os.PathLike[str],
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        """
        Stream a single winning overlay entry atomically to `destination_file`.

        Parameters
        ----------
        entry_name : str
            Virtual path of the entry inside the overlay.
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
            If `entry_name` is missing or the destination parent directory does
            not exist.
        OperationCancelledError
            If `progress_callback` returns ``False``.
        ArchiveIOError
            If the overlay session is closed or disk writes fail.
        """
        overlay = self._require_overlay()
        dest_path = Path(destination_file)
        if not dest_path.parent.is_dir():
            raise ArchiveNotFoundError(
                f"Destination directory does not exist: '{dest_path.parent}'.",
            )

        entry = self._resolve_entry(overlay, entry_name)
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

                overlay.stream_entry(entry.name, on_chunk)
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
        Extract winning overlay entries matching `filter_pattern` into `output_dir`.

        Parameters
        ----------
        output_dir : str | os.PathLike[str]
            Destination directory for extracted files.
        filter_pattern : str, default=""
            Optional glob filter restricting which winning entries are extracted.
        progress_callback : ProgressCallback | None, default=None
            Optional callback receiving `ProgressInfo`; return ``False`` to cancel.
        create_directories : bool, default=True
            If ``True``, creates `output_dir` automatically when missing.
        safe_mode : bool, default=False
            If ``True``, stages extracted files inside a hidden same-volume
            temporary directory and commits them transactionally with rollback
            on cancellation or I/O errors.

        Raises
        ------
        OperationCancelledError
            If `progress_callback` returns ``False``.
        ArchiveSecurityError
            If extraction triggers `lotm` path security or amplification guards.
        ArchiveValidationError
            If `output_dir` is not a directory or is missing when
            `create_directories` is ``False``.
        ArchiveIOError
            If the overlay session is closed or disk writes fail.
        """
        overlay = self._require_overlay()
        dest_dir = Path(output_dir)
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
            overlay.extract_all(
                dest_dir,
                progress_callback=native_callback,
                filter_pattern=filter_pattern,
                create_directories=create_directories,
                safe_mode=safe_mode,
            )
        except Exception as exc:
            raise_translated_archive_error(
                exc,
                f"extract '{self._label}'",
                was_cancelled=was_cancelled,
            )


__all__ = [
    "BigOverlaySession",
    "OverlaySessionProtocol",
]
